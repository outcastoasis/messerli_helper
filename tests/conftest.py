import pytest

from app.services.pc_activity_service import PcActivity, PcActivityService


@pytest.fixture(autouse=True)
def _no_real_event_log(monkeypatch, request):
    """Tests lesen nie das echte Windows-Ereignisprotokoll."""
    if request.node.get_closest_marker("real_system"):
        return
    if "test_pc_activity_service" in request.node.name:
        return
    monkeypatch.setattr(PcActivityService, "load", lambda self, day: PcActivity(day))
