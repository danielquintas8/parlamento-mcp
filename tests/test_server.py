import pytest
from mcp.server.mcpserver.exceptions import ToolError

from parlamento_mcp import server

NATIONALITY_LAW = "315160"
STATE_BUDGET_2027 = "377352"


def test_debate_speakers_come_with_the_first_window_only(cache):
    first = server.get_debate(NATIONALITY_LAW, include_text=False, max_speakers=5)
    assert len(first["speakers"]) == 5
    assert first["speakers_omitted"] == first["speakers_total"] - 5
    later = server.get_debate(NATIONALITY_LAW, include_text=False, offset=30000)
    assert "speakers" not in later


def test_position_without_party_is_rejected(cache):
    with pytest.raises(ToolError, match="needs party"):
        server.list_votes(position="against")


def test_party_and_position_filter(cache):
    against = server.list_votes(party="PS", position="against", limit=50)["results"]
    assert against and all(any(entry.endswith("PS") for entry in vote["positions"]["against"]) for vote in against)


def test_party_filter_ignores_letter_case(cache):
    upper = server.list_votes(party="PS", limit=50)["results"]
    lower = server.list_votes(party="ps", limit=50)["results"]
    assert upper and [vote["vote_id"] for vote in lower] == [vote["vote_id"] for vote in upper]


def test_committee_vote_is_not_linked_to_the_plenary_diario(cache):
    committee_votes = server.list_votes(body="committee", limit=1)["results"]
    assert committee_votes, "the sample needs at least one committee vote"
    vote = server.get_vote(committee_votes[0]["vote_id"])
    assert vote["sitting_diario_issues"] == []
    assert vote["diario_status"].startswith("not a plenary vote")


def test_plenary_vote_is_linked_to_its_sitting_issue(cache):
    final = server.list_votes(query="nacionalidade", phase="novo decreto", limit=1)["results"][0]  # 2026-04-01, debated that day
    assert server.get_vote(final["vote_id"])["sitting_diario_issues"]


def test_title_search_matches_word_beginnings(cache):
    found = server.search_initiatives(query="nacional")["results"]
    assert [initiative["initiative_id"] for initiative in found] == [NATIONALITY_LAW]


def test_vote_list_leaves_out_the_raw_html_detail(cache):
    vote = server.list_votes(limit=1)["results"][0]
    assert "published_detail" not in vote
    assert "published_detail" in server.get_vote(vote["vote_id"])


def test_unanimous_votes_without_detail_count_for_every_party(tmp_path, monkeypatch):
    import json

    from parlamento_mcp import store

    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    votes = [
        {"id": "1", "data": "2026-01-10", "resultado": "Aprovado", "unanime": "unanime", "detalhe": None, "tipoReuniao": "RP"},
        {"id": "2", "data": "2026-01-11", "resultado": "Aprovado", "unanime": "unanime",
         "detalhe": "Ausência: <I>JPP</I>", "tipoReuniao": "RP"},
        {"id": "3", "data": "2026-01-12", "resultado": "Rejeitado", "unanime": None,
         "detalhe": "A Favor: <I>PS</I><BR>Contra:<I>PSD</I>", "tipoReuniao": "RP"},
        # Like committee vote 193283: unanimous, but the record names the voters and JPP is not among them.
        {"id": "4", "data": "2026-01-13", "resultado": "Aprovado", "unanime": "unanime",
         "detalhe": "A Favor: <I>PSD</I>, <I> PS</I><BR>Ausência: <I>PCP</I>", "tipoReuniao": "RP"},
    ]
    # A unanimous committee vote with no voters named: the small groups may not sit on the committee.
    committee = {"Nome": "Comissão de Saúde", "Votacao": [
        {"id": "5", "data": "2026-01-14", "resultado": "Aprovado", "unanime": "unanime", "detalhe": None}]}
    initiative = {"IniId": "9", "IniLeg": "XVII", "IniTitulo": "Teste", "IniDescTipo": "Projeto de Lei",
                  "IniEventos": [{"Fase": "Votação na generalidade", "DataFase": "2026-01-10", "Votacao": votes,
                                  "Comissao": [committee]}]}
    dataset = store.dataset_path("XVII")
    dataset.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(json.dumps([initiative]), encoding="utf-8")

    def ids(**filters):
        return sorted(vote["vote_id"] for vote in server.list_votes(**filters)["results"])

    assert ids(party="PS", position="in_favour") == ["1", "2", "3", "4"]
    assert ids(party="JPP", position="in_favour") == ["1"]
    assert ids(party="JPP", position="absent") == ["2"]
    assert ids(party="PSD", position="against") == ["3"]
    assert ids(party="PCP") == ["1", "2", "4"]  # in favour in 1 and 2, absent in 4
    assert "unanimous_note" in server.get_vote("1")
    assert "unanimous_note" not in server.get_vote("4")
    assert ids(party="JPP", body="committee") == []
    assert "unanimous_note" not in server.get_vote("5")
    with pytest.raises(ToolError, match="unknown party"):
        server.list_votes(party="XYZ")


def test_author_filter_matches_whole_party_codes(tmp_path, monkeypatch):
    import json

    from parlamento_mcp import store

    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))

    def initiative(initiative_id, groups, deputies=()):
        return {"IniId": initiative_id, "IniLeg": "XVII", "IniTitulo": f"Iniciativa {initiative_id}",
                "IniAutorGruposParlamentares": [{"GP": group} for group in groups],
                "IniAutorDeputados": [{"GP": party, "nome": name} for name, party in deputies],
                "IniEventos": [{"Fase": "Entrada", "DataFase": f"2026-01-{initiative_id.zfill(2)}"}]}

    dataset = store.dataset_path("XVII")
    dataset.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(json.dumps([
        initiative("1", ["PS"]), initiative("2", ["PSD"]), initiative("3", [], [("André Ventura", "CH")]),
        initiative("4", [], [("Ana Silva", "PS")]),
    ]), encoding="utf-8")

    def ids(author):
        return sorted(found["initiative_id"] for found in server.search_initiatives(author=author)["results"])

    assert ids("PS") == ["1", "4"]
    assert ids("PSD") == ["2"]
    assert ids("Ventura") == ["3"]
    assert ids("Ana") == ["4"]
    assert ids("CH") == ["3"]
    assert ids("_") == []


def test_debate_without_a_speaker_list_points_to_its_sitting_issue(tmp_path, monkeypatch):
    import json

    from parlamento_mcp import diario, store

    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    # Like initiative 377299: the open data lists the sitting of 2026-10-21 but no speakers yet.
    initiative = {"IniId": "377299", "IniLeg": "XVII", "IniTitulo": "Teste", "IniEventos": [
        {"Fase": "Apreciação", "DataFase": "2026-10-21",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2026-10-21", "oradores": None}]}]}
    dataset = store.dataset_path("XVII")
    dataset.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(json.dumps([initiative]), encoding="utf-8")
    issue = diario.DiarioIssue("XVII", 2, "014", {}, "pdf", "https://debates.parlamento.pt/")
    looked_up = []

    def issues_for_sitting(legislature, sitting_date):
        looked_up.append(sitting_date)
        return [issue], []

    monkeypatch.setattr(server, "_issues_for_sitting", issues_for_sitting)
    debate = server.get_debate("377299")
    assert "note" not in debate and debate["speakers"] == []
    [sitting] = debate["sittings_without_speaker_list"]
    assert sitting["sitting_date"] == "2026-10-21" and sitting["phases"] == ["Apreciação"]
    assert sitting["diario_issues"] == [{"session": 2, "number": "014"}]
    looked_up.clear()
    quick = server.get_debate("377299", include_text=False)
    assert quick["sittings_without_speaker_list"] == [{"sitting_date": "2026-10-21", "phases": ["Apreciação"]}]
    assert looked_up == []


def test_sitting_lookup_failure_is_not_reported_as_unpublished(tmp_path, monkeypatch):
    import json

    import httpx

    from parlamento_mcp import store

    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    initiative = {"IniId": "1", "IniLeg": "XVII", "IniTitulo": "Teste", "IniEventos": [
        {"Fase": "Apreciação", "DataFase": "2026-10-21",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2026-10-21", "oradores": None}]}]}
    dataset = store.dataset_path("XVII")
    dataset.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(json.dumps([initiative]), encoding="utf-8")

    def unreachable(legislature, sitting_date):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(server, "_issues_for_sitting", unreachable)
    [sitting] = server.get_debate("1")["sittings_without_speaker_list"]
    assert "could not read everything" in sitting["note"] and "not published yet;" not in sitting["note"]


def test_only_sittings_without_speakers_are_listed_and_only_in_the_first_window(tmp_path, monkeypatch):
    import json

    from parlamento_mcp import store

    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    speaker = {"deputadosOradores": [{"GP": "PS", "nome": "Ana Silva"}],
               "publicacao": [{"pubTipo": "DAR I série",
                               "URLDiario": "https://debates.parlamento.pt/catalogo/r3/dar/01/17/02/012/2026-10-16/4?pgs=4&org=PLC"}]}
    initiative = {"IniId": "1", "IniLeg": "XVII", "IniTitulo": "Teste", "IniEventos": [
        {"Fase": "Discussão generalidade", "DataFase": "2026-10-15",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2026-10-15", "oradores": [speaker]}]},
        {"Fase": "Discussão especialidade", "DataFase": "2026-11-20",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2026-11-20", "oradores": None}]}]}
    dataset = store.dataset_path("XVII")
    dataset.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(json.dumps([initiative]), encoding="utf-8")
    looked_up = []
    monkeypatch.setattr(server, "_issues_for_sitting", lambda legislature, date: looked_up.append(date) or ([], []))
    first = server.get_debate("1", include_text=False)
    assert [sitting["sitting_date"] for sitting in first["sittings_without_speaker_list"]] == ["2026-11-20"]
    assert server.get_initiative("1")["debates"] == [
        {"sitting_date": "2026-10-15", "phase": "Discussão generalidade", "speeches": 1},
        {"sitting_date": "2026-11-20", "phase": "Discussão especialidade", "speeches": 0},
    ]
    assert first["speakers_total"] == 1
    monkeypatch.setattr(server, "_load_issue_or_error", lambda *arguments: (None, "not cached"))
    later = server.get_debate("1", offset=5000)
    assert "sittings_without_speaker_list" not in later and looked_up == []


def test_unpublished_sitting_in_the_newest_session_is_reported_as_not_published(tmp_path, monkeypatch):
    import json

    from parlamento_mcp import diario, store

    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    speaker = {"deputadosOradores": [{"GP": "PS", "nome": "Ana Silva"}],
               "publicacao": [{"pubTipo": "DAR I série",
                               "URLDiario": "https://debates.parlamento.pt/catalogo/r3/dar/01/17/02/012/2026-10-16/4?pgs=4&org=PLC"}]}
    # Like the State Budget's sittings of 18-23 November 2026: the newest session is 2 and session 3 does not exist.
    initiative = {"IniId": "1", "IniLeg": "XVII", "IniTitulo": "Teste", "IniEventos": [
        {"Fase": "Discussão generalidade", "DataFase": "2026-10-15",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2026-10-15", "oradores": [speaker]}]},
        {"Fase": "Discussão especialidade", "DataFase": "2026-11-20",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2026-11-20", "oradores": None}]}]}
    dataset = store.dataset_path("XVII")
    dataset.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(json.dumps([initiative]), encoding="utf-8")
    searched = []

    def find_issues_for_sitting(legislature, session, sitting_date):
        searched.append(session)
        if session == 3:
            raise diario.SessionNotListed("the Série I listing offers no option '3.ª Sessão'")
        return []

    monkeypatch.setattr(diario, "find_issues_for_sitting", find_issues_for_sitting)
    [sitting] = server.get_debate("1", sitting_date="2026-11-20")["sittings_without_speaker_list"]
    assert searched == [2, 3]
    assert "unavailable" not in sitting and sitting["note"].startswith("no published Diário issue records this sitting yet")
