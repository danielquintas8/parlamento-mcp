"""MCP tools over the Assembleia da República's official records."""

from __future__ import annotations

import functools
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import ar_site, diario, documents, store
from .parsing import as_list, clean_text, paginate

DEFAULT_LEGISLATURE = "XVII"
DEFAULT_MAX_CHARS = 30000

INSTRUCTIONS = """\
Official records of Portugal's parliament (Assembleia da República), returned as published, never summarised.

- Initiatives and votes come from the parliament's open-data initiatives file, refreshed daily. Plenary votes
  are recorded per parliamentary group; an entry such as '77-PSD' is a counted group, a name is a deputy
  who voted apart from their group.
- Reasons for a vote are in: the bill's own 'Exposição de motivos' (read_document on text_url), the plenary
  debate (get_debate), the oral and written vote statements of the sitting (get_vote_statements) and the
  committee documents listed by get_initiative.
- Debate text comes from the Diário da Assembleia da República, I série. It is published some weeks after
  each sitting, so the newest sittings may have votes but no text yet; the tools then say so.
- Long texts are paginated: call again with offset=next_offset until next_offset is null.
- Cite pages using the '[página N]' markers in the text.
"""

server = MCPServer(name="parlamento-mcp", instructions=INSTRUCTIONS)
logging.getLogger("httpx").setLevel(logging.WARNING)

def _reported(tool: Callable[..., Any]) -> Callable[..., Any]:
    """Let the agent see why a call failed: bad arguments, an unpublished record or an unreachable site."""

    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return tool(*args, **kwargs)
        except (ValueError, ar_site.NotPublished) as error:
            raise ToolError(str(error)) from error
        except httpx.HTTPError as error:
            raise ToolError(f"parlamento.pt could not be reached or refused the request: {error}") from error

    return wrapper


_LEGISLATURE = re.compile(r"^[IVXL]+$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _legislature(value: str | None) -> str:
    legislature = (value or DEFAULT_LEGISLATURE).strip().upper()
    if not _LEGISLATURE.match(legislature):
        raise ValueError(f"legislature must be a Roman numeral such as 'XVII', got {value!r}")
    return legislature


def _date(value: str | None, name: str) -> str | None:
    if value is None or value == "":
        return None
    if not _DATE.match(value):
        raise ValueError(f"{name} must be YYYY-MM-DD, got {value!r}")
    return value


def _limit(value: int, maximum: int) -> int:
    return max(1, min(int(value), maximum))


def _fts_query(text: str) -> str | None:
    # Each word also matches longer words it starts ("nacional" finds "nacionalidade").
    words = re.findall(r"\w+", text or "")
    return " ".join(f'"{word}"*' for word in words) or None


def _initiative_brief(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "initiative_id": row["id"],
        "reference": f"{row['type']} n.º {row['number']}/{row['legislature']}/{row['session']}.ª",
        "type": row["type"],
        "title": row["title"],
        "authors": json.loads(row["authors"] or "[]"),
        "entry_date": row["entry_date"],
        "last_phase": row["last_phase"],
        "last_phase_date": row["last_phase_date"],
        "text_url": row["text_url"],
    }


def _vote_record(row: sqlite3.Row) -> dict[str, Any]:
    positions = json.loads(row["positions"] or "{}")
    record = {
        "vote_id": row["vote_id"],
        "initiative_id": row["initiative_id"],
        "date": row["date"],
        "body": row["body"],
        "phase": row["phase"],
        "description": row["description"],
        "result": row["result"],
        "unanimous": bool(row["unanimous"]),
        "positions": positions,
        "published_detail": row["detail"],
    }
    named_voters = any(positions.get(name) for name in ("in_favour", "against", "abstention"))
    # Only the plenary seats every group. A committee or the Comissão Permanente may leave a small group out,
    # so a unanimous vote there says nothing about a group that is not named.
    if row["unanimous"] and not named_voters and row["body"] == "plenary":
        side = "in favour" if (row["result"] or "").startswith("Aprovad") else "against"
        record["unanimous_note"] = (
            f"unanimous with no voters named: every group not listed as absent voted {side}"
        )
    return record


def _known_parties(legislature: str) -> set[str]:
    with store.connect(legislature) as connection:
        return {row[0].upper() for row in connection.execute("SELECT DISTINCT party FROM vote_positions") if row[0]}


def _sitting_issues(connection: sqlite3.Connection, legislature: str, sitting_date: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT session, number, issue_date FROM sitting_issues WHERE legislature=? AND sitting_date=? ORDER BY session, number",
        (legislature, sitting_date),
    ).fetchall()
    return [{"session": row["session"], "number": row["number"], "issue_date": row["issue_date"]} for row in rows]


@server.tool()
@_reported
def search_initiatives(
    query: str = "",
    legislature: str = DEFAULT_LEGISLATURE,
    initiative_type: str | None = None,
    author: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Find initiatives (bills, resolutions, motions, votos...) by words in the title, type, author and entry date.

    initiative_type matches the published type, e.g. 'Projeto de Lei', 'Proposta de Lei', 'Projeto de Resolução'.
    author: a party code in capitals matches exactly ('PS' does not match 'PSD'); other text matches part of a
    deputy's name or another author such as 'Governo'. Newest first.
    """
    legislature = _legislature(legislature)
    clauses, parameters = [], []
    join = ""
    fts = _fts_query(query)
    if fts:
        join = "JOIN initiatives_fts ON initiatives_fts.rowid = initiatives.rowid AND initiatives_fts MATCH ?"
        parameters.append(fts)
    if initiative_type:
        clauses.append("(initiatives.type LIKE ? OR initiatives.type_code = ?)")
        parameters += [f"%{initiative_type}%", initiative_type]
    if author:
        # 'PS' must not match 'PSD': a code in capitals matches whole author entries ('PS', 'Ana Silva (PS)');
        # anything else ('Rui', 'Ventura', 'Governo') also matches part of a name.
        author = author.strip()
        literal = author.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append(
            "EXISTS (SELECT 1 FROM json_each(initiatives.authors) AS entry WHERE UPPER(entry.value) = UPPER(?) "
            "OR UPPER(entry.value) LIKE UPPER(?) ESCAPE '\\' OR (? AND entry.value LIKE ? ESCAPE '\\'))"
        )
        parameters += [author, f"%({literal})", 0 if author.isupper() else 1, f"%{literal}%"]
    if _date(date_from, "date_from"):
        clauses.append("initiatives.entry_date >= ?")
        parameters.append(date_from)
    if _date(date_to, "date_to"):
        clauses.append("initiatives.entry_date <= ?")
        parameters.append(date_to)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    limit = _limit(limit, 100)
    with store.connect(legislature) as connection:
        rows = connection.execute(
            f"SELECT initiatives.* FROM initiatives {join} {where} ORDER BY initiatives.entry_date DESC, initiatives.id DESC LIMIT ? OFFSET ?",
            [*parameters, limit + 1, max(0, offset)],
        ).fetchall()
    return {
        "legislature": legislature,
        "results": [_initiative_brief(row) for row in rows[:limit]],
        "next_offset": max(0, offset) + limit if len(rows) > limit else None,
    }


def _publications(items: Any) -> list[dict[str, Any]]:
    return [
        {
            "publication": clean_text(item.get("pubTipo")),
            "number": clean_text(item.get("pubNr")),
            "date": clean_text(item.get("pubdt")),
            "note": clean_text(item.get("obs")) or None,
            "url": clean_text(item.get("URLDiario")) or None,
        }
        for item in as_list(items)
        if isinstance(item, dict)
    ]


def _committee(committee: dict[str, Any]) -> dict[str, Any]:
    return {
        "committee": clean_text(committee.get("Nome")),
        "lead_committee": clean_text(committee.get("Competente")) == "S",
        "rapporteurs": [
            clean_text(rapporteur.get("nome")) + (f" ({clean_text(rapporteur.get('gp'))})" if rapporteur.get("gp") else "")
            for rapporteur in as_list(committee.get("Relatores"))
            if isinstance(rapporteur, dict) and rapporteur.get("nome")
        ],
        "documents": [
            {
                "title": clean_text(document.get("TituloDocumento")),
                "kind": clean_text(document.get("TipoDocumento")),
                "date": clean_text(document.get("DataDocumento")),
                "url": clean_text(document.get("URL")),
            }
            for document in as_list(committee.get("Documentos"))
            if isinstance(document, dict) and document.get("URL")
        ],
        "opinions_received": [
            {"from": clean_text(opinion.get("nome")), "url": clean_text(opinion.get("link")) or None}
            for opinion in as_list(committee.get("PareceresRecebidos")) if isinstance(opinion, dict) and opinion.get("nome")
        ],
        "no_report_reason": clean_text(committee.get("MotivoNaoParecer")) or None,
        "report_publication": _publications(committee.get("PublicacaoRelatorio")),
    }


@server.tool()
@_reported
def get_initiative(initiative_id: str, legislature: str = DEFAULT_LEGISLATURE) -> dict[str, Any]:
    """Everything recorded for one initiative: author, text link, every phase with its documents and committee
    reports, linked petitions, all votes with each party's position, and the sittings where it was debated."""
    legislature = _legislature(legislature)
    with store.connect(legislature) as connection:
        row = connection.execute("SELECT * FROM initiatives WHERE id=?", (str(initiative_id),)).fetchone()
        if row is None:
            return {"error": f"initiative {initiative_id} not found in legislature {legislature}"}
        votes = connection.execute(
            "SELECT * FROM votes WHERE initiative_id=? ORDER BY date, vote_id", (str(initiative_id),)
        ).fetchall()
        # Debate sittings with their number of listed speeches; the newest have none listed yet (0).
        debates = connection.execute(
            """SELECT sitting_date, phase, SUM(listed) AS speeches FROM (
                   SELECT sitting_date, phase, 1 AS listed FROM speeches WHERE initiative_id=?
                   UNION ALL SELECT sitting_date, phase, 0 FROM debate_sittings WHERE initiative_id=?)
               GROUP BY sitting_date, phase ORDER BY sitting_date, phase""",
            (str(initiative_id), str(initiative_id)),
        ).fetchall()
    raw = json.loads(row["raw"])
    timeline = []
    for event in sorted(as_list(raw.get("IniEventos")), key=lambda item: clean_text(item.get("DataFase"))):
        timeline.append({
            "date": clean_text(event.get("DataFase")),
            "phase": clean_text(event.get("Fase")),
            "note": clean_text(event.get("ObsFase")) or None,
            "documents": [
                {"title": clean_text(annex.get("anexoNome")), "url": clean_text(annex.get("anexoFich"))}
                for annex in as_list(event.get("AnexosFase")) if isinstance(annex, dict) and annex.get("anexoFich")
            ],
            "publications": _publications(event.get("PublicacaoFase")),
            "committees": [_committee(committee) for committee in as_list(event.get("Comissao")) if isinstance(committee, dict)],
        })
    return {
        **_initiative_brief(row),
        "epigraph": clean_text(raw.get("IniEpigrafe")) or None,
        "annexes": [
            {"title": clean_text(annex.get("anexoNome")), "url": clean_text(annex.get("anexoFich"))}
            for annex in as_list(raw.get("IniAnexos")) if isinstance(annex, dict) and annex.get("anexoFich")
        ],
        "petitions": [
            {"number": clean_text(petition.get("numero") or petition.get("nr")), "subject": clean_text(petition.get("assunto"))}
            for petition in as_list(raw.get("Peticoes")) if isinstance(petition, dict)
        ],
        "timeline": timeline,
        "votes": [_vote_record(vote) for vote in votes],
        "debates": [dict(debate) for debate in debates],
        "how_to_read_reasons": "Bill text: read_document(text_url). Debate: get_debate(initiative_id). "
                               "Vote statements: get_vote_statements(sitting_date of the vote).",
    }


@server.tool()
@_reported
def list_votes(
    legislature: str = DEFAULT_LEGISLATURE,
    date_from: str | None = None,
    date_to: str | None = None,
    query: str = "",
    party: str | None = None,
    position: str | None = None,
    result: str | None = None,
    phase: str | None = None,
    initiative_type: str | None = None,
    body: str = "plenary",
    unanimous: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Votes with each party's position, newest first.

    party + position filter by how a party voted: position is 'in_favour', 'against', 'abstention' or 'absent'
    (party alone matches any position). A unanimous plenary vote with no voters named counts for every group
    not listed as absent; a unanimous committee vote counts only for the groups it names.
    result: 'Aprovado' / 'Rejeitado'. phase matches the published phase,
    e.g. 'Generalidade', 'Final Global', 'Especialidade'. body: 'plenary', 'committee' or 'any' ('any' also
    returns the few votes of the Comissão Permanente, which sits when the plenary does not).
    query searches initiative titles.
    """
    legislature = _legislature(legislature)
    if position and position not in ("in_favour", "against", "abstention", "absent"):
        raise ValueError("position must be in_favour, against, abstention or absent")
    if position and not party:
        raise ValueError("position filters how a party voted, so it needs party as well (e.g. party='PS')")
    clauses, parameters = [], []
    join = "JOIN initiatives ON initiatives.id = votes.initiative_id"
    fts = _fts_query(query)
    if fts:
        join += " JOIN initiatives_fts ON initiatives_fts.rowid = initiatives.rowid AND initiatives_fts MATCH ?"
        parameters.append(fts)
    if body == "plenary":
        clauses.append("votes.body = 'plenary'")
    elif body == "committee":
        clauses.append("votes.body LIKE 'committee:%'")
    elif body != "any":
        raise ValueError("body must be plenary, committee or any")
    if _date(date_from, "date_from"):
        clauses.append("votes.date >= ?")
        parameters.append(date_from)
    if _date(date_to, "date_to"):
        clauses.append("votes.date <= ?")
        parameters.append(date_to)
    if party:
        known = _known_parties(legislature)
        if party.upper() not in known:
            raise ValueError(f"unknown party {party!r}; parties in {legislature}: {', '.join(sorted(known))}")
        # Unanimous votes are often published with no voters named (absent groups may still be listed): every
        # group not listed then voted with everyone else, in favour when approved, against when rejected.
        same_vote = (
            "vote_positions.vote_id = votes.vote_id AND vote_positions.initiative_id = votes.initiative_id "
            "AND vote_positions.body = votes.body"
        )
        party_rows = f"SELECT 1 FROM vote_positions WHERE {same_vote} AND UPPER(vote_positions.party) = UPPER(?)"
        no_named_voters = (
            f"votes.unanimous = 1 AND votes.body = 'plenary' AND NOT EXISTS (SELECT 1 FROM vote_positions WHERE {same_vote} "
            "AND vote_positions.position != 'absent')"
        )
        unanimous_position = "CASE WHEN votes.result LIKE 'Aprovad%' THEN 'in_favour' ELSE 'against' END"
        if position:
            clauses.append(
                f"(EXISTS ({party_rows} AND vote_positions.position = ?) "
                f"OR ({no_named_voters} AND NOT EXISTS ({party_rows}) AND {unanimous_position} = ?))"
            )
            parameters += [party, position, party, position]
        else:
            clauses.append(f"(EXISTS ({party_rows}) OR ({no_named_voters}))")
            parameters.append(party)
    if result:
        clauses.append("votes.result LIKE ?")
        parameters.append(f"%{result}%")
    if phase:
        clauses.append("votes.phase LIKE ?")
        parameters.append(f"%{phase}%")
    if initiative_type:
        clauses.append("(initiatives.type LIKE ? OR initiatives.type_code = ?)")
        parameters += [f"%{initiative_type}%", initiative_type]
    if unanimous is not None:
        clauses.append("votes.unanimous = ?")
        parameters.append(1 if unanimous else 0)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    limit = _limit(limit, 200)
    with store.connect(legislature) as connection:
        rows = connection.execute(
            f"""SELECT votes.*, initiatives.type AS initiative_type, initiatives.title AS initiative_title,
                       initiatives.number AS initiative_number, initiatives.session AS initiative_session
                FROM votes {join} {where}
                ORDER BY votes.date DESC, votes.vote_id DESC, votes.initiative_id, votes.body LIMIT ? OFFSET ?""",
            [*parameters, limit + 1, max(0, offset)],
        ).fetchall()
    results = []
    for row in rows[:limit]:
        record = _vote_record(row)
        del record["published_detail"]  # the same positions as raw HTML; get_vote keeps it
        record["initiative"] = f"{row['initiative_type']} n.º {row['initiative_number']}/{legislature}/{row['initiative_session']}.ª"
        record["initiative_title"] = row["initiative_title"]
        results.append(record)
    return {"legislature": legislature, "results": results, "next_offset": max(0, offset) + limit if len(rows) > limit else None}


@server.tool()
@_reported
def get_vote(vote_id: str, legislature: str = DEFAULT_LEGISLATURE) -> dict[str, Any]:
    """One vote: each party's position, the initiative(s) it decided, and the Diário issue of that sitting."""
    legislature = _legislature(legislature)
    with store.connect(legislature) as connection:
        rows = connection.execute("SELECT * FROM votes WHERE vote_id=?", (str(vote_id),)).fetchall()
        if not rows:
            return {"error": f"vote {vote_id} not found in legislature {legislature}"}
        initiatives = {
            row["initiative_id"]: _initiative_brief(
                connection.execute("SELECT * FROM initiatives WHERE id=?", (row["initiative_id"],)).fetchone()
            )
            for row in rows
        }
        plenary = rows[0]["body"] == "plenary"
        sitting = _sitting_issues(connection, legislature, rows[0]["date"]) if plenary and rows[0]["date"] else []
    if not plenary:
        status = "not a plenary vote: the plenary Diário does not record it"
    elif sitting:
        status = "known"
    else:
        status = "no Diário issue linked to this sitting yet (it may not be published)"
    return {
        **_vote_record(rows[0]),
        "initiatives": list(initiatives.values()),
        "sitting_diario_issues": sitting,
        "diario_status": status,
    }


def _load_issue_or_error(legislature: str, session: int, number: str) -> tuple[diario.DiarioIssue | None, str | None]:
    try:
        return diario.load_issue(legislature, session, number), None
    except ar_site.NotPublished as error:
        return None, str(error)


def _issues_for_sitting(legislature: str, sitting_date: str) -> tuple[list[diario.DiarioIssue], list[str]]:
    """The Diário issue(s) recording a sitting: from the open-data links, or else by a search of the session
    listing on each issue's first page (the session of the last linked sitting, then the next one)."""
    with store.connect(legislature) as connection:
        linked = _sitting_issues(connection, legislature, sitting_date)
        previous = connection.execute(
            "SELECT session FROM sitting_issues WHERE legislature=? AND sitting_date < ? ORDER BY sitting_date DESC LIMIT 1",
            (legislature, sitting_date),
        ).fetchone()
    issues, unavailable = [], []
    for reference in linked:
        issue, error = _load_issue_or_error(legislature, reference["session"], reference["number"])
        if issue is None:
            unavailable.append(error)
            continue
        recorded = diario.sitting_date_of(issue)
        if recorded and recorded != sitting_date:
            unavailable.append(f"issue {issue.session}/{issue.number} records the sitting of {recorded}, not {sitting_date}; skipped")
            continue
        issues.append(issue)
    if issues or (linked and not unavailable):
        return issues, unavailable
    sessions = [previous["session"], previous["session"] + 1] if previous and previous["session"] else [1]
    for session in sessions:
        try:
            found = diario.find_issues_for_sitting(legislature, session, sitting_date)
        except diario.SessionNotListed:
            continue  # a session with no published issue has nothing to search, and nothing went unread
        except ar_site.NotPublished as error:
            unavailable.append(str(error))
            continue
        if found:
            return found, unavailable
    return [], unavailable


def _unlisted_sittings(legislature: str, unlisted: dict[str, list[str]], look_up_issues: bool) -> list[dict[str, Any]]:
    """Sittings that debated the initiative but whose speakers the open data does not list yet (the newest
    weeks, and some older sittings), with the Diário issue that holds the whole sitting when one is published."""
    entries = []
    for sitting_date, phases in sorted(unlisted.items()):
        entry: dict[str, Any] = {"sitting_date": sitting_date, "phases": phases}
        if look_up_issues:
            try:
                issues, unavailable = _issues_for_sitting(legislature, sitting_date)
            except httpx.HTTPError as error:
                issues, unavailable = [], [f"parlamento.pt could not be reached: {error}"]
            entry["diario_issues"] = [{"session": issue.session, "number": issue.number} for issue in issues]
            if issues:
                entry["note"] = (
                    "the open data lists this debate but not its speakers; the sitting's whole Diário issue holds it: "
                    "read_diario with the issue above and look for the initiative's number"
                )
            elif unavailable:
                entry["note"] = (
                    "no Diário issue for this sitting was found; it is probably not published yet, but the search "
                    "could not read everything (see unavailable)"
                )
            else:
                entry["note"] = "no published Diário issue records this sitting yet; the Diário appears some weeks after each sitting"
            if unavailable:
                entry["unavailable"] = unavailable
        entries.append(entry)
    return entries


@server.tool()
@_reported
def get_debate(
    initiative_id: str,
    legislature: str = DEFAULT_LEGISLATURE,
    sitting_date: str | None = None,
    include_text: bool = True,
    max_chars: int = DEFAULT_MAX_CHARS,
    offset: int = 0,
    max_speakers: int = 100,
) -> dict[str, Any]:
    """The plenary debate of an initiative: who spoke (party, government role, video) and the official
    Diário text of the pages where they spoke. Optionally restrict to one sitting_date (YYYY-MM-DD).

    Sittings that debated the initiative but whose speakers the open data does not list yet come under
    sittings_without_speaker_list, with the Diário issue that holds the whole sitting (looked up only when
    include_text is true).
    The speaker list and that list come only with the first window (offset 0); the speaker list holds at most max_speakers entries;
    long debates such as the State Budget have hundreds, so filter by sitting_date to see them all."""
    legislature = _legislature(legislature)
    sitting_date = _date(sitting_date, "sitting_date")
    with store.connect(legislature) as connection:
        where = "WHERE initiative_id=?"
        parameters: list[Any] = [str(initiative_id)]
        if sitting_date:
            where += " AND sitting_date=?"
            parameters.append(sitting_date)
        speeches = connection.execute(f"SELECT * FROM speeches {where} ORDER BY sitting_date, first_page", parameters).fetchall()
        sittings = connection.execute(
            f"SELECT sitting_date, phase FROM debate_sittings {where} ORDER BY sitting_date, phase", parameters
        ).fetchall()
    dates_with_speakers = {speech["sitting_date"] for speech in speeches}
    unlisted: dict[str, list[str]] = {}
    for sitting in sittings:
        if sitting["sitting_date"] not in dates_with_speakers:
            unlisted.setdefault(sitting["sitting_date"], []).append(sitting["phase"])
    if not speeches and not unlisted:
        return {"initiative_id": initiative_id, "speakers": [], "note": "no plenary debate recorded for this initiative"}
    output: dict[str, Any] = {"initiative_id": initiative_id, "speakers_total": len(speeches)}
    if unlisted and offset <= 0:
        # Like the speaker list, these come with the first window only, so later windows repeat no search.
        output["sittings_without_speaker_list"] = _unlisted_sittings(legislature, unlisted, look_up_issues=include_text)
    if not speeches:
        output["speakers"] = []
        return output
    if offset <= 0:
        shown = speeches[: _limit(max_speakers, 1000)]
        output["speakers"] = [
            {
                "sitting_date": speech["sitting_date"],
                "phase": speech["phase"],
                "speaker": speech["speaker"],
                "party": speech["party"],
                "government_role": speech["government_role"],
                "video_url": speech["video_url"],
                "diario_pages": (
                    f"{speech['diario_session']}.ª sessão n.º {speech['diario_number']}, "
                    f"págs. {speech['first_page']}-{speech['last_page']}"
                    if speech["diario_number"] else None
                ),
            }
            for speech in shown
        ]
        output["speakers_omitted"] = len(speeches) - len(shown)
    if not include_text:
        return output
    ranges: dict[tuple[int, str], list[int]] = {}
    for speech in speeches:
        if speech["diario_number"] and speech["first_page"]:
            bounds = ranges.setdefault((speech["diario_session"], speech["diario_number"]), [speech["first_page"], speech["last_page"]])
            bounds[0] = min(bounds[0], speech["first_page"])
            bounds[1] = max(bounds[1], speech["last_page"])
    parts, unavailable, sources = [], [], []
    for (session, number), (first_page, last_page) in sorted(ranges.items()):
        issue, error = _load_issue_or_error(legislature, session, number)
        if issue is None:
            unavailable.append(error)
            continue
        sources.append({"session": session, "number": number, "pages": f"{first_page}-{last_page}", "source": issue.source, "url": issue.source_url})
        parts.append(f"=== Diário I série, {session}.ª sessão, n.º {number} ===\n{issue.text(first_page, last_page)}")
    without_pages = sorted({
        f"{speech['diario_session']}.ª sessão n.º {speech['diario_number']}"
        for speech in speeches if speech["diario_number"] and not speech["first_page"]
    })
    if without_pages:
        unavailable.append(
            "some speeches have no page reference in the open data, so their text is not included; read the whole "
            "issue with read_diario: " + ", ".join(without_pages)
        )
    output["sources"] = sources
    output["unavailable"] = unavailable
    output.update(paginate("\n\n".join(parts), offset, max_chars))
    return output


@server.tool()
@_reported
def get_vote_statements(
    sitting_date: str,
    legislature: str = DEFAULT_LEGISLATURE,
    max_chars: int = DEFAULT_MAX_CHARS,
    offset: int = 0,
) -> dict[str, Any]:
    """The oral and written vote statements (declarações de voto) of one plenary sitting, as printed in that
    sitting's Diário. Statements are tied to the sitting, not to one vote: read them for the bill you need.
    Use the date of the vote (YYYY-MM-DD)."""
    legislature = _legislature(legislature)
    sitting_date = _date(sitting_date, "sitting_date")
    if not sitting_date:
        raise ValueError("sitting_date is required (YYYY-MM-DD)")
    issues, unavailable = _issues_for_sitting(legislature, sitting_date)
    if not issues:
        return {
            "sitting_date": sitting_date,
            "unavailable": unavailable,
            "error": "no published Diário issue records this sitting yet; the Diário appears some weeks after "
                     "each sitting. If you know the issue number, use read_diario",
        }
    parts, sources = [], []
    for issue in issues:
        sections = diario.vote_statement_sections(issue.text())
        sources.append({"session": issue.session, "number": issue.number, "source": issue.source, "url": issue.source_url,
                        "mentions_of_vote_statements": sections["mentions_of_vote_statements"]})
        header = f"Diário I série, {issue.session}.ª sessão, n.º {issue.number}"
        parts.append(f"=== {header}: declarações de voto orais ===\n{sections['oral'] or '(nenhuma encontrada)'}")
        parts.append(f"=== {header}: declarações de voto escritas (enviadas à Mesa) ===\n{sections['written'] or '(secção não encontrada)'}")
    return {"sitting_date": sitting_date, "sources": sources, "unavailable": unavailable,
            **paginate("\n\n".join(parts), offset, max_chars)}


@server.tool()
@_reported
def read_diario(
    issue_number: str,
    session: int,
    legislature: str = DEFAULT_LEGISLATURE,
    first_page: int | None = None,
    last_page: int | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    offset: int = 0,
) -> dict[str, Any]:
    """Official text of a Diário da Assembleia da República, I série issue (e.g. issue_number '111', session 1),
    optionally limited to a page range."""
    legislature = _legislature(legislature)
    issue, error = _load_issue_or_error(legislature, int(session), issue_number)
    if issue is None:
        return {"error": error}
    return {
        "legislature": legislature, "session": issue.session, "number": issue.number,
        "pages_available": [min(issue.pages), max(issue.pages)] if issue.pages else [],
        "source": issue.source, "url": issue.source_url,
        **paginate(issue.text(first_page, last_page), offset, max_chars),
    }


@server.tool()
@_reported
def read_document(url: str, max_chars: int = DEFAULT_MAX_CHARS, offset: int = 0) -> dict[str, Any]:
    """Text of a document linked from the records (bill text, committee report, opinion), parlamento.pt only."""
    result = documents.document_text(url)
    return {"url": url, "format": result["format"], **paginate(result["text"], offset, max_chars)}


@server.tool()
@_reported
def data_status(legislature: str = DEFAULT_LEGISLATURE, refresh: bool = False) -> dict[str, Any]:
    """How current the local copy is: download time, counts, newest vote and newest sitting with Diário text.
    refresh=True downloads the initiatives file again now."""
    legislature = _legislature(legislature)
    store.ensure_database(legislature, force_refresh=refresh)
    with store.connect(legislature) as connection:
        counts = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("initiatives", "votes", "speeches")
        }
        newest_vote = connection.execute("SELECT MAX(date) FROM votes WHERE body='plenary'").fetchone()[0]
        newest_sitting = connection.execute("SELECT MAX(sitting_date) FROM sitting_issues").fetchone()[0]
    dataset = store.dataset_path(legislature)
    return {
        "legislature": legislature,
        "initiatives_file_downloaded_at": datetime.fromtimestamp(dataset.stat().st_mtime, timezone.utc).isoformat(),
        "counts": counts,
        "newest_plenary_vote": newest_vote,
        "newest_sitting_linked_to_a_diario_issue": newest_sitting,
        "cache_dir": str(ar_site.cache_dir()),
    }
