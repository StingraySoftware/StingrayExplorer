"""Two disjoint RXTE windows, much shorter than one millisecond."""

from models.event_selection import EventSelection
from services.event_selection import apply_event_selection


def inspection_windows(events):
    times = events.time
    return [(float(times[a]), float(times[b])) for a, b in ((2, 3), (4, 7))]


def add_inspection(state):
    events = state.get_event_data("m82")
    selection = EventSelection(time_intervals=inspection_windows(events))
    state.add_event_data("inspection", apply_event_selection(events, selection))
