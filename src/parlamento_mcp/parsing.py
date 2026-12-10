"""Pure parsing helpers for the Assembleia da República open-data records."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

POSITION_LABELS = {
    "a favor": "in_favour",
    "contra": "against",
    "abstenção": "abstention",
    "abstencao": "abstention",
    "ausência": "absent",
    "ausencia": "absent",
}
POSITIONS = ("in_favour", "against", "abstention", "absent")

_ITALIC_ITEM = re.compile(r"<i>(.*?)</i>", re.IGNORECASE | re.DOTALL)
_LINE_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def as_list(value: Any) -> list:
    """The open data sometimes gives one object where a list is expected, and null for empty lists."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", str(value or "")))).strip()


def parse_vote_detail(detail: str | None, absences: Any = None) -> dict[str, list[str]]:
    """Split a vote 'detalhe' string ('A Favor: <I>PSD</I>, <I> CH</I><BR>Contra:<I>PS</I>') by position.

    Entries are kept as published: a party ('PS'), a counted group ('77-PSD') or a named deputy.
    """
    positions: dict[str, list[str]] = {name: [] for name in POSITIONS}
    for chunk in _LINE_BREAK.split(detail or ""):
        label, separator, rest = chunk.partition(":")
        if not separator:
            continue
        position = POSITION_LABELS.get(clean_text(label).casefold())
        if position is None:
            continue
        items = _ITALIC_ITEM.findall(rest) or rest.split(",")
        for item in items:
            entry = clean_text(item)
            if entry and entry not in positions[position]:
                positions[position].append(entry)
    for absent in as_list(absences):
        entry = clean_text(absent)
        if entry and entry not in positions["absent"]:
            positions["absent"].append(entry)
    return positions


_COUNTED_GROUP = re.compile(r"^(\d+)\s*-\s*(.+)$")
_TRAILING_PARTY = re.compile(r"\(([^()]+)\)\s*$")


def party_of(entry: str) -> str:
    """The party of a vote entry: 'PS' -> 'PS', '77-PSD' -> 'PSD', 'Ana Silva (PS)' -> 'PS'."""
    counted = _COUNTED_GROUP.match(entry)
    if counted:
        return counted.group(2).strip()
    named = _TRAILING_PARTY.search(entry)
    if named:
        return named.group(1).strip()
    return entry.strip()


def pages_from_diario_url(url: str | None) -> tuple[int, int] | None:
    """The page range in a debates.parlamento.pt link, from its 'pgs=4-30' query or its trailing page."""
    if not url:
        return None
    query = parse_qs(urlparse(url).query)
    pages = (query.get("pgs") or [""])[0]
    match = re.fullmatch(r"(\d+)(?:-(\d+))?", pages)
    if match:
        first = int(match.group(1))
        return first, int(match.group(2) or first)
    trailing = re.search(r"/(\d+)/?$", urlparse(url).path)
    if trailing:
        page = int(trailing.group(1))
        return page, page
    return None


_DIARIO_PATH = re.compile(
    r"/catalogo/r3/dar/(?P<series>[0-9a-z]+)/(?P<leg>\d+)/(?P<session>\d+)/(?P<number>[0-9A-Za-z]+)/(?P<date>\d{4}-\d{2}-\d{2})"
)


def diario_ref_from_url(url: str | None) -> dict[str, Any] | None:
    """Series, legislature number, session, issue number and issue date from a debates.parlamento.pt link."""
    if not url:
        return None
    match = _DIARIO_PATH.search(urlparse(url).path)
    if not match:
        return None
    return {
        "series": match.group("series"),
        "legislature_number": int(match.group("leg")),
        "session": int(match.group("session")),
        "number": normalize_issue_number(match.group("number")),
        "issue_date": match.group("date"),
    }


def normalize_issue_number(number: str | int) -> str:
    """'9', '009', 'Número 009' -> '009'; '017S1' stays '017S1'."""
    text = str(number).strip()
    match = re.search(r"(\d+)\s*(S\d+)?", text, re.IGNORECASE)
    if not match:
        return text
    suffix = (match.group(2) or "").upper()
    return f"{int(match.group(1)):03d}{suffix}"


ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50}


def roman_to_int(roman: str) -> int:
    total = 0
    previous = 0
    for character in reversed(roman.upper()):
        value = ROMAN_VALUES[character]
        total = total - value if value < previous else total + value
        previous = max(previous, value)
    return total


def authors_of(initiative: dict[str, Any]) -> list[str]:
    """Authors as published: parliamentary groups, deputies ('Nome (GP)') and other authors (e.g. 'Governo')."""
    authors: list[str] = []
    for group in as_list(initiative.get("IniAutorGruposParlamentares")):
        name = clean_text(group.get("GP") if isinstance(group, dict) else group)
        if name:
            authors.append(name)
    for deputy in as_list(initiative.get("IniAutorDeputados")):
        if isinstance(deputy, dict):
            name = clean_text(deputy.get("nome"))
            party = clean_text(deputy.get("GP"))
            label = f"{name} ({party})" if party else name
        else:
            label = clean_text(deputy)
        if label and label not in authors:
            authors.append(label)
    for other in as_list(initiative.get("IniAutorOutros")):
        name = clean_text(other.get("nome") if isinstance(other, dict) else other)
        if name and name not in authors:
            authors.append(name)
    return authors


# One window stays well inside an agent's context; longer texts are read in several calls.
MAX_WINDOW_CHARS = 100_000


def paginate(text: str, offset: int, max_chars: int) -> dict[str, Any]:
    """A window of a long text (1,000 to 100,000 characters), with the offset to continue from (None at the end)."""
    offset = max(0, offset)
    max_chars = min(max(1000, max_chars), MAX_WINDOW_CHARS)
    window = text[offset : offset + max_chars]
    end = offset + len(window)
    return {
        "text": window,
        "offset": offset,
        "next_offset": end if end < len(text) else None,
        "total_chars": len(text),
    }
