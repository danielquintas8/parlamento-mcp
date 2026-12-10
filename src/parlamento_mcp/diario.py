"""The Diário da Assembleia da República, I série: full page text of each plenary sitting.

Two official sources, tried in order:
1. the open-data portal (JSON with the text of every page), which lags months behind;
2. the Série I listing on parlamento.pt, which links a PDF of each issue; it shows the current session and
   switches to another legislature or session through the page's own form.
"""

from __future__ import annotations

import html
import io
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

from . import ar_site
from .ar_site import normalize_label
from .parsing import normalize_issue_number


@dataclass
class DiarioIssue:
    legislature: str
    session: int
    number: str
    pages: dict[int, str]
    source: str
    source_url: str

    def text(self, first_page: int | None = None, last_page: int | None = None) -> str:
        """Pages joined in order, each preceded by a '[página N]' marker so quotes can be cited."""
        selected = [
            page for page in sorted(self.pages)
            if (first_page is None or page >= first_page) and (last_page is None or page <= last_page)
        ]
        return "\n".join(f"[página {page}]\n{self.pages[page]}" for page in selected)


def _issue_cache_path(legislature: str, session: int, number: str) -> Path:
    return ar_site.cache_dir() / "diario" / legislature / f"{session:02d}" / f"{number}.json"


_PARAGRAPH_END = re.compile(r"</p>|<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def html_page_to_text(page_html: str) -> str:
    text = html.unescape(_TAG.sub("", _PARAGRAPH_END.sub("\n", page_html or "")))
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _find_pages(node) -> list | None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key.casefold() == "pages" and isinstance(value, list):
                return value
            found = _find_pages(value)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_pages(item)
            if found is not None:
                return found
    return None


_session_folder_cache: dict[tuple[str, int], tuple[float, list[ar_site.Link]]] = {}
FOLDER_MAX_AGE_SECONDS = 3600


def _open_data_session_folder(legislature: str, session: int) -> list[ar_site.Link]:
    """Links of the open-data folder holding one session's issues, kept for an hour (it changes rarely)."""
    cached = _session_folder_cache.get((legislature, session))
    if cached and time.time() - cached[0] < FOLDER_MAX_AGE_SECONDS:
        return cached[1]
    _, links = ar_site.follow_folders(
        ar_site.DIARIO_DATASET_PAGE, ["Série I", f"{legislature} Legislatura", f"Sessão {session:02d}"]
    )
    _session_folder_cache[(legislature, session)] = (time.time(), links)
    return links


def _from_open_data(legislature: str, session: int, number: str) -> DiarioIssue:
    issue_label = f"Número {number}"
    folder = ar_site.find_link(_open_data_session_folder(legislature, session), issue_label)
    if folder is None:
        raise ar_site.NotPublished(f"{issue_label} is not (yet) in the open-data folder for {legislature} session {session}")
    links = ar_site.parse_links(ar_site.fetch_text(folder.url), folder.url)
    json_link = next((link for link in links if link.label.casefold().endswith(".json.txt")), None)
    if json_link is None:
        raise ar_site.NotPublished(f"no JSON file in open-data folder {issue_label}")
    document = json.loads(ar_site.fetch_bytes(json_link.url).decode("utf-8-sig"))
    pages = {
        int(page["page"]): html_page_to_text(page.get("text") or "")
        for page in (_find_pages(document) or [])
        if str(page.get("page", "")).isdigit()
    }
    if not pages:
        raise ar_site.NotPublished(f"open-data file for {issue_label} has no page text")
    return DiarioIssue(legislature, session, number, pages, "open-data JSON", json_link.url)


_SELECTED_OPTION = re.compile(r"<option\b[^>]*selected[^>]*>([^<]*)</option>", re.IGNORECASE)
_LISTED_ISSUE = re.compile(r"DAR I S[ée]rie n\.?º\s*([0-9]+(?:\s*S\d+)?)", re.IGNORECASE)


def listing_scope(page_html: str) -> tuple[str | None, int | None]:
    """Which legislature and session the Série I listing page currently shows (its selected options)."""
    legislature = session = None
    for option in _SELECTED_OPTION.findall(page_html):
        label = normalize_label(option)
        legislature_match = re.match(r"([IVXL]+) Legislatura", label)
        session_match = re.match(r"(\d+)\.ª Sessão Legislativa", label)
        if legislature_match:
            legislature = legislature_match.group(1)
        elif session_match:
            session = int(session_match.group(1))
    return legislature, session


def listed_issue_urls(page_html: str) -> dict[str, str]:
    """Issue number -> PDF URL, from the Série I listing page (the first link wins when a number repeats)."""
    issues: dict[str, str] = {}
    for link in ar_site.parse_links(page_html, ar_site.DIARIO_SERIES_I_LIST_PAGE):
        match = _LISTED_ISSUE.fullmatch(link.label.strip())
        if match:
            issues.setdefault(normalize_issue_number(match.group(1)), link.url)
    return issues


_INPUT = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_SELECT = re.compile(r'<select\b[^>]*name="([^"]+)"[^>]*>(.*?)</select>', re.IGNORECASE | re.DOTALL)
_OPTION = re.compile(r'<option\b([^>]*)value="([^"]*)"[^>]*>([^<]*)', re.IGNORECASE)


def _form_state(page_html: str) -> tuple[dict[str, str], dict[str, list[tuple[str, str]]]]:
    """The hidden ASP.NET fields with the current selection of each dropdown, and each dropdown's options."""
    fields: dict[str, str] = {}
    for tag in _INPUT.findall(page_html):
        name = re.search(r'name="([^"]+)"', tag)
        if name and re.search(r'type="hidden"', tag, re.IGNORECASE):
            value = re.search(r'value="([^"]*)"', tag)
            fields[html.unescape(name.group(1))] = html.unescape(value.group(1)) if value else ""
    dropdowns: dict[str, list[tuple[str, str]]] = {}
    for name, body in _SELECT.findall(page_html):
        options = _OPTION.findall(body)
        name = html.unescape(name)
        dropdowns[name] = [(html.unescape(value), normalize_label(label)) for _, value, label in options]
        selected = next((html.unescape(value) for attributes, value, _ in options if "selected" in attributes), None)
        if selected is not None or options:
            fields[name] = selected if selected is not None else html.unescape(options[0][1])
    return fields, dropdowns


def _choose(client, page_html: str, dropdown_suffix: str, label_prefix: str) -> str:
    """Post the listing form back with one dropdown changed, as the page's own onchange handler does."""
    fields, dropdowns = _form_state(page_html)
    name = next((key for key in dropdowns if key.endswith(dropdown_suffix)), None)
    value = next((value for value, label in dropdowns.get(name, []) if label.startswith(label_prefix)), None)
    if name is None or value is None:
        if dropdown_suffix == "ddlSessaoLegislativa" and name is not None:
            raise SessionNotListed(f"the Série I listing offers no option {label_prefix!r}")
        raise ar_site.NotPublished(f"the Série I listing offers no option {label_prefix!r}")
    fields.update({name: value, "__EVENTTARGET": name, "__EVENTARGUMENT": ""})
    response = client.post(ar_site.DIARIO_SERIES_I_LIST_PAGE, data=fields)
    response.raise_for_status()
    return response.text


class SessionNotListed(ar_site.NotPublished):
    """The Série I listing has no such session yet, so none of its issues is published."""


# None marks a session the listing does not offer yet, so it is not asked again within the hour.
_listing_cache: dict[tuple[str, int], tuple[float, dict[str, str] | None]] = {}
LISTING_MAX_AGE_SECONDS = 3600


def listing_for(legislature: str, session: int) -> dict[str, str]:
    """Issue number -> PDF URL for one legislature and session, switching the listing page's dropdowns if needed."""
    cached = _listing_cache.get((legislature, session))
    if cached and time.time() - cached[0] < LISTING_MAX_AGE_SECONDS:
        if cached[1] is None:
            raise SessionNotListed(f"the Série I listing has no {session}.ª Sessão of {legislature} yet")
        return cached[1]
    with ar_site.http_client() as client:
        response = client.get(ar_site.DIARIO_SERIES_I_LIST_PAGE)
        response.raise_for_status()
        page_html = response.text
        if listing_scope(page_html)[0] != legislature:
            page_html = _choose(client, page_html, "ddlLegislatura", f"{legislature} Legislatura")
        if listing_scope(page_html)[1] != session:
            try:
                page_html = _choose(client, page_html, "ddlSessaoLegislativa", f"{session}.ª Sessão")
            except SessionNotListed:
                _listing_cache[(legislature, session)] = (time.time(), None)
                raise
    if listing_scope(page_html) != (legislature, session):
        raise ar_site.NotPublished(f"could not switch the Série I listing to {legislature} session {session}")
    issues = listed_issue_urls(page_html)
    _listing_cache[(legislature, session)] = (time.time(), issues)
    return issues


def _from_listing(legislature: str, session: int, number: str) -> DiarioIssue:
    url = listing_for(legislature, session).get(number)
    if url is None:
        raise ar_site.NotPublished(f"issue {number} is not (yet) in the Série I listing for {legislature} session {session}")
    reader = PdfReader(io.BytesIO(ar_site.fetch_bytes(url)))
    pages = {index + 1: (page.extract_text() or "").strip() for index, page in enumerate(reader.pages)}
    return DiarioIssue(legislature, session, number, pages, "Série I PDF", url)


_ISSUE_NUMBER = re.compile(r"\d{1,4}(S\d+)?", re.IGNORECASE)


def load_issue(legislature: str, session: int, number: str | int) -> DiarioIssue:
    """Load an issue from cache, open data or the Série I PDF listing, in that order."""
    if not _ISSUE_NUMBER.fullmatch(str(number).strip()):
        raise ValueError(f"issue number must look like '111' or '017S1', got {number!r}")
    number = normalize_issue_number(number)
    if not re.fullmatch(r"[IVXL]+", legislature):
        raise ValueError(f"legislature must be a Roman numeral such as 'XVII', got {legislature!r}")
    cached = _issue_cache_path(legislature, session, number)
    if cached.exists():
        try:
            stored = json.loads(cached.read_text(encoding="utf-8"))
            return DiarioIssue(
                legislature, session, number, {int(page): text for page, text in stored["pages"].items()},
                stored["source"], stored["source_url"],
            )
        except (ValueError, KeyError, AttributeError):
            cached.unlink(missing_ok=True)  # damaged copy: fetch the issue again
    failures = []
    for loader in (_from_open_data, _from_listing):
        try:
            issue = loader(legislature, session, number)
        except ar_site.NotPublished as error:
            failures.append(str(error))
            continue
        ar_site.atomic_write_text(
            cached, json.dumps({"pages": issue.pages, "source": issue.source, "source_url": issue.source_url}, ensure_ascii=False)
        )
        return issue
    raise ar_site.NotPublished(
        f"Diário I série {legislature} session {session} issue {number} is not available: " + "; ".join(failures)
    )


MONTHS = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4, "maio": 5, "junho": 6,
    "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}
# The open-data text drops the spaces: 'REUNIÃOPLENÁRIADE4DEJULHODE 2025'; the PDF keeps them.
# "REUNIÃO PLENÁRIA DE 28 DE OUTUBRO DE 2026", or for the Comissão Permanente, which sits when the plenary does
# not, either "COMISSÃO PERMANENTE\nREUNIÃODE27DEAGOSTODE 2025" (1/015) or "REUNIÃODA COMISSÃO PERMANENTEDE10DE
# SETEMBRODE 2025" (1/016).
_SITTING_HEADER = re.compile(
    r"(?:REUNI[ÃA]O\s*PLEN[ÁA]RIA|COMISS[ÃA]O\s*PERMANENTE\s*REUNI[ÃA]O|REUNI[ÃA]O\s*DA\s*COMISS[ÃA]O\s*PERMANENTE)"
    r"\s*DE\s*(\d{1,2})\s*DE\s*([A-ZÇ]+?)\s*DE\s*(\d{4})",
    re.IGNORECASE,
)


def sitting_date_of(issue: DiarioIssue) -> str | None:
    """The date of the sitting (plenary or Comissão Permanente) an issue records, from its first page header."""
    for page in sorted(issue.pages)[:2]:
        match = _SITTING_HEADER.search(issue.pages[page])
        if match:
            month = MONTHS.get(match.group(2).casefold())
            if month:
                return f"{int(match.group(3)):04d}-{month:02d}-{int(match.group(1)):02d}"
    return None


# Each issue read is a PDF of 1 to 3 MB. Issues are numbered in sitting order, so a binary search over a
# session's listing (up to about 120 issues) needs about 7 reads; the cap leaves room for unreadable issues.
MAX_ISSUES_SCANNED = 12


class _ScanBudgetSpent(Exception):
    pass


def find_issues_for_sitting(legislature: str, session: int, sitting_date: str) -> list[DiarioIssue]:
    """Issues of a session whose first page records the given sitting, found by binary search on the issue number.

    Used when the open data has not linked the sitting to its issue. Reads at most MAX_ISSUES_SCANNED issues.
    """
    numbers = sorted(listing_for(legislature, session))
    read: dict[str, tuple[DiarioIssue | None, str | None]] = {}

    def read_issue(number: str) -> tuple[DiarioIssue | None, str | None]:
        if number not in read:
            if len(read) >= MAX_ISSUES_SCANNED:
                raise _ScanBudgetSpent
            try:
                issue = load_issue(legislature, session, number)
                read[number] = (issue, sitting_date_of(issue))
            except ar_site.NotPublished:
                read[number] = (None, None)
        return read[number]

    def date_from(index: int) -> str | None:
        # An issue without a readable sitting header (a supplement, say) takes the date of the next one.
        for probe in range(index, min(index + 3, len(numbers))):
            recorded = read_issue(numbers[probe])[1]
            if recorded:
                return recorded
        return None

    found = []
    try:
        low, high = 0, len(numbers)
        while low < high:
            middle = (low + high) // 2
            recorded = date_from(middle)
            if recorded is not None and recorded >= sitting_date:
                high = middle
            else:
                low = middle + 1
        for number in numbers[low:]:
            issue, recorded = read_issue(number)
            if recorded is None:
                continue  # no sitting header with a date: a solemn sitting, say
            if recorded != sitting_date:
                break
            found.append(issue)
    except _ScanBudgetSpent:
        if not found:
            raise ar_site.NotPublished(
                f"gave up after reading {MAX_ISSUES_SCANNED} issues of {legislature} session {session} without "
                f"finding the sitting of {sitting_date}; read_diario can open a specific issue"
            ) from None
    return found


def _flexible(phrase: str) -> str:
    """A regex for a phrase that tolerates line breaks and either form of Portuguese accents from PDF text."""
    accent_classes = {"ç": "[çc]", "õ": "[õo]", "ã": "[ãa]", "à": "[àa]", "ê": "[êe]", "é": "[ée]"}
    pieces = []
    for word in phrase.split():
        pieces.append("".join(accent_classes.get(character, re.escape(character)) for character in word))
    return r"\s+".join(pieces)


# The heading is singular when only one statement was handed in ("Declaração de voto enviada à Mesa", 1/110).
WRITTEN_STATEMENTS = re.compile(
    _flexible("declarações de voto enviadas à Mesa") + "|" + _flexible("declaração de voto enviada à Mesa"), re.IGNORECASE
)
ORAL_STATEMENTS = re.compile(_flexible("declarações de voto orais") + "|" + _flexible("declaração de voto oral"), re.IGNORECASE)
STATEMENTS_END = re.compile(r"Presen[çc]as\s+e\s+faltas|A\s+DIVIS[ÃA]O\s+DE\s+REDA[ÇC][ÃA]O", re.IGNORECASE)
ANY_STATEMENT_MENTION = re.compile(_flexible("declaração de voto") + "|" + _flexible("declarações de voto"), re.IGNORECASE)
# The sitting opens with a line of its own, "Eram 15 horas e 4 minutos."; the summary before it can also
# mention vote statements, so oral statements are searched only after this line.
SITTING_OPENS = re.compile(r"^\s*Eram \d+ horas", re.MULTILINE)
# A speaker turn: "O Sr. Presidente: —", "A Sr.ª Presidente (Teresa Morais): —", "O Sr. André Ventura (CH): —".
SPEAKER_TURN = re.compile(r"(?:^|\n)\s*((?:O|A)\s+Sr\.(?:ª)?\s+[^:—\n]{1,120}?)\s*:\s*—")
# Deputies announce statements during the votes ("para anunciar uma declaração de voto oral") and the chair
# notes them ("Fica registado"). A part with oral statements starts where the chair opens them, in one of two
# ways seen in the Diário: an opening phrase before the mention ("Passamos agora às declarações de voto orais",
# "Vamos então dar início", "Para uma declaração de voto oral, tem a palavra") or giving the floor right after it
# ("…desde já, a declaração de voto oral, pelo que dou a palavra à Sr.ª Deputada Paula Santos").
CHAIR_OPENS_BEFORE = re.compile(
    r"passamos|passar|dar\s+in[íi]cio|come[çc]ar|para\s+(as|a|uma)\b|para\s+fazer|primeira|desde\s+j[áa]|temos\s+agora",
    re.IGNORECASE,
)
CHAIR_GIVES_FLOOR = re.compile(
    r"\b(tem|dou)\s+(?:agora\s+|ent[ãa]o\s+|j[áa]\s+)?a\s+palavra|tem\s+in[íi]cio", re.IGNORECASE
)
# A general offer to all deputies (plural "se quiserem") gives nobody the floor: in 2/007 the chair says, during
# the votes, "se quiserem apresentar declarações de voto, pedem a palavra e eu dou a palavra para esse efeito".
CHAIR_OFFERS = re.compile(r"\bse\s+quiserem\b", re.IGNORECASE)
CHAIR_DEFERS = re.compile(
    r"no\s+final|procederemos|ter[ãa]o\s+direito|inscri[çc]|fica\s+registad|anunci|antes\s+de", re.IGNORECASE
)
WRITTEN_WORD = re.compile(r"escrit", re.IGNORECASE)
# Sentence ends, not counting the abbreviations "Sr.", "Srs.", "Sr.as" and "n.º".
SENTENCE_END = re.compile(r"(?<!\bSr)(?<!\bSrs)(?<!\bn)[.!?]\s")
# Voting resumes at a vote's stage direction ("Submetido à votação, foi aprovado.") or when the chair speaks of
# voting again without mentioning vote statements. Deputies' own words ("nós votamos contra") never end a part.
VOTE_RECORDED = re.compile(r"Submetid[oa]s?\s+[àa]\s+vota", re.IGNORECASE)
CHAIR_VOTING = re.compile(r"\bvot(ar|amos|a[çc][ãa]o|a[çc][õo]es)\b", re.IGNORECASE)


def _turns(issue_text: str, start: int, limit: int) -> list[tuple[int, int, str]]:
    """(header start, header end, speaker) of every speaker turn between two offsets."""
    return [
        (turn.start(1), turn.end(), re.sub(r"\s+", " ", turn.group(1)))
        # Start one character early: the pattern anchors on the newline before a header, and a search that
        # starts on the header itself would skip that first turn.
        for turn in SPEAKER_TURN.finditer(issue_text, max(0, start - 1), limit)
    ]


def _turn_containing(issue_text: str, position: int) -> tuple[int, int, str] | None:
    turns = _turns(issue_text, max(0, position - 20000), position)
    return turns[-1] if turns else None


def _sentence_start(issue_text: str, turn_end: int, position: int) -> int:
    before = issue_text[turn_end:position]
    return turn_end + max((end.end() for end in SENTENCE_END.finditer(before)), default=0)


def _chair_opens(issue_text: str, mention: re.Match, sentence_start: int, next_turn: int) -> bool:
    before = issue_text[sentence_start : mention.start()]
    after = issue_text[mention.end() : min(next_turn, mention.end() + 300)]
    sentence_end = SENTENCE_END.search(after)
    sentence = before + mention.group(0) + (after[: sentence_end.start()] if sentence_end else after)
    if CHAIR_DEFERS.search(before) or CHAIR_OFFERS.search(sentence):
        return False
    if ORAL_STATEMENTS.match(issue_text, mention.start()):
        return bool(CHAIR_OPENS_BEFORE.search(before) or CHAIR_GIVES_FLOOR.search(after))
    # Without the word "oral" ("dou agora a palavra à Sr.ª Deputada Andreia Galvão, para proferir a sua
    # declaração de voto"), only giving the floor in the same sentence opens a statement; written ones never do.
    return bool(CHAIR_GIVES_FLOOR.search(sentence)) and not WRITTEN_WORD.search(sentence)


def _voting_resumes(issue_text: str, start: int, limit: int) -> int:
    recorded = VOTE_RECORDED.search(issue_text, start, limit)
    end = recorded.start() if recorded else limit
    turns = _turns(issue_text, start, end)
    for index, (header_start, header_end, speaker) in enumerate(turns):
        if "Presidente" not in speaker:
            continue
        content_end = turns[index + 1][0] if index + 1 < len(turns) else end
        content = issue_text[header_end:content_end]
        if CHAIR_VOTING.search(content) and not ANY_STATEMENT_MENTION.search(content):
            return header_start
    return end


def oral_statement_segments(issue_text: str, start: int, limit: int) -> list[tuple[int, int]]:
    """(start, end) offsets of the parts of a sitting where the chair opens oral vote statements.

    Each part starts at the line of the chair's sentence that opens the statements and ends where voting
    resumes, or at `limit` (the written-statements section or the end of the text). Overlapping parts merge.
    """
    segments: list[tuple[int, int]] = []
    for mention in ANY_STATEMENT_MENTION.finditer(issue_text, start, limit):
        turn = _turn_containing(issue_text, mention.start())
        if turn is None or "Presidente" not in turn[2]:
            continue
        following = SPEAKER_TURN.search(issue_text, mention.end(), limit)
        next_turn = following.start(1) if following else limit
        sentence_start = _sentence_start(issue_text, turn[1], mention.start())
        if not _chair_opens(issue_text, mention, sentence_start, next_turn):
            continue
        part_start = sentence_start + len(issue_text[sentence_start:mention.start()]) - len(issue_text[sentence_start:mention.start()].lstrip())
        part_end = max(_voting_resumes(issue_text, next_turn, limit), mention.end())
        if segments and part_start <= segments[-1][1]:
            segments[-1] = (segments[-1][0], max(segments[-1][1], part_end))
        else:
            segments.append((part_start, part_end))
    return segments


def vote_statement_sections(issue_text: str) -> dict[str, str | int | None]:
    """The raw text of the oral and written vote-statement parts of a sitting's Diário.

    Oral: each part of the sitting that the chair opens for oral vote statements, up to where voting
    resumes. Written: the 'Declarações de voto enviadas à Mesa para publicação' section, up to the
    attendance list. Both are cut from the official text without any rewording.
    """
    written_match = WRITTEN_STATEMENTS.search(issue_text)
    written = None
    oral_limit = len(issue_text)
    if written_match:
        start = issue_text.rfind("\n", 0, written_match.start()) + 1
        end_match = STATEMENTS_END.search(issue_text, written_match.end())
        written = issue_text[start : end_match.start() if end_match else len(issue_text)].strip()
        oral_limit = start
    opening = SITTING_OPENS.search(issue_text)
    segments = oral_statement_segments(issue_text, opening.end() if opening else 0, oral_limit)
    oral = "\n[…]\n".join(issue_text[start:end].strip() for start, end in segments) or None
    mentions = len(ANY_STATEMENT_MENTION.findall(issue_text))
    return {"oral": oral, "oral_parts": len(segments), "written": written, "mentions_of_vote_statements": mentions}
