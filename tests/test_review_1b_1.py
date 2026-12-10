"""Reviewer probes for chunk 1b.1: the jobs command and the list job source."""

import json
import sys

import pytest

from pytest_admission.config import read_config


POPULATION = """
def test_a(): pass
def test_b(): pass
def test_c(): pass
"""


def cli(project, *args):
    return project.run(sys.executable, "-m", "pytest_admission.cli", *args)


def toml(*jobs):
    text = '[tool.pytest-admission]\nregistry = "contracts.toml"\nrecord = "admission_record.json"\n'
    for name, sources in jobs:
        text += f'\n[[tool.pytest-admission.jobs]]\nname = "{name}"\nsources = [{sources}]\n'
    return text


@pytest.fixture
def project(contract_project):
    project, commit = contract_project
    project.makepyfile(test_population=POPULATION)
    return project, commit


def test_list_with_workflow_key_is_refused_naming_the_key(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest-admission]\n[[tool.pytest-admission.jobs]]\nname = "x"\n'
        'sources = [{ list = "n.txt", workflow = "ci.yml" }]\n')
    with pytest.raises(pytest.UsageError, match=r"workflow"):
        read_config(tmp_path)


def test_only_list_jobs_need_no_workflow(project):
    p, commit = project
    (p.path / "n.txt").write_text("# header\ntest_population.py::test_a\n\ntest_population.py::test_c\n")
    p.makepyprojecttoml(toml(("cluster", '{ list = "n.txt" }')))
    commit()
    result = cli(p, "jobs")
    assert result.ret == 0
    assert json.loads(result.stdout.str()) == {
        "test_population.py::test_a": ["cluster"],
        "test_population.py::test_b": [],
        "test_population.py::test_c": ["cluster"],
    }


def test_python_list_format(project):
    p, commit = project
    (p.path / "n.py").write_text('NODES = ["test_population.py::test_b"]\n')
    p.makepyprojecttoml(toml(("cluster", '{ list = "n.py", field = "NODES" }')))
    commit()
    mapping = json.loads(cli(p, "jobs").stdout.str())
    assert mapping["test_population.py::test_b"] == ["cluster"]
    assert mapping["test_population.py::test_a"] == []


def test_missing_list_file_fails_on_stderr_only(project):
    p, commit = project
    p.makepyprojecttoml(toml(("cluster", '{ list = "absent.txt" }')))
    commit()
    result = cli(p, "jobs")
    assert result.ret == 1
    assert result.stdout.str().strip() == ""
    assert "absent.txt" in result.stderr.str()


def test_empty_collection_prints_an_empty_object(contract_project):
    p, commit = contract_project
    p.makepyprojecttoml(toml())
    commit()
    result = cli(p, "jobs")
    assert result.ret == 0
    assert json.loads(result.stdout.str()) == {}


def test_stale_list_entry_selects_nothing_and_does_not_fail(project):
    p, commit = project
    (p.path / "n.txt").write_text("test_population.py::test_gone\ntest_population.py::test_a\n")
    p.makepyprojecttoml(toml(("cluster", '{ list = "n.txt" }')))
    commit()
    result = cli(p, "jobs")
    assert result.ret == 0
    assert json.loads(result.stdout.str())["test_population.py::test_a"] == ["cluster"]


def test_check_with_tier_records_and_list_job_runs(project):
    p, commit = project
    (p.path / "n.txt").write_text("test_population.py::test_a\n")
    p.makepyprojecttoml(
        toml(("cluster", '{ list = "n.txt" }'))
        + '\n[tool.pytest-admission.tier_records]\ndirectory = "timing"\n'
    )
    (p.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": 3, "gaps": [
        "test_population.py::test_b", "test_population.py::test_c"]}))
    commit()
    result = cli(p, "check")
    assert result.ret == 0, result.stdout.str() + result.stderr.str()


def test_record_with_list_job_excludes_listed_nodes_from_gaps(project):
    p, commit = project
    (p.path / "n.txt").write_text("test_population.py::test_a\n")
    p.makepyprojecttoml(toml(("cluster", '{ list = "n.txt" }')))
    (p.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": 3, "gaps": [
        "test_population.py::test_a", "test_population.py::test_b", "test_population.py::test_c"]}))
    commit()
    result = cli(p, "record")
    assert result.ret == 0, result.stdout.str() + result.stderr.str()
    gaps = json.loads((p.path / "admission_record.json").read_text())["gaps"]
    assert gaps == ["test_population.py::test_b", "test_population.py::test_c"]
