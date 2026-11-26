from parlamento_mcp.diario import (
    DiarioIssue,
    _form_state,
    html_page_to_text,
    listed_issue_urls,
    listing_scope,
    sitting_date_of,
    vote_statement_sections,
)

# Shortened from Diário I série n.º 111 (XVII, 1.ª sessão), sitting of 3 July 2026.
ISSUE_TEXT = """\
[página 1]
REUNIÃO PLENÁRIA DE 3 DE JULHO DE 2026
S U M Á R I O
Produziram declarações de voto orais os Deputados Alexandre Poço (PSD) e Paula Santos (PCP).
[página 4]
O Sr. Presidente: — Peço às autoridades para abrirem as portas das galerias ao público.

Eram 9 horas.

Bom dia, Sr.as e Srs. Deputados.
O Sr. Alexandre Poço (PSD): — Sr. Presidente, para anunciar uma declaração de voto oral, em nome da
minha bancada, no final dos trabalhos.
Passamos, assim, às declarações de voto orais sobre as diversas votações.
O Sr. Alexandre Poço (PSD): — Sr. Presidente, Sr.as e Srs. Deputados: Hoje todo o País ficará a saber.
Eram 14 horas e 12 minutos.
————
Declarações de voto enviadas à Mesa para publicação
Nota: As declarações de voto anunciadas pelo Deputado do PS Luís Moreira Testa não foram entregues no prazo.
———
Presenças e faltas dos Deputados à reunião plenária.
A DIVISÃO DE REDAÇÃO.
"""


def test_written_section_is_cut_between_heading_and_attendance():
    sections = vote_statement_sections(ISSUE_TEXT)
    assert sections["written"].startswith("Declarações de voto enviadas à Mesa para publicação")
    assert "Luís Moreira Testa" in sections["written"]
    assert "Presenças e faltas" not in sections["written"]


def test_oral_section_skips_the_summary_and_stops_at_written_section():
    sections = vote_statement_sections(ISSUE_TEXT)
    assert sections["oral"].startswith("O Sr. Alexandre Poço (PSD): — Sr. Presidente, para anunciar")
    assert "S U M Á R I O" not in sections["oral"]
    assert "enviadas à Mesa" not in sections["oral"]
    assert sections["mentions_of_vote_statements"] == 5


def test_pdf_line_breaks_inside_headings_still_match():
    text = "Eram 9 horas.\nDeclarações de voto\nenviadas à Mesa para publicação\nTexto da declaração.\nPresenças e faltas"
    assert vote_statement_sections(text)["written"].endswith("Texto da declaração.")


def test_no_statements_gives_none():
    sections = vote_statement_sections("Eram 15 horas.\nO Sr. Presidente: — Está encerrada a sessão.")
    assert sections == {"oral": None, "written": None, "mentions_of_vote_statements": 0}


def test_sitting_date_from_open_data_header_without_spaces():
    issue = DiarioIssue("XVII", 1, "009", {1: "XVII LEGISLATURA\n\nREUNIÃOPLENÁRIADE4DEJULHODE 2025\nPresidente"}, "test", "")
    assert sitting_date_of(issue) == "2025-07-04"


def test_sitting_date_from_pdf_header():
    issue = DiarioIssue("XVII", 2, "016", {1: "XVII LEGISLATURA 2.ª SESSÃO LEGISLATIVA (2026-2027)\n\nREUNIÃO PLENÁRIA DE 28 DE OUTUBRO DE 2026"}, "test", "")
    assert sitting_date_of(issue) == "2026-10-28"


def test_issue_text_marks_pages_and_filters_range():
    issue = DiarioIssue("XVII", 1, "009", {1: "um", 2: "dois", 3: "três"}, "test", "")
    assert issue.text(2, 3) == "[página 2]\ndois\n[página 3]\ntrês"


def test_html_page_to_text_keeps_paragraphs():
    assert html_page_to_text("<p>O Sr. Presidente: &mdash; Bom dia. </p><p></p><p>Eram 10 horas.</p>") == "O Sr. Presidente: — Bom dia.\n\nEram 10 horas."


LISTING_HTML = """
<select name="ctl00$x$ddlLegislatura" onchange="x"><option selected="selected" value="http://arnet/XVII">XVII Legislatura [2025-06-03 a ]</option>
<option value="http://arnet/XVI">XVI Legislatura [2024-03-26 a 2025-06-02]</option></select>
<select name="ctl00$x$ddlSessaoLegislativa" onchange="x"><option selected="selected" value="s2">2.&#170; Sess&#227;o Legislativa</option>
<option value="s1">1.&#170; Sess&#227;o Legislativa</option></select>
<input type="hidden" name="__VIEWSTATE" value="abc&amp;d" />
<a href="https://app.parlamento.pt/webutils/docs/doc.pdf?path=one&amp;fich=DAR-I-016.pdf">DAR I Série n.º 016</a>
<a href="https://app.parlamento.pt/webutils/docs/doc.pdf?path=two&amp;fich=DAR-I-015.pdf">DAR I Série n.º 015</a>
<a href="https://app.parlamento.pt/webutils/docs/doc.pdf?path=dup">DAR I Série n.º 015</a>
<a href="https://app.parlamento.pt/webutils/docs/doc.pdf?path=sum">Sumário de A a Z</a>
"""


def test_listing_scope_reads_selected_options():
    assert listing_scope(LISTING_HTML) == ("XVII", 2)


def test_listed_issue_urls_keeps_first_link_per_number():
    issues = listed_issue_urls(LISTING_HTML)
    assert set(issues) == {"016", "015"}
    assert issues["015"].endswith("path=two&fich=DAR-I-015.pdf")


def test_form_state_carries_hidden_fields_and_selections():
    fields, dropdowns = _form_state(LISTING_HTML)
    assert fields["__VIEWSTATE"] == "abc&d"
    assert fields["ctl00$x$ddlSessaoLegislativa"] == "s2"
    assert dropdowns["ctl00$x$ddlSessaoLegislativa"] == [("s2", "2.ª Sessão Legislativa"), ("s1", "1.ª Sessão Legislativa")]
