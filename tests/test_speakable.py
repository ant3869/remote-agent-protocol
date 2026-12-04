"""Spoken text names folders and files instead of reading whole paths."""

import pytest

from remote_agent_protocol.speakable import speakable


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        (
            r"I cloned it to C:\Users\SuperHands\Documents\harness2 with the demo.",
            "I cloned it to harness2 with the demo.",
        ),
        (
            r"Results are in C:\Users\me\harness2\runs\demo-ant-20261203\demo.json to open.",
            "Results are in demo.json to open.",
        ),
        (r"It ran in runs\demo-ant-20261203.", "It ran in demo ant."),
        (
            "See /home/ant/rap/README.md, then src/pipecat/frames.py.",
            "See README.md, then frames.py.",
        ),
        ("Use ~/projects/rap for it.", "Use rap for it."),
        (
            "and/or a 3/4 split, version 1.2.3, at 10:30",
            "and/or a 3/4 split, version 1.2.3, at 10:30",
        ),
        (
            "https://github.com/ant3869/rap is the link",
            "https://github.com/ant3869/rap is the link",
        ),
    ],
)
def test_paths_are_spoken_as_their_last_name(text, spoken):
    assert speakable(text) == spoken


def test_the_bridge_speaks_short_paths_and_keeps_the_utterance_identity():
    from remote_agent_protocol import openai_bridge
    from remote_agent_protocol.conversation import SpeechText

    piece = SpeechText(r"Saved to C:\Users\me\notes\todo.md.", {"message_id": "m1"})
    spoken = openai_bridge._spoken(piece)
    assert spoken == "Saved to todo.md." and spoken.utterance["message_id"] == "m1"
    assert openai_bridge._spoken("plain") == "plain"
