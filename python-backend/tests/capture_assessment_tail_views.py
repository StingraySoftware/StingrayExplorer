"""Capture real M82/Cyg assessment projections for renderer tail regressions.

Run from python-backend with the test dependencies installed:
python -B -m tests.capture_assessment_tail_views /path/to/new/tail-views.json
The measured PSD selections and actual posterior/refit protocols are reused
from the independent assessment science and persistence regressions.
"""

import argparse
import json
from pathlib import Path

import stingray

from services.assessment_products import (
    build_psd_assessment_record,
    psd_assessment_projection,
)
from services.assessment_service import AssessmentService
from services.project_service import _validate_renderer_assessments
from services.psd_assessment_math import assess_psd
from tests.mission_rxte import SHA256
from tests.test_assessment_persistence_export import (
    _failed_math,
    _make_assessment,
    _request,
    _state_with_parents,
)
from tests.test_psd_assessment_scientific import _cyg_band, _real_parent_inputs


def cyg_excess():
    null, alternative, posterior = _real_parent_inputs(*_cyg_band(), low_frequency=True)
    controls = {"simulations": 32, "seed": 59127, "starts": 1, "max_iterations": 200}
    result = assess_psd(null, alternative, posterior, **controls)
    record = build_psd_assessment_record(
        name="cyg-low-frequency-excess",
        backend_session_id=null["backend_session_id"],
        null_fit=null,
        alternative_fit=alternative,
        null_posterior=posterior,
        request_dict={
            "null_fit_name": null["name"],
            "expected_null_fit_id": null["result_id"],
            "alternative_fit_name": alternative["name"],
            "expected_alternative_fit_id": alternative["result_id"],
            "posterior_name": posterior["name"],
            "expected_posterior_id": posterior["result_id"],
            "output_name": "cyg-low-frequency-excess",
            **controls,
        },
        math_result=result,
    )
    return psd_assessment_projection(record)


def failed_refits():
    state = _state_with_parents(search=True)
    record = _make_assessment(
        state, name="m82-incomplete-calibration", math_result=_failed_math(1729)
    )
    return psd_assessment_projection(record)


def bounded_preview():
    state = _state_with_parents()
    requested = dict(
        _request(state, "m82-bounded-calibration"),
        simulations=513,
        max_iterations=100,
        starts=1,
    )
    result = AssessmentService(state).assess(requested)
    assert result["success"], result
    record = state.get_analysis_result("m82-bounded-calibration")
    assert record is not None
    view = psd_assessment_projection(record)
    assert len(record["trials"]["index"]) == 513 and len(view["trials"]["index"]) == 512
    return view


def historical():
    path = Path(__file__).resolve().parents[2] / "src/test/rxteAssessment.json"
    captured = json.loads(path.read_text(encoding="utf-8"))
    assert captured["sha256"] == SHA256
    renderer = {"PSD Assessment": captured["assessment"]}
    # This is the actual project-reopen validation step with no canonical
    # assessment product present, as in a historical display-only workspace.
    _validate_renderer_assessments(renderer, analyses={})
    assert not renderer["PSD Assessment"]["result"]["display"][
        "full_calibration_verified"
    ]
    return renderer["PSD Assessment"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    result = {
        "stingray": stingray.__version__,
        "m82_observation_sha256": SHA256,
        "cyg": cyg_excess(),
        "failed_refits": failed_refits(),
        "bounded_preview": bounded_preview(),
        "historical": historical(),
    }
    with options.destination.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


if __name__ == "__main__":
    main()
