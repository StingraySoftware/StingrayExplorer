"""Timing form requests for the two measured RXTE bands in correlation_cases."""


def timing_cases(state):
    pair = dict(
        event_list_1_name="soft",
        event_list_2_name="hard",
        expected_dataset_ids=[state.get_event_identity(k) for k in ("soft", "hard")],
    )
    return {
        "coherence": {
            "raw": dict(pair, dt=0.5, segment_size=8),
            "intrinsic": dict(pair, dt=1, segment_size=8),
            "compact": dict(pair, dt=2, segment_size=8),
            "iterate": dict(
                pair,
                dt=1,
                segment_size=8,
                intrinsic_adjust_bias=True,
                output_name="Run 17",
            ),
        },
        "time-lags": {
            "lags": dict(pair, dt=0.5, segment_size=8, output_name="Lag 17"),
            "single": dict(pair, dt=1, spectrum_type="single", freq_range=[0.1, 0.2]),
        },
    }
