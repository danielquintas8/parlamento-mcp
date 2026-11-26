import multiprocessing
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from parlamento_mcp import ar_site, store

SAMPLE = Path(__file__).parent / "fixtures" / "initiatives_xvii_sample.json"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    destination = tmp_path / "initiatives" / "IniciativasXVII.json"
    destination.parent.mkdir(parents=True)
    shutil.copy(SAMPLE, destination)
    return tmp_path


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
