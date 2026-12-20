"""The repository must never track local assistant or reference material."""

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/check_repository_hygiene.py"

@pytest.fixture()
def git_subprocesses(request):
    if request.config.getoption("--qualification-no-git"):
        pytest.skip("Git subprocesses disabled for this qualification run")
    if shutil.which("git") is None:
        pytest.skip("needs git")


def _git(repository, *args):
    subprocess.run(
        ["git", "-C", str(repository), *args],
        check=True,
        capture_output=True,
    )


def _repository(tmp_path, tracked_files):
    _git(tmp_path, "init", "-q")
    for relative_path in tracked_files:
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("content\n", encoding="utf-8")
        _git(tmp_path, "add", "--force", relative_path)
    return tmp_path


def _check(repository):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repository", str(repository)],
        capture_output=True,
        text=True,
    )


def test_clean_repository_passes(tmp_path, git_subprocesses):
    result = _check(_repository(tmp_path, ["README.md", "docs/claude.txt"]))

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "private_path",
    [
        "AI_DOCS/guide.md",
        ".claude/settings.local.json",
        "ai_docs/notes.md",
        "nested/AI_DOCS/notes.md",
        "nested/.claude/launch.json",
    ],
)
def test_tracked_private_material_fails_and_is_named(
    tmp_path, private_path, git_subprocesses
):
    result = _check(_repository(tmp_path, ["README.md", private_path]))

    assert result.returncode == 1
    assert private_path in result.stderr


def test_this_repository_tracks_no_private_material(git_subprocesses):
    result = _check(ROOT)

    assert result.returncode == 0, result.stderr


def test_ci_runs_the_hygiene_check():
    workflow = (ROOT / ".github/workflows/cross-platform.yml").read_text(
        encoding="utf-8"
    )

    assert "python scripts/check_repository_hygiene.py" in workflow


def test_qualification_guard_allows_real_python_and_refuses_git():
    # Install the same guard in a disposable process so ordinary test runs do
    # not permanently prohibit Git for other tests in this module.
    code = """
import os
import shutil
import subprocess
import sys

sys.path.insert(0, sys.argv[1])
from conftest import _refuse_git
sys.addaudithook(_refuse_git)

child = subprocess.run(
    [sys.executable, '-c', 'print("qualification child")'],
    check=True, capture_output=True, text=True, timeout=30,
)
assert child.stdout.strip() == 'qualification child'

def assert_git_refused(command, **kwargs):
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=30, **kwargs)
    except PermissionError as error:
        assert str(error) == 'Git is disabled for this qualification run', str(error)
    else:
        raise AssertionError('The qualification guard allowed a direct Git subprocess')

assert_git_refused(['git', '--version'])
assert_git_refused(['GIT.EXE', '--version'])
assert_git_refused(['git', '--version'], executable='git')
git = shutil.which('git')
if git:
    assert_git_refused([git, '--version'])
    if os.name == 'nt':
        assert_git_refused(f'"{git}" --version')

if os.name == 'nt':
    # A quoted Windows executable with a separate argument containing spaces.
    quoted = subprocess.run(
        f'"{sys.executable}" -c "import sys; print(sys.argv[1])" "argument with spaces"',
        check=True, capture_output=True, text=True, timeout=30,
    )
    assert quoted.stdout.strip() == 'argument with spaces'
"""
    completed = subprocess.run(
        [sys.executable, "-B", "-c", code, str(Path(__file__).parent)],
        capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
