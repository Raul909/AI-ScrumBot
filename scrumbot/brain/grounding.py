"""Grounding and outbound hygiene -- the anti-hallucination layer.

Prompts *ask* a model to stay factual; this module *checks*:

* :func:`unknown_references` finds work-item keys in a reply that do not exist on
  the board. The agent then gets one self-correction pass before anything is
  sent (see :meth:`ScrumAgent.ask`).
* :func:`clean_outbound` strips artefacts models sometimes leak into chat:
  raw tool-call JSON, citation markers, dangling table rows.
* :func:`has_placeholder` blocks template residue ("[Client]", "{{name}}",
  "<Your Name>") from ever being posted proactively.
"""
from __future__ import annotations

import re
from typing import Iterable, List, Set

_KEYED = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)$")
_PLACEHOLDER = re.compile(
    r"\{\{\s*\w+\s*\}\}"
    # [client name], [Your Name], [insert date here] -- but not markdown links "[text](url)"
    r"|\[(?:client|customer|recipient|your|first|last|company|team|person|insert|date|name)(?:[ _-][\w]+){0,3}\](?!\()"
    r"|<\s*your[ _-]?name\s*>|\bTODO_[A-Z]+",
    re.IGNORECASE,
)
_TOOL_JSON = re.compile(r'^\s*\{\s*"(?:name|tool|function|tool_calls?)"\s*:.*\}\s*$')
_CITATION = re.compile(r"【[^】]*】|\[\^\d+\]")


def _key_pattern(known_keys: Iterable[str]) -> re.Pattern[str] | None:
    prefixes: Set[str] = set()
    hashes = False
    for key in known_keys:
        if key.startswith("#"):
            hashes = True
        elif (m := _KEYED.match(key)) is not None:
            prefixes.add(re.escape(m.group(1)))
    parts = []
    if prefixes:
        parts.append(rf"\b(?:{'|'.join(sorted(prefixes))})-\d+\b")
    if hashes:
        parts.append(r"(?<![\w/&])#\d+\b")
    return re.compile("|".join(parts), re.IGNORECASE) if parts else None


def unknown_references(text: str, known_keys: Iterable[str]) -> List[str]:
    """Item keys mentioned in ``text`` that are not among ``known_keys``.

    Only keys in the board's own format are checked (same prefixes, or ``#n`` for
    GitHub), so ordinary text like "ISO-8601" or "COVID-19" is not flagged.
    """
    keys = [k for k in known_keys if k]
    pattern = _key_pattern(keys)
    if pattern is None:
        return []
    known = {k.lower() for k in keys}
    seen: List[str] = []
    for match in pattern.finditer(text):
        ref = match.group(0)
        if ref.lower() not in known and ref.upper() not in seen:
            seen.append(ref.upper())
    return seen


def has_placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER.search(text or ""))


def clean_outbound(text: str) -> str:
    """Remove leaked tool-call JSON, citation markers and broken table rows."""
    lines = []
    for line in (text or "").splitlines():
        if _TOOL_JSON.match(line):
            continue
        stripped = line.strip()
        if stripped.startswith("|") and not stripped.endswith("|"):
            continue  # a table row cut off mid-way
        lines.append(_CITATION.sub("", line).rstrip())
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()
