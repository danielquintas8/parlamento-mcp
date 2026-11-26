from parlamento_mcp import server

NATIONALITY_LAW = "315160"
STATE_BUDGET_2027 = "377352"


def test_debate_speakers_come_with_the_first_window_only(cache):
    first = server.get_debate(NATIONALITY_LAW, include_text=False, max_speakers=5)
    assert len(first["speakers"]) == 5
    assert first["speakers_omitted"] == first["speakers_total"] - 5
    later = server.get_debate(NATIONALITY_LAW, include_text=False, offset=30000)
    assert "speakers" not in later
