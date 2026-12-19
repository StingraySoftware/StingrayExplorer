"""Exact RXTE requests shared by the desktop and numerical checks."""


def averaged_request(dataset_id):
    return dict(
        event_list_name="m82",
        expected_dataset_id=dataset_id,
        dt=0.06250001,
        segment_size=8.01,
        norm="frac",
        output_name="m82_aps",
    )


def toolkit_requests(result_id):
    source = dict(name="m82_aps", expected_result_id=result_id)
    return {
        "band-rms": dict(**source, min_freq=1, max_freq=3, noise="poisson"),
        "modulation-upper-limit": dict(**source, confidence=0.95),
        "subtract-white-noise": dict(**source, output_name="m82_aps_nsub"),
    }
