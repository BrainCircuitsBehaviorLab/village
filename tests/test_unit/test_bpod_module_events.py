from types import SimpleNamespace

import pytest

from village.pybpodapi.bpod import bpod_com_protocol_modules as protocol
from village.pybpodapi.bpod.bpod_com_protocol_modules import BpodCOMProtocolModules


class FakeArCOM:
    """Answers 'not connected' for every module, then 1 to the '%' message."""

    def __init__(self, n_modules: int) -> None:
        self.replies = [0] * n_modules + [1]
        self.written: list[list[int]] = []

    def write_char(self, char: str) -> None:
        pass

    def bytes_available(self) -> int:
        return len(self.replies)

    def read_uint8(self) -> int:
        return self.replies.pop(0)

    def write_array(self, message) -> None:
        self.written.append([int(b) for b in message])


def event_assignment(inputs: list[str], max_serial_events: int) -> list[int]:
    """Returns the '%' message sent for a state machine with these inputs."""
    n_modules = inputs.count("U")
    arcom = FakeArCOM(n_modules)
    bpod = BpodCOMProtocolModules.__new__(BpodCOMProtocolModules)
    bpod._arcom = arcom  # type: ignore[assignment]
    hardware = SimpleNamespace(inputs=inputs, max_serial_events=max_serial_events)
    bpod._bpodcom_get_modules_info(hardware)
    return arcom.written[-1]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(protocol.time, "sleep", lambda s: None)


def test_one_value_per_serial_channel_firmware_22():
    # Bpod 2.0 on firmware v22: 5 modules and the USB channel
    message = event_assignment(["U"] * 5 + ["X", "B", "B", "P"], 90)
    assert message == [ord("%"), 15, 15, 15, 15, 15, 15]


def test_one_value_per_serial_channel_firmware_23():
    # Bpod 2.0 on firmware v23: 5 modules, USB and the second USB channel 'Z',
    # 7 values in all (the firmware waits for the 7th one otherwise). As in
    # the Bpod software, each module gets 105 // 7 = 15 events (the same as on
    # firmware v22); USB gets the other 30 (its soft codes) and 'Z' none.
    message = event_assignment(["U"] * 5 + ["X", "Z", "B", "B", "P"], 105)
    assert message == [ord("%"), 15, 15, 15, 15, 15, 30, 0]
    assert sum(message[1:]) == 105
