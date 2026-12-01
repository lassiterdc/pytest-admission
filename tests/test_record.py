"""The record command collects without running and never raises the ratchet."""

import json
import sys

import pytest

from pytest_admission.record import parse_record


def command(project):
    return project.run(sys.executable, "-m", "pytest_admission.record", "record", "--root", str(project.path))


def test_record_initializes_from_collection_without_running_tests(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case='''
from pathlib import Path
import pytest
@pytest.fixture
def side_effect():
    Path("fixture-ran").touch()
@pytest.mark.parametrize("value", [1, 2])
def test_old(value, side_effect):
    Path("body-ran").touch()
''')
    (project.path / "admission_record.json").unlink()
    commit()
    assert command(project).ret == 0
    data = json.loads((project.path / "admission_record.json").read_text())
    assert data == {"unmarked_tests": 2, "simulation_listed": 0, "gaps": []}
    assert not (project.path / "fixture-ran").exists()
    assert not (project.path / "body-ran").exists()


def test_record_lowers_count_preserving_gap_set(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    path = project.path / "admission_record.json"
    path.write_text(json.dumps({"unmarked_tests": 2, "gaps": ["test_case.py::test_old"]}))
    commit()
    assert command(project).ret == 0
    assert json.loads(path.read_text()) == {"unmarked_tests": 1, "simulation_listed": 0, "gaps": ["test_case.py::test_old"]}


def test_record_cannot_raise_count(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_new(): pass")
    commit()
    path = project.path / "admission_record.json"
    before = path.read_bytes()
    result = command(project)
    assert result.ret == 1
    assert "may only fall" in result.stdout.str()
    assert path.read_bytes() == before


def test_check_collection_does_not_write_record(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    path = project.path / "admission_record.json"
    path.write_text('{"unmarked_tests": 2, "gaps": []}\n')
    before = path.read_bytes()
    commit()
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "--collect-only")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert path.read_bytes() == before


def test_ordinary_collection_does_not_write_record(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    path = project.path / "admission_record.json"
    path.write_text('{"unmarked_tests": 2, "gaps": []}\n')
    before = path.read_bytes()
    commit()
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "--collect-only")
    assert result.ret == 0
    assert path.read_bytes() == before


@pytest.mark.parametrize("source", ["def test_bad(: pass", 'import pytest\n@pytest.mark.contract("missing")\ndef test_bad(): pass'])
def test_failed_collection_does_not_write_record(contract_project, source):
    project, commit = contract_project
    project.makepyfile(test_case=source)
    path = project.path / "admission_record.json"
    before = path.read_bytes()
    commit()
    assert command(project).ret != 0
    assert path.read_bytes() == before


def test_record_empty_collection_writes_zero(contract_project):
    project, commit = contract_project
    path = project.path / "admission_record.json"
    path.write_text('{"unmarked_tests": 2, "gaps": []}\n')
    commit()
    assert command(project).ret == 0
    assert json.loads(path.read_text())["unmarked_tests"] == 0


@pytest.mark.parametrize("text", ['{}', '{"unmarked_tests": true}', '{"unmarked_tests": -1}', '{"unmarked_tests": 1, "gaps": 3}', 'invalid'])
def test_malformed_record_refused(text):
    with pytest.raises(pytest.UsageError, match="record"):
        parse_record(text, "record.json")


@pytest.mark.parametrize("listed", [True, -1, "1", None], ids=["bool", "negative", "string", "null"])
def test_malformed_simulation_count_refused(listed):
    with pytest.raises(pytest.UsageError, match="simulation_listed"):
        parse_record(json.dumps({"unmarked_tests": 0, "simulation_listed": listed}), "record.json")


def test_record_requires_configuration(admission_project):
    result = command(admission_project)
    assert result.ret == 1
    assert "requires registry and record" in result.stdout.str()


def configure_gaps(project):
    project.makepyprojecttoml('''
[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
[[tool.pytest-admission.jobs]]
name = "fast"
sources = [{workflow="ci.yml", job="unit"}]
''')
    (project.path / "ci.yml").write_text("jobs:\n  unit:\n    steps:\n      - run: pytest -k selected\n")
    project.makepyfile(test_case='''
def test_selected():
    raise AssertionError("must only collect")
def test_gap():
    raise AssertionError("must only collect")
''')


def test_record_initializes_commits_and_lowers_selection_gaps(contract_project):
    project, commit = contract_project
    configure_gaps(project)
    path = project.path / "admission_record.json"
    path.unlink()
    commit()
    assert command(project).ret == 0
    assert json.loads(path.read_text()) == {
        "unmarked_tests": 2, "simulation_listed": 0, "gaps": ["test_case.py::test_gap"],
    }
    commit()
    checked = project.run(sys.executable, "-m", "pytest_admission.cli", "check")
    assert checked.ret == 0
    (project.path / "ci.yml").write_text("jobs:\n  unit:\n    steps:\n      - run: pytest\n")
    assert command(project).ret == 0
    assert json.loads(path.read_text())["gaps"] == []


def test_record_refuses_added_gap_without_increasing_counts(contract_project):
    project, commit = contract_project
    configure_gaps(project)
    path = project.path / "admission_record.json"
    path.write_text('{"unmarked_tests": 2, "simulation_listed": 0, "gaps": []}\n')
    commit()
    before = path.read_bytes()
    result = command(project)
    assert result.ret == 1
    assert "may not add gaps: test_case.py::test_gap" in result.stdout.str()
    assert path.read_bytes() == before


def test_check_missing_committed_record_names_initializer(contract_project):
    project, commit = contract_project
    configure_gaps(project)
    (project.path / "admission_record.json").unlink()
    commit()
    result = project.run(sys.executable, "-m", "pytest_admission.cli", "check")
    assert result.ret == 1
    assert "run pytest-admission record and commit it" in result.stdout.str()
