"""Tests for the encoding of the values written to and read from the OptoGrid."""

import dataclasses
import importlib.util
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest

MODULE = "village.devices.optogrid"

# Imported by the module, not used by the encoding (and they may not be
# installed): the Bluetooth and IMU libraries
MOCKED = (
    "ahrs",
    "ahrs.common",
    "ahrs.common.orientation",
    "ahrs.filters",
    "bleak",
    "bleak.backends",
    "bleak.backends.device",
)


@pytest.fixture
def optogrid(monkeypatch) -> ModuleType:
    """The module, loaded again with MOCKED replaced by mocks. sys.modules is
    left as it was after the test."""
    for name in MOCKED:
        monkeypatch.setitem(sys.modules, name, MagicMock())
    spec = importlib.util.find_spec(MODULE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, MODULE, module)
    spec.loader.exec_module(module)
    return module


def test_uled_check_is_read_as_a_number(optogrid) -> None:
    """The uLED check is a 64-bit mask (bit=1: that LED is fine). It was read
    as hex ("ffffffffffffffff"), so read_uled_check failed on int()."""
    text = optogrid._decode(optogrid.ULED_CHECK_UUID, bytes([0xFF] * 8))
    assert int(text) == (1 << 64) - 1


@pytest.mark.parametrize("value", [0, 1, 18, 1729382256910270464, 1 << 63])
def test_led_selection_reads_back_what_was_written(optogrid, value) -> None:
    uuid = optogrid.OPTO_CHAR_MAP["led_selection"]
    assert optogrid._decode(uuid, optogrid._encode(uuid, value)) == str(value)


def test_every_parameter_reads_back_what_was_written(optogrid) -> None:
    """The calibration panel shows the parameters as they are read, and
    PROGRAM writes its fields as they are (int(text)): a parameter read as
    anything but its number is programmed wrong. It happened to
    led_selection, read as hex: 1729382256910270464 (bits 59 and 60) was
    read as "0000000000000018" and programmed again as 18 (bits 1 and 4)."""
    defaults = dataclasses.asdict(optogrid.OptoSetting())
    assert set(defaults) == set(optogrid.OPTO_CHAR_MAP)
    for key, uuid in optogrid.OPTO_CHAR_MAP.items():
        value = defaults[key]
        assert optogrid._decode(uuid, optogrid._encode(uuid, value)) == str(value), key
