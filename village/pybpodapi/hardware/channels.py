import logging

logger = logging.getLogger(__name__)


class ChannelType:
    """
    Define if channel type is input or output.
    These values must be set according to Bpod firmware specification.
    """

    #: Input channel
    INPUT = 1

    #: Output channel
    OUTPUT = 2


class ChannelName:
    """
    Available channel names.
    These values must be set according to Bpod firmware specification.
    """

    #: Analog channel with PWM support (e.g. Led)
    PWM = "PWM"

    #: Analog channel for connecting a valve
    VALVE = "Valve"

    #: BNC channel
    BNC = "BNC"

    #: Wire channel
    WIRE = "Wire"

    #: Serial channel
    SERIAL = "Serial"


class EventsPositions:
    """ """

    def __init__(self) -> None:
        self.Event_USB = 0
        self.Event_Flex = 0  # type: int
        self.Event_Port = 0  # type: int
        self.Event_BNC = 0  # type: int
        self.Event_Wire = 0  # type: int
        self.globalTimerStart = 0  # type: int
        self.globalTimerEnd = 0  # type: int
        self.globalTimerTrigger = 0  # type: int
        self.globalTimerCancel = 0  # type: int
        self.globalCounterReset = 0  # type: int
        self.globalCounter = 0  # type: int
        self.condition = 0  # type: int
        self.jump = 0  # type: int
        self.Tup = 0  # type: int
        self.output_USB = 0  # type: int
        self.output_Flex = 0  # type: int
        self.output_VALVE = 0  # type: int
        self.output_BNC = 0  # type: int
        self.output_Wire = 0  # type: int
        self.output_PWM = 0  # type: int


class Channels:
    """
    Bpod main class
    """

    def __init__(self):
        self.event_names = []
        self.input_channel_names = []
        self.output_channel_names = []
        self.events_positions = EventsPositions()

    def _pad_event_names_to(self, target):
        """Pads self.event_names with placeholders up to length `target`.

        get_event_name() looks up an incoming event_idx by direct list
        position, so the list itself must contain an entry at every index up
        to `target`, or the next real event name appended still lands right
        after whatever was last appended, not at `target`.
        """
        while len(self.event_names) < target:
            self.event_names += ["Reserved" + str(len(self.event_names))]

    def setup_input_channels(self, hardware, modules):
        """
        Generate event and input channel names

        The event codes follow the firmware (v22 and v23, every machine type):

        - Serial channels, in the order of hardware.inputs: each module ('U')
          gets the number of events assigned to it with the '%' message, the
          USB channel ('X') the remaining codes (its soft codes) and the
          second USB channel ('Z', firmware v23) none.
        - Digital channels (Flex 'F' on the Bpod 2+, then BNC 'B', Wire 'W'
          and Port 'P') get two events each, starting at
          hardware.max_serial_events, whatever the serial channels used.
        - Then global timer starts and ends, global counters, conditions
          and Tup.

        input_channel_names has one entry per input channel, in the order of
        hardware.inputs (its index is the channel code the firmware uses in
        manual overrides and conditions), followed by the global timers.
        """
        n_usb = 0
        n_uart = 0
        n_flex = 0
        n_bncs = 0
        n_wires = 0
        n_ports = 0
        digital_events_started = False
        n_soft_codes = hardware.max_serial_events - sum(
            module.n_serial_events for module in modules
        )

        for channel in hardware.inputs:
            if channel in ("F", "B", "W", "P") and not digital_events_started:
                self._pad_event_names_to(hardware.max_serial_events)
                digital_events_started = True

            if channel == "U":
                n_uart += 1
                module = modules[n_uart - 1]
                if module.connected:
                    module_name = module.name
                else:
                    module_name = "Serial" + str(n_uart)
                self.input_channel_names += [module_name]

                n_module_event_names = len(module.event_names)
                for j in range(module.n_serial_events):
                    if j < n_module_event_names:
                        self.event_names += [module_name + "_" + module.event_names[j]]
                    else:
                        self.event_names += [module_name + "_" + str(j + 1)]

            elif channel == "X":
                if n_usb == 0:
                    self.events_positions.Event_USB = len(self.event_names)
                n_usb += 1
                self.input_channel_names += ["USB" + str(n_usb)]
                for j in range(n_soft_codes):
                    self.event_names += ["SoftCode" + str(j + 1)]

            elif channel == "Z":
                # Second USB serial channel (firmware v23, Bpod 2.0+). VILLAGE
                # gives it no events (see the '%' message), but it takes a
                # slot in the channel list: without it every channel after it
                # (BNC, Port...) would get the code of the previous one.
                n_usb += 1
                self.input_channel_names += ["USB" + str(n_usb)]

            elif channel == "F":
                # Flex I/O channel (Bpod 2+). VILLAGE does not configure them
                # (their inputs stay disabled), but each one takes two event
                # codes and a slot in the channel list before the BNCs.
                if n_flex == 0:
                    self.events_positions.Event_Flex = len(self.event_names)
                n_flex += 1
                self.input_channel_names += ["Flex" + str(n_flex)]
                self.event_names += [self.input_channel_names[-1] + "High"]
                self.event_names += [self.input_channel_names[-1] + "Low"]

            elif channel == "P":
                if n_ports == 0:
                    self.events_positions.Event_Port = len(self.event_names)
                n_ports += 1
                self.input_channel_names += ["Port" + str(n_ports)]
                self.event_names += [self.input_channel_names[-1] + "In"]
                self.event_names += [self.input_channel_names[-1] + "Out"]

            elif channel == "B":
                if n_bncs == 0:
                    self.events_positions.Event_BNC = len(self.event_names)
                n_bncs += 1
                self.input_channel_names += ["BNC" + str(n_bncs)]
                self.event_names += [self.input_channel_names[-1] + "High"]
                self.event_names += [self.input_channel_names[-1] + "Low"]

            elif channel == "W":
                if n_wires == 0:
                    self.events_positions.Event_Wire = len(self.event_names)
                n_wires += 1
                self.input_channel_names += ["Wire" + str(n_wires)]
                self.event_names += [self.input_channel_names[-1] + "High"]
                self.event_names += [self.input_channel_names[-1] + "Low"]

            else:
                # Unknown channel type: keep the channel codes of the rest
                self.input_channel_names += [
                    "Input" + str(len(self.input_channel_names) + 1)
                ]

        if not digital_events_started:
            self._pad_event_names_to(hardware.max_serial_events)

        self.events_positions.globalTimerStart = len(self.event_names)
        for i in range(hardware.n_global_timers):
            self.event_names += ["GlobalTimer" + str(i + 1) + "Start"]

        self.events_positions.globalTimerEnd = len(self.event_names)
        for i in range(hardware.n_global_timers):
            self.event_names += ["GlobalTimer" + str(i + 1) + "End"]
            self.input_channel_names += ["GlobalTimer" + str(i + 1)]

        self.events_positions.globalCounter = len(self.event_names)
        for i in range(hardware.n_global_counters):
            self.event_names += ["GlobalCounter" + str(i + 1) + "End"]

        self.events_positions.condition = len(self.event_names)
        for i in range(hardware.n_conditions):
            self.event_names += ["Condition" + str(i + 1)]

        self.events_positions.Tup = len(self.event_names)
        self.event_names += ["Tup"]

        logger.debug("event_names: %s", self.event_names)
        logger.debug("events_positions: %s", self.events_positions)

    def setup_output_channels(self, hw_outputs, hardware):
        """
        Generate output channel names

        One name per physical output, in the order of the hardware description
        (its index is the channel code of the output matrix and of manual
        overrides), followed by the virtual outputs GlobalTimerTrig,
        GlobalTimerCancel and GlobalCounterReset.
        """
        nUSB = 0
        nUART = 0
        nFLEX = 0
        nVALVE = 0
        nBNCs = 0
        nWires = 0
        nPorts = 0
        for channel in hw_outputs:
            if channel == "U":
                nUART += 1
                self.output_channel_names += ["Serial" + str(nUART)]

            elif channel == "X":
                if nUSB == 0:
                    self.events_positions.output_USB = len(self.output_channel_names)
                nUSB += 1
                self.output_channel_names += ["SoftCode"]

            elif channel == "Z":
                # Second USB serial channel (firmware v23): one slot, as in
                # the inputs, or every output after it is off by one.
                self.output_channel_names += ["SoftCodeB"]

            elif channel == "F":
                # Flex I/O channel (Bpod 2+), see setup_input_channels
                if nFLEX == 0:
                    self.events_positions.output_Flex = len(self.output_channel_names)
                nFLEX += 1
                self.output_channel_names += ["Flex" + str(nFLEX)]

            elif channel == "V":
                if nVALVE == 0:
                    self.events_positions.output_VALVE = len(self.output_channel_names)
                nVALVE += 1
                self.output_channel_names += ["Valve" + str(nVALVE)]

            elif channel == "B":
                if nBNCs == 0:
                    self.events_positions.output_BNC = len(self.output_channel_names)
                nBNCs += 1
                self.output_channel_names += ["BNC" + str(nBNCs)]

            elif channel == "W":
                if nWires == 0:
                    self.events_positions.output_Wire = len(self.output_channel_names)
                nWires += 1
                self.output_channel_names += ["Wire" + str(nWires)]

            elif channel == "P":
                if nPorts == 0:
                    self.events_positions.output_PWM = len(self.output_channel_names)
                nPorts += 1
                self.output_channel_names += ["PWM" + str(nPorts)]

            else:
                # Unknown channel type: keep the channel codes of the rest
                self.output_channel_names += [
                    "Output" + str(len(self.output_channel_names) + 1)
                ]

        self.output_channel_names += ["GlobalTimerTrig"]
        self.events_positions.globalTimerTrigger = len(self.output_channel_names) - 1
        self.output_channel_names += ["GlobalTimerCancel"]
        self.events_positions.globalTimerCancel = len(self.output_channel_names) - 1
        self.output_channel_names += ["GlobalCounterReset"]
        self.events_positions.globalCounterReset = len(self.output_channel_names) - 1

        logger.debug("output_channel_names: %s", self.output_channel_names)

    def get_event_name(self, event_idx):
        """

        :param event_idx:
        :return:
        """

        try:
            event_name = self.event_names[event_idx]
        except IndexError:
            event_name = "unknown event name"

        return event_name

    def __str__(self):

        buff = "\n****************** EVENTS ******************\n"
        for idx, event in enumerate(self.event_names):
            buff += f"{idx: >3} : {event: <24}"
            if ((idx + 1) % 3) == 0 and idx != 0:
                buff += "\n"

        buff += "\n\n****************** INPUT CHANNELS ******************\n"
        for idx, channel in enumerate(self.input_channel_names):
            buff += f"{idx: >3} : {channel: <24}"
            if ((idx + 1) % 3) == 0 and idx != 0:
                buff += "\n"

        buff += "\n\n****************** OUTPUT CHANNELS ******************\n"
        for idx, channel in enumerate(self.output_channel_names):
            buff += f"{idx: >3} : {channel: <24}"
            if ((idx + 1) % 3) == 0 and idx != 0:
                buff += "\n"

        return "SMA Channels\n" + buff + "\n\n"
