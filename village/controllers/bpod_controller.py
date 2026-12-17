import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

from village.classes.null_classes import (
    NullBpod,
    NullSoftCodeToBpod,
    NullStateMachine,
)
from village.controllers.trial_recorder import TrialRecorder
from village.pybpodapi.bpod.bpod_com_protocol_modules import (
    BpodCOMProtocolModules as Bpod,
)
from village.pybpodapi.com.softcode_to_bpod import SoftCodeToBpod
from village.pybpodapi.state_machine.state_machine_runner import (
    StateMachineRunner as StateMachine,
)
from village.scripts.log import log
from village.scripts.parse_bpod_messages import (
    parse_input_to_tuple_override,
    parse_output_to_tuple_override,
)
from village.settings import settings


class BpodController:
    def __init__(self) -> None:
        super().__init__()

        self.bpod_hardware: Bpod | NullBpod = NullBpod()
        self.sma: StateMachine | NullStateMachine = NullStateMachine()
        self.softcode_to_bpod: SoftCodeToBpod | NullSoftCodeToBpod = (
            NullSoftCodeToBpod()
        )
        self.connected = False
        self.recorder = TrialRecorder()
        self.error: str = ""

    def _make_bpod(self) -> Bpod:
        return Bpod(
            serial_port=settings.get("CONTROLLER_PORT"),
            baudrate=settings.get("BPOD_BAUDRATE"),
            sync_channel=settings.get("BPOD_SYNC_CHANNEL"),
            sync_mode=settings.get("BPOD_SYNC_MODE"),
            net_port=settings.get("BPOD_NET_PORT"),
            target_firmware=settings.get("BPOD_TARGET_FIRMWARE"),
            bnc_ports=settings.get("BPOD_BNC_PORTS"),
            behavior_ports=settings.get("BPOD_BEHAVIOR_PORTS"),
        )

    def check_connection(self) -> None:
        try:
            self.bpod_hardware = self._make_bpod()
            self.error = ""
            self.bpod_hardware.close()
        except Exception:
            time.sleep(0.1)
            try:
                self.bpod_hardware = self._make_bpod()
                self.error = ""
                self.bpod_hardware.close()
            except Exception:
                self.error = log.clean_text(
                    traceback.format_exc(), "Could not initialize bpod"
                )

    def connect(self, handler_function: Callable) -> None:
        """Connects to the Bpod and initializes session."""
        try:
            self.bpod_hardware = self._make_bpod()
        except Exception:
            time.sleep(0.1)
            self.bpod_hardware = self._make_bpod()
        self.sma = StateMachine(self.bpod_hardware)
        self.softcode_to_bpod = SoftCodeToBpod(net_port=settings.get("BPOD_NET_PORT"))
        self.recorder = self.bpod_hardware.recorder
        self.connected = True
        self.bpod_hardware.softcode_handler_function = handler_function  # type: ignore

    def add_state(
        self,
        state_name: Any,
        state_timer: float = 0,
        state_change_conditions: Any = None,
        output_actions: Any = (),
    ) -> None:
        """Adds a state to the state machine.

        Args:
            state_name (Any): The name of the state.
            state_timer (float): Duration of the state in seconds.
            state_change_conditions (Any): Dictionary of events that trigger
                state transitions.
            output_actions (Any): Actions to perform when entering the state.
        """
        if state_change_conditions is None:
            state_change_conditions = {}
        self.sma.add_state(
            state_name=state_name,
            state_timer=state_timer,
            state_change_conditions=state_change_conditions,
            output_actions=output_actions,
        )

    def set_global_timer(
        self,
        timer_id: Any,
        timer_duration: Any,
        on_set_delay: int = 0,
        channel: Any | None = None,
        on_message: int = 1,
        off_message: int = 0,
        loop_mode: int = 0,
        loop_intervals: int = 0,
        send_events: int = 1,
        oneset_triggers: Any | None = None,
    ) -> None:
        """Sets a global timer.

        Args:
            timer_id (Any): The ID of the timer.
            timer_duration (Any): The duration of the timer.
            on_set_delay (int): Delay before setting the timer.
            channel (Any | None): The channel associated with the timer.
            on_message (int): Message to send when timer starts.
            off_message (int): Message to send when timer ends.
            loop_mode (int): Loop mode configuration.
            loop_intervals (int): Number of loop intervals.
            send_events (int): Whether to send events.
            oneset_triggers (Any | None): Triggers to set once.
        """
        self.sma.set_global_timer(
            timer_id=timer_id,
            timer_duration=timer_duration,
            on_set_delay=on_set_delay,
            channel=channel,
            on_message=on_message,
            off_message=off_message,
            loop_mode=loop_mode,
            loop_intervals=loop_intervals,
            send_events=send_events,
            oneset_triggers=oneset_triggers,
        )

    def set_condition(
        self, condition_number: Any, condition_channel: Any, channel_value: Any
    ) -> None:
        """Sets a condition for the state machine.

        Args:
            condition_number (Any): The identifier for the condition.
            condition_channel (Any): The channel to check.
            channel_value (Any): The value to check against.
        """
        self.sma.set_condition(
            condition_number=condition_number,
            condition_channel=condition_channel,
            channel_value=channel_value,
        )

    def set_global_counter(
        self, counter_number: Any, target_event: Any, threshold: Any
    ) -> None:
        """Sets a global counter.

        Args:
            counter_number (Any): The ID of the counter.
            target_event (Any): The event to count.
            threshold (Any): The count threshold.
        """
        self.sma.set_global_counter(
            counter_number=counter_number,
            target_event=target_event,
            threshold=threshold,
        )

    def create_state_machine(self) -> None:
        """Creates a new state machine instance."""
        self.sma = StateMachine(self.bpod_hardware)

    def send_and_run_state_machine(self) -> None:
        """Sends and runs the current state machine on the Bpod."""
        self.bpod_hardware.send_state_machine(self.sma)
        self.bpod_hardware.run_state_machine(self.sma)

    def send_softcode_to_bpod(self, idx: int) -> None:
        """Handles sending a softcode to the bpod.

        Args:
            idx (int): The softcode index.
        """
        self.softcode_to_bpod.send(idx)

    def manual_override_input(self, message: str) -> None:
        """Manually overrides an input channel.

        Args:
            message (str): The override message string.
        """
        channel_name, channel_number, value = parse_input_to_tuple_override(message)

        self.bpod_hardware.manual_override(
            channel_type=Bpod.ChannelTypes.INPUT,
            channel_name=channel_name,
            channel_number=channel_number,
            value=value,
        )

    def manual_override_output(self, message: str | tuple) -> None:
        """Manually overrides an output channel.

        Args:
            message (str | tuple): The override message string or tuple.
        """
        channel_name, channel_number, value = parse_output_to_tuple_override(message)

        self.bpod_hardware.manual_override(
            channel_type=Bpod.ChannelTypes.OUTPUT,
            channel_name=channel_name,
            channel_number=channel_number,
            value=value,
        )

    def led(self, i: int, close: bool = False) -> None:
        """Triggers an LED in a separate thread.

        Args:
            i (int): LED index.
            close (bool): Whether to close connection after triggered.
        """
        thread = threading.Thread(
            target=self.led_thread,
            args=(
                i,
                close,
            ),
        )
        thread.start()

    def led_thread(self, i: int, close: bool) -> None:
        """Thread function to blink an LED.

        Args:
            i (int): LED index.
            close (bool): Whether to close connection after.
        """
        port = "PWM" + str(i)
        self.manual_override_output((port, 255))
        time.sleep(1)
        self.manual_override_output((port, 0))
        if close:
            self.close()

    def water(self, i: int, close: bool = False) -> None:
        """Triggers a water valve in a separate thread.

        Args:
            i (int): Valve index.
            close (bool): Whether to close connection.
        """
        thread = threading.Thread(
            target=self.water_thread,
            args=(
                i,
                close,
            ),
        )
        thread.start()

    def water_thread(self, i: int, close: bool) -> None:
        """Thread function to open and close a water valve.

        Args:
            i (int): Valve index.
            close (bool): Whether to close connection.
        """
        self.manual_override_output("Valve" + str(i))
        time.sleep(1)
        self.manual_override_output("Valve" + str(i) + "Off")
        if close:
            self.close()

    def poke(self, i: int, close: bool = False) -> None:
        """Simulates a poke event in a separate thread.

        Args:
            i (int): Poke port index.
            close (bool): Whether to close connection.
        """
        thread = threading.Thread(
            target=self.poke_thread,
            args=(
                i,
                close,
            ),
        )
        thread.start()

    def poke_thread(self, i: int, close: bool) -> None:
        """Thread function to simulate poke entry and exit.

        Starts with an Out: a port with nothing connected reads as In, so a
        bare In would not change it and only the Out would be registered.
        With a port that is already Out, the first Out does nothing.

        Args:
            i (int): Poke port index.
            close (bool): Whether to close connection.
        """
        self.manual_override_input("Port" + str(i) + "Out")
        time.sleep(0.01)
        self.manual_override_input("Port" + str(i) + "In")
        time.sleep(0.1)
        self.manual_override_input("Port" + str(i) + "Out")
        if close:
            self.close()

    def clean(self) -> None:
        """Runs a cleanup state machine that exits immediately."""
        self.add_state(
            state_name="End",
            state_timer=0,
            state_change_conditions={"Tup": "exit"},
            output_actions=[],
        )
        self.send_and_run_state_machine()

    def stop(self) -> None:
        """Stops the trial running on the Bpod, if there is one, and the task
        thread with it (pybpodapi ends it when it receives the kill).

        No more state machines are run on this connection, but it stays open,
        so the task's close() can still change the outputs of the Bpod:
        TaskBase.disconnect_and_save closes it after close(). Without a trial
        running, the kill is never read: a state machine run afterwards would
        take it, and it ends the thread it runs in.
        """
        self.bpod_hardware.skip_all_trials = True
        self.softcode_to_bpod.kill()

    def close(self) -> None:
        """Closes the Bpod connection."""
        self.connected = False
        try:
            self.bpod_hardware.close()
        except AttributeError:
            pass


bpod = BpodController()
