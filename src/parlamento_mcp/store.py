"""Download the official initiatives dataset for a legislature and index it in SQLite."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import ar_site
from .parsing import (
    as_list,
    authors_of,
    clean_text,
    diario_ref_from_url,
    pages_from_diario_url,
    parse_vote_detail,
    party_of,
    POSITIONS,
)

DATASET_MAX_AGE_SECONDS = 24 * 3600
RETRY_AFTER_FAILURE_SECONDS = 3600
SCHEMA_VERSION = 5

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE initiatives (
    id TEXT PRIMARY KEY,
    legislature TEXT,
    session TEXT,
    number TEXT,
    type_code TEXT,
    type TEXT,
    title TEXT,
    authors TEXT,
    entry_date TEXT,
    last_phase TEXT,
    last_phase_date TEXT,
    text_url TEXT,
    raw TEXT
);
CREATE VIRTUAL TABLE initiatives_fts USING fts5(
    title, content='initiatives', content_rowid='rowid', tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE votes (
    vote_id TEXT,
    initiative_id TEXT,
    date TEXT,
    phase TEXT,
    description TEXT,
    result TEXT,
    unanimous INTEGER,
    body TEXT,
    meeting TEXT,
    detail TEXT,
    positions TEXT,
    diario_urls TEXT,
    PRIMARY KEY (vote_id, initiative_id, body)
);
CREATE INDEX votes_by_date ON votes(date);
CREATE INDEX votes_by_initiative ON votes(initiative_id);
CREATE TABLE vote_positions (vote_id TEXT, initiative_id TEXT, body TEXT, entry TEXT, party TEXT, position TEXT);
CREATE INDEX vote_positions_by_party ON vote_positions(party, position);
CREATE TABLE speeches (
    initiative_id TEXT,
    sitting_date TEXT,
    phase TEXT,
    speaker TEXT,
    party TEXT,
    government_role TEXT,
    video_url TEXT,
    diario_url TEXT,
    diario_session INTEGER,
    diario_number TEXT,
    diario_issue_date TEXT,
    first_page INTEGER,
    last_page INTEGER
);
CREATE INDEX speeches_by_initiative ON speeches(initiative_id);
-- Every sitting (plenary or Comissão Permanente) that debated an initiative, including the newest ones, whose speakers the open data
-- has not listed yet.
CREATE TABLE debate_sittings (
    initiative_id TEXT,
    sitting_date TEXT,
    phase TEXT,
    PRIMARY KEY (initiative_id, sitting_date, phase)
);
CREATE TABLE sitting_issues (
    legislature TEXT,
    sitting_date TEXT,
    session INTEGER,
    number TEXT,
    issue_date TEXT,
    PRIMARY KEY (legislature, sitting_date, session, number)
);
"""

_build_lock = threading.Lock()


def dataset_path(legislature: str) -> Path:
    return ar_site.cache_dir() / "initiatives" / f"Iniciativas{legislature}.json"


def database_path(legislature: str) -> Path:
    return ar_site.cache_dir() / "initiatives" / f"Iniciativas{legislature}.sqlite"


def download_dataset(legislature: str) -> Path:
    """Find this legislature's JSON file in the open-data folders and download it."""
    _, links = ar_site.follow_folders(ar_site.INITIATIVES_DATASET_PAGE, [f"{legislature} Legislatura"])
    file_label = f"Iniciativas{legislature}_json.txt"
    link = ar_site.find_link(links, file_label)
    if link is None:
        raise ar_site.NotPublished(f"{file_label} not listed in the {legislature} initiatives folder")
    return ar_site.download_to(link.url, dataset_path(legislature), validate=check_json_array)


def check_json_array(path: Path) -> None:
    """Reject a download that is not a JSON array, such as an HTML error page served with status 200."""
    with open(path, "rb") as handle:
        head = handle.read(64).lstrip(b"\xef\xbb\xbf \t\r\n")
        handle.seek(max(0, path.stat().st_size - 64))
        tail = handle.read().rstrip()
    if not head.startswith(b"[") or not tail.endswith(b"]"):
        raise ar_site.NotPublished(f"{path.name} is not a JSON array; the download was kept out of the cache")


def _speeches(initiative_id: str, event: dict[str, Any]) -> Iterator[tuple]:
    phase = clean_text(event.get("Fase"))
    for debate in as_list(event.get("Intervencoesdebates")):
        sitting_date = clean_text(debate.get("dataReuniaoPlenaria"))
        for speaker in as_list(debate.get("oradores")):
            video_url = next((clean_text(video.get("link")) for video in as_list(speaker.get("linkVideo")) if video.get("link")), None)
            publications = [
                publication for publication in as_list(speaker.get("publicacao"))
                if publication.get("URLDiario") and clean_text(publication.get("pubTipo")).casefold() == "dar i série"
            ] or [None]
            people: list[tuple[str | None, str | None, str | None]] = []
            for deputy in as_list(speaker.get("deputadosOradores")):
                # Some records name only the group ({"GP": "PS", "nome": null}) but still give the Diário page.
                if deputy.get("nome") or deputy.get("GP"):
                    people.append((clean_text(deputy.get("nome")) or None, clean_text(deputy.get("GP")) or None, None))
            member = speaker.get("membrosGoverno") or {}
            if isinstance(member, dict) and member.get("nome"):
                people.append((clean_text(member["nome"]), None, clean_text(member.get("cargo")) or None))
            guest = speaker.get("convidados") or {}
            if isinstance(guest, dict) and guest.get("nome"):
                people.append((clean_text(guest["nome"]), None, clean_text(guest.get("cargo")) or None))
            for name, party, role in people:
                for publication in publications:
                    url = publication.get("URLDiario") if publication else None
                    pages = pages_from_diario_url(url) or (None, None)
                    reference = diario_ref_from_url(url) or {}
                    yield (
                        initiative_id, sitting_date, phase, name, party, role, video_url, url,
                        reference.get("session"), reference.get("number"), reference.get("issue_date"), pages[0], pages[1],
                    )


def _votes(initiative_id: str, event: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for vote in as_list(event.get("Votacao")):
        yield "plenary" if clean_text(vote.get("tipoReuniao")) == "RP" else clean_text(vote.get("tipoReuniao")) or "plenary", vote
    for committee in as_list(event.get("Comissao")):
        name = clean_text(committee.get("Nome"))
        for vote in as_list(committee.get("Votacao")):
            yield f"committee: {name}", vote


def build_database(legislature: str, json_path: Path, db_path: Path) -> None:
    initiatives = json.loads(json_path.read_text(encoding="utf-8-sig"))
    temporary = ar_site.unique_temporary(db_path, suffix=".building")
    connection = sqlite3.connect(temporary)
    try:
        connection.executescript(SCHEMA)
        for initiative in initiatives:
            initiative_id = clean_text(initiative.get("IniId"))
            events = as_list(initiative.get("IniEventos"))
            entry = next((event for event in events if clean_text(event.get("Fase")) == "Entrada"), events[0] if events else {})
            last = max(events, key=lambda event: clean_text(event.get("DataFase")), default={})
            connection.execute(
                "INSERT OR REPLACE INTO initiatives VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    initiative_id,
                    clean_text(initiative.get("IniLeg")) or legislature,
                    clean_text(initiative.get("IniSel")),
                    clean_text(initiative.get("IniNr")),
                    clean_text(initiative.get("IniTipo")),
                    clean_text(initiative.get("IniDescTipo")),
                    clean_text(initiative.get("IniTitulo")),
                    json.dumps(authors_of(initiative), ensure_ascii=False),
                    clean_text(entry.get("DataFase")) or None,
                    clean_text(last.get("Fase")) or None,
                    clean_text(last.get("DataFase")) or None,
                    clean_text(initiative.get("IniLinkTexto")) or None,
                    json.dumps(initiative, ensure_ascii=False),
                ),
            )
            seen_speeches: set[tuple] = set()
            for event in events:
                # The open data repeats some speeches word for word; keep one row for each.
                speeches = [row for row in _speeches(initiative_id, event) if not (row in seen_speeches or seen_speeches.add(row))]
                connection.executemany("INSERT INTO speeches VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", speeches)
                connection.executemany(
                    "INSERT OR IGNORE INTO debate_sittings VALUES (?,?,?)",
                    [
                        (initiative_id, sitting_date, clean_text(event.get("Fase")))
                        for debate in as_list(event.get("Intervencoesdebates"))
                        if (sitting_date := clean_text(debate.get("dataReuniaoPlenaria")))
                    ],
                )
                for body, vote in _votes(initiative_id, event):
                    vote_id = clean_text(vote.get("id"))
                    positions = parse_vote_detail(vote.get("detalhe"), vote.get("ausencias"))
                    diario_urls = [
                        publication["URLDiario"] for publication in as_list(vote.get("publicacao")) if publication.get("URLDiario")
                    ]
                    connection.execute(
                        "INSERT OR REPLACE INTO votes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            vote_id, initiative_id, clean_text(vote.get("data")) or None, clean_text(event.get("Fase")),
                            clean_text(vote.get("descricao")) or None, clean_text(vote.get("resultado")) or None,
                            1 if clean_text(vote.get("unanime")).casefold() == "unanime" else 0, body,
                            clean_text(vote.get("reuniao")) or None, vote.get("detalhe") or None,
                            json.dumps(positions, ensure_ascii=False), json.dumps(diario_urls),
                        ),
                    )
                    connection.execute(
                        "DELETE FROM vote_positions WHERE vote_id=? AND initiative_id=? AND body=?", (vote_id, initiative_id, body)
                    )
                    connection.executemany(
                        "INSERT INTO vote_positions VALUES (?,?,?,?,?,?)",
                        [
                            (vote_id, initiative_id, body, entry_text, party_of(entry_text), position)
                            for position in POSITIONS
                            for entry_text in positions[position]
                        ],
                    )
        connection.execute("INSERT INTO initiatives_fts(initiatives_fts) VALUES ('rebuild')")
        # Some speeches under one sitting date cite later issues, sometimes more of them than cite the right one
        # (2025-12-05: 3 cite issue 038 of 2025-12-06, 6 cite issue 040 of 2025-12-12). A sitting's issue is the
        # first one published on or after the sitting.
        connection.execute(
            """INSERT OR IGNORE INTO sitting_issues
               SELECT ?, sitting_date, diario_session, diario_number, diario_issue_date FROM (
                   SELECT sitting_date, diario_session, diario_number, diario_issue_date,
                          MIN(diario_issue_date) OVER (PARTITION BY sitting_date) AS first_issue_date
                   FROM speeches
                   WHERE sitting_date != '' AND diario_session IS NOT NULL AND diario_number IS NOT NULL
                         AND diario_issue_date >= sitting_date
                   GROUP BY sitting_date, diario_session, diario_number)
               WHERE diario_issue_date = first_issue_date""",
            (legislature,),
        )
        connection.executemany(
            "INSERT OR REPLACE INTO meta VALUES (?,?)",
            [("schema_version", str(SCHEMA_VERSION)), ("legislature", legislature), ("source_mtime", str(json_path.stat().st_mtime))],
        )
        connection.commit()
        connection.close()
        temporary.replace(db_path)
    finally:
        connection.close()
        temporary.unlink(missing_ok=True)


def _index_is_current(db_path: Path, json_path: Path) -> bool:
    """The index exists, has this code's schema, and was built from the JSON file now on disk."""
    if not db_path.exists():
        return False
    try:
        connection = sqlite3.connect(db_path)
        try:
            meta = dict(connection.execute("SELECT key, value FROM meta").fetchall())
        finally:
            connection.close()
    except sqlite3.Error:
        return False
    return meta.get("schema_version") == str(SCHEMA_VERSION) and meta.get("source_mtime") == str(json_path.stat().st_mtime)


def ensure_database(legislature: str, force_refresh: bool = False) -> Path:
    """Return a current SQLite index for the legislature, downloading and rebuilding when older than a day.

    The lock is held across processes: every agent session runs its own server on the same cache.
    """
    lock_path = ar_site.cache_dir() / "initiatives" / f"{legislature}.lock"
    with _build_lock, ar_site.cross_process_lock(lock_path):
        json_path = dataset_path(legislature)
        db_path = database_path(legislature)
        failure_marker = json_path.with_suffix(".last-failure")
        recently_failed = json_path.exists() and ar_site.is_fresh(failure_marker, RETRY_AFTER_FAILURE_SECONDS)
        if force_refresh or (not ar_site.is_fresh(json_path, DATASET_MAX_AGE_SECONDS) and not recently_failed):
            try:
                download_dataset(legislature)
                failure_marker.unlink(missing_ok=True)
            except Exception:
                # A scheduled refresh falls back to the copy on disk and waits before trying again;
                # a requested one reports the failure.
                failure_marker.touch()
                if force_refresh or not json_path.exists():
                    raise
        if not _index_is_current(db_path, json_path):
            build_database(legislature, json_path, db_path)
        return db_path


@contextmanager
def connect(legislature: str) -> Iterator[sqlite3.Connection]:
    """A read connection to the legislature's index, closed on exit."""
    connection = sqlite3.connect(ensure_database(legislature))
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()
