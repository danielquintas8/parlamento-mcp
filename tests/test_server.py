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
