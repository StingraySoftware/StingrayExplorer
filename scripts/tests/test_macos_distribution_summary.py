"""Check public summary boundaries with complete, genuine stage evidence."""

import json
from pathlib import Path

import pytest

import qualification_artifacts  # noqa: F401

pytest_plugins = ("qualification_artifacts",)


@pytest.mark.parametrize(
    ("mode", "signature_type", "requires_signing"),
    [
        ("rehearsal", "ad-hoc", True),
        ("distribution", "developer-id-application", False),
    ],
)
def test_only_public_fields_survive_summary(
    prior_stage, mode, signature_type, requires_signing
):
    import macos_distribution_summary as summary

    stage, qualification = prior_stage(mode)
    private_path = stage["binding"]["app"]
    public = summary.public_summary(stage, qualification)
    rendered = json.dumps(public)

    assert private_path not in rendered and "attempt_history" not in rendered
    assert public["artifact"]["archive_sha256"] == stage["binding"]["archive_sha256"]
    assert public["signature_type"] == signature_type
    assert public["ready_to_publish"] is False
    assert "publication" in public["separate_release_gates"]
    assert (
        "developer_id_signing" in public["separate_release_gates"]
    ) is requires_signing


@pytest.mark.parametrize(
    "error_condition", ["mode", "archive", "missing-gate", "version"]
)
def test_mismatched_or_incomplete_evidence_is_rejected(
    prior_stage, request, error_condition
):
    import macos_distribution_summary as summary

    if error_condition == "archive":
        # The hash admission check comes after complete qualification. Use the
        # genuinely qualified historical stage, if preserved, for that case.
        stage, qualification = prior_stage("rehearsal")
        qualification["artifact"]["archive_sha256"] = stage["binding"][
            "manifest_sha256"
        ]
        rejection = "Qualification does not bind"
    else:
        import plistlib
        from macos_distribution_validation import collect_validation
        from release_version import macos_application_version

        artifact = request.getfixturevalue("artifact")
        with (artifact.app / "Contents/Info.plist").open("rb") as stream:
            version = macos_application_version(plistlib.load(stream))
        binding = {
            **artifact.binding,
            "version": version,
            "size": artifact.archive.stat().st_size,
        }
        stage = {"mode": binding["mode"], "binding": binding}
        qualification = collect_validation(artifact.run, binding=binding)
        assert qualification["status"] == "failed"
        if error_condition == "mode":
            qualification["mode"] = "distribution"
            rejection = "modes differ"
        elif error_condition == "missing-gate":
            assert summary.VALIDATION_GATES[-1] not in qualification["accepted_gates"]
            rejection = "complete passing local qualification"
        else:
            stage["binding"]["version"] = str(Path(stage["binding"]["app"]))
            rejection = "Invalid application version"

    with pytest.raises(ValueError, match=rejection):
        summary.public_summary(stage, qualification)
