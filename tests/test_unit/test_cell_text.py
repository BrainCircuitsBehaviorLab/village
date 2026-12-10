import numpy as np
import pandas as pd
import pytest

from village.scripts.utils import cell_text


@pytest.mark.parametrize("value", [np.nan, np.float64("nan"), None, pd.NA, pd.NaT])
def test_missing_values_are_empty(value):
    assert cell_text(value) == ""


@pytest.mark.parametrize(
    ("value", "text"),
    [(0, "0"), (1.5, "1.5"), ("Port1In", "Port1In"), ("", ""), (True, "True")],
)
def test_single_values(value, text):
    assert cell_text(value) == text


def test_lists_of_the_session_in_progress_as_in_the_csv():
    """The session in progress, as TaskBase builds it: its states, events and
    ordered_list_of_events are lists, which were shown empty when they had
    more than one element (pd.isna of a list raised). Shown as the CSV saves
    them."""
    row = {
        "STATE_a_START": [1.5],
        "Tup": [0.1, 1.2, 1.5],
        "ordered_list_of_events": ["Tup", "Port1In", "Tup"],
        "STATE_b_START": [float("nan")],
        "water": 0,
    }
    session_df = pd.concat([pd.DataFrame(), pd.DataFrame([row])], ignore_index=True)

    texts = [cell_text(session_df.iat[0, c]) for c in range(session_df.shape[1])]

    assert texts == [
        "[1.5]",
        "[0.1, 1.2, 1.5]",
        "['Tup', 'Port1In', 'Tup']",
        "[nan]",
        "0",
    ]
    csv_row = session_df.to_csv(sep=";", index=False).splitlines()[1]
    assert texts == csv_row.split(";")
