"""AC-1.10: ordinary and source sessions install only the runtime refusal."""

import sys

import pytest


@pytest.mark.parametrize("source_mode", [False, True], ids=["ordinary", "source"])
def test_collection_has_no_checks_or_subprocesses(admission_project, monkeypatch, source_mode):
    project = admission_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch"]
launch_executables = ["admission-launch-stub"]
registry = "contracts.toml"
record = "admission_record.json"
[[tool.pytest-admission.jobs]]
name = "unit"
sources = [{workflow="ci.yml", job="unit"}]
''')
    # These are deliberately invalid check inputs, not invalid configuration.
    (project.path / "contracts.toml").write_text("contracts = ['unused']")
    (project.path / "admission_record.json").write_text('{"unmarked_tests": 0, "gaps": []}')
    (project.path / "ci.yml").write_text("jobs:\n  unit:\n    steps:\n      - run: pytest\n")
    project.makepyfile(test_sink='''
from launch_site import launch

def test_unlisted():
    launch()
''')
    project.makeconftest('''
import os
import subprocess
import sys
import pytest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

if os.environ.get("FORBID_SESSION_SUBPROCESSES"):
    def forbidden(*args, **kwargs):
        raise AssertionError("ordinary/source session started a subprocess")

    # Forbid subprocesses throughout collection only. Test bodies then run with the
    # real Popen, so the launch-scoped refusal is what stops the sink's launch.
    @pytest.hookimpl(wrapper=True)
    def pytest_collection():
        original = subprocess.Popen
        subprocess.Popen = forbidden
        try:
            return (yield)
        finally:
            subprocess.Popen = original
''')
    monkeypatch.setenv("FORBID_SESSION_SUBPROCESSES", "1")
    options = ["--admission-source"] if source_mode else []
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "--collect-only", "-q", *options)
    assert result.ret == 0
    assert not (project.path / ".pytest_cache" / "admission").exists()
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q", *options)
    result.assert_outcomes(failed=1)
    assert "refused launch admission-launch-stub in sink launch_site:launch" in result.stdout.str()
    assert not (project.path / "launched.txt").exists()
    assert not (project.path / ".pytest_cache" / "admission").exists()

    # The command on this same project still performs admission.
    monkeypatch.delenv("FORBID_SESSION_SUBPROCESSES")
    result = project.run(sys.executable, "-m", "pytest_admission.cli", "check")
    assert result.ret == 1
    assert "[simulation]" in result.stdout.str()
    assert "test_sink.py::test_unlisted" in result.stdout.str()
