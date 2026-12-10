import shutil
from pathlib import Path

import pytest

SAMPLE = Path(__file__).parent / "fixtures" / "initiatives_xvii_sample.json"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """A cache holding three real XVII initiatives (Proposta de Lei 1, 72 and 110), marked fresh so nothing downloads."""
    monkeypatch.setenv("PARLAMENTO_MCP_CACHE", str(tmp_path))
    destination = tmp_path / "initiatives" / "IniciativasXVII.json"
    destination.parent.mkdir(parents=True)
    shutil.copy(SAMPLE, destination)
    return tmp_path
