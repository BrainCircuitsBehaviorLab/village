"""The Bpod protocol of VILLAGE checked against the state machine firmware
v22 and v23, for every machine type (Bpod 0.5, 0.7-1.0, 2.0-2.5 and 2+)."""

import struct
import time

import pytest
from serial.serialutil import PortNotOpenError

from tests.test_unit.bpod_fakes import VARIANTS, FakeArCOM, make_bpod, module_reply
from tests.test_unit.bpod_firmware import event_codes, load_state_matrix
from village.classes.enums import Active
from village.controllers import trial_recorder
from village.controllers.trial_recorder import TrialRecorder
from village.pybpodapi.bpod import bpod_base
from village.pybpodapi.com.arcom import ArCOM, BpodReadTimeout
from village.pybpodapi.state_machine.state_machine_base import SMAError
from village.pybpodapi.state_machine.state_machine_runner import (
    StateMachineRunner as StateMachine,
)

ALL_VARIANTS = list(VARIANTS)


def sent_assignment(arcom: FakeArCOM) -> list[int]:
    """Values of the '%' message written while connecting."""
    written = bytes(arcom.written)
    return list(written[written.index(b"%") + 1 :])


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


# ── event and channel numbering ──────────────────────────────────────────────


@pytest.mark.parametrize("name", ALL_VARIANTS)
def test_event_names_have_the_codes_of_the_firmware(name):
    variant = VARIANTS[name]
    bpod, arcom = make_bpod(variant)
    channels = bpod.hardware.channels

    codes = event_codes(variant, sent_assignment(arcom))
    for event_name, code in codes.items():
        assert channels.event_names[code] == event_name
    assert channels.events_positions.Tup == codes["Tup"]
    assert channels.events_positions.globalTimerStart == codes["GlobalTimer1Start"]
    assert len(channels.event_names) == codes["Tup"] + 1


@pytest.mark.parametrize("name", ALL_VARIANTS)
def test_channel_names_have_the_codes_of_the_firmware(name):
    variant = VARIANTS[name]
    bpod, _ = make_bpod(variant)
    channels = bpod.hardware.channels

    def expected(hw: str, kind: str) -> list[str]:
        names = {
            "inputs": {
                "U": "Serial",
                "F": "Flex",
                "B": "BNC",
                "W": "Wire",
                "P": "Port",
            },
            "outputs": {
                "U": "Serial",
                "F": "Flex",
                "B": "BNC",
                "W": "Wire",
                "P": "PWM",
                "V": "Valve",
            },
        }[kind]
        counts: dict[str, int] = {}
        result = []
        for channel in hw:
            if channel == "X":
                result.append("USB1" if kind == "inputs" else "SoftCode")
            elif channel == "Z":
                result.append("USB2" if kind == "inputs" else "SoftCodeB")
            else:
                counts[channel] = counts.get(channel, 0) + 1
                result.append(f"{names[channel]}{counts[channel]}")
        return result

    n_inputs = len(variant.inputs)
    assert channels.input_channel_names[:n_inputs] == expected(variant.inputs, "inputs")
    # global timers follow the inputs (condition channel nInputs + timer)
    assert channels.input_channel_names[n_inputs] == "GlobalTimer1"
    assert channels.output_channel_names == expected(variant.outputs, "outputs") + [
        "GlobalTimerTrig",
        "GlobalTimerCancel",
        "GlobalCounterReset",
    ]


@pytest.mark.parametrize("name", ALL_VARIANTS)
def test_event_assignment_has_one_value_per_serial_channel(name):
    variant = VARIANTS[name]
    _, arcom = make_bpod(variant)
    assignment = sent_assignment(arcom)

    serial_channels = [c for c in variant.inputs if c in "UXZ"]
    assert len(assignment) == len(serial_channels)
    assert sum(assignment) == variant.max_serial_events
    share = variant.max_serial_events // len(serial_channels)
    for channel, n_events in zip(serial_channels, assignment, strict=True):
        if channel == "U":
            assert n_events == share
        elif channel == "Z":
            assert n_events == 0  # bytes on the second USB port are ignored


def test_module_requesting_more_events_takes_them_from_the_last_modules():
    variant = VARIANTS["v23 Bpod 2.0-2.5"]
    replies = {
        0: module_reply("Rotary", requested_events=50, event_names=["Left", "Right"]),
        1: module_reply("Analog", requested_events=10),
        2: module_reply("Ports"),
        4: module_reply("ValveModule", hardware_version=1),
    }
    bpod, arcom = make_bpod(variant, replies)
    channels = bpod.hardware.channels

    # 15 events each; Rotary1 needs 35 more: 15 from module 5 (a valve
    # module), 15 from module 4 (not connected), none from module 3 (asked
    # for none) and 5 from module 2 (asked for 10); USB gets the other 30
    assignment = sent_assignment(arcom)
    assert assignment == [50, 10, 15, 0, 0, 30, 0]
    assert [m.n_serial_events for m in bpod.bpod_modules] == [50, 10, 15, 0, 0]

    codes = event_codes(variant, assignment)
    assert channels.event_names[codes["Serial1_1"]] == "Rotary1_Left"
    assert channels.event_names[codes["Serial1_2"]] == "Rotary1_Right"
    assert channels.event_names[codes["Serial1_50"]] == "Rotary1_50"
    assert channels.event_names[codes["Serial2_10"]] == "Analog1_10"
    assert channels.event_names[codes["Serial3_15"]] == "Ports1_15"
    assert channels.event_names[codes["SoftCode30"]] == "SoftCode30"
    assert channels.event_names[codes["BNC1High"]] == "BNC1High"
    assert channels.input_channel_names[:7] == [
        "Rotary1",
        "Analog1",
        "Ports1",
        "Serial4",
        "ValveModule1",
        "USB1",
        "USB2",
    ]


def test_modules_requesting_too_many_events():
    with pytest.raises(bpod_base.BpodErrorException, match="too many events"):
        make_bpod(
            VARIANTS["v23 Bpod 2.0-2.5"], {0: module_reply("Big", requested_events=106)}
        )


def test_incomplete_module_information(no_sleep):
    bpod, _ = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    # module 1 connected, then the state machine stops sending
    bpod._arcom = FakeArCOM(bytes([1, 1, 0]))

    with pytest.raises(bpod_base.BpodErrorException, match="enough data"):
        bpod._bpodcom_get_modules_info(bpod.hardware)


# ── state machine description ────────────────────────────────────────────────


def build_state_machine(bpod) -> StateMachine:
    """A state machine using every part of the description."""
    sma = StateMachine(bpod)
    sma.set_global_timer(
        timer_id=1, timer_duration=0.57, channel="PWM1", on_message=255
    )
    sma.set_global_timer(
        timer_id=3,
        timer_duration=2,
        on_set_delay=0.25,
        channel="BNC1",
        loop_mode=1,
        loop_intervals=0.1,
        send_events=0,
        oneset_triggers="010",
    )
    sma.set_global_counter(counter_number=2, target_event="Port1In", threshold=5)
    sma.set_condition(condition_number=1, condition_channel="Port2", channel_value=1)
    sma.add_state(
        state_name="start",
        state_timer=0.3,
        state_change_conditions={"Tup": "wait"},
        output_actions=[
            "GlobalTimer1Trig",
            "GlobalTimer3Trig",
            ("PWM2", 128),
            "Valve1",
            "BNC1High",
            ("Serial1", 3),
            "SoftCode4",
        ],
    )
    sma.add_state(
        state_name="wait",
        state_timer=0,
        state_change_conditions={
            "Port1In": "reward",
            "GlobalTimer1End": "exit",
            "GlobalTimer3Start": "reward",
            "GlobalCounter2End": "reward",
            "Condition1": "reward",
        },
        output_actions=["GlobalCounter2Reset", "GlobalTimer3Cancel"],
    )
    sma.add_state(
        state_name="reward",
        state_timer=0.57,
        state_change_conditions={"Tup": "exit", "Port2Out": "wait"},
        output_actions=[("Valve", 2)],
    )
    return sma


@pytest.mark.parametrize("name", ALL_VARIANTS)
def test_state_machine_is_read_by_the_firmware(name):
    variant = VARIANTS[name]
    bpod, arcom = make_bpod(variant)
    sma = build_state_machine(bpod)
    arcom.written = bytearray()

    bpod.send_state_machine(sma)

    sent = bytes(arcom.written)
    assert sent[:3] == b"C\x00\x00"
    n_bytes = struct.unpack("<H", sent[3:5])[0]
    body = sent[5:]
    assert n_bytes == len(body)

    fw = load_state_matrix(
        body, variant.firmware, variant.machine_type, variant.n_global_timers
    )

    event = bpod.hardware.channels.event_names.index
    output = bpod.hardware.channels.output_channel_names.index
    inputs = bpod.hardware.channels.input_channel_names.index
    exit_state = 3

    assert (fw["n_states"], fw["n_timers"], fw["n_counters"], fw["n_conditions"]) == (
        3,
        3,
        2,
        1,
    )
    assert fw["state_timer_matrix"] == [1, 1, exit_state]
    assert fw["input_matrix"] == [{}, {event("Port1In"): 2}, {event("Port2Out"): 1}]
    assert fw["output_matrix"] == [
        {
            output("PWM2"): 128,
            output("Valve1"): 1,
            output("BNC1"): 3,
            output("Serial1"): 3,
            output("SoftCode"): 4,
        },
        {},
        {output("Valve2"): 1},
    ]
    assert fw["global_timer_start_matrix"] == [{}, {2: 2}, {}]
    assert fw["global_timer_end_matrix"] == [{}, {0: exit_state}, {}]
    assert fw["global_counter_matrix"] == [{}, {1: 2}, {}]
    assert fw["condition_matrix"] == [{}, {0: 2}, {}]
    assert fw["timer_channels"] == [output("PWM1"), 255, output("BNC1")]
    assert fw["timer_on_messages"] == [255, 255, 1]
    assert fw["timer_off_messages"] == [255, 255, 255]
    assert fw["timer_loop"] == [0, 0, 1]
    assert fw["timer_send_events"] == [1, 1, 0]
    assert fw["counter_events"] == [254, event("Port1In")]
    assert fw["condition_channels"] == [inputs("Port2")]
    assert fw["condition_values"] == [1]
    # counter 2 is reset on entering state 1 ("wait")
    assert fw["counter_resets"] == [0, 2, 0]
    # timers 1 and 3 triggered in "start", timer 3 cancelled in "wait"
    assert fw["timer_trig"] == [0b101, 0, 0]
    assert fw["timer_cancel"] == [0, 0b100, 0]
    assert fw["timer_onset_triggers"] == [0, 0, 0b10]
    # cycles of 100 us, rounded (0.57 s used to be sent as 5699)
    assert fw["state_timers"] == [3000, 0, 5700]
    assert fw["timer_durations"] == [5700, 0, 20000]
    assert fw["timer_onset_delays"] == [0, 0, 2500]
    assert fw["timer_loop_intervals"] == [0, 0, 1000]
    assert fw["counter_thresholds"] == [0, 5]
    if variant.machine_type == 4:
        assert fw["analog_thresh_enable"] == {}
        assert fw["analog_thresh_disable"] == {}


@pytest.mark.parametrize("name", ALL_VARIANTS)
def test_one_state_machine_is_read_by_the_firmware(name):
    variant = VARIANTS[name]
    bpod, arcom = make_bpod(variant)
    sma = StateMachine(bpod)
    sma.add_state("only", 1, {"Tup": "exit"}, [])
    arcom.written = bytearray()

    bpod.send_state_machine(sma)

    fw = load_state_matrix(
        bytes(arcom.written)[5:],
        variant.firmware,
        variant.machine_type,
        variant.n_global_timers,
    )
    assert fw["state_timer_matrix"] == [1]
    assert fw["state_timers"] == [10000]


def test_bpod_0_5_accepts_at_most_128_states():
    bpod, _ = make_bpod(VARIANTS["v23 Bpod 0.5"])
    sma = StateMachine(bpod)
    for i in range(128):
        sma.add_state(f"s{i}", 0, {"Tup": "exit"}, [])
    with pytest.raises(SMAError):
        sma.add_state("s128", 0, {"Tup": "exit"}, [])


@pytest.mark.parametrize("name", ["v22 Bpod 2.0-2.5", "v23 Bpod 2.0-2.5"])
def test_global_timer_zero_is_no_timer(name):
    # As in earlier versions of VILLAGE: tasks may use 0 to mean "no timer"
    variant = VARIANTS[name]
    bpod, arcom = make_bpod(variant)
    sma = StateMachine(bpod)
    sma.set_global_timer(timer_id=1, timer_duration=1)
    sma.add_state(
        "a",
        0,
        {"Tup": "b"},
        ["GlobalTimer1Trig", "GlobalTimer0Trig", ("GlobalTimerCancel", 0)],
    )
    sma.add_state("b", 0, {"Tup": "exit"}, [("GlobalTimerTrig", 0)])
    arcom.written = bytearray()

    bpod.send_state_machine(sma)

    fw = load_state_matrix(
        bytes(arcom.written)[5:],
        variant.firmware,
        variant.machine_type,
        variant.n_global_timers,
    )
    assert fw["timer_trig"] == [0b1, 0]
    assert fw["timer_cancel"] == [0, 0]


# ── trial ────────────────────────────────────────────────────────────────────


RASPBERRY_TRIAL_START = 1000.0


@pytest.fixture
def recorder(tmp_path, monkeypatch):
    monkeypatch.setattr(
        trial_recorder.settings, "get", lambda key: str(tmp_path), raising=False
    )
    monkeypatch.setattr(
        bpod_base.time_utils, "now_timestamp", lambda: RASPBERRY_TRIAL_START
    )
    rec = TrialRecorder()
    yield rec
    rec.close()


def prepare_trial(bpod, recorder) -> None:
    bpod.recorder = recorder


def events_message(events: list[int], cycles: int) -> bytes:
    return bytes([1, len(events)] + events) + struct.pack("<I", cycles)


def trial_end_message(cycles: int) -> bytes:
    return bytes([1, 1, 255]) + struct.pack("<IIQ", cycles, cycles, cycles * 100)


def trial_start_message() -> bytes:
    return struct.pack("<Q", 5_000_000)


@pytest.mark.parametrize("name", ALL_VARIANTS)
def test_states_follow_the_firmware(name, recorder, no_sleep):
    bpod, arcom = make_bpod(VARIANTS[name])
    prepare_trial(bpod, recorder)
    sma = StateMachine(bpod)
    sma.set_condition(condition_number=1, condition_channel="Port2", channel_value=1)
    sma.set_global_counter(counter_number=1, target_event="Port1In", threshold=2)
    sma.add_state("a", 0.1, {"Tup": "b"}, [])
    sma.add_state(
        "b",
        0,
        {"Port1In": "b", "Condition1": "c", "GlobalCounter1End": "d"},
        [],
    )
    sma.add_state("c", 1, {"Port1Out": "b", "Tup": "exit"}, [])
    sma.add_state("d", 0.1, {"Tup": "exit"}, [])
    bpod.send_state_machine(sma)

    code = bpod.hardware.channels.event_names.index
    arcom.feed(
        bytes([1])  # state machine received
        + trial_start_message()
        + events_message([code("Tup")], 1000)
        # the explicit transition to the same state is no transition: the
        # firmware takes the next event of the message (Condition1)
        + events_message([code("Port1In"), code("Condition1")], 2000)
        + events_message([code("Port1Out")], 3000)
        + events_message([code("GlobalCounter1End")], 4000)
        + events_message([code("Tup")], 5000)
        + trial_end_message(5000)
    )

    bpod.run_state_machine(sma)

    assert bpod._current_trial.states == [0, 1, 2, 1, 3]
    assert len(arcom.replies) == 0
    data = recorder.get_trial_data("2026-12-10 10:00:00", 1, "mouse", "Task", "v1")
    start = RASPBERRY_TRIAL_START
    assert data["STATE_a_START"] == pytest.approx([start])
    assert data["STATE_b_START"] == pytest.approx([start + 0.1, start + 0.3])
    assert data["STATE_c_START"] == pytest.approx([start + 0.2])
    assert data["STATE_d_START"] == pytest.approx([start + 0.4])
    assert data["STATE_d_END"] == pytest.approx([start + 0.5])


def test_trial_start_is_read_on_every_trial(recorder, no_sleep):
    bpod, arcom = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    prepare_trial(bpod, recorder)
    sma = StateMachine(bpod)
    sma.add_state("only", 0.1, {"Tup": "exit"}, [])
    tup = bpod.hardware.channels.events_positions.Tup

    bpod.send_state_machine(sma)
    arcom.feed(
        bytes([1])
        + trial_start_message()
        + events_message([tup], 1000)
        + trial_end_message(1000)
    )
    bpod.run_state_machine(sma)

    # same state machine again: no status byte, but a trial start timestamp
    arcom.feed(
        trial_start_message() + events_message([tup], 1000) + trial_end_message(1000)
    )
    bpod.run_state_machine(sma)

    assert len(arcom.replies) == 0
    assert bpod.com_error is False


def test_back_returns_to_the_previous_state(recorder, no_sleep):
    bpod, arcom = make_bpod(VARIANTS["v22 Bpod 2.0-2.5"])
    prepare_trial(bpod, recorder)
    sma = StateMachine(bpod)
    sma.add_state("a", 0, {"Port1In": "b", "Port2In": "back"}, [])
    sma.add_state("b", 0, {"Port1In": "back", "Port2In": "exit"}, [])
    bpod.send_state_machine(sma)
    code = bpod.hardware.channels.event_names.index
    arcom.feed(
        bytes([1])
        + trial_start_message()
        + events_message([code("Port2In")], 100)  # back from the first state: 0
        + events_message([code("Port1In")], 200)  # a -> b
        + events_message([code("Port1In")], 300)  # back: b -> a
        + events_message([code("Port1In")], 400)  # a -> b
        + events_message([code("Port2In")], 500)  # exit
        + trial_end_message(500)
    )

    bpod.run_state_machine(sma)

    assert bpod._current_trial.states == [0, 0, 1, 0, 1]


class KillSocket:
    """The net socket of the trial, with what BpodController.stop sends."""

    def __init__(self) -> None:
        self.lines = [b"kill", b"s"]

    def readline(self):
        return self.lines.pop(0) if self.lines else None


def test_kill_ends_the_trial_and_keeps_the_connection(recorder, no_sleep):
    # When the session ends, the trial is stopped and the task thread ends,
    # but the task's close() can still use the Bpod
    class Arcom(FakeArCOM):
        def write_char(self, value):
            super().write_char(value)
            if value == "X":  # the firmware ends the trial and sends its end
                self.feed(trial_end_message(10))

    bpod, _ = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    arcom = Arcom()
    bpod._arcom = arcom
    prepare_trial(bpod, recorder)
    sma = StateMachine(bpod)
    sma.add_state("wait", 0, {"Port1In": "exit"}, [])
    bpod.send_state_machine(sma)
    arcom.written = bytearray()
    arcom.feed(bytes([1]) + trial_start_message())
    bpod.socketin = KillSocket()

    with pytest.raises(SystemExit):
        bpod.run_state_machine(sma)

    assert bytes(arcom.written) == b"RX"  # run, stopped and not disconnected
    assert bpod.bpod_com_ready
    assert len(arcom.replies) == 0  # the end of the stopped trial, discarded

    bnc2 = bpod.hardware.channels.output_channel_names.index("BNC2")
    bpod.manual_override(bpod_base.ChannelType.OUTPUT, "BNC", 2, 0)
    assert bytes(arcom.written[2:]) == bytes([ord("O"), bnc2, 0])


def test_no_state_machine_runs_after_stop(recorder, no_sleep):
    # BpodController.stop between trials: the kill is not read by any trial,
    # and a state machine run afterwards (in the task's close()) would take
    # it and end the thread it runs in
    bpod, arcom = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    prepare_trial(bpod, recorder)
    bpod.socketin = KillSocket()
    bpod.skip_all_trials = True
    sma = StateMachine(bpod)
    sma.add_state("wait", 0, {"Port1In": "exit"}, [])
    arcom.written = bytearray()

    bpod.send_state_machine(sma)
    assert bpod.run_state_machine(sma) is False

    assert len(arcom.written) == 0
    assert bpod.socketin.lines == [b"kill", b"s"]


# ── connection and commands ──────────────────────────────────────────────────


def test_handshake_discards_what_the_bpod_sent_before(no_sleep):
    class Arcom(FakeArCOM):
        def write_char(self, value):
            super().write_char(value)
            if value == "6":
                self.feed(b"5")

    bpod, _ = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    # discovery bytes and the data of a trial left running
    arcom = Arcom(bytes([222, 222]) + trial_end_message(10))
    bpod._arcom = arcom

    assert bpod._bpodcom_handshake()
    assert bytes(arcom.written) == b"XZ66"


@pytest.mark.parametrize(
    ("name", "high_value"),
    [("v22 Bpod 0.5", 1), ("v22 Bpod 0.7-1.0", 0), ("v23 Bpod 2.0-2.5", 0)],
)
def test_bnc_input_override_uses_the_firmware_logic(name, high_value):
    # From Bpod 0.7 on, BNC inputs are inverted: the firmware reads 0 as high
    bpod, arcom = make_bpod(VARIANTS[name])
    bnc1 = bpod.hardware.channels.input_channel_names.index("BNC1")
    port1 = bpod.hardware.channels.input_channel_names.index("Port1")

    arcom.written = bytearray()
    bpod.manual_override(bpod_base.ChannelType.INPUT, "BNC", 1, 1)
    bpod.manual_override(bpod_base.ChannelType.INPUT, "BNC", 1, 0)
    bpod.manual_override(bpod_base.ChannelType.INPUT, "Port", 1, 1)

    assert bytes(arcom.written) == bytes(
        [ord("V"), bnc1, high_value, ord("V"), bnc1, 1 - high_value]
        + [ord("V"), port1, 1]
    )


@pytest.mark.parametrize("channel_type", ["INPUT", "OUTPUT"])
def test_override_of_an_unknown_channel(channel_type):
    bpod, _ = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])

    with pytest.raises(
        bpod_base.BpodErrorException, match="BNC9 is not a valid channel name"
    ):
        bpod.manual_override(getattr(bpod_base.ChannelType, channel_type), "BNC", 9, 1)


def test_override_with_the_connection_closed():
    # The real error, not an invalid channel name
    class ClosedArcom(FakeArCOM):
        def write_array(self, array):
            raise PortNotOpenError()

    bpod, _ = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    bpod._arcom = ClosedArcom()

    with pytest.raises(PortNotOpenError):
        bpod.manual_override(bpod_base.ChannelType.OUTPUT, "BNC", 2, 0)


def test_soft_codes_above_9():
    bpod, arcom = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    arcom.written = bytearray()

    bpod.handle_inline("SoftCode12", None)

    assert bytes(arcom.written) == bytes([ord("~"), 11])


@pytest.mark.parametrize(
    ("name", "max_bytes", "max_id"),
    [
        ("v22 Bpod 2.0-2.5", 3, 255),
        ("v23 Bpod 2.0-2.5", 5, 255),
        ("v23 Bpod 0.5", 3, 128),
    ],
)
def test_serial_message_limits(name, max_bytes, max_id):
    bpod, arcom = make_bpod(VARIANTS[name])

    arcom.feed(bytes([1]))
    assert bpod._bpodcom_load_serial_message(1, max_id, [7] * max_bytes, 1)
    with pytest.raises(bpod_base.BpodErrorException):
        bpod._bpodcom_load_serial_message(1, 1, [7] * (max_bytes + 1), 1)
    with pytest.raises(bpod_base.BpodErrorException):
        bpod._bpodcom_load_serial_message(1, max_id + 1, [7], 1)


@pytest.mark.parametrize("value", ["ON", Active.ON])
def test_enabled_ports_accept_settings_and_strings(value):
    bpod, arcom = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    bpod.bnc_ports = [value, Active.OFF]
    bpod.behavior_ports = ["OFF", value, "OFF", "OFF"]
    arcom.written = bytearray()
    arcom.feed(bytes([1]))

    assert bpod._bpodcom_enable_ports(bpod.hardware)

    inputs = VARIANTS["v23 Bpod 2.0-2.5"].inputs
    expected = [0] * len(inputs)
    expected[inputs.index("B")] = 1
    expected[inputs.index("P") + 1] = 1
    assert bytes(arcom.written) == bytes([ord("E")] + expected)


def test_reset_clock_reply():
    bpod, arcom = make_bpod(VARIANTS["v23 Bpod 2.0-2.5"])
    arcom.feed(bytes([1]))

    assert bpod._bpodcom_reset_clock() is True


def test_short_read_raises():
    class Serial:
        def read(self, size):
            return b"\x01"

    arcom = ArCOM()
    arcom.serial_object = Serial()

    assert arcom.read_uint8() == 1
    with pytest.raises(BpodReadTimeout):
        arcom.read_uint32()
    # handled like a disconnection by the trial loop
    assert issubclass(BpodReadTimeout, bpod_base.serial.SerialException)
