# mypy: ignore-errors
import logging
import time

import numpy as np

from village.pybpodapi.bpod.bpod_base import BpodErrorException
from village.pybpodapi.bpod.bpod_com_protocol import BpodCOMProtocol
from village.pybpodapi.bpod_modules.bpod_modules import BpodModules
from village.pybpodapi.com.arcom import ArduinoTypes
from village.pybpodapi.com.recv_msg_headers import ReceiveMessageHeader
from village.pybpodapi.com.send_msg_headers import SendMessageHeader

logger = logging.getLogger(__name__)


class BpodCOMProtocolModules(BpodCOMProtocol):
    """
    Define command actions that can be requested to Bpod device.

    **Private attributes**

        _arcom
            :class:`pybpodapi.com.arcom.ArCOM`

            ArCOM object that performs serial communication.

    **Methods**

    """

    def _bpodcom_get_modules_info(self, hardware):
        """
        Reads the modules connected to the state machine and assigns event
        codes to every serial channel with the '%' message.

        Follows the Bpod software (LoadModules.m): every serial channel starts
        with an equal share of the max_serial_events codes, and a module that
        requests more takes them from disconnected modules, valve modules or
        modules that requested fewer than their share, starting from the last
        module. The USB channel ('X') gets the codes the modules do not use
        (its soft codes) and the second USB channel ('Z', firmware v23) none:
        VILLAGE does not use it, and the firmware then ignores any byte that
        arrives there.
        """
        bpod_modules = BpodModules(self)  # type: BpodModules

        n_modules = hardware.inputs.count("U")
        n_serial_channels = sum(1 for c in hardware.inputs if c in ("U", "X", "Z"))
        n_serial_events = hardware.max_serial_events // n_serial_channels

        self._arcom.write_char(SendMessageHeader.GET_MODULES)
        time.sleep(0.3)

        modules_requested_events = [0] * n_modules
        names = {}

        try:
            for i in range(n_modules):
                connected = self._arcom.read_uint8() == 1
                firmware_version = None
                module_name = None
                events_names = []

                if connected:
                    firmware_version = self._arcom.read_uint32()
                    name_length = self._arcom.read_uint8()
                    name_string = "".join(self._arcom.read_char_array(name_length))

                    if name_string not in names:
                        names[name_string] = 0
                    names[name_string] += 1

                    module_name = name_string + str(names[name_string])

                    flag = self._arcom.read_uint8()
                    while flag == 1:  # has more info to be read
                        param_type = self._arcom.read_uint8()

                        if param_type == ReceiveMessageHeader.MODULE_REQUESTED_EVENT:
                            modules_requested_events[i] = self._arcom.read_uint8()

                        elif param_type == ReceiveMessageHeader.MODULE_EVENT_NAMES:
                            n_event_names = self._arcom.read_uint8()
                            for _ in range(n_event_names):
                                n_chars = self._arcom.read_uint8()
                                event_name = self._arcom.read_char_array(n_chars)
                                events_names.append("".join(event_name))

                        elif param_type in (
                            ReceiveMessageHeader.MODULE_HARDWARE_VERSION_MAJOR,
                            ReceiveMessageHeader.MODULE_HARDWARE_VERSION_MINOR,
                        ):
                            # Firmware v23+ modules may report a hardware version
                            # byte here; not currently used, but it must still be
                            # read off the wire or every byte after it
                            # (including the next module's info) desyncs.
                            self._arcom.read_uint8()

                        flag = self._arcom.read_uint8()

                bpod_modules += BpodModules.create_module(
                    connected,
                    module_name,
                    firmware_version,
                    events_names,
                    n_serial_events,
                    serial_port=i + 1,
                )
        except OSError as e:
            raise BpodErrorException(
                "Error requesting module information: "
                "the state machine did not return enough data."
            ) from e

        n_events = [n_serial_events] * n_modules
        for i, module in enumerate(bpod_modules):
            if not module.connected:
                continue
            n_to_reassign = max(0, modules_requested_events[i] - n_events[i])
            n_events[i] = max(n_events[i], modules_requested_events[i])
            index = n_modules - 1
            while n_to_reassign > 0:
                if index < 0:
                    raise BpodErrorException(
                        "Error: Connected modules requested too many events."
                    )
                other = bpod_modules[index]
                if not other.connected or "ValveModule" in other.name:
                    n_free = n_events[index]
                elif modules_requested_events[index] > 0:
                    n_free = n_events[index] - modules_requested_events[index]
                else:
                    n_free = 0
                if index != i and n_free > 0:
                    taken = min(n_free, n_to_reassign)
                    n_events[index] -= taken
                    n_to_reassign -= taken
                index -= 1

        for module, n in zip(bpod_modules, n_events, strict=True):
            module.n_serial_events = n

        n_soft_codes = hardware.max_serial_events - sum(n_events)
        if n_soft_codes < 0:
            raise BpodErrorException(
                "Error: Connected modules requested too many events."
            )

        # One value per serial channel, in the order of the hardware
        # description. The firmware reads exactly that many (from v23 the
        # second USB channel 'Z' included) and, if one is missing, waits 1 s
        # for it, racing the 1 s serial timeout here.
        assignment = []
        uart_events = iter(n_events)
        for channel in hardware.inputs:
            if channel == "U":
                assignment.append(next(uart_events))
            elif channel == "X":
                assignment.append(n_soft_codes)
            elif channel == "Z":
                assignment.append(0)

        bytes2send = ArduinoTypes.get_uint8_array([ord("%")] + assignment)

        self._arcom.write_array(bytes2send)
        res = self._arcom.read_uint8()

        if res != 1:
            raise BpodErrorException(
                "Error: Failed to configure module event assignment."
            )

        return bpod_modules

    def _bpodcom_activate_module_relay(self, module_index):
        self._arcom.write_array(
            [ord(SendMessageHeader.SET_MODULE_RELAY), module_index, 1]
        )

    def _bpodcom_deactivate_module_relay(self, module_index):
        self._arcom.write_array(
            [ord(SendMessageHeader.SET_MODULE_RELAY), module_index, 0]
        )

    def _bpodcom_clean_any_data_in_the_buffer(self):
        n_bytes_available = self.bytes_available()
        if n_bytes_available > 0:
            self._arcom.read_uint8_array(n_bytes_available)

    def _bpodcom_module_write(self, module_index, message, dtype=None):
        if dtype is None:
            dtype = ArduinoTypes.UINT8

        if isinstance(message, str):
            message = [ord(c) for c in message]
        elif not isinstance(message, list | np.ndarray):
            message = [message]
        else:
            message = message

        msg = ArduinoTypes.get_array(message, dtype)

        if len(msg) > 64:
            raise BpodErrorException(
                "Error: module messages must be under 64 bytes per transmission"
            )

        to_send = [
            ord(SendMessageHeader.WRITE_TO_MODULE),
            module_index + 1,
            len(msg),
        ]
        to_send = ArduinoTypes.get_uint8_array(to_send)

        self._arcom.write_array(to_send + msg)

    def _bpodcom_module_read(self, module_index, size, dtype=None):
        if dtype is None:
            dtype = ArduinoTypes.UINT8

        if dtype == ArduinoTypes.CHAR:
            return self._arcom.read_char_array(size)
        elif dtype == ArduinoTypes.UINT8:
            return self._arcom.read_uint8_array(size)
        elif dtype == ArduinoTypes.UINT16:
            return self._arcom.read_uint16_array(size)
        elif dtype == ArduinoTypes.UINT32:
            return self._arcom.read_uint32_array(size)
        elif dtype == ArduinoTypes.FLOAT32:
            return self._arcom.read_float32_array(size)
        else:
            return None
