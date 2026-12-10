import logging
import math

from village.pybpodapi.com.arcom import ArduinoTypes
from village.pybpodapi.com.send_msg_headers import SendMessageHeader
from village.pybpodapi.state_machine.state_machine_base import StateMachineBase

logger = logging.getLogger(__name__)


class StateMachineBuilder(StateMachineBase):
    """
    Extend state machine with builder logic

    .. warning:: A lot of data structures are kept here for compatibility
    with original matlab library which are not so python-like.
    Anyone is welcome to enhance this class but keep in mind that it
    will affect the whole pybpodapi library.
    """

    def _replace_in_matrix(self, matrix, j, old_state, new_state):
        transitions = matrix[j]
        matrix[j] = [(t[0], new_state) if t[1] == old_state else t for t in transitions]

    def update_state_numbers(self):
        """
        Replace undeclared states (at the time they were referenced)
        with actual state numbers
        """
        for i in range(len(self.undeclared)):
            undeclared_number = i + 10000
            actual_number = self.manifest.index(self.undeclared[i])
            for j in range(self.total_states_added):
                if self.state_timer_matrix[j] == undeclared_number:
                    self.state_timer_matrix[j] = actual_number
                for matrix in [
                    self.input_matrix,
                    self.global_timers.start_matrix,
                    self.global_timers.end_matrix,
                    self.global_counters.matrix,
                    self.conditions.matrix,
                ]:
                    self._replace_in_matrix(matrix, j, undeclared_number, actual_number)

        # Check to make sure all states in manifest exist
        logger.debug(
            "Total states added: %s | Manifested states: %s",
            self.total_states_added,
            len(self.manifest),
        )
        if len(self.manifest) > self.total_states_added:
            raise StateMachineBuilderError(
                "Error: some states were referenced by name, but not declared."
            )

    def build_header(self, run_asap=None, statemachine_body_size=0):
        message = [ord(SendMessageHeader.NEW_STATE_MATRIX)]
        message += [0 if run_asap is None else 1]
        message += [1 if self.use_255_back_signal else 0]

        return ArduinoTypes.get_uint8_array(message) + ArduinoTypes.get_uint16_array(
            [statemachine_body_size]
        )

    def _update_used_counts(self):
        """Number of global timers, counters and conditions used (highest + 1)."""
        timer = self.global_timers.get_max_index_used()
        counter = self.global_counters.get_max_index_used()
        condition = self.conditions.get_max_index_used()
        self.highest_used_global_timer = 0 if timer is None else timer + 1
        self.highest_used_global_counter = 0 if counter is None else counter + 1
        self.highest_used_global_condition = 0 if condition is None else condition + 1

    def _check_number_of_states(self):
        """
        The firmware uses the number of states as the code of the exit state
        and, with '>back', 255 as the code of the previous state; state codes
        are sent as bytes.
        """
        max_states = min(self.hardware.max_states, 255)
        if self.use_255_back_signal:
            max_states = min(max_states, 254)
        if self.total_states_added > max_states:
            raise StateMachineBuilderError(
                f"Error: the state machine has {self.total_states_added} states; "
                f"this Bpod accepts at most {max_states}."
            )

    def _state_code(self, state):
        """Code of a destination state: 'exit' (NaN) is the number of states."""
        return self.total_states_added if math.isnan(state) else state

    def _compressed_matrix(self, matrix, first_event):
        """
        Transitions of each state, as the firmware reads them: the number of
        transitions, then (column, destination state) for each one. The
        column is the event code minus the first code of its event type.
        """
        message = []
        for i in range(self.total_states_added):
            transitions = matrix[i]
            message += [len(transitions)]
            for event_code, dest_state in transitions:
                message += [event_code - first_event, self._state_code(dest_state)]
        return ArduinoTypes.get_uint8_array(message)

    def build_message(self):
        """
        Builds the 8-bit part of the state machine description (the 16-bit
        output matrix and global timer messages on the Bpod 2+ included).

        Follows loadStateMatrix() of the state machine firmware v22 and v23,
        for every machine type (see also SendStateMachine.m):

        - firmware v23: the global counter resets are sent as overrides
          (number of overrides, then (state, counter) for each one); v22
          takes one byte per state.
        - Bpod 2+ (machine type 4): the output matrix and the global timer
          on/off messages are 16-bit, and two override lists follow the
          counter resets (analog threshold enable and disable; VILLAGE sends
          none).

        :rtype: bytes
        """
        self._check_number_of_states()
        self._update_used_counts()

        n_states = self.total_states_added
        n_timers = self.highest_used_global_timer
        n_counters = self.highest_used_global_counter
        n_conditions = self.highest_used_global_condition
        positions = self.hardware.channels.events_positions
        firmware_version = self.hardware.firmware_version
        is_bpod_2_plus = self.hardware.machine_type == 4
        u8 = ArduinoTypes.get_uint8_array
        u16 = ArduinoTypes.get_uint16_array

        message = u8([n_states, n_timers, n_counters, n_conditions])

        # STATE TIMER MATRIX: state to enter when the state timer ends
        message += u8(
            [self._state_code(self.state_timer_matrix[i]) for i in range(n_states)]
        )

        # INPUT MATRIX: event-triggered transitions (event code = column)
        message += self._compressed_matrix(self.input_matrix, 0)

        # OUTPUT MATRIX: values of the physical outputs (the virtual outputs
        # GlobalTimerTrig, GlobalTimerCancel and GlobalCounterReset are sent
        # apart, below)
        outputs = []
        for i in range(n_states):
            hw_state = [
                evt
                for evt in self.output_matrix[i]
                if evt[0] < positions.globalTimerTrigger
            ]
            outputs += [len(hw_state)]
            for output_code, output_value in hw_state:
                outputs += [output_code, output_value]
        message += u16(outputs) if is_bpod_2_plus else u8(outputs)

        # GLOBAL TIMER START, GLOBAL TIMER END, GLOBAL COUNTER and CONDITION
        # MATRICES
        message += self._compressed_matrix(
            self.global_timers.start_matrix, positions.globalTimerStart
        )
        message += self._compressed_matrix(
            self.global_timers.end_matrix, positions.globalTimerEnd
        )
        message += self._compressed_matrix(
            self.global_counters.matrix, positions.globalCounter
        )
        message += self._compressed_matrix(self.conditions.matrix, positions.condition)

        # GLOBAL TIMERS: channel, on message, off message, loop mode, events
        timers = range(n_timers)
        on_messages = [self.global_timers.on_messages[i] for i in timers]
        off_messages = [self.global_timers.off_messages[i] for i in timers]
        on_messages = [255 if v == 0 else v for v in on_messages]
        off_messages = [255 if v == 0 else v for v in off_messages]
        message += u8([self.global_timers.channels[i] for i in timers])
        message += u16(on_messages) if is_bpod_2_plus else u8(on_messages)
        message += u16(off_messages) if is_bpod_2_plus else u8(off_messages)
        message += u8([self.global_timers.loop_mode[i] for i in timers])
        message += u8([self.global_timers.send_events[i] for i in timers])

        # GLOBAL COUNTERS: attached events
        message += u8(
            [self.global_counters.attached_events[i] for i in range(n_counters)]
        )

        # CONDITIONS: channels and values
        message += u8([self.conditions.channels[i] for i in range(n_conditions)])
        message += u8([self.conditions.values[i] for i in range(n_conditions)])

        # GLOBAL COUNTER RESETS: counter (1 = first, 0 = none) reset on
        # entering each state
        resets = [self.global_counters.reset_matrix[i] for i in range(n_states)]
        if firmware_version >= 23:
            overrides = [(i, counter) for i, counter in enumerate(resets) if counter]
            message += u8([len(overrides)] + [v for pair in overrides for v in pair])
        else:
            message += u8(resets)

        # ANALOG THRESHOLD ENABLE and DISABLE (Bpod 2+ only): no overrides
        if is_bpod_2_plus:
            message += u8([0, 0])

        logger.debug("8-bit message: %s", list(message))
        return message

    def build_message_global_timer(self):
        """
        Builds the global timer triggers and cancels of each state and the
        onset triggers of each timer used (bits = timers). The firmware reads
        them as 8, 16 or 32-bit values depending on its number of timers.

        :rtype: bytes
        """
        self._update_used_counts()
        message = []

        for i in range(self.total_states_added):
            message += (self.global_timers.triggers_matrix[i],)

        for i in range(self.total_states_added):
            message += (self.global_timers.cancels_matrix[i],)

        for i in range(self.highest_used_global_timer):
            message += (self.global_timers.onset_matrix[i],)

        if self.hardware.n_global_timers > 16:
            return ArduinoTypes.get_uint32_array(message)
        elif self.hardware.n_global_timers > 8:
            return ArduinoTypes.get_uint16_array(message)
        else:
            return ArduinoTypes.get_uint8_array(message)

    def build_message_32_bits(self):
        """
        Builds the 32-bit part: state timers, global timer durations, onset
        delays and loop intervals (in state machine cycles) and global counter
        thresholds.

        Times are rounded to the nearest cycle: truncating made, for example,
        0.57 s (5699.999... cycles) one cycle short.

        :rtype: bytes
        """
        self._update_used_counts()
        used_timers = range(self.highest_used_global_timer)
        used_counters = range(self.highest_used_global_counter)
        frequency = self.hardware.cycle_frequency

        def cycles(seconds):
            return round(seconds * frequency)

        thirty_two_bit_message = (
            [cycles(self.state_timers[i]) for i in range(self.total_states_added)]
            + [cycles(self.global_timers.timers[i]) for i in used_timers]
            + [cycles(self.global_timers.on_set_delays[i]) for i in used_timers]
            + [cycles(self.global_timers.loop_intervals[i]) for i in used_timers]
            + [self.global_counters.thresholds[i] for i in used_counters]
        )

        return ArduinoTypes.get_uint32_array(thirty_two_bit_message)

    def build_message_additional_ops(self):
        """
        Firmware v23 reads one more byte after the state machine description:
        whether additional operations (e.g. loading serial messages) follow.
        VILLAGE sends none: a single 0. Firmware v22 reads nothing more.

        :rtype: bytes
        """
        if self.hardware.firmware_version >= 23:
            return ArduinoTypes.get_uint8_array([0])
        return b""

    def build_body(self):
        """
        Builds the whole state machine description sent after the header.

        :rtype: bytes
        """
        return (
            self.build_message()
            + self.build_message_global_timer()
            + self.build_message_32_bits()
            + self.build_message_additional_ops()
        )


class StateMachineBuilderError(Exception):
    pass
