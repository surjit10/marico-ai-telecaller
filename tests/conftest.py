import pytest

from app import config, oms_mock
from app.data_store import DataStore


@pytest.fixture(autouse=True)
def isolated_outputs(tmp_path, monkeypatch):
    """Every test writes orders/tasks/logs into its own temp folder."""
    for name in ("ORDERS_DIR", "TASKS_DIR", "CALL_LOGS_DIR", "BRIEFS_DIR", "MESSAGES_DIR"):
        d = tmp_path / name.lower()
        d.mkdir()
        monkeypatch.setattr(config, name, d)
    monkeypatch.setattr(oms_mock, "_LEDGER", tmp_path / "orders_dir" / "oms_ledger.json")
    monkeypatch.setattr(config, "HINDI_SCRIPT", "roman")   # tests must not depend on the local .env
    # the read-back gate tests use small orders; the "anything else?" basket check has its own tests
    monkeypatch.setattr(config, "BASKET_CHECK_SHARE", 0.0)
    yield


@pytest.fixture
def store():
    return DataStore()          # fresh store per test: no reservations / runtime DNC leak between tests


@pytest.fixture(autouse=True)
def _no_model_cooldown():
    """Rate-limit rest periods are process-wide; each test starts without any."""
    from app.agent import COOLDOWN
    COOLDOWN.clear()
    yield
    COOLDOWN.clear()
