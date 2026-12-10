"""The jobs command reports, per collected node, the jobs whose sources select it."""

import json
import sys

import pytest


WORKFLOW = """jobs:
  fast:
    steps:
      - run: python -m pytest test_population.py -k "shared or fast_only"
  slow:
    steps:
      - run: python -m pytest test_population.py -k "shared or slow_only"
"""

POPULATION = """
def test_shared(): pass
def test_fast_only(): pass
def test_slow_only(): pass
def test_gap(): pass
"""


def config(slow_workflow="ci.yml"):
    return f"""[tool.pytest-admission]
[[tool.pytest-admission.jobs]]
name = "laptop"
sources = [{{workflow = "{slow_workflow}", job = "slow"}}]
[[tool.pytest-admission.jobs]]
name = "hosted"
sources = [{{workflow = "ci.yml", job = "fast"}}, {{workflow = "ci.yml", job = "slow"}}]
[[tool.pytest-admission.jobs]]
name = "fast-only"
sources = [{{workflow = "ci.yml", job = "fast"}}]
"""


def run_jobs(project):
    return project.run(sys.executable, "-m", "pytest_admission.cli", "jobs")


@pytest.fixture
def jobs_project(admission_project):
    project = admission_project
    project.makepyfile(test_population=POPULATION)
    (project.path / "ci.yml").write_text(WORKFLOW)
    return project


def test_each_node_maps_to_exactly_the_jobs_that_select_it(jobs_project):
    jobs_project.makepyprojecttoml(config())
    result = run_jobs(jobs_project)
    assert result.ret == 0
    assert json.loads(result.stdout.str()) == {
        "test_population.py::test_fast_only": ["fast-only", "hosted"],
        "test_population.py::test_gap": [],
        "test_population.py::test_shared": ["fast-only", "hosted", "laptop"],
        "test_population.py::test_slow_only": ["hosted", "laptop"],
    }


def test_project_without_jobs_maps_every_node_to_no_job(jobs_project):
    jobs_project.makepyprojecttoml("[tool.pytest-admission]\n")
    result = run_jobs(jobs_project)
    assert result.ret == 0
    mapping = json.loads(result.stdout.str())
    assert len(mapping) == 4
    assert all(jobs == [] for jobs in mapping.values())


def test_unreadable_source_fails_with_diagnostics_on_stderr_only(jobs_project):
    jobs_project.makepyprojecttoml(config(slow_workflow="missing.yml"))
    result = run_jobs(jobs_project)
    assert result.ret == 1
    assert result.stdout.str().strip() == ""
    assert any(line.startswith("[selection]") and "missing.yml" in line for line in result.stderr.str().splitlines())
