"""RXTE PCA measurement requests shared by the API and live renderer checks."""


def correlation_cases(state):
    source = state.get_event_data("m82")
    for name, band in (("soft", (0, 64)), ("hard", (64, 256))):
        selected = source.filter_energy_range(band, use_pi=True)
        selected.gti = source.gti.copy()
        state.add_event_data(name, selected)
    identity = state.get_event_identity("m82")
    auto = dict(
        event_list_name="m82",
        expected_dataset_id=identity,
        dt=0.1,
        mode="same",
        norm="none",
    )
    pair = dict(
        event_list_1_name="soft",
        event_list_2_name="hard",
        expected_dataset_ids=[
            state.get_event_identity(name) for name in ("soft", "hard")
        ],
        dt=0.1,
        mode="same",
        norm="none",
    )
    return {
        "auto": dict(auto, dt=2),
        "normalized": dict(auto, dt=2, norm="variance"),
        "cross": dict(pair, dt=2),
        "undefined": dict(pair, dt=32, norm="variance"),
        "fine": dict(auto, dt=0.05),
        "stored": dict(auto, output_name="acf kept"),
        "pair": pair,
        "split": dict(
            pair,
            event_list_1_name="m82",
            event_list_2_name="m82",
            expected_dataset_ids=[identity, identity],
            selection_1=dict(energy_range=[0.5, 2]),
            selection_2=dict(energy_range=[2, 10]),
        ),
    }
