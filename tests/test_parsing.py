from parlamento_mcp.parsing import (
    authors_of,
    diario_ref_from_url,
    normalize_issue_number,
    pages_from_diario_url,
    paginate,
    parse_vote_detail,
    party_of,
    roman_to_int,
)


def test_vote_detail_split_by_position():
    detail = (
        "A Favor: <I>PSD</I>, <I> CH</I>, <I> IL</I>, <I> CDS-PP</I><BR>Contra:<I>PS</I>, <I> L</I>, "
        "<I> PCP</I>, <I> BE</I>, <I> PAN</I><BR>Abstenção:<I>JPP</I>"
    )
    assert parse_vote_detail(detail) == {
        "in_favour": ["PSD", "CH", "IL", "CDS-PP"],
        "against": ["PS", "L", "PCP", "BE", "PAN"],
        "abstention": ["JPP"],
        "absent": [],
    }


def test_vote_detail_keeps_counted_groups_and_split_parties():
    detail = "A Favor: <I>PSD</I><BR>Contra:<I>CH</I>, <I> 2-PS</I><BR>Abstenção:<I>PS</I>"
    positions = parse_vote_detail(detail)
    assert positions["against"] == ["CH", "2-PS"]
    assert positions["abstention"] == ["PS"]


def test_vote_detail_merges_absences_field():
    positions = parse_vote_detail("Ausência: <I>JPP</I>", ["JPP", "BE"])
    assert positions["absent"] == ["JPP", "BE"]


def test_empty_detail_gives_empty_positions():
    assert parse_vote_detail(None) == {"in_favour": [], "against": [], "abstention": [], "absent": []}


def test_party_of_entry_forms():
    assert party_of("PS") == "PS"
    assert party_of("77-PSD") == "PSD"
    assert party_of("1-CDS-PP") == "CDS-PP"
    assert party_of("Ana Silva (PS)") == "PS"


def test_pages_from_diario_url():
    assert pages_from_diario_url("https://debates.parlamento.pt/catalogo/r3/dar/01/17/01/009/2025-07-05/4?pgs=4-30&org=PLC") == (4, 30)
    assert pages_from_diario_url("https://debates.parlamento.pt/catalogo/r3/dar/01/17/01/009/2025-07-05/6?pgs=6&org=PLC") == (6, 6)
    assert pages_from_diario_url("https://debates.parlamento.pt/catalogo/r3/dar/01/17/01/009/2025-07-05/12") == (12, 12)
    assert pages_from_diario_url(None) is None


def test_diario_ref_from_url():
    reference = diario_ref_from_url("https://debates.parlamento.pt/catalogo/r3/dar/01/17/01/111/2026-07-04/78?pgs=78&org=PLC")
    assert reference == {"series": "01", "legislature_number": 17, "session": 1, "number": "111", "issue_date": "2026-07-04"}
    assert diario_ref_from_url("https://example.org/") is None


def test_normalize_issue_number():
    assert normalize_issue_number("9") == "009"
    assert normalize_issue_number("Número 009") == "009"
    assert normalize_issue_number("017S1") == "017S1"
    assert normalize_issue_number(16) == "016"


def test_roman_to_int():
    assert roman_to_int("XVII") == 17
    assert roman_to_int("XIV") == 14


def test_authors_of_all_kinds():
    initiative = {
        "IniAutorGruposParlamentares": [{"GP": "BE"}],
        "IniAutorDeputados": [{"GP": "BE", "idCadastro": "7257", "nome": "Andreia Galvão"}],
        "IniAutorOutros": {"iniAutorComissao": None, "nome": "Governo", "sigla": "V"},
    }
    assert authors_of(initiative) == ["BE", "Andreia Galvão (BE)", "Governo"]


def test_paginate_walks_to_the_end():
    text = "x" * 2500
    first = paginate(text, 0, 1000)
    assert (len(first["text"]), first["next_offset"]) == (1000, 1000)
    last = paginate(text, 2000, 1000)
    assert (len(last["text"]), last["next_offset"], last["total_chars"]) == (500, None, 2500)


def test_paginate_caps_the_window():
    window = paginate("y" * 300_000, 0, 10_000_000)
    assert len(window["text"]) == 100_000 and window["next_offset"] == 100_000
