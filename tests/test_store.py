import json
import multiprocessing
import sqlite3
import time

import pytest

from parlamento_mcp import ar_site, store


def _counts(db_path):
    with sqlite3.connect(db_path) as connection:
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("initiatives", "votes", "speeches")
        }


def test_build_indexes_initiatives_votes_and_speeches(cache):
    counts = _counts(store.ensure_database("XVII"))
    assert counts["initiatives"] == 3
    assert counts["votes"] > 0 and counts["speeches"] > 0


def _hold_lock(lock_path, marker_path):
    from pathlib import Path
    import time

    from parlamento_mcp import ar_site as process_site

    marker = Path(marker_path)
    with process_site.cross_process_lock(Path(lock_path)):
        marker.write_text("holding")
        time.sleep(1.0)
        marker.write_text("released")


def test_cross_process_lock_makes_a_second_process_wait(tmp_path):
    lock_path, marker = tmp_path / "XVII.lock", tmp_path / "marker"
    holder = multiprocessing.get_context("spawn").Process(target=_hold_lock, args=(str(lock_path), str(marker)))
    holder.start()
    deadline = time.time() + 30
    while not marker.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert marker.read_text() == "holding"
    with ar_site.cross_process_lock(lock_path):
        seen_inside_lock = marker.read_text()
    holder.join(timeout=30)
    assert seen_inside_lock == "released"


def test_temporary_files_are_unique_per_writer(tmp_path):
    destination = tmp_path / "IniciativasXVII.sqlite"
    first, second = ar_site.unique_temporary(destination), ar_site.unique_temporary(destination)
    assert first != second and first.parent == destination.parent


def test_atomic_write_leaves_no_temporary_file(tmp_path):
    destination = tmp_path / "issue.json"
    ar_site.atomic_write_text(destination, "{}")
    assert [path.name for path in tmp_path.iterdir()] == ["issue.json"]


def test_index_is_rebuilt_when_the_json_on_disk_changes(cache):
    store.ensure_database("XVII")
    json_path = store.dataset_path("XVII")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    json_path.write_text(json.dumps(data[:1], ensure_ascii=False), encoding="utf-8")
    assert _counts(store.ensure_database("XVII"))["initiatives"] == 1


def test_html_error_page_is_rejected_as_a_dataset(tmp_path):
    page = tmp_path / "download.partial"
    page.write_text("<!DOCTYPE html><html><body>Erro</body></html>")
    with pytest.raises(ar_site.NotPublished):
        store.check_json_array(page)
    good = tmp_path / "good.partial"
    good.write_bytes(b'\xef\xbb\xbf[{"IniId": "1"}]\n')
    store.check_json_array(good)


def test_requested_refresh_reports_a_failed_download(cache, monkeypatch):
    store.ensure_database("XVII")

    def failing_download(legislature):
        raise ar_site.NotPublished("site down")

    monkeypatch.setattr(store, "download_dataset", failing_download)
    with pytest.raises(ar_site.NotPublished):
        store.ensure_database("XVII", force_refresh=True)


def test_failed_scheduled_refresh_waits_before_trying_again(cache, monkeypatch):
    store.ensure_database("XVII")
    attempts = []

    def failing_download(legislature):
        attempts.append(legislature)
        raise ar_site.NotPublished("site down")

    monkeypatch.setattr(store, "download_dataset", failing_download)
    monkeypatch.setattr(store, "DATASET_MAX_AGE_SECONDS", 0)
    store.ensure_database("XVII")
    store.ensure_database("XVII")
    assert attempts == ["XVII"]


def test_repeated_speech_records_are_stored_once(tmp_path):
    speaker = {
        "deputadosOradores": [{"GP": "CH", "idCadastro": "6535", "nome": "André Ventura"}],
        "linkVideo": [{"link": "https://av.parlamento.pt/videos/Plenary/17/1/9/5"}],
        "publicacao": [{"URLDiario": "https://debates.parlamento.pt/catalogo/r3/dar/01/17/01/009/2025-07-05/6?pgs=6-8&org=PLC", "pubTipo": "DAR I série"}],
    }
    initiative = {
        "IniId": "1", "IniLeg": "XVII", "IniTitulo": "Teste",
        "IniEventos": [{"Fase": "Discussão generalidade", "DataFase": "2025-07-04",
                        "Intervencoesdebates": [{"dataReuniaoPlenaria": "2025-07-04", "oradores": [speaker, speaker]}]}],
    }
    json_path = tmp_path / "IniciativasXVII.json"
    json_path.write_text(json.dumps([initiative]), encoding="utf-8")
    db_path = tmp_path / "IniciativasXVII.sqlite"
    store.build_database("XVII", json_path, db_path)
    assert _counts(db_path)["speeches"] == 1


def test_a_sitting_maps_to_the_first_issue_published_after_it(tmp_path):
    def speech(issue_number, issue_date, page):
        return {
            "deputadosOradores": [{"GP": "PS", "idCadastro": str(page), "nome": f"Deputado {page}"}],
            "publicacao": [{"pubTipo": "DAR I série",
                            "URLDiario": f"https://debates.parlamento.pt/catalogo/r3/dar/01/17/01/{issue_number}/{issue_date}/{page}?pgs={page}&org=PLC"}],
        }

    # Real counts for the sitting of 2025-12-05: most of its speeches cite a later issue.
    speakers = ([speech("038", "2025-12-06", page) for page in range(4, 7)]
                + [speech("040", "2025-12-12", page) for page in range(20, 26)]
                + [speech("050", "2026-01-24", 40)])
    initiative = {"IniId": "1", "IniLeg": "XVII", "IniTitulo": "Teste", "IniEventos": [
        {"Fase": "Discussão generalidade", "DataFase": "2025-12-05",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2025-12-05", "oradores": speakers}]}]}
    json_path = tmp_path / "IniciativasXVII.json"
    json_path.write_text(json.dumps([initiative]), encoding="utf-8")
    db_path = tmp_path / "IniciativasXVII.sqlite"
    store.build_database("XVII", json_path, db_path)
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute("SELECT sitting_date, session, number, issue_date FROM sitting_issues").fetchall()
    assert rows == [("2025-12-05", 1, "038", "2025-12-06")]


def test_speaker_named_only_by_group_is_kept(tmp_path):
    # Like initiative 315180 at the sitting of 2025-07-04: the record names the group and the page, not the deputy.
    speaker = {
        "deputadosOradores": [{"GP": "PS", "idCadastro": None, "nome": None}],
        "publicacao": [{"URLDiario": "https://debates.parlamento.pt/catalogo/r3/dar/01/17/01/009/2025-07-05/101?pgs=101&org=PLC", "pubTipo": "DAR I série"}],
    }
    initiative = {"IniId": "1", "IniLeg": "XVII", "IniTitulo": "Teste", "IniEventos": [
        {"Fase": "Discussão generalidade", "DataFase": "2025-07-04",
         "Intervencoesdebates": [{"dataReuniaoPlenaria": "2025-07-04", "oradores": [speaker]}]}]}
    json_path = tmp_path / "IniciativasXVII.json"
    json_path.write_text(json.dumps([initiative]), encoding="utf-8")
    db_path = tmp_path / "IniciativasXVII.sqlite"
    store.build_database("XVII", json_path, db_path)
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute("SELECT speaker, party, first_page FROM speeches").fetchall()
    assert rows == [(None, "PS", 101)]
