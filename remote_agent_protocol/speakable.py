"""Text rewrites that only apply to what is spoken, never to what is shown or stored.

A path read aloud is a string of slashes, drive letters and dates. Speech names the
folder or file instead: a full path to a ``harness2`` folder is said as "harness2".
"""

from __future__ import annotations

import re

# A drive or UNC path, a rooted or home-relative POSIX path, or any run with a
# backslash or two or more forward slashes ("and/or" has one and stays as is).
_PATH = re.compile(
    r"(?<![\w/\\:])(?:"
    r"[A-Za-z]:[\\/][^\s\"'<>|,;]*"
    r"|\\\\[^\s\"'<>|,;]+"
    r"|~?/[\w.\-~]+(?:/[\w.\-~]*)+"
    r"|[\w.\-~]+(?:\\[\w.\-~]+)+\\?"
    r"|[\w.\-~]+(?:/[\w.\-~]+){2,}/?"
    r")"
)
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
_TRAILING = ".,;:!?)]'\""
_LONG_NUMBER = re.compile(r"^\d{5,}$")


def _name(component: str) -> str:
    """A path's last part, with separators as spaces and long id/date runs dropped."""
    stem, dot, ext = component.rpartition(".") if "." in component[1:] else (component, "", "")
    words = [w for w in re.split(r"[-_ ]+", stem) if w]
    kept = [w for w in words if not _LONG_NUMBER.match(w)] or words
    return " ".join(kept) + (f".{ext}" if dot else "")


def _replace(match: re.Match[str]) -> str:
    raw = match.group(0)
    path = raw.rstrip(_TRAILING)
    tail = raw[len(path) :]
    parts = [p for p in re.split(r"[\\/]+", path) if p and not p.endswith(":")]
    return (_name(parts[-1]) if parts else path) + tail


def speakable(text: str) -> str:
    """``text`` with every file path replaced by the name of its folder or file.

    URLs are left alone: a link is rare in speech and its host is the useful part.
    """
    pieces, last = [], 0
    for url in _URL.finditer(text):
        pieces += [_PATH.sub(_replace, text[last : url.start()]), url.group(0)]
        last = url.end()
    pieces.append(_PATH.sub(_replace, text[last:]))
    return "".join(pieces)
