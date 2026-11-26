import pytest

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
O Sr. Presidente: — Fica registado.
Submetido à votação, foi aprovado por unanimidade.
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


def test_oral_section_starts_where_the_chair_opens_statements():
    sections = vote_statement_sections(ISSUE_TEXT)
    assert sections["oral"].startswith("Passamos, assim, às declarações de voto orais")
    assert "para anunciar" not in sections["oral"]
    assert "S U M Á R I O" not in sections["oral"]
    assert "enviadas à Mesa" not in sections["oral"]
    assert sections["oral_parts"] == 1
    assert sections["mentions_of_vote_statements"] == 5


# Shortened from Diário I série n.º 13 (XVII, 2.ª sessão): statements in the middle of the votes and at the end.
MID_SITTING_TEXT = """\
Eram 10 horas.
O Sr. Luís Moreira Testa (PS): — Sr.ª Presidente, apresentaremos uma declaração de voto oral sobre o conjunto.

A Sr.ª Presidente (Teresa Morais): — Fica registado. A Mesa foi informada de que o PCP também fará uma declaração de voto
oral.
Submetido à votação, foi aprovado.
A Sr.ª Presidente (Teresa Morais): — Para as declarações de voto orais, relativamente à aprovação do Projeto de Lei n.º
176/XVII/1.ª, tem a palavra a Sr.ª Deputada Isabel Mendes Lopes.
A Sr.ª Isabel Mendes Lopes (L): — Sr.ª Presidente, votámos a favor porque a licença parental importa.
A Sr.ª Presidente (Teresa Morais): — Passamos agora à votação do projeto de resolução seguinte.
Submetido à votação, foi rejeitado.
A Sr.ª Presidente (Teresa Morais): — Vamos agora passar às declarações de voto orais, que ficaram para o final.
O Sr. Fabian Figueiredo (BE): — Sr.ª Presidente, votámos contra porque o texto não resolve o problema.
Eram 14 horas e 47 minutos.
"""


def test_oral_statements_mid_sitting_and_at_the_end_are_separate_parts():
    sections = vote_statement_sections(MID_SITTING_TEXT)
    assert sections["oral_parts"] == 2
    first, second = sections["oral"].split("\n[…]\n")
    assert first.startswith("Para as declarações de voto orais")
    assert "licença parental importa" in first
    assert "foi rejeitado" not in first
    assert second.startswith("Vamos agora passar às declarações de voto orais")
    assert "o texto não resolve o problema" in second
    assert "apresentaremos" not in sections["oral"]


def test_member_announcements_alone_give_no_oral_section():
    text = "Eram 10 horas.\nO Sr. André Ventura (CH): — Para anunciar uma declaração de voto oral.\nSubmetido à votação."
    assert vote_statement_sections(text)["oral"] is None


def test_pdf_line_breaks_inside_headings_still_match():
    text = "Eram 9 horas.\nDeclarações de voto\nenviadas à Mesa para publicação\nTexto da declaração.\nPresenças e faltas"
    assert vote_statement_sections(text)["written"].endswith("Texto da declaração.")


def test_singular_written_heading_matches():
    # Real heading from 1/110, where only one statement was handed in.
    text = ("Eram 17 horas e 51 minutos.\n———\nDeclaração de voto enviada à Mesa para publicação\n"
            "Relativa ao Projeto de Lei n.º 513/XVII/1.ª:\nO Livre partilha a preocupação de fundo.\nPresenças e faltas")
    assert vote_statement_sections(text)["written"].endswith("O Livre partilha a preocupação de fundo.")


def test_no_statements_gives_none():
    sections = vote_statement_sections("Eram 15 horas.\nO Sr. Presidente: — Está encerrada a sessão.")
    assert sections == {"oral": None, "oral_parts": 0, "written": None, "mentions_of_vote_statements": 0}


def test_sitting_date_from_open_data_header_without_spaces():
    issue = DiarioIssue("XVII", 1, "009", {1: "XVII LEGISLATURA\n\nREUNIÃOPLENÁRIADE4DEJULHODE 2025\nPresidente"}, "test", "")
    assert sitting_date_of(issue) == "2025-07-04"


@pytest.mark.parametrize(("number", "page", "date"), [
    # Real first pages of two Comissão Permanente issues, which print the header in two forms.
    ("015", "XVII LEGISLATURA 1.ª SESSÃO LEGISLATIVA (2025-2026)\nCOMISSÃO PERMANENTE\nREUNIÃODE27DEAGOSTODE 2025\n",
     "2025-08-27"),
    ("016", "XVII LEGISLATURA 1.ª SESSÃO LEGISLATIVA (2025-2026)\nREUNIÃODA COMISSÃO PERMANENTEDE10DE\nSETEMBRODE 2025\n",
     "2025-09-10"),
])
def test_sitting_date_from_standing_committee_header(number, page, date):
    assert sitting_date_of(DiarioIssue("XVII", 1, number, {1: page}, "test", "")) == date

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


def test_damaged_cached_issue_is_fetched_again(tmp_path, monkeypatch):
    from parlamento_mcp import diario

    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    damaged = tmp_path / "diario" / "XVII" / "01" / "009.json"
    damaged.parent.mkdir(parents=True)
    damaged.write_text('{"pages": {"1": "truncated')
    fresh = DiarioIssue("XVII", 1, "009", {1: "REUNIÃO PLENÁRIA DE 4 DE JULHO DE 2025"}, "open-data JSON", "https://app.parlamento.pt/x")
    monkeypatch.setattr(diario, "_from_open_data", lambda legislature, session, number: fresh)
    issue = diario.load_issue("XVII", 1, "009")
    assert issue.pages == fresh.pages
    assert diario.load_issue("XVII", 1, "009").source == "open-data JSON"


def _listing_of_sittings(monkeypatch, sitting_dates):
    """A session listing whose issue n records sitting_dates[n-1]; returns the list of issue numbers read."""
    from parlamento_mcp import diario

    listing = {f"{number:03d}": f"https://app.parlamento.pt/{number}.pdf" for number in range(1, len(sitting_dates) + 1)}
    monkeypatch.setattr(diario, "listing_for", lambda legislature, session: listing)
    read = []
    months = {10: "OUTUBRO", 11: "NOVEMBRO"}

    def load(legislature, session, number):
        read.append(number)
        sitting = sitting_dates[int(number) - 1]
        if sitting is None:  # an issue without a plenary header, such as a Comissão Permanente sitting
            return DiarioIssue(legislature, session, number, {1: "REUNIÃO DA COMISSÃO PERMANENTE"}, "test", "")
        year, month, day = sitting.split("-")
        header = f"REUNIÃO PLENÁRIA DE {int(day)} DE {months[int(month)]} DE {year}"
        return DiarioIssue(legislature, session, number, {1: header}, "test", "")

    monkeypatch.setattr(diario, "load_issue", load)
    return read


def _sitting_dates(count):
    import datetime

    first = datetime.date(2026, 10, 1)
    return [(first + datetime.timedelta(days=index)).isoformat() for index in range(count)]


def test_unlinked_sitting_is_found_by_binary_search(monkeypatch):
    from parlamento_mcp import diario

    dates = _sitting_dates(60)
    read = _listing_of_sittings(monkeypatch, dates)
    found = diario.find_issues_for_sitting("XVII", 2, dates[40])
    assert [issue.number for issue in found] == ["041"]
    assert len(read) <= 8


def test_search_for_an_unpublished_sitting_reads_a_bounded_number_of_issues(monkeypatch):
    from parlamento_mcp import diario

    read = _listing_of_sittings(monkeypatch, _sitting_dates(60))
    assert diario.find_issues_for_sitting("XVII", 2, "2026-11-30") == []
    assert len(read) <= diario.MAX_ISSUES_SCANNED


@pytest.mark.parametrize("position", [0, 1, 29, 30, 58])
def test_sitting_after_issues_without_a_plenary_header_is_found(monkeypatch, position):
    from parlamento_mcp import diario

    dates = _sitting_dates(60)
    target = dates[position + 1]
    dates[position] = None  # like 1/115 before 1/116, or the solemn sitting 1/084 before 1/085
    if position > 0:
        dates[position - 1] = None
    _listing_of_sittings(monkeypatch, dates)
    found = diario.find_issues_for_sitting("XVII", 2, target)
    assert [issue.number for issue in found] == [f"{position + 2:03d}"]


def test_spent_search_budget_is_reported(monkeypatch):
    from parlamento_mcp import ar_site, diario

    dates = _sitting_dates(60)
    _listing_of_sittings(monkeypatch, dates)
    monkeypatch.setattr(diario, "MAX_ISSUES_SCANNED", 2)
    with pytest.raises(ar_site.NotPublished, match="gave up"):
        diario.find_issues_for_sitting("XVII", 2, dates[40])


# Wordings with which the chair opens oral statements in other sittings (Diário I série, XVII, 1.ª sessão).
OTHER_OPENINGS = {
    "113": "O Sr. Presidente: — Vamos então dar início às declarações de voto. A primeira é do Partido Socialista, que "
           "tinha pedido para\nfazer uma declaração de voto oral relativamente aos TVDE.",
    "083": "O Sr. Presidente: — Para fazer uma declaração de voto oral, dou a palavra ao Sr. Deputado Hugo Costa.",
    "041": "O Sr. Presidente: — Srs. Deputados, como só nos falta fazer a votação do parecer, creio que é melhor fazer, "
           "desde já, a declaração de voto oral, pelo que dou a palavra à Sr.ª Deputada Paula Santos.",
    "commas": "O Sr. Presidente: — Passamos agora, Sr.as e Srs. Deputados, às declarações de voto orais.",
    "024": "O Sr. Presidente: — Concluídas as votações regimentais, dou agora a palavra à Sr.ª Deputada Andreia "
           "Galvão, para proferir a sua declaração de voto. Tem 2 minutos para o efeito. Faça favor.",
    # Synthetic: only the floor being given marks the opening.
    "floor-only": "O Sr. Presidente: — Segue-se a declaração de voto oral do PS. Tem a palavra o Sr. Deputado Hugo Costa.",
    # Shortened from 1/086: the floor goes to a group.
    "086": "O Sr. Presidente: — Sendo assim, dou a palavra ao Livre para fazer a declaração de voto que anunciou.",
    # Synthetic: the floor is given with an aside between commas.
    "aside": "O Sr. Presidente: — Tem a palavra, para uma declaração de voto, o Sr. Deputado Hugo Costa.",
    # Synthetic, with an idiom that appears in 1/097, 1/101, 1/107, 2/006 and 2/007.
    "esse-efeito": "O Sr. Presidente: — Temos uma declaração de voto oral do PCP e, para esse efeito, tem a palavra a "
                   "Sr.ª Deputada Paula Santos.",
    # Synthetic: an offer to one named deputy still gives the floor.
    "named-offer": "O Sr. Presidente: — Sr. Deputado Hugo Costa, se quiser fazer agora a sua declaração de voto oral, "
                   "tem a palavra.",
}


@pytest.mark.parametrize("issue", sorted(OTHER_OPENINGS))
def test_other_chair_wordings_open_oral_statements(issue):
    text = (
        "Eram 15 horas.\nSubmetido à votação, foi aprovado.\n"
        f"{OTHER_OPENINGS[issue]}\n"
        "O Sr. Hugo Costa (PS): — Sr. Presidente, nós votamos contra porque a proposta não protege os trabalhadores.\n"
        "Não aceitamos esta solução.\n"
        "Eram 13 horas e 11 minutos.\n"
    )
    sections = vote_statement_sections(text)
    assert sections["oral_parts"] == 1
    assert "Não aceitamos esta solução." in sections["oral"]
    assert "Submetido" not in sections["oral"]


def test_chair_deferring_statements_does_not_open_them():
    text = (
        "Eram 15 horas.\n"
        "O Sr. Presidente: — Fica registado. No final, procederemos às declarações de voto orais.\n"
        "Submetido à votação, foi aprovado.\n"
    )
    assert vote_statement_sections(text)["oral"] is None


@pytest.mark.parametrize("chair_line", [
    # Real text from 1/077: the chair defers the statements to vote first.
    "O Sr. Presidente: — Antes de passarmos às declarações de voto orais, vamos só fazer a votação do parecer.",
    # A written statement is handed in, not delivered in the chamber.
    "O Sr. Presidente: — Tem a palavra o Sr. Deputado Hugo Soares sobre a declaração de voto escrita do PSD.",
    # Real text from 2/007: a general offer during the votes, with nobody named.
    "O Sr. Presidente: — Srs. Deputados, se quiserem apresentar declarações de voto, pedem a\npalavra e eu dou a "
    "palavra para esse efeito.",
])
def test_chair_lines_that_do_not_open_oral_statements(chair_line):
    text = f"Eram 15 horas.\n{chair_line}\nSubmetido à votação, foi aprovado.\n"
    assert vote_statement_sections(text)["oral"] is None


@pytest.mark.parametrize("chair_line", [
    # Real text from 1/105: the name comes first and the floor follows.
    "O Sr. Presidente: — Sr. Deputado Hugo Soares, para uma declaração de voto, tem a palavra.",
    "O Sr. Presidente: — Sr. Deputado Paulo Núncio, do CDS-PP, tem a palavra para uma declaração de voto.",
])
def test_chair_naming_the_speaker_first_opens_statements(chair_line):
    text = (
        "Eram 15 horas.\nSubmetido à votação, foi aprovado.\n"
        f"{chair_line}\n"
        "O Sr. Hugo Soares (PSD): — Sr. Presidente, votámos a favor porque o País precisa.\n"
        "Eram 13 horas e 11 minutos.\n"
    )
    assert "votámos a favor porque o País precisa" in vote_statement_sections(text)["oral"]


def test_session_missing_from_the_listing_is_reported_once_as_not_listed(monkeypatch):
    from contextlib import contextmanager

    from parlamento_mcp import ar_site, diario

    requests = []

    class Page:
        text = LISTING_HTML

        def raise_for_status(self):
            pass

    class Client:
        def get(self, url):
            requests.append(url)
            return Page()

    @contextmanager
    def http_client():
        yield Client()

    monkeypatch.setattr(ar_site, "http_client", http_client)
    monkeypatch.setattr(diario, "_listing_cache", {})
    for _ in range(2):
        with pytest.raises(diario.SessionNotListed):
            diario.listing_for("XVII", 3)
    assert len(requests) == 1


def test_only_a_missing_session_option_counts_as_not_listed():
    from parlamento_mcp import ar_site, diario

    with pytest.raises(diario.SessionNotListed):
        diario._choose(None, LISTING_HTML, "ddlSessaoLegislativa", "3.ª Sessão")
    # A missing legislature, or a page without the session dropdown (an error page, say), is a failure to read.
    for page, dropdown, label in [(LISTING_HTML, "ddlLegislatura", "XVIII Legislatura"),
                                  ("<html>Erro</html>", "ddlSessaoLegislativa", "3.ª Sessão")]:
        with pytest.raises(ar_site.NotPublished) as raised:
            diario._choose(None, page, dropdown, label)
        assert not isinstance(raised.value, diario.SessionNotListed)
