"""Independent C2 controls for history, ceiling enforcement and source outcomes."""

import json
import sys

from pytest_admission.ratchet import latest_records
from pytest_admission.timing import TierKey, TierRecord, dump_record, load_records


KEY = TierKey("reference", "serial", False)


def _write_observation(directory, number, *, commit="subject", seconds=120):
    record = TierRecord("D", KEY, str(number), commit, number, True, seconds, 1, seconds)
    path = directory / f"tier-record-{number}.json"
    path.write_text(dump_record(record), encoding="utf-8")
    return path


def test_unmeasured_tolerance_cannot_disguise_a_ceiling_raise(contract_project):
    project, commit = contract_project
    project.makepyprojecttoml('''
[tool.pytest-admission.ceilings]
path = "ceilings.json"
[tool.pytest-admission.tier_records]
directory = "timing"
''')
    ceilings = project.path / "ceilings.json"
    row = {"tier": "D", "host": KEY.host, "execution_mode": KEY.execution_mode,
           "solver_present": False, "seconds": 100, "tolerance": 0, "rulings": []}
    ceilings.write_text(json.dumps({"ceilings": [row]}), encoding="utf-8")
    base = commit()
    state = project.path / "timing"
    state.mkdir()
    for number in range(1, 6):
        _write_observation(state, number, commit=base)

    # All five observed costs are 120. Neither 99 nor a spread of 100 is
    # derived from those runs. The edit increases the refusal threshold to 199.
    row.update(seconds=99, tolerance=100)
    ceilings.write_text(json.dumps({"ceilings": [row]}), encoding="utf-8")
    result = project.run(sys.executable, "-m", "pytest_admission.cli", "ratchet", "--base", base,
                         "--tier", "D", "--host", KEY.host, "--execution-mode", KEY.execution_mode)
    assert result.ret == 1, result.stdout.str()


def test_repeated_copy_does_not_erase_a_completed_observation(tmp_path):
    history = tmp_path / "history"
    current = tmp_path / "current"
    history.mkdir()
    current.mkdir()
    for number in range(1, 5):
        _write_observation(history, number)
    uploaded = _write_observation(history, 5)
    (current / uploaded.name).write_bytes(uploaded.read_bytes())

    runs = latest_records(load_records([current, history]), "D", KEY)
    assert [run.run_id for run in runs] == ["5", "4", "3", "2", "1"]


def test_earlier_pytest_step_still_contributes_the_job_outcome(contract_project, monkeypatch):
    project, commit = contract_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
[tool.pytest-admission.tier_records]
directory = "timing"
[[tool.pytest-admission.jobs]]
name = "ci"
sources = [{workflow="ci.yml", job="checks"}]
''')
    (project.path / "ci.yml").write_text('''
jobs:
  checks:
    steps:
      - run: pytest test_first.py
      - run: pytest test_second.py
''', encoding="utf-8")
    (project.path / "admission_record.json").write_text(
        json.dumps({"unmarked_tests": 2, "gaps": []}), encoding="utf-8",
    )
    project.makepyfile(test_first='''
import os
import pytest

@pytest.mark.skipif(os.environ.get("RUN_FIRST") != "yes", reason="optional environment")
def test_first():
    assert os.environ["RUN_FIRST"] == "yes"
''', test_second='''
def test_second():
    assert 2 * 3 == 6
''')
    commit()
    monkeypatch.delenv("RUN_FIRST", raising=False)
    monkeypatch.setenv("PYTEST_ADMISSION_TIER", "D")
    monkeypatch.setenv("PYTEST_ADMISSION_WORKFLOW", "ci.yml")
    monkeypatch.setenv("PYTEST_ADMISSION_JOB", "checks")
    project.runpytest_subprocess("-p", "pytest_admission.plugin", "test_first.py").assert_outcomes(skipped=1)
    project.runpytest_subprocess("-p", "pytest_admission.plugin", "test_second.py").assert_outcomes(passed=1)

    result = project.run(sys.executable, "-m", "pytest_admission.cli", "check")
    assert (result.ret, result.stdout.str().strip()) == (
        1, "[outcomes] skipped in every selecting source: test_first.py::test_first",
    )
