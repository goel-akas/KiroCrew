"""A Bot's conversation starters: short prompts its owner pins to the empty chat.

A starter is the Bot owner's own text. It is shown as a button on the Bot's empty
chat and a press sends it as the person's first message, so it is cleaned as the
Bot's display name is (control and format characters removed, whitespace collapsed),
refused when credential-shaped as its description is, and bounded in length and in
how many a Bot keeps.

The rule is *drop, never refuse*. A value that does not pass is left out and named by
its place in the list, never quoted, so no text it held reaches a log or an API
answer; what passes is kept. A hand-edited ``config.json`` therefore never fails to
load over a starter, and a save that carries a bad starter keeps the others. Each
character the cleaning takes out of a starter that is kept, that held nothing else, or
that repeats an earlier one once they are gone is named too, by its code point
(``U+1FAE9``), since the owner may not see it go: an emoji newer than this Python's
Unicode table reads as unassigned here, and the cleaning takes it out as it takes a
control out. Tag characters, which copy ASCII, are named only as their block, so no
text they held is spelled out. A starter left out for another reason is named by that
reason alone.

The credential check needs the platform's redactor, which the config load runs
before (an enterprise boot loads the config to compose the platform), so the load
passes ``check_credentials=False`` and the save and the roster row, which run after
boot, keep a credential-shaped value out.
"""

from __future__ import annotations

from typing import NamedTuple

# The display name's own cleaner, from its light home: the config load runs this, and
# kiro_crew.members would pull the roster and hook graph into every server's floor.
from kiro_crew.control_chars import _strip_controls
from kiro_crew.external_text import external_text_requires_redaction

#: How many starters a Bot keeps. Four stacked buttons fit an empty chat on a phone.
STARTER_MAX_COUNT = 4
#: The longest starter, in characters, once it is cleaned.
STARTER_MAX_CHARS = 120


class LeftOut(NamedTuple):
    """One value :func:`clean_starters` left out: its 1-based place and why.

    The place lets the editor that sent the list name the line without the text
    travelling back; the reason is one of ``not_text``, ``empty``, ``too_long``,
    ``credential``, ``repeated`` and ``over_limit``, so the editor words it itself.
    """

    place: int
    reason: str


#: The reason of a starter the cleaning took characters out of.
DROPPED_CHARACTERS = "dropped_characters"


class DroppedCharacters(NamedTuple):
    """A starter the cleaning took characters out of: its place, the reason
    :data:`DROPPED_CHARACTERS`, and each character, once, by its code point, the tag
    characters as one :data:`TAG_CHARACTERS`. The rest is kept when anything is left; a
    starter of nothing else is left out, and a repeat is named this way as well as by its
    :class:`LeftOut`."""

    place: int
    reason: str
    characters: tuple[str, ...]


class CleanedStarters(NamedTuple):
    """What :func:`clean_starters` kept, a warning per value left out or cut, and each one."""

    kept: list[str]
    warnings: list[str]
    left_out: list[LeftOut | DroppedCharacters]


#: How the tag characters a starter lost are named: once, as their block. They are an
#: invisible copy of printable ASCII (U+E0041 is "A") that a flag such as Scotland's
#: carries, so their code points in typed order would spell what they held.
TAG_CHARACTERS = "U+E0000..U+E007F"


def _dropped(raw: str) -> tuple[str, ...]:
    """Each character the cleaning takes out of *raw*, once, as ``U+XXXX``, in typed order,
    and every tag character as :data:`TAG_CHARACTERS`.

    It asks the cleaner about each character alone, which matches the cleaning while
    the cleaner judges every character by itself, as it does.
    """
    gone = (ord(ch) for ch in raw if not _strip_controls(ch, keep_newlines=False))
    return tuple(
        dict.fromkeys(TAG_CHARACTERS if 0xE0000 <= cp <= 0xE007F else f"U+{cp:04X}" for cp in gone)
    )


def clean_starters(raw: object, *, check_credentials: bool = True) -> CleanedStarters:
    """The starters in *raw* that pass, and a warning for each value left out.

    ``None`` is "no starters" and says nothing. Anything else that is not a list is
    left out whole. Each string is cleaned as a display name is; then a value that is
    not text, is empty, is too long, looks like a credential (only with
    *check_credentials*) or repeats an earlier starter is left out, and so is every
    one past :data:`STARTER_MAX_COUNT`. A starter that kept its place but lost
    characters, held nothing but such characters, or repeats an earlier one without
    them, is named with them (:class:`DroppedCharacters`).
    """
    if raw is None:
        return CleanedStarters([], [], [])
    if not isinstance(raw, list):
        return CleanedStarters([], ["starters must be a list of text; none were kept"], [])
    kept: list[str] = []
    warnings: list[str] = []
    left_out: list[LeftOut | DroppedCharacters] = []
    for place, item in enumerate(raw, start=1):
        text = None
        dropped: tuple[str, ...] = ()
        if isinstance(item, str):
            text = " ".join(_strip_controls(item, keep_newlines=False).split())
            dropped = _dropped(item)
        if text is None:
            reason, why = "not_text", "is not text"
        elif not text and dropped:
            reason, why = DROPPED_CHARACTERS, f"holds only {', '.join(dropped)}"
        elif not text:
            reason, why = "empty", "is empty"
        elif len(text) > STARTER_MAX_CHARS:
            reason, why = "too_long", f"is longer than {STARTER_MAX_CHARS} characters"
        elif check_credentials and external_text_requires_redaction(text):
            reason, why = "credential", "looks like a credential"
        elif text in kept:
            reason, why = "repeated", "repeats an earlier starter"
            if dropped:
                why += f" without {', '.join(dropped)}"
        elif len(kept) >= STARTER_MAX_COUNT:
            reason, why = "over_limit", f"is past the first {STARTER_MAX_COUNT}"
        else:
            kept.append(text)
            if dropped:
                warnings.append(f"starter {place} was kept without {', '.join(dropped)}")
                left_out.append(DroppedCharacters(place, DROPPED_CHARACTERS, dropped))
            continue
        warnings.append(f"starter {place} {why} and was left out")
        # Taking characters out is what blanks a line, and can be what makes it a repeat.
        if dropped and reason in (DROPPED_CHARACTERS, "repeated"):
            left_out.append(DroppedCharacters(place, DROPPED_CHARACTERS, dropped))
        if reason != DROPPED_CHARACTERS:
            left_out.append(LeftOut(place, reason))
    return CleanedStarters(kept, warnings, left_out)
