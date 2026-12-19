import pytest


@pytest.fixture(autouse=True)
def _state_dir(tmp_path, monkeypatch):
    """Audit and alarm logs of a test go to a temporary folder, never into dashboard/state/."""
    monkeypatch.setenv("ITS_STATE_DIR", str(tmp_path / "state"))
