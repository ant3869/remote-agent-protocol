import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from remote_agent_protocol import process_guard


def _win32():
    return patch.object(process_guard.sys, "platform", "win32")


def _missing_path():
    path = process_guard.cfg.DATA_DIR / "test_jess_never_created.pid"
    if path.exists():
        path.unlink()
    return path


def _write(content: str):
    path = process_guard.cfg.DATA_DIR / "test_jess_lock.pid"
    path.write_text(content)
    return path


def _completed(stdout: str = ""):
    return SimpleNamespace(stdout=stdout, returncode=0)


class CloseInstanceTests(unittest.TestCase):
    def test_no_op_when_lock_file_is_missing(self) -> None:
        with _win32(), patch("subprocess.run") as run:
            process_guard.close_previous_instance(lock_file=_missing_path())
        run.assert_not_called()

    def test_no_op_when_lock_file_has_garbage(self) -> None:
        lock_file = _write("not-a-pid")
        with _win32(), patch("subprocess.run") as run:
            process_guard.close_previous_instance(lock_file=lock_file)
        run.assert_not_called()

    def test_no_op_on_non_windows_platforms(self) -> None:
        lock_file = _write("12345")
        with patch.object(process_guard.sys, "platform", "linux"), patch("subprocess.run") as run:
            process_guard.close_previous_instance(lock_file=lock_file)
        run.assert_not_called()

    def test_skips_a_pid_whose_command_line_does_not_match(self) -> None:
        # Guards against PID reuse: some unrelated process now has that PID.
        lock_file = _write("4242")
        with _win32(), patch("subprocess.run", return_value=_completed("notepad.exe\n")) as run:
            process_guard.close_previous_instance(lock_file=lock_file)
        self.assertEqual(run.call_count, 1)  # only the CIM query, never taskkill

    def test_kills_the_process_tree_when_identity_matches(self) -> None:
        lock_file = _write("4242")
        cim_output = _completed("python.exe -u -m remote_agent_protocol\n")
        with _win32(), patch("subprocess.run", side_effect=[cim_output, _completed()]) as run:
            process_guard.close_previous_instance(lock_file=lock_file)
        self.assertEqual(run.call_count, 2)
        kill_args = run.call_args_list[1].args[0]
        self.assertEqual(kill_args, ["taskkill", "/PID", "4242", "/T", "/F"])

    def test_kill_failure_does_not_raise(self) -> None:
        lock_file = _write("4242")
        cim_output = _completed("python.exe -m remote_agent_protocol.terminal\n")
        with _win32(), patch("subprocess.run", side_effect=[cim_output, OSError("boom")]):
            process_guard.close_previous_instance(lock_file=lock_file)  # must not raise


class SingleInstanceLockTests(unittest.TestCase):
    def test_acquires_lock_when_no_other_instance_holds_it(self) -> None:
        process_guard._mutex_handle = None
        kernel32 = SimpleNamespace(
            CreateMutexW=lambda *_a: 42,
            GetLastError=lambda: 0,
            CloseHandle=lambda _h: None,
        )
        with (
            _win32(),
            patch.object(
                process_guard.ctypes, "windll", SimpleNamespace(kernel32=kernel32), create=True
            ),
        ):
            self.assertTrue(process_guard.acquire_single_instance_lock("test-mutex"))
        self.assertEqual(process_guard._mutex_handle, 42)
        process_guard._mutex_handle = None

    def test_refuses_when_another_instance_already_holds_it(self) -> None:
        process_guard._mutex_handle = None
        closed: list[int] = []
        kernel32 = SimpleNamespace(
            CreateMutexW=lambda *_a: 42,
            GetLastError=lambda: process_guard._ERROR_ALREADY_EXISTS,
            CloseHandle=closed.append,
        )
        with (
            _win32(),
            patch.object(
                process_guard.ctypes, "windll", SimpleNamespace(kernel32=kernel32), create=True
            ),
        ):
            self.assertFalse(process_guard.acquire_single_instance_lock("test-mutex"))
        self.assertIsNone(process_guard._mutex_handle)
        self.assertEqual(closed, [42])

    def test_no_op_on_non_windows_platforms(self) -> None:
        with patch.object(process_guard.sys, "platform", "linux"):
            self.assertTrue(process_guard.acquire_single_instance_lock("test-mutex"))


class InstanceProbeTests(unittest.TestCase):
    """The launcher must be able to ask without claiming the slot."""

    def test_reports_a_running_instance_and_releases_the_probe_handle(self) -> None:
        closed: list[int] = []
        kernel32 = SimpleNamespace(OpenMutexW=lambda *_a: 7, CloseHandle=closed.append)
        with (
            _win32(),
            patch.object(
                process_guard.ctypes, "windll", SimpleNamespace(kernel32=kernel32), create=True
            ),
        ):
            self.assertTrue(process_guard.instance_is_running("test-mutex"))
        # A leaked handle would keep the slot looking taken after the app exits.
        self.assertEqual(closed, [7])

    def test_reports_a_free_machine_without_creating_the_lock(self) -> None:
        created: list = []
        kernel32 = SimpleNamespace(
            OpenMutexW=lambda *_a: 0,
            CreateMutexW=lambda *_a: created.append(_a) or 1,
            CloseHandle=lambda _h: None,
        )
        with (
            _win32(),
            patch.object(
                process_guard.ctypes, "windll", SimpleNamespace(kernel32=kernel32), create=True
            ),
        ):
            self.assertFalse(process_guard.instance_is_running("test-mutex"))
        self.assertEqual(created, [])

    def test_no_op_on_non_windows_platforms(self) -> None:
        with patch.object(process_guard.sys, "platform", "linux"):
            self.assertFalse(process_guard.instance_is_running("test-mutex"))


class CloseHandlerTests(unittest.TestCase):
    def _install(self, on_close):
        """Install the handler against a fake kernel32 and return the raw callback."""
        if not hasattr(process_guard.ctypes, "WINFUNCTYPE"):
            self.skipTest("the console handler needs Windows' ctypes.WINFUNCTYPE")
        registered: list = []
        kernel32 = SimpleNamespace(
            SetConsoleCtrlHandler=lambda handler, add: registered.append(handler) or True,
        )
        with (
            _win32(),
            patch.object(
                process_guard.ctypes, "windll", SimpleNamespace(kernel32=kernel32), create=True
            ),
        ):
            process_guard.install_close_handler(on_close)
        self.assertEqual(len(registered), 1)
        return registered[0]

    def test_close_event_runs_the_callback_and_reports_handled(self) -> None:
        calls: list[int] = []
        handler = self._install(lambda: calls.append(1))
        self.assertTrue(handler(process_guard._CTRL_CLOSE_EVENT))
        self.assertEqual(calls, [1])

    def test_logoff_and_shutdown_events_also_run_the_callback(self) -> None:
        calls: list[int] = []
        handler = self._install(lambda: calls.append(1))
        self.assertTrue(handler(process_guard._CTRL_LOGOFF_EVENT))
        self.assertTrue(handler(process_guard._CTRL_SHUTDOWN_EVENT))
        self.assertEqual(calls, [1, 1])

    def test_ctrl_c_event_is_left_to_pythons_own_handler(self) -> None:
        # CTRL_C_EVENT (0) is already KeyboardInterrupt via CPython's handler;
        # forwarding it here too would run cleanup twice.
        calls: list[int] = []
        handler = self._install(lambda: calls.append(1))
        self.assertFalse(handler(0))
        self.assertEqual(calls, [])

    def test_callback_exception_is_logged_not_raised(self) -> None:
        def _boom():
            raise RuntimeError("boom")

        handler = self._install(_boom)
        self.assertTrue(handler(process_guard._CTRL_CLOSE_EVENT))  # must not raise

    def test_no_op_on_non_windows_platforms(self) -> None:
        with (
            patch.object(process_guard.sys, "platform", "linux"),
            patch.object(process_guard.ctypes, "windll", create=True) as windll,
        ):
            process_guard.install_close_handler(lambda: None)
        windll.kernel32.SetConsoleCtrlHandler.assert_not_called()


class LockFileTests(unittest.TestCase):
    def test_write_lock_records_our_own_pid(self) -> None:
        lock_file = _missing_path()
        process_guard.write_lock(lock_file=lock_file)
        self.assertEqual(int(lock_file.read_text()), os.getpid())
        lock_file.unlink()

    def test_release_lock_removes_the_file(self) -> None:
        lock_file = _write(str(os.getpid()))
        process_guard.release_lock(lock_file=lock_file)
        self.assertFalse(lock_file.exists())

    def test_release_lock_does_not_remove_another_process_lock(self) -> None:
        lock_file = _write("999")
        process_guard.release_lock(lock_file=lock_file)
        self.assertTrue(lock_file.exists())
        lock_file.unlink()

    def test_close_previous_instance_does_not_kill_current_process(self) -> None:
        lock_file = _write(str(os.getpid()))
        with _win32(), patch("subprocess.run") as run:
            process_guard.close_previous_instance(lock_file=lock_file)
        run.assert_not_called()
        lock_file.unlink()

    def test_release_lock_is_a_no_op_when_already_gone(self) -> None:
        process_guard.release_lock(lock_file=_missing_path())  # must not raise


if __name__ == "__main__":
    unittest.main()


class ReclaimInstanceSlotTests(unittest.TestCase):
    """A crashed run's leftover must not stop the next launch."""

    def test_a_free_slot_needs_no_reclaiming(self) -> None:
        with patch.object(process_guard, "instance_is_running", return_value=False):
            self.assertTrue(process_guard.reclaim_instance_slot())

    def test_closing_the_recorded_leftover_is_enough(self) -> None:
        held = iter([True, False])
        closed: list = []
        with (
            patch.object(process_guard, "instance_is_running", lambda: next(held, False)),
            patch.object(process_guard, "close_previous_instance", closed.append),
            patch.object(process_guard, "app_instance_pids", return_value=[123]),
            patch.object(process_guard.subprocess, "run") as killer,
        ):
            self.assertTrue(process_guard.reclaim_instance_slot())
        self.assertEqual(len(closed), 1)
        killer.assert_not_called()  # no need to hunt processes when the PID file worked

    def test_a_leftover_that_never_recorded_a_pid_is_still_closed(self) -> None:
        # Crash before write_lock: the lock file names nobody, so the process
        # has to be identified by what it is running.
        killed: list = []

        def fake_run(args, **kwargs):
            killed.append(args)
            return _completed()

        with (
            patch.object(process_guard, "instance_is_running", lambda: not killed),
            patch.object(process_guard, "close_previous_instance", lambda *_a: None),
            patch.object(process_guard, "app_instance_pids", return_value=[4242]),
            patch.object(process_guard.subprocess, "run", fake_run),
        ):
            self.assertTrue(process_guard.reclaim_instance_slot(timeout=1.0))

        self.assertIn("4242", killed[0])

    def test_a_slot_held_by_something_unknown_is_reported_not_forced(self) -> None:
        with (
            patch.object(process_guard, "instance_is_running", return_value=True),
            patch.object(process_guard, "close_previous_instance", lambda *_a: None),
            patch.object(process_guard, "app_instance_pids", return_value=[]),
        ):
            self.assertFalse(process_guard.reclaim_instance_slot(timeout=0.3))

    def test_the_running_launcher_is_never_a_kill_candidate(self) -> None:
        # voice_stack's own command line carries the identity marker too; a
        # launcher that reaps itself solves nothing.
        completed = _completed(f"{os.getpid()}\n9999\n")
        with (
            _win32(),
            patch.object(process_guard.subprocess, "run", return_value=completed),
        ):
            self.assertEqual(process_guard.app_instance_pids(), [9999])
