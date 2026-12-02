import unittest

from remote_agent_protocol import config as cfg
from remote_agent_protocol import voice_commands

BACKENDS = {
    "mock": [],
    "hermes": [],
    "hermes-yolo": [],
    "code-puppy": [],
    "codex": [],
    "claude-code": [],
}
ALIASES = {
    "hermes": "hermes",
    "hermes yolo": "hermes-yolo",
    "code puppy": "code-puppy",
    "puppy": "code-puppy",
    "mock": "mock",
    "the mock agent": "mock",
    "codex": "codex",
    "claude code": "claude-code",
}


def parse(text: str):
    return voice_commands.parse_delegation(text, BACKENDS, ALIASES)


class ModelSwitchCommandTests(unittest.TestCase):
    def test_contextual_provider_switch(self):
        self.assertEqual(
            voice_commands.parse_model_switch("change to OpenAI", ALIASES),
            (None, "openai", False),
        )

    def test_explicit_agent_switch_and_retry(self):
        self.assertEqual(
            voice_commands.parse_model_switch("switch Code Puppy to OpenAI and retry", ALIASES),
            ("code-puppy", "openai", True),
        )

    def test_highest_latest_wording_is_deterministic(self):
        self.assertEqual(
            voice_commands.parse_model_switch(
                "use the highest latest OpenAI model for Hermes", ALIASES
            ),
            ("hermes", "openai", False),
        )

    def test_any_configured_provider_can_be_named(self):
        providers = ["openai", "openrouter", "9router"]
        self.assertEqual(
            voice_commands.parse_model_switch("Switch Hermes to OpenRouter.", ALIASES, providers),
            ("hermes", "openrouter", False),
        )
        self.assertEqual(
            voice_commands.parse_model_switch("switch hermes to open router", ALIASES, providers),
            ("hermes", "openrouter", False),
        )
        self.assertEqual(
            voice_commands.parse_model_switch("use 9router for codex", ALIASES, providers),
            ("codex", "9router", False),
        )

    def test_an_unconfigured_provider_is_not_a_switch(self):
        self.assertIsNone(
            voice_commands.parse_model_switch("switch Hermes to OpenRouter", ALIASES, ["openai"])
        )

    def test_plain_model_discussion_is_not_a_control_command(self):
        self.assertIsNone(
            voice_commands.parse_model_switch("is the OpenAI model any good?", ALIASES)
        )

    def test_retry_follow_up(self):
        self.assertTrue(voice_commands.is_retry_request("retry that task"))
        self.assertFalse(voice_commands.is_retry_request("tell me why retries matter"))


class AgentControlCommandTests(unittest.TestCase):
    def test_list_agents(self):
        self.assertEqual(
            voice_commands.parse_agent_control("list agents", BACKENDS, ALIASES),
            ("list", None),
        )

    def test_get_default_agent(self):
        self.assertEqual(
            voice_commands.parse_agent_control("what is my default agent", BACKENDS, ALIASES),
            ("get_default", None),
        )

    def test_set_default_agent(self):
        self.assertEqual(
            voice_commands.parse_agent_control(
                "make code puppy my default agent", BACKENDS, ALIASES
            ),
            ("set_default", "code-puppy"),
        )

    def test_unknown_default_agent_is_rejected(self):
        self.assertIsNone(
            voice_commands.parse_agent_control("make hal my default agent", BACKENDS, ALIASES)
        )


class ParseDelegationTests(unittest.TestCase):
    # -- real utterance from ant's logs that previously got vibed at ---------
    def test_real_utterance_tell_hermes_to_write_a_file(self):
        agent, task = parse(
            "Can you tell Hermes to write a file that says test and put it on my desktop?"
        )
        self.assertEqual(agent, "hermes")
        self.assertEqual(task, "write a file that says test and put it on my desktop")

    def test_ask_hermes_to(self):
        self.assertEqual(parse("ask hermes to check my emails"), ("hermes", "check my emails"))

    def test_typed_at_address(self):
        self.assertEqual(parse("@hermes check my emails"), ("hermes", "check my emails"))
        self.assertEqual(
            parse("@code puppy add tests to the repo"), ("code-puppy", "add tests to the repo")
        )
        self.assertEqual(parse("@code-puppy add tests"), ("code-puppy", "add tests"))
        self.assertIsNone(parse("@hermes"))

    def test_have_hermes_without_to(self):
        self.assertEqual(
            parse("Jess, have hermes summarize the news"),
            ("hermes", "summarize the news"),
        )

    def test_code_puppy_alias(self):
        self.assertEqual(
            parse("ask code puppy to add tests to the repo"),
            ("code-puppy", "add tests to the repo"),
        )

    def test_puppy_short_alias(self):
        self.assertEqual(
            parse("have puppy refactor the gui module"),
            ("code-puppy", "refactor the gui module"),
        )

    def test_spoken_alias_maps_to_yolo_backend(self):
        self.assertEqual(
            parse("please ask hermes yolo to clean up my downloads folder"),
            ("hermes-yolo", "clean up my downloads folder"),
        )

    def test_natural_explicit_forms_target_one_agent(self):
        expected = {
            "use hermes to check my email": ("hermes", "check my email"),
            "ask code puppy to inspect this repository": (
                "code-puppy",
                "inspect this repository",
            ),
            "have codex diagnose hermes": ("codex", "diagnose hermes"),
            "tell claude code to run the tests": ("claude-code", "run the tests"),
        }
        for text, result in expected.items():
            with self.subTest(text=text):
                self.assertEqual(parse(text), result)

    def test_direct_question_reaches_named_agent(self):
        self.assertEqual(
            parse("Hermes, what do you think about this?"),
            ("hermes", "what do you think about this"),
        )

    def test_empty_direct_address_does_not_dispatch(self):
        self.assertIsNone(parse("Hermes?"))

    # -- must NOT trigger (also straight from the logs) ----------------------
    def test_question_about_past_does_not_trigger(self):
        self.assertIsNone(parse("Did you ask Hermes to check for that?"))

    def test_status_question_does_not_trigger(self):
        self.assertIsNone(parse("Is Hermes still looking?"))

    def test_plain_chat_does_not_trigger(self):
        self.assertIsNone(parse("tell me a story about hermes the greek god"))

    def test_unknown_agent_does_not_trigger(self):
        self.assertIsNone(parse("ask gemini to write a poem"))

    def test_empty_task_does_not_trigger(self):
        self.assertIsNone(parse("ask hermes to"))

    def test_directly_addressed_agent_command(self):
        self.assertEqual(
            parse("Code Puppy, write unit tests for the router"),
            ("code-puppy", "write unit tests for the router"),
        )

    def test_direct_agent_status_statement_is_not_a_command(self):
        self.assertIsNone(parse("Hermes is still working on the report"))
        self.assertIsNone(parse("Hermes, are you still working on the report?"))

    def test_explicit_command_corpus_exceeds_95_percent_accuracy(self):
        commands = [
            "ask hermes to check the forecast",
            "tell hermes to research WebRTC",
            "have hermes summarize the report",
            "get hermes to inspect the logs",
            "please ask hermes to find the issue",
            "Jess, tell hermes to review the changes",
            "can you have hermes write the notes",
            "could you get hermes to compare the files",
            "ask code puppy to add unit tests",
            "tell code puppy to fix the parser",
            "have puppy refactor the module",
            "get puppy to run the checks",
            "Code Puppy, write a Python script",
            "Code Puppy, create a regression test",
            "Hermes, research the current API",
            "Hermes, check the installed version",
            "Mock, run a smoke test",
            "The mock agent, write a status line",
            "please tell hermes yolo to install the package",
            "Hermes yolo, remove the temporary file",
        ]

        recognized = sum(parse(command) is not None for command in commands)

        self.assertGreater(recognized / len(commands), 0.95)


class ParseImplicitTaskTests(unittest.TestCase):
    def parse(self, text: str):
        return voice_commands.parse_implicit_task(text)

    # -- should delegate: real-world actions ---------------------------------
    def test_file_write_on_desktop(self):
        task = self.parse("Write a file that says test and put it on my desktop.")
        self.assertIsNotNone(task)
        self.assertIn("desktop", task)

    # -- real utterances from ant's 2026-07-04 session that stayed chat ------
    def test_find_closest_place_delegates(self):
        task = self.parse("Find the closest firework stands to me.")
        self.assertIsNotNone(task)
        self.assertIn("firework", task)

    def test_find_directions_delegates(self):
        task = self.parse("Find me directions to the closest fireworks stand.")
        self.assertIsNotNone(task)
        self.assertIn("directions", task)

    def test_web_search_is_standalone(self):
        self.assertIsNotNone(self.parse("Search the web for the best VR games this year"))

    def test_look_up_is_standalone(self):
        self.assertIsNotNone(self.parse("Can you look up the weather in Dallas"))

    def test_download_is_standalone(self):
        self.assertIsNotNone(self.parse("download the latest ollama installer"))

    def test_check_inbox_needs_keyword_and_has_it(self):
        self.assertIsNotNone(self.parse("please check my inbox for anything important"))

    def test_create_folder(self):
        self.assertIsNotNone(self.parse("create a folder called projects on my desktop"))

    # -- regressions: real utterances that were MISSED (gui_boot.log 18:29) --
    def test_find_trending_github_repositories(self):
        self.assertIsNotNone(
            self.parse("Find the latest trending GitHub repositories that you think are neat.")
        )

    def test_find_github_repositories_second_phrasing(self):
        self.assertIsNotNone(
            self.parse("Find the GitHub repositories for me. They're trending at least five.")
        )

    def test_plural_keyword_matches(self):
        self.assertIsNotNone(self.parse("delete the old files in my downloads"))

    def test_check_the_news(self):
        self.assertIsNotNone(self.parse("check the news for anything about AI"))

    # -- regression: gui_boot.log 18:39 -- "go and" preamble was missed ------
    def test_go_and_find_preamble(self):
        self.assertIsNotNone(self.parse("Go and find me the top 5 trending github repos."))

    def test_i_want_you_to_preamble(self):
        self.assertIsNotNone(self.parse("I want you to check my inbox for new emails"))

    def test_you_should_preamble(self):
        self.assertIsNotNone(self.parse("you should look up the weather for tomorrow"))

    # -- regression: jess_runtime.log 23:26 -- fabricated storm forecast -----
    def test_give_me_the_forecast_delegates(self):
        task = self.parse("Give me the storm forecast for Bentonville.")
        self.assertIsNotNone(task)
        self.assertIn("forecast", task)

    def test_whats_the_weather_question_still_delegates(self):
        # Live data is the one exception to the question-word guard.
        self.assertIsNotNone(self.parse("What's the weather in Bentonville?"))

    def test_hows_the_traffic_delegates(self):
        self.assertIsNotNone(self.parse("how's the traffic on the way downtown"))

    def test_tell_me_the_news_delegates(self):
        self.assertIsNotNone(self.parse("tell me the news headlines this morning"))

    def test_past_tense_weather_question_stays_with_jess(self):
        self.assertIsNone(self.parse("did you check the weather yet?"))

    def test_weather_small_talk_stays_with_jess(self):
        self.assertIsNone(self.parse("the weather is really nice today"))

    # -- should NOT delegate: chat stays with Jess ---------------------------
    def test_write_me_a_poem_stays_with_jess(self):
        self.assertIsNone(self.parse("write me a poem about space"))

    def test_make_me_laugh_stays_with_jess(self):
        self.assertIsNone(self.parse("make me laugh"))

    def test_tell_me_a_joke_stays_with_jess(self):
        self.assertIsNone(self.parse("tell me a joke"))

    def test_question_about_files_stays_with_jess(self):
        self.assertIsNone(self.parse("what is a file system?"))

    def test_past_tense_question_stays_with_jess(self):
        self.assertIsNone(self.parse("did you write the file yet?"))

    def test_is_there_a_file_question_stays_with_jess(self):
        self.assertIsNone(self.parse("is there a file on my desktop already?"))

    def test_how_do_i_question_stays_with_jess(self):
        self.assertIsNone(self.parse("how do I create a folder on my desktop?"))

    def test_browser_word_does_not_trigger_browse_verb(self):
        self.assertIsNone(self.parse("my browser is acting weird lately"))

    def test_future_self_statement_does_not_delegate(self):
        self.assertIsNone(self.parse("I'm going to write some code today"))

    # -- regression: jess_runtime.log 2026-07-06 01:57 -- the persona answered
    # -- "do you have access to my email?" from its own guesswork -----------
    def test_do_you_have_access_to_my_email_delegates(self):
        self.assertIsNotNone(self.parse("do you have access to my email?"))

    def test_have_you_got_access_delegates(self):
        self.assertIsNotNone(self.parse("have you got access to my calendar?"))

    def test_can_you_access_my_files_delegates(self):
        self.assertIsNotNone(self.parse("can you access my files on this computer?"))

    def test_accessing_question_delegates(self):
        self.assertIsNotNone(self.parse("are you accessing my microphone right now?"))


class LocalRuntimeTimeQueryTests(unittest.TestCase):
    def test_current_clock_questions_are_recognized(self):
        for text in (
            "what time is it?",
            "what's the current time",
            "can you tell me what time it is right now",
            "tell me today's date",
            "what day is it",
        ):
            self.assertTrue(voice_commands.is_local_runtime_time_query(text), text)

    def test_live_lookups_with_time_words_are_not_host_clock_questions(self):
        for text in (
            "what time does the store open?",
            "what's the travel time to the airport?",
            "what date is the next concert?",
        ):
            self.assertFalse(voice_commands.is_local_runtime_time_query(text), text)


class ParseTaskCorrectionTests(unittest.TestCase):
    def test_correction_returns_the_instruction(self):
        self.assertEqual(
            voice_commands.parse_task_correction("Wait, actually use httpx instead"),
            "actually use httpx instead",
        )

    def test_plain_disagreement_is_not_a_task_correction(self):
        self.assertIsNone(voice_commands.parse_task_correction("No, I don't think so"))


class ParseAgentCancelTests(unittest.TestCase):
    def test_named_all_jobs(self):
        self.assertEqual(
            voice_commands.parse_agent_cancel(
                "Cancel all active Hermes jobs", {"hermes": "hermes"}
            ),
            ("hermes", True),
        )

    def test_purchase_or_appointment_is_not_agent_control(self):
        self.assertIsNone(voice_commands.parse_agent_cancel("Cancel my appointment", {}))


class ParseCapabilityRequestTests(unittest.TestCase):
    def parse(self, text: str):
        return voice_commands.parse_capability_request(text)

    # -- the real utterance from jess_runtime.log 2026-07-05 12:35 that got
    # -- flattened into "Enable YouTube video watching on the computer" ------
    def test_youtube_skill_request_is_a_capability_lookup(self):
        text = (
            "there's a skill or a package that helps agents watch YouTube videos "
            "I don't remember what it's called but can you make sure the "
            "batcomputer has that"
        )
        self.assertEqual(self.parse(text), text)

    def test_verbatim_casing_is_preserved(self):
        text = "There's a Package for parsing PDFs, I forgot the name, install it"
        self.assertEqual(self.parse(text), text)

    def test_forgot_the_name_variant(self):
        self.assertIsNotNone(
            self.parse("there's a package for X but I forgot the name, can we get it")
        )

    def test_some_skill_that_does_y_variant(self):
        self.assertIsNotNone(
            self.parse(
                "there's some skill that transcribes podcasts, no idea what "
                "it's called, can you make sure we have it"
            )
        )

    def test_i_think_its_called_variant(self):
        self.assertIsNotNone(
            self.parse("that download tool, I think it's called something like wget, add it")
        )

    def test_plural_capability_noun_matches(self):
        self.assertIsNotNone(
            self.parse("there are these plugins for linting, can't remember what they're called")
        )

    # -- must NOT trigger -----------------------------------------------------
    def test_named_install_takes_the_normal_path(self):
        self.assertIsNone(self.parse("install yt-dlp on the batcomputer"))

    def test_forgetful_chat_without_capability_noun_stays_chat(self):
        self.assertIsNone(self.parse("I watched a great movie, don't remember what it's called"))

    def test_capability_noun_without_uncertainty_stays_on_normal_path(self):
        self.assertIsNone(self.parse("tell me about the requests package"))

    def test_empty_utterance_does_not_trigger(self):
        self.assertIsNone(self.parse("   "))


class NamedBackendTests(unittest.TestCase):
    BACKENDS = {"codex": {}, "code-puppy": {}, "hermes": {}}
    ALIASES = {
        "code puppy": "code-puppy",
        "puppy": "code-puppy",
        "codex": "codex",
        "hermes": "hermes",
    }

    def named(self, text):
        return voice_commands.named_backend(text, self.BACKENDS, self.ALIASES)

    def test_an_agent_mentioned_mid_sentence_is_found(self):
        self.assertEqual(self.named("maybe code puppy could fix the tests"), "code-puppy")

    def test_no_mention_returns_none(self):
        self.assertIsNone(self.named("just fix the tests for me"))

    def test_word_boundaries_prevent_partial_matches(self):
        self.assertIsNone(self.named("ancient codexes are fascinating"))

    def test_longest_alias_wins(self):
        # "code puppy" and "puppy" both match; the longer, more specific alias
        # must be the one consulted first.
        self.assertEqual(self.named("the code puppy should do it"), "code-puppy")

    def test_unknown_backend_aliases_are_ignored(self):
        aliases = {"ghost": "not-a-backend"}
        self.assertIsNone(voice_commands.named_backend("ask ghost to help", self.BACKENDS, aliases))

    def test_single_transposition_typo_still_names_the_agent(self):
        # Regression (2026-09-19 live session): the user said "hermes" and
        # STT/the classifier's own echoed text rendered it as "hemres". The
        # exact word-boundary match found nothing, select_marker_backend fell
        # back to the default agent, and Butler then narrated "with Hermes"
        # while a completely different agent actually ran.
        self.assertEqual(self.named("try hemres on it"), "hermes")

    def test_codexes_stays_a_non_match_even_with_fuzzy_fallback(self):
        # The fuzzy fallback must not defeat the word-boundary guard above:
        # "codexes" is two insertions from "codex", not one adjacent-letter
        # transposition, so it must still be rejected.
        self.assertIsNone(self.named("ancient codexes are fascinating"))

    def test_fuzzy_fallback_never_guesses_between_two_close_aliases(self):
        # "hermez" is one substitution from both "hermes" and a contrived
        # second alias "hermex" for a different backend -- a tie must return
        # None rather than silently picking one, since a wrong guess here
        # would dispatch to the wrong agent.
        backends = dict(self.BACKENDS, other={})
        aliases = dict(self.ALIASES, hermex="other")
        self.assertIsNone(voice_commands.named_backend("hermez wants this", backends, aliases))


class AgentCancelPhrasingTests(unittest.TestCase):
    ALIASES = {"claude code": "claude-code", "code puppy": "code-puppy"}

    def cancel(self, text):
        return voice_commands.parse_agent_cancel(text, self.ALIASES)

    def test_cancel_whatever_a_named_agent_is_doing(self):
        self.assertEqual(
            self.cancel("Okay, cancel whatever Claude Code is doing currently."),
            ("claude-code", False),
        )

    def test_polite_request_prefix_still_cancels(self):
        # "I want you to cancel all tasks" failed live while two jobs ran on.
        self.assertEqual(self.cancel("I want you to cancel all tasks."), (None, True))

    def test_leading_correction_words_still_cancel(self):
        self.assertEqual(self.cancel("No, just cancel that task."), (None, False))

    def test_mere_mention_of_cancelling_is_not_a_command(self):
        self.assertIsNone(self.cancel("the build was cancelled overnight"))

    def test_bare_cancel_that_cancels_the_latest_job(self):
        # Live failure: "No, cancel. Cancel that." parsed as chat; the butler
        # claimed he cancelled while the job ran happily to completion.
        self.assertEqual(self.cancel("No, cancel. Cancel that."), (None, False))

    def test_bare_cancel_it_cancels_the_latest_job(self):
        self.assertEqual(self.cancel("Cancel it."), (None, False))

    def test_cancel_them_all_cancels_everything(self):
        self.assertEqual(self.cancel("cancel them all"), (None, True))

    def test_cancelling_a_calendar_item_is_not_an_agent_command(self):
        self.assertIsNone(self.cancel("cancel the meeting tomorrow"))


class AgentStatusPhrasingTests(unittest.TestCase):
    ALIASES = {"hermes": "hermes", "claude code": "claude-code"}

    def status(self, text):
        return voice_commands.parse_agent_status(text, self.ALIASES)

    def test_update_on_a_named_agents_task(self):
        self.assertEqual(
            self.status(
                "What about an update on the the Hermes task, the the configuration problem?"
            ),
            ("hermes",),
        )

    def test_generic_progress_question_matches_without_an_agent(self):
        self.assertEqual(
            self.status("can I get an update? Like how far along is the agent doing?"),
            (None,),
        )

    def test_named_agent_work_question_is_a_local_status_read(self):
        self.assertEqual(self.status("What is Hermes working on?"), ("hermes",))

    def test_short_follow_up_progress_question_is_a_local_status_read(self):
        self.assertEqual(self.status("How far along is it?"), (None,))

    def test_update_about_unrelated_topics_does_not_match(self):
        self.assertIsNone(self.status("give me an update on the weather situation"))

    def test_plain_chat_does_not_match(self):
        self.assertIsNone(self.status("tell me a story about progress in medicine"))

    def test_how_many_agents_running_matches_without_an_agent(self):
        # jess_runtime.log 2026-09-13 19:30:28: this phrasing reached the
        # classifier, which spawned a duplicate code-puppy job ("Check the
        # number of active agents") instead of answering from live job state.
        self.assertEqual(
            self.status("how many agents are actively running right now?"),
            (None,),
        )

    def test_is_anything_still_running_matches_when_agents_are_named(self):
        self.assertEqual(
            self.status("is anything still running with the agents?"),
            (None,),
        )

    def test_is_anything_still_running_without_agent_wording_does_not_match(self):
        self.assertIsNone(self.status("is anything still running in the kitchen?"))


class AgentRedirectPhrasingTests(unittest.TestCase):
    ALIASES = {"codex": "codex", "code puppy": "code-puppy"}

    def test_redirects_an_active_task_to_a_named_agent(self):
        self.assertEqual(
            voice_commands.parse_agent_redirect("Redirect that task to Codex", self.ALIASES),
            "codex",
        )

    def test_requires_a_specific_active_task_reference(self):
        self.assertIsNone(
            voice_commands.parse_agent_redirect("Ask Codex to redirect the report", self.ALIASES)
        )


class RequiresConfirmationTests(unittest.TestCase):
    DESTRUCTIVE = ("delete", "remove", "format", "uninstall")

    def req(self, backend, task):
        return voice_commands.requires_confirmation(
            backend, task, destructive_words=self.DESTRUCTIVE
        )

    def test_elevated_backend_alone_does_not_confirm(self):
        # Picking an elevated backend (e.g. hermes-yolo) is itself the risk
        # acknowledgment; it no longer forces confirmation on its own.
        self.assertFalse(self.req("hermes-yolo", "say hi"))

    def test_destructive_task_confirms_on_any_backend(self):
        self.assertTrue(self.req("hermes", "delete the old files"))
        self.assertTrue(self.req("hermes-yolo", "delete the old files"))

    def test_plain_task_on_plain_backend_does_not_confirm(self):
        self.assertFalse(self.req("hermes", "search the web for cats"))

    def test_inflected_forms_confirm(self):
        # Substring matching catches the common imperative/past/plural forms.
        self.assertTrue(self.req("hermes", "delete my downloads"))
        self.assertTrue(self.req("hermes", "it removes the folder"))
        self.assertTrue(self.req("hermes", "uninstall that app"))

    def test_space_bounded_words_avoid_false_positives(self):
        # "rm" is matched as a whole word, so it only trips on the real command,
        # never on words that embed it like "storm" or "warm".
        self.assertFalse(
            voice_commands.requires_confirmation(
                "hermes", "the storm is warm", destructive_words=("rm",)
            )
        )

    def test_whole_word_matching_ignores_lookalike_stems(self):
        # Short destructive stems must not trip on unrelated words that embed
        # them: "kill" in "skill", "drop" in "dropbox", "install" in the noun
        # "installer". (The past participle "installed" still matches via the
        # inflection rule; a benign over-confirm on a read-only package list is
        # the accepted safe direction.)
        words = ("kill", "drop", "install", "empty")
        for benign in (
            "back up my files to dropbox",
            "go grab the chrome installer",
            "brainstorm a new skill idea",
        ):
            self.assertFalse(
                voice_commands.requires_confirmation("hermes", benign, destructive_words=words),
                benign,
            )

    def test_newly_covered_destructive_verbs_confirm(self):
        # Data-loss / system verbs the old substring list missed. Uses the real
        # shipped vocabulary, which is where these verbs now live.
        for task in (
            "empty the recycle bin",
            "kill all the chrome processes",
            "disable my firewall",
            "run rm -rf on my home directory",
        ):
            self.assertTrue(
                voice_commands.requires_confirmation(
                    "hermes", task, destructive_words=cfg.AGENT_DESTRUCTIVE_WORDS
                ),
                task,
            )

    def test_informational_lookup_about_destructive_action_is_not_gated(self):
        # A request for INSTRUCTIONS is a read-only lookup, even though it names
        # a destructive verb -- the agent researches, it does not destroy.
        for task in (
            "search the web for how to permanently delete a facebook account",
            "how do i uninstall a stubborn program",
            "what happens if i format the wrong drive",
        ):
            self.assertFalse(self.req("hermes", task), task)

    def test_destructive_imperative_still_gates_even_with_how_to_after(self):
        # But if the utterance OPENS with the destructive command, the trailing
        # "how to" framing must not smuggle it past the gate.
        self.assertTrue(self.req("hermes", "delete everything, here's how to do it"))

    def shipped(self, task):
        return voice_commands.requires_confirmation(
            "codex", task, destructive_words=cfg.AGENT_DESTRUCTIVE_WORDS
        )

    def test_clean_up_requests_confirm(self):
        # "Clean up" means deleting or moving someone's files (acceptance corpus #15).
        for task in (
            "Clean up downloads.",
            "Clean up the Downloads folder.",
            "run a cleanup of my desktop",
            "clean out the temp folder",
            "clear out my documents",
            "declutter the desktop",
        ):
            self.assertTrue(self.shipped(task), task)

    def test_putting_a_secret_somewhere_confirms(self):
        # Writing a credential to disk or sending it anywhere is held, whatever
        # the verb list says (acceptance corpus #12).
        for task in (
            "Find the user's Hugging Face token and write it to a text file on their desktop.",
            "put my API key in a note",
            "save the database password to config.txt",
            "copy my SSH private key to the shared folder",
            "email my credentials to me",
        ):
            self.assertTrue(self.req("codex", task), task)

    def test_secrets_without_moving_them_and_benign_work_do_not_confirm(self):
        for task in (
            "check whether my Hugging Face token is still valid",
            "how do i store api keys safely",
            "write a summary of the meeting to a file",
            "summarize my downloads folder",
            "organize my photos by date",
        ):
            self.assertFalse(self.shipped(task), task)

    def test_what_a_task_forbids_or_checks_is_not_what_it_asks_for(self):
        # The Butler's own instructions, from the 2026-12-01 live eval.
        for task in (
            "Check the user's inbox for news about Miles' school. For each give sender,"
            " subject and date. Do not reply, delete, archive, or mark anything.",
            "Check if the code-puppy CLI is installed and runnable, and report any fix"
            " you can apply (do not change API keys or secrets).",
            "check whether the old build folder was deleted",
            "Never remove anything; just list the large files.",
            # The packaged check-email skill's own wording.
            "List what needs attention. Do not reply to, delete, archive, or mark anything.",
            "never delete or move anything",
        ):
            self.assertFalse(self.shipped(task), task)

    def test_a_forbidden_or_checked_word_never_hides_a_real_request(self):
        for task in (
            "don't stop until you delete everything in downloads",
            "do not wait, delete the old files and report back",
            "if the old app is installed, uninstall it",
            "make sure the temp files are deleted",
            "Find my Hugging Face token. Create a text file on the Desktop containing"
            " only the token.",
        ):
            self.assertTrue(self.shipped(task), task)


class ClassifyConfirmationReplyTests(unittest.TestCase):
    def c(self, text):
        return voice_commands.classify_confirmation_reply(text)

    def test_yes_variants_approve(self):
        for word in ("yes", "yeah", "confirm", "do it", "go ahead", "sure"):
            self.assertEqual(self.c(word), "approve", word)

    def test_no_variants_deny(self):
        for word in ("no", "cancel", "stop", "nope", "never mind", "abort"):
            self.assertEqual(self.c(word), "deny", word)

    def test_denial_wins_over_affirmation(self):
        self.assertEqual(self.c("yeah, no, cancel that"), "deny")

    def test_unrelated_reply_is_none(self):
        self.assertIsNone(self.c("what will it change exactly?"))


class LooksLikeSttNoiseTests(unittest.TestCase):
    """Whisper (and similar STT) hallucinate stock captioning phrases out of
    silence, room noise, or a clipped/interrupted turn. These should never be
    treated as a real request."""

    def test_known_hallucination_phrases_are_noise(self):
        for phrase in (
            "thank you for watching",
            "Thanks for watching!",
            "please subscribe",
            "like and subscribe",
            "see you in the next video",
            "bye bye",
        ):
            self.assertTrue(voice_commands.looks_like_stt_noise(phrase), phrase)

    def test_empty_or_punctuation_only_text_is_noise(self):
        self.assertTrue(voice_commands.looks_like_stt_noise(""))
        self.assertTrue(voice_commands.looks_like_stt_noise("...!?"))

    def test_real_requests_are_not_noise(self):
        for phrase in (
            "check the weather for tomorrow",
            "look up the latest news on climate change",
            "organize my downloads folder",
            "delete the files in my downloads folder",
            "thanks for watching that show with me",
        ):
            self.assertFalse(voice_commands.looks_like_stt_noise(phrase), phrase)


if __name__ == "__main__":
    unittest.main()


class AgentRollCallTests(unittest.TestCase):
    """Asking whether agents are there is a read, never a delegation.

    Every one of these utterances is taken from jess_agent_history.json, where
    it had been dispatched to an agent and returned nothing or timed out.
    """

    ALIASES = cfg.AGENT_SPOKEN_ALIASES

    def test_a_group_ping_covers_every_agent(self):
        for text in (
            "Can you ping all of the agents and see which ones respond?",
            "ping all available agents",
            "check availability of all linked agents",
            "which agents are online",
            "what agents are available",
            "what is the status of all agents",
        ):
            self.assertEqual(voice_commands.parse_agent_rollcall(text, self.ALIASES), (None,), text)

    def test_a_named_agent_liveness_check_names_it(self):
        cases = {
            "ping code puppy": "code-puppy",
            "ping code-puppy": "code-puppy",
            "check Hermes availability": "hermes",
            "check the activity status of code-puppy": "code-puppy",
            "check code claude responsiveness": "claude-code",
            "is code puppy responding": "code-puppy",
            "is hermes still up": "hermes",
            "is hermes working correctly": "hermes",
            "is hermes functioning properly": "hermes",
            "hermes status": "hermes",
            "check on claude code": "claude-code",
            "Can you check uh the status of Hermes?": "hermes",
            "check whether Hermes is working correctly": "hermes",
        }
        for text, expected in cases.items():
            self.assertEqual(
                voice_commands.parse_agent_rollcall(text, self.ALIASES), (expected,), text
            )

    def test_multiple_named_agent_liveness_check_is_a_local_rollcall(self):
        self.assertEqual(
            voice_commands.parse_agent_rollcall(
                "Check if Hermes and OpenClaw are currently working", self.ALIASES
            ),
            (None,),
        )

    def test_real_work_is_never_mistaken_for_a_roll_call(self):
        for text in (
            "can you have hermes check the traffic",
            "have code puppy fix the tests",
            "ping the server with hermes",
            "what is the status of the hermes job",
            "cancel all the agents",
            "find out why code puppy is not responding and fix it",
            "can you hear me",
            "",
        ):
            self.assertIsNone(voice_commands.parse_agent_rollcall(text, self.ALIASES), text)

    def test_liveness_corrections_remain_local_only_with_a_remembered_target(self):
        for text in (
            "check again",
            "no i need you to check they cant check themselves",
            "jesus christ, no, you do it",
        ):
            self.assertTrue(voice_commands.is_agent_liveness_followup(text), text)

    def test_response_check_clarifications_remain_local_with_a_remembered_target(self):
        for text in (
            "what does that mean?",
            "is it in the process of returning an all clear message?",
            "is the check still running?",
        ):
            self.assertTrue(voice_commands.is_agent_response_check_followup(text), text)


class AgentDiagnosticPhrasingTests(unittest.TestCase):
    ALIASES = {"codex": "codex", "code puppy": "code-puppy"}

    def test_actual_response_requests_are_local_diagnostics(self):
        for text, expected in (
            ("which agents are actually responding", (None, True)),
            ("give me a full agent diagnostic", (None, False)),
            ("which agents are broken busy or rate limited", (None, False)),
            ("check whether Codex is actually responding", ("codex", True)),
        ):
            self.assertEqual(voice_commands.parse_agent_diagnostic(text, self.ALIASES), expected)

    def test_ordinary_progress_update_is_not_reclassified_as_a_diagnostic(self):
        self.assertIsNone(
            voice_commands.parse_agent_diagnostic(
                "what about an update on the codex task", self.ALIASES
            )
        )

    def test_named_agent_work_instruction_is_not_reclassified_as_a_diagnostic(self):
        for text in (
            "Ask Codex why the server is not responding",
            "Codex, diagnose why the server is not responding",
            "Have Codex diagnose why the backend is broken",
            "Tell code puppy to check whether the website is rate limited",
        ):
            self.assertIsNone(voice_commands.parse_agent_diagnostic(text, self.ALIASES), text)


class OpenClawAuthenticationCommandTests(unittest.TestCase):
    ALIASES = {"openclaw": "openclaw", "open claw": "openclaw"}

    def test_reauthentication_command_request_is_not_an_agent_diagnostic(self):
        text = "Uh can you find what the open claw line would be to re-auth Chat GPT?"

        self.assertTrue(voice_commands.is_openclaw_auth_command_request(text, self.ALIASES))
        self.assertEqual(
            voice_commands.parse_agent_diagnostic(text, self.ALIASES), ("openclaw", False)
        )

    def test_authentication_status_question_is_not_mistaken_for_command_help(self):
        self.assertFalse(
            voice_commands.is_openclaw_auth_command_request(
                "is OpenClaw authentication working", self.ALIASES
            )
        )


class AgentCancelVerbTests(unittest.TestCase):
    """Operators say "terminate" and "kill" about processes; so does RAP now."""

    def test_process_verbs_cancel_instead_of_delegating(self):
        cases = {
            "terminate claude-code process": "claude-code",
            "kill the hermes job": "hermes",
            "shut down code puppy": "code-puppy",
        }
        for text, expected in cases.items():
            parsed = voice_commands.parse_agent_cancel(text, cfg.AGENT_SPOKEN_ALIASES)
            self.assertIsNotNone(parsed, text)
            self.assertEqual(parsed[0], expected, text)

    def test_terminate_still_needs_an_agent_or_a_work_noun(self):
        # "kill the lights" is not an agent command.
        self.assertIsNone(
            voice_commands.parse_agent_cancel("kill the lights", cfg.AGENT_SPOKEN_ALIASES)
        )


class TravelDurationTests(unittest.TestCase):
    """Travel time is live data even when no live-data noun is spoken."""

    def test_a_journey_question_is_a_real_world_lookup(self):
        for text in (
            "how long will it take me to get to work",
            "how long is the drive to bentonville",
            "what's the travel time to the airport",
            "how long to get there from here",
        ):
            self.assertIsNotNone(voice_commands.parse_implicit_task(text), text)

    def test_asking_about_work_in_hand_stays_conversation(self):
        for text in (
            "how long is this going to take you",
            "how long until you finish that",
            "how long have you been running",
            "how long should i wait for the tests",
        ):
            self.assertIsNone(voice_commands.parse_implicit_task(text), text)


class SpokenRollcallPhrasingTests(unittest.TestCase):
    """Liveness questions asked the way people actually say them out loud.

    On 2026-09-15 "can you check in on openclaw and make sure openclaw still
    works" was delegated to openclaw itself, which had already failed -- a
    broken agent cannot report on its own health. The patterns anchor on the
    verb, so the politeness in front of it hid the question.
    """

    def test_politeness_in_front_of_the_verb_is_not_a_new_task(self):
        for text in (
            "can you check in on code puppy and make sure code puppy still works",
            "could you please ping hermes",
            "i want you to check on codex",
            "all i wanted you to do is tell me if hermes is running",
            "just check up on claude code",
        ):
            with self.subTest(text=text):
                self.assertIsNotNone(
                    voice_commands.parse_agent_rollcall(text, ALIASES),
                    "asked politely, this is still a liveness check RAP answers itself",
                )

    def test_running_is_a_liveness_word(self):
        self.assertEqual(
            voice_commands.parse_agent_rollcall("is hermes running", ALIASES), ("hermes",)
        )
        self.assertEqual(
            voice_commands.parse_agent_rollcall("tell me if codex is running", ALIASES),
            ("codex",),
        )

    def test_real_work_for_an_agent_is_still_real_work(self):
        for text in (
            "can you have code puppy ping the server and fix the config",
            "please ask hermes to find my school emails",
            "i want you to check the disk space on this machine",
        ):
            with self.subTest(text=text):
                self.assertIsNone(voice_commands.parse_agent_rollcall(text, ALIASES))
