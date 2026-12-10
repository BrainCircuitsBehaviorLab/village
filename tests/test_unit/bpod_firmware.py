"""Python ports of the parts of the Bpod state machine firmware (v22 and v23)
that read what VILLAGE sends, to check the messages byte by byte.

Sources: Bpod_Gen2 state machine firmware v22 (StateMachineFirmware.ino) and
v23 (StateMachine-Bpod2_0.ino and the 2+ build with MACHINE_TYPE 4):
loadStateMatrix() and the event numbering of the timer handler.
"""

import struct


class Reader:
    """Reads the state machine description as the firmware does."""

    def __init__(self, data: bytes) -> None:
        self.data = bytes(data)
        self.pos = 0

    def read(self, size: int) -> bytes:
        if self.pos + size > len(self.data):
            raise AssertionError(
                f"the firmware reads past the message ({len(self.data)} bytes)"
            )
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def u8(self) -> int:
        return self.read(1)[0]

    def uint(self, width: int) -> int:
        return int.from_bytes(self.read(width), "little")

    def u32(self) -> int:
        return struct.unpack("<I", self.read(4))[0]


def globaltimer_trig_bytewidth(max_global_timers: int) -> int:
    if max_global_timers > 16:
        return 4
    if max_global_timers > 8:
        return 2
    return 1


def load_state_matrix(body: bytes, firmware: int, machine_type: int, max_timers: int):
    """
    Port of loadStateMatrix() (firmware v22 and v23; the buffer path of
    Bpod 0.7+ and the serial path of Bpod 0.5 read the same fields).
    Returns the decoded state machine; fails if the firmware would read a
    different number of bytes than the ones sent.
    """
    r = Reader(body)
    n_states, n_timers, n_counters, n_conditions = r.u8(), r.u8(), r.u8(), r.u8()
    sm: dict = {
        "n_states": n_states,
        "n_timers": n_timers,
        "n_counters": n_counters,
        "n_conditions": n_conditions,
    }
    sm["state_timer_matrix"] = [r.u8() for _ in range(n_states)]

    def pairs(n: int, width: int = 1) -> dict[int, int]:
        """n overrides: (column, value), read in this order."""
        result = {}
        for _ in range(n):
            column = r.uint(width)
            result[column] = r.uint(width)
        return result

    def overrides_per_state() -> list[dict[int, int]]:
        return [pairs(r.u8()) for _ in range(n_states)]

    sm["input_matrix"] = overrides_per_state()

    if machine_type == 4:
        # 16-bit output matrix on the Bpod 2+ (nOverrides keeps the low byte)
        sm["output_matrix"] = [pairs(r.uint(2) & 0xFF, 2) for _ in range(n_states)]
    else:
        sm["output_matrix"] = overrides_per_state()

    sm["global_timer_start_matrix"] = overrides_per_state()
    sm["global_timer_end_matrix"] = overrides_per_state()
    sm["global_counter_matrix"] = overrides_per_state()
    sm["condition_matrix"] = overrides_per_state()

    message_width = 2 if machine_type == 4 else 1
    sm["timer_channels"] = [r.u8() for _ in range(n_timers)]
    sm["timer_on_messages"] = [r.uint(message_width) for _ in range(n_timers)]
    sm["timer_off_messages"] = [r.uint(message_width) for _ in range(n_timers)]
    sm["timer_loop"] = [r.u8() for _ in range(n_timers)]
    sm["timer_send_events"] = [r.u8() for _ in range(n_timers)]
    sm["counter_events"] = [r.u8() for _ in range(n_counters)]
    sm["condition_channels"] = [r.u8() for _ in range(n_conditions)]
    sm["condition_values"] = [r.u8() for _ in range(n_conditions)]

    counter_resets = [0] * n_states
    if firmware >= 23:
        for _ in range(r.u8()):
            state, counter = r.u8(), r.u8()
            counter_resets[state] = counter
    else:
        counter_resets = [r.u8() for _ in range(n_states)]
    sm["counter_resets"] = counter_resets

    if firmware >= 23 and machine_type == 4:
        sm["analog_thresh_enable"] = pairs(r.u8())
        sm["analog_thresh_disable"] = pairs(r.u8())

    width = globaltimer_trig_bytewidth(max_timers)
    sm["timer_trig"] = [r.uint(width) for _ in range(n_states)]
    sm["timer_cancel"] = [r.uint(width) for _ in range(n_states)]
    sm["timer_onset_triggers"] = [r.uint(width) for _ in range(n_timers)]

    sm["state_timers"] = [r.u32() for _ in range(n_states)]
    sm["timer_durations"] = [r.u32() for _ in range(n_timers)]
    sm["timer_onset_delays"] = [r.u32() for _ in range(n_timers)]
    sm["timer_loop_intervals"] = [r.u32() for _ in range(n_timers)]
    sm["counter_thresholds"] = [r.u32() for _ in range(n_counters)]

    if firmware >= 23:
        contains_additional_ops = r.u8()
        while contains_additional_ops:
            op = r.u8()
            assert op == ord("L"), f"unknown additional op {op}"
            r.u8()  # channel
            for _ in range(r.u8()):
                r.u8()  # message index
                r.read(r.u8())
            contains_additional_ops = r.u8()

    assert r.pos == len(
        body
    ), f"the firmware reads {r.pos} bytes but {len(body)} were sent"
    return sm


def event_codes(variant, assignment: list[int]) -> dict[str, int]:
    """
    Event codes generated by the firmware, by event name, for the event
    assignment sent with '%' (one value per serial channel).
    """
    inputs = variant.inputs
    codes: dict[str, int] = {}

    # Serial channels: module bytes b (1..n) -> b + Ev - 1; soft codes s -> s + Ev
    ev = 0
    serial_channels = [c for c in inputs if c in "UXZ"]
    n_module = 0
    for channel, n_events in zip(serial_channels, assignment, strict=True):
        if channel == "U":
            n_module += 1
            for b in range(1, n_events + 1):
                codes[f"Serial{n_module}_{b}"] = b - 1 + ev
        elif channel == "X":
            for s in range(n_events):
                codes[f"SoftCode{s + 1}"] = s + ev
        ev += n_events

    # Digital channels from DigitalInputPos (first Flex channel on the 2+,
    # first BNC otherwise), two events each, starting at maxSerialEvents
    first = inputs.index("F") if variant.machine_type == 4 else inputs.index("B")
    ev = variant.max_serial_events
    counters = {"F": 0, "B": 0, "W": 0, "P": 0}
    names = {
        "F": ("Flex", "High", "Low"),
        "B": ("BNC", "High", "Low"),
        "W": ("Wire", "High", "Low"),
        "P": ("Port", "In", "Out"),
    }
    for channel in inputs[first:]:
        counters[channel] += 1
        prefix, high, low = names[channel]
        codes[f"{prefix}{counters[channel]}{high}"] = ev
        codes[f"{prefix}{counters[channel]}{low}"] = ev + 1
        ev += 2

    n_digital_inputs = len(inputs) - len(serial_channels)
    input_matrix_size = variant.max_serial_events + n_digital_inputs * 2
    timer_start = input_matrix_size
    timer_end = timer_start + variant.n_global_timers
    counter = timer_end + variant.n_global_timers
    condition = counter + variant.n_global_counters
    tup = condition + variant.n_conditions
    for i in range(variant.n_global_timers):
        codes[f"GlobalTimer{i + 1}Start"] = timer_start + i
        codes[f"GlobalTimer{i + 1}End"] = timer_end + i
    for i in range(variant.n_global_counters):
        codes[f"GlobalCounter{i + 1}End"] = counter + i
    for i in range(variant.n_conditions):
        codes[f"Condition{i + 1}"] = condition + i
    codes["Tup"] = tup
    return codes
