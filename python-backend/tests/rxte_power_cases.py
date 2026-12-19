"""Exact RXTE requests shared by the desktop and numerical checks."""


def add_difference_curve(state_manager):
    """Measured M82 light curve whose propagated errors are non-Poisson."""
    from tests.mission_rxte import observed_window
    from services.curve_transforms import CurveTransformRequest, CurveTransformService

    # Disjoint PI selections exercise the two-curve variance propagation.
    # This control band is not an estimate of the astronomical background.
    for name, band in (("soft", (0, 64)), ("hard", (64, 256))):
        state_manager.add_lightcurve_data(
            name, observed_window(pi=band).to_lc(dt=1 / 16)
        )
    transform = CurveTransformService(state_manager).run(
        CurveTransformRequest(
            name="soft",
            expected_result_id=state_manager.get_lightcurve_identity("soft"),
            second_name="hard",
            second_result_id=state_manager.get_lightcurve_identity("hard"),
            method="subtract_background",
            background_scale=0.25,
            output_name="lc",
        )
    )
    assert transform["success"], transform["message"]
    assert state_manager.get_lightcurve_data("lc").err_dist == "gauss"
    return state_manager.get_lightcurve_data("lc")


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


def single_request(dataset_id, name, norm="leahy"):
    return dict(
        event_list_name="m82",
        expected_dataset_id=dataset_id,
        dt=0.06250001,
        norm=norm,
        output_name=name,
    )


def allowed_power_requests(state, action):
    """Restrict the private loopback service to measured cases and live identities."""
    if action == "power-spectrum":
        dataset = state.get_event_identity("m82")
        requests = [single_request(dataset, name) for name in (
            "m82_hold", "m82_next", "m82_ps", "m82_norm", "m82_log", "m82_signed", "m82_again", "m82_restart",
            "m82_limits", "m82_weak", "m82_units", "m82_draft",
        )]
        requests.append(single_request(dataset, "m82_ps", "frac"))
        requests.append(single_request(dataset, "m82_again", "frac"))
        requests.append(dict(single_request(dataset, "m82_band"), selection=dict(energy_range=[2, 10])))
        curve_id = state.get_lightcurve_identity("m82_lc")
        if curve_id:
            requests.append(dict(lightcurve_name="m82_lc", expected_lightcurve_id=curve_id, norm="leahy"))
        for name, norm, target in (("cyg", "frac", "cyg_frac"), ("lc", "leahy", "diff_ps")):
            if identity := state.get_lightcurve_identity(name):
                requests.append(dict(
                    lightcurve_name=name, expected_lightcurve_id=identity, norm=norm, output_name=target,
                ))
        return requests

    def parent(name):
        product = state.get_spectrum_data(name)
        if product is None:
            return None
        return dict(name=name, expected_result_id=product.result_identity["result_id"])

    requests = []
    averaged = parent("m82_aps")
    if averaged:
        payload = toolkit_requests(averaged["expected_result_id"]).get(action)
        if payload:
            requests.append(payload)
    if action == "renormalize" and (source := parent("m82_norm")):
        requests.append(dict(**source, norm="frac", output_name="m82_norm_frac"))
    if action == "rebin":
        for name, factor, log, dest in (
            ("m82_log", .02, True, "m82_variable"),
            ("m82_norm_frac", 4, False, "m82_four"),
            ("m82_four", 2, False, "m82_eight"),
        ):
            if source := parent(name):
                requests.append(dict(**source, rebin_factor=factor, log=log, output_name=dest))
    if action == "subtract-white-noise" and (source := parent("m82_signed")):
        requests.append(dict(**source, output_name="m82_signed_nsub"))
    if action == "white-noise-level" and (source := parent("m82_ps")):
        requests.append(source)
    if source := parent("m82_limits"):
        if action == "band-rms":
            requests.extend([
                dict(**source, min_freq=8, max_freq=10, noise="custom", noise_level=1.95),
                dict(**source, min_freq=4, max_freq=6, noise="custom", noise_level=1.95),
            ])
        if action == "modulation-upper-limit":
            requests.extend([
                dict(**source, min_freq=8, max_freq=10, confidence=.95),
                dict(**source, min_freq=.25, max_freq=1, confidence=.95),
            ])
    if action == "modulation-upper-limit" and (source := parent("m82_restart")):
        requests.append(dict(**source, confidence=.95))
    if action == "white-noise-level" and (source := parent("m82_hold")):
        requests.append(source)
    if source := parent("diff_ps"):
        if action == "white-noise-level":
            requests.append(source)
        if action == "subtract-white-noise":
            requests.append(dict(**source, output_name="diff_ps_nsub", level=1.9))
    if source := parent("cyg_frac"):
        if action == "modulation-upper-limit":
            requests.append(dict(**source, confidence=.95))
    if action == "renormalize" and (source := parent("m82_units")):
        requests.append(dict(**source, norm="abs", output_name="m82_units_abs"))
    if action == "renormalize" and (source := parent("m82_draft")):
        requests.append(dict(**source, norm="frac", output_name="m82_draft_frac"))
    if source := parent("m82_weak"):
        if action == "white-noise-level":
            requests.append(source)
        if action == "modulation-upper-limit":
            requests.append(dict(**source, min_freq=6.493, max_freq=6.497, confidence=.95))
    if action == "significant-powers":
        for name in ("m82_ps", "m82_band", "m82_hold", "cyg_frac", "diff_ps"):
            if source := parent(name):
                for correct in (True, False):
                    requests.append(dict(**source, threshold=0.01, trial_correction=correct))
    return requests
