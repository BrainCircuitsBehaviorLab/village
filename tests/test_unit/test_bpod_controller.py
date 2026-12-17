"""BpodController at the end of a session."""

import importlib

from village.settings import settings


class Calls:
    """Records what BpodController does to the Bpod."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.skip_all_trials = False

    def kill(self) -> None:
        self.names.append("kill")

    def close(self) -> None:
        self.names.append("close")


def test_stop_ends_the_trial_and_keeps_the_connection(tmp_path, monkeypatch):
    # The task's close() runs after stop() and may still change the outputs:
    # TaskBase.disconnect_and_save closes the connection after close()
    monkeypatch.setattr(settings, "get", lambda key: str(tmp_path), raising=False)
    bpod_controller = importlib.import_module("village.controllers.bpod_controller")
    controller = bpod_controller.BpodController()
    calls = Calls()
    controller.softcode_to_bpod = calls  # type: ignore[assignment]
    controller.bpod_hardware = calls  # type: ignore[assignment]
    controller.connected = True

    controller.stop()

    assert calls.names == ["kill"]
    assert calls.skip_all_trials  # no more state machines
    assert controller.connected
