"""Helpers to test the Bpod protocol without hardware.

FakeArCOM replays the bytes a state machine would send and records what is
written. VARIANTS describes the state machines as the firmware reports them
(firmware v22 and v23, every machine type), and make_bpod builds a Bpod object
connected to one of them, without a serial port.
"""

import struct
from dataclasses import dataclass

from village.pybpodapi.bpod import bpod_com_protocol_modules as protocol
from village.pybpodapi.bpod.bpod_com_protocol_modules import BpodCOMProtocolModules
from village.pybpodapi.com.arcom import BpodReadTimeout
from village.pybpodapi.hardware.hardware import Hardware


class FakeSerial:
    def __init__(self, arcom: "FakeArCOM") -> None:
        self.arcom = arcom

    def reset_input_buffer(self) -> None:
        self.arcom.replies = bytearray()

    def reset_output_buffer(self) -> None:
        pass


class FakeArCOM:
    """Serves `replies` byte by byte and records every write."""

    def __init__(self, replies: bytes = b"") -> None:
        self.replies = bytearray(replies)
        self.written = bytearray()
        self.serial_object = FakeSerial(self)

    def feed(self, data: bytes) -> None:
        self.replies += data

    # writes
    def write_char(self, value: str) -> None:
        self.written += value.encode("latin-1")

    def write_array(self, array) -> None:
        self.written += bytes(array)

    # reads
    def bytes_available(self) -> int:
        return len(self.replies)

    def read_exact(self, size: int) -> bytes:
        if len(self.replies) < size:
            raise BpodReadTimeout(f"expected {size} bytes, got {len(self.replies)}")
        data = bytes(self.replies[:size])
        del self.replies[:size]
        return data

    def read_byte(self) -> bytes:
        return self.read_exact(1)

    def read_char(self) -> str:
        return self.read_exact(1).decode("latin-1")

    def read_uint8(self) -> int:
        return self.read_exact(1)[0]

    def read_uint16(self) -> int:
        return int.from_bytes(self.read_exact(2), "little")

    def read_uint32(self) -> int:
        return int.from_bytes(self.read_exact(4), "little")

    def read_bytes_array(self, array_len: int = 1) -> list[bytes]:
        return [bytes([b]) for b in self.read_exact(array_len)]

    def read_char_array(self, array_len: int = 1) -> list[str]:
        return list(self.read_exact(array_len).decode("latin-1"))

    def read_uint8_array(self, array_len: int = 1) -> list[int]:
        return list(self.read_exact(array_len))


@dataclass
class Variant:
    firmware: int
    machine_type: int
    inputs: str
    outputs: str
    max_serial_events: int
    max_states: int
    n_global_timers: int
    n_global_counters: int
    n_conditions: int
    serial_message_max_bytes: int


# InputHW / OutputHW, maxSerialEvents, MaxStates and feature profile of every
# state machine firmware (Bpod_Gen2 firmware v22 and v23, ETHERNET_COM 0)
VARIANTS = {
    "v22 Bpod 0.5": Variant(
        22, 1, "UUXBBWWWWPPPPPPPP", "UUXBBWWWWPPPPPPPPVVVVVVVV", 30, 128, 5, 5, 5, 3
    ),
    "v22 Bpod 0.7-1.0": Variant(
        22, 2, "UUUXBBWWPPPPPPPP", "UUUXBBWWWPPPPPPPPVVVVVVVV", 60, 256, 5, 5, 5, 3
    ),
    "v22 Bpod 2.0-2.5": Variant(
        22, 3, "UUUUUXBBPPPP", "UUUUUXBBPPPPVVVV", 90, 256, 16, 8, 16, 3
    ),
    "v23 Bpod 0.5": Variant(
        23, 1, "UUXBBWWWWPPPPPPPP", "UUXBBWWWWPPPPPPPPVVVVVVVV", 30, 128, 5, 5, 5, 3
    ),
    "v23 Bpod 0.7-1.0": Variant(
        23, 2, "UUUXBBWWPPPPPPPP", "UUUXBBWWWPPPPPPPPVVVVVVVV", 60, 256, 5, 5, 5, 3
    ),
    "v23 Bpod 2.0-2.5": Variant(
        23, 3, "UUUUUXZBBPPPP", "UUUUUXZBBPPPPVVVV", 105, 256, 16, 8, 16, 5
    ),
    "v23 Bpod 2+": Variant(
        23, 4, "UUUXZFFFFBBPPPPP", "UUUXZFFFFBBPPPPPVVVVV", 75, 256, 16, 8, 16, 5
    ),
    # BControl feature profile: 20 global timers, so 32-bit timer bit fields
    "v23 Bpod 2.0-2.5 BControl": Variant(
        23, 3, "UUUUUXZBBPPPP", "UUUUUXZBBPPPPVVVV", 105, 256, 20, 2, 20, 5
    ),
}


def module_reply(
    name: str,
    requested_events: int | None = None,
    event_names: list[str] | None = None,
    hardware_version: int | None = None,
) -> bytes:
    """Reply of a connected module to 'M', as relayed by the state machine."""
    reply = bytes([1]) + struct.pack("<I", 1) + bytes([len(name)]) + name.encode()
    if requested_events is not None:
        reply += bytes([1, ord("#"), requested_events])
    if event_names:
        reply += bytes([1, ord("E"), len(event_names)])
        for event_name in event_names:
            reply += bytes([len(event_name)]) + event_name.encode()
    if hardware_version is not None:
        reply += bytes([1, ord("V"), hardware_version, 1, ord("v"), 0])
    return reply + bytes([0])


def make_bpod(variant: Variant, module_replies: dict[int, bytes] | None = None):
    """
    A Bpod object connected to a fake state machine of this variant: hardware
    description, module information and '%' already exchanged.
    Returns (bpod, arcom).
    """
    module_replies = module_replies or {}
    n_modules = variant.inputs.count("U")
    replies = b"".join(module_replies.get(i, bytes([0])) for i in range(n_modules))
    arcom = FakeArCOM(replies + bytes([1]))  # module info, then 1 to '%'

    hardware = Hardware()
    hardware.firmware_version = variant.firmware
    hardware.machine_type = variant.machine_type
    hardware.inputs = list(variant.inputs)
    hardware.outputs = list(variant.outputs)
    hardware.max_states = variant.max_states
    hardware.cycle_period = 100
    hardware.max_serial_events = variant.max_serial_events
    hardware.serial_message_max_bytes = variant.serial_message_max_bytes
    hardware.n_global_timers = variant.n_global_timers
    hardware.n_global_counters = variant.n_global_counters
    hardware.n_conditions = variant.n_conditions
    hardware.live_timestamps = 1
    hardware.inputs_enabled = [0] * len(variant.inputs)

    # what __init__ sets, without opening a serial port
    bpod = BpodCOMProtocolModules.__new__(BpodCOMProtocolModules)
    bpod._arcom = arcom  # type: ignore[assignment]
    bpod._hardware = hardware
    bpod.bpod_com_ready = True
    bpod._skip_all_trials = False
    bpod._new_sma_sent = False
    bpod._current_trial = None
    bpod._trial_count = 0
    bpod.msg_id_list = [False] * 256
    bpod.bnc_ports = ["OFF", "OFF"]
    bpod.behavior_ports = ["ON"] + ["OFF"] * 7
    bpod.sync_channel = 255
    bpod.sync_mode = 1
    bpod.bpod_start_timestamp = None
    bpod.raspberry_trial_start = 0.0
    bpod.com_error = False
    bpod.socketin = None
    sleep = protocol.time.sleep
    protocol.time.sleep = lambda s: None
    try:
        bpod.bpod_modules = bpod._bpodcom_get_modules_info(hardware)
    finally:
        protocol.time.sleep = sleep
    hardware.setup(bpod.bpod_modules)
    return bpod, arcom
