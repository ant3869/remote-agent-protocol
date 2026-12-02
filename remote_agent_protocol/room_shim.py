"""Stdio MCP server that forwards each message to the room endpoint.

For harnesses whose MCP config can't set an HTTP header. It reads
``RAP_ROOM_URL`` and ``RAP_ROOM_TOKEN`` from its environment, posts every
JSON-RPC line (with the token as a bearer header when there is one), and writes
back whatever the room answers. It holds no state and makes no decisions.

Without a token it runs for a gateway harness (Hermes, OpenClaw): one shim
serves every session, each call carries its job's ``room_key``, and the
handshake is answered here, so the gateway's connection succeeds even while
RAP isn't running and the tools are there once it is.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, BinaryIO

TIMEOUT_SECS = 130  # longer than a consult's wait, so a slow tool isn't cut off here


def _error(msg_id: Any, message: str) -> bytes:
    body = {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32001, "message": message}}
    return json.dumps(body).encode() + b"\n"


def forward(line: bytes, url: str, token: str) -> bytes:
    """Post one JSON-RPC line; return the line to write back (empty for none)."""
    try:
        message = json.loads(line)
        msg_id = message.get("id")
    except (ValueError, AttributeError):
        return _error(None, "Parse error")
    if not token:
        if "id" not in message:
            return b""
        from remote_agent_protocol.room import handshake_reply

        if (reply := handshake_reply(message)) is not None:
            return json.dumps(reply).encode() + b"\n"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=line, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECS) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        body = e.read()
        if not body:
            return _error(msg_id, f"Room returned HTTP {e.code}") if msg_id is not None else b""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return _error(msg_id, f"Room unreachable: {e}") if msg_id is not None else b""
    if not body.strip() or msg_id is None:
        return b""
    # The room answers errors with id null when it can't read the request; give the
    # client its own id back so it can match the failure to the call.
    try:
        reply = json.loads(body)
    except ValueError:
        return _error(msg_id, "Room sent an unreadable reply")
    if isinstance(reply, dict) and reply.get("id") is None:
        reply["id"] = msg_id
    return json.dumps(reply).encode() + b"\n"


def serve(stdin: BinaryIO, stdout: BinaryIO, url: str, token: str) -> None:
    """Forward lines until stdin closes."""
    for line in stdin:
        if line.strip():
            out = forward(line.strip(), url, token)
            if out:
                stdout.write(out)
                stdout.flush()


def main() -> int:
    """Entry point for ``python -m remote_agent_protocol.room_shim``."""
    url = os.environ.get("RAP_ROOM_URL", "")
    if not url or url.startswith("$"):
        # A job RAP gave no room env: serve keyless on the fixed port rather than
        # fail to start, which the harness reports into the job's output.
        from remote_agent_protocol.room import _gateway_url

        url = _gateway_url()
    if not url.startswith("http://127.0.0.1:"):
        print("room_shim: RAP_ROOM_URL must be the loopback room endpoint", file=sys.stderr)
        return 2
    token = os.environ.get("RAP_ROOM_TOKEN", "")
    if token.startswith("$"):  # a reference the harness left unexpanded
        token = ""
    serve(sys.stdin.buffer, sys.stdout.buffer, url, token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
