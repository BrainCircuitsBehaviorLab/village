import logging

logger = logging.getLogger(__name__)


class Conditions:
    def __init__(self, max_states, n_conditions):
        self.matrix = [[] for i in range(max_states)]
        self.values = [0] * n_conditions
        self.channels = [0] * n_conditions

        # True for every condition configured with set_condition (a condition
        # on input channel 0 cannot be told apart by its channel)
        self.is_set = [False] * n_conditions

        self.max_size = n_conditions

    def get_max_index_used(self):
        """Index of the last condition configured, or None."""
        for i in range(self.max_size - 1, -1, -1):
            if self.is_set[i] or self.channels[i] != 0:
                return i

        return None
