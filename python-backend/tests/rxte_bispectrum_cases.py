"""Complete exposure and noncontiguous RXTE PCA time selections."""

from models.event_selection import EventSelection
from services.event_selection import apply_event_selection


def bispectrum_cases(state):
    events = state.get_event_data("m82")
    start = float(events.gti[0, 0])
    selection = EventSelection(
        time_intervals=[
            (start, start + 32),
            (start + 48, start + 80),
        ]
    )
    state.add_event_data("gapped", apply_event_selection(events, selection))
    return {
        name: dict(
            event_list_name=name,
            expected_dataset_id=state.get_event_identity(name),
            dt=0.001,
            maxlag=4,
            scale="unbiased",
            window="uniform",
        )
        for name in ("m82", "gapped")
    }
