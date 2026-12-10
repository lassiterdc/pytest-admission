"""A list source selects the node IDs a declared list holds."""

import json
import sys

import pytest

from pytest_admission.config import ListSource, read_config
from pytest_admission.hand_kept import resolve_entries


def test_parent_selectors_select_children_and_nothing_else():
    nodes = [
        "t.py::C::test_a", "t.py::C::test_b", "t.py::CD::test_a",
        "t.py::test_p[1]", "t.py::test_p[2]", "t.py::test_pq", "t.py::test_p2",
        "t.py::test_exact",
    ]
    selected = resolve_entries(["t.py::C", "t.py::test_p", "t.py::test_exact"], nodes)
    assert selected == {"t.py::C::test_a", "t.py::C::test_b", "t.py::test_p[1]", "t.py::test_p[2]", "t.py::test_exact"}


@pytest.mark.parametrize("name,field,format", [
    pytest.param("nodes.toml", "node.id", "toml", id="toml"),
    pytest.param("nodes.py", "NODES", "python", id="python"),
    pytest.param("nodes.txt", None, "lines", id="lines"),
])
def test_format_follows_the_path_and_matches_hand_kept_reading(tmp_path, name, field, format):
    field_text = f', field = "{field}"' if field else ""
    (tmp_path / "pyproject.toml").write_text(f'''[tool.pytest-admission]
[[tool.pytest-admission.jobs]]
name = "cluster"
sources = [{{ list = "{name}"{field_text} }}]
''')
    (source,) = read_config(tmp_path).jobs[0].sources
    assert isinstance(source, ListSource)
    assert (source.declaration().format, source.declaration().field) == (format, field)


@pytest.mark.parametrize("source,key", [
    pytest.param('{ list = "nodes.toml" }', "jobs.sources.field", id="toml-needs-field"),
    pytest.param('{ list = "nodes.txt", field = "x" }', "jobs.sources.field", id="lines-forbids-field"),
    pytest.param('{ list = "nodes.txt", job = "unit" }', "jobs.sources.job", id="list-with-workflow-key"),
    pytest.param('{ list = "/abs/nodes.txt" }', "jobs.sources.list", id="absolute-path"),
])
def test_invalid_list_source_names_key(tmp_path, source, key):
    (tmp_path / "pyproject.toml").write_text(f'''[tool.pytest-admission]
[[tool.pytest-admission.jobs]]
name = "cluster"
sources = [{source}]
''')
    with pytest.raises(pytest.UsageError, match=key.replace(".", r"\.")):
        read_config(tmp_path)


WORKFLOW = """jobs:
  unit:
    steps:
      - run: python -m pytest test_population.py -k "shared or hosted_only"
"""

POPULATION = """
def test_shared(): pass
def test_hosted_only(): pass
def test_cluster_only(): pass
class TestGroup:
    def test_one(): pass
    def test_two(): pass
"""


def cli(project, *args):
    return project.run(sys.executable, "-m", "pytest_admission.cli", *args)


@pytest.fixture
def listed_project(contract_project):
    project, commit = contract_project
    project.makepyfile(test_population=POPULATION)
    (project.path / "ci.yml").write_text(WORKFLOW)
    # A parent selector and an exact ID, so the list also exercises selector resolution.
    (project.path / "cluster.toml").write_text(
        '[[node]]\nid = "test_population.py::test_shared"\n'
        '[[node]]\nid = "test_population.py::test_cluster_only"\n'
        '[[node]]\nid = "test_population.py::TestGroup"\n'
    )
    return project, commit


def jobs_config(extra_jobs=0):
    text = '''[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
'''
    for number in range(extra_jobs):
        text += f'''
[[tool.pytest-admission.jobs]]
name = "hosted{number}"
sources = [{{ workflow = "ci.yml", job = "unit" }}]
'''
    text += '''
[[tool.pytest-admission.jobs]]
name = "cluster"
sources = [{ list = "cluster.toml", field = "node.id" }]
'''
    return text


def test_jobs_command_maps_list_selection_beside_workflow_selection(listed_project):
    project, commit = listed_project
    project.makepyprojecttoml(jobs_config(extra_jobs=1))
    commit()
    result = cli(project, "jobs")
    assert result.ret == 0
    assert json.loads(result.stdout.str()) == {
        "test_population.py::TestGroup::test_one": ["cluster"],
        "test_population.py::TestGroup::test_two": ["cluster"],
        "test_population.py::test_cluster_only": ["cluster"],
        "test_population.py::test_hosted_only": ["hosted0"],
        "test_population.py::test_shared": ["cluster", "hosted0"],
    }


def test_list_source_as_sixth_job_closes_every_gap(listed_project):
    project, commit = listed_project
    (project.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": 5, "gaps": []}))
    project.makepyprojecttoml(jobs_config(extra_jobs=5))
    commit()
    assert cli(project, "check").ret == 0


def test_stage_two_refuses_a_node_the_list_does_not_hold(listed_project):
    project, commit = listed_project
    (project.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": 5, "gaps": []}))
    (project.path / "cluster.toml").write_text('[[node]]\nid = "test_population.py::test_shared"\n')
    project.makepyprojecttoml(jobs_config(extra_jobs=5))
    commit()
    result = cli(project, "check")
    assert result.ret == 1
    lines = result.stdout.str().splitlines()
    assert any("selection stage 2" in line and "test_cluster_only" in line for line in lines)
    assert not any("test_hosted_only" in line for line in lines)
