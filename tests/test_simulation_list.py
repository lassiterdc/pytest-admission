"""Exact file admissions and the downward-only entry-count record."""

import json
import sys

import pytest


def run(project, command, *args):
    return project.run(sys.executable, "-m", "pytest_admission.cli", command, *args)


def configure(project, entries, *, record_count=None):
    project.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch"]
launch_executables = ["admission-launch-stub"]
registry = "contracts.toml"
record = "admission_record.json"
simulation_lists = [{path="simulation.txt", format="lines"}]
''')
    project.makepyfile(test_case='''
import pytest
from launch_site import launch
@pytest.mark.parametrize("value", [1, 2])
def test_run(value):
    launch()
''')
    (project.path / "simulation.txt").write_text("\n".join(entries) + "\n")
    (project.path / "admission_record.json").write_text(json.dumps({
        "unmarked_tests": 2,
        "simulation_listed": len(entries) if record_count is None else record_count,
        "gaps": [],
    }))


IDS = ["test_case.py::test_run[1]", "test_case.py::test_run[2]"]


def test_exact_entries_admit_each_parametrized_item(contract_project):
    project, commit = contract_project
    configure(project, IDS)
    commit()
    assert run(project, "check").ret == 0
    assert not (project.path / "launched.txt").exists()
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin")
    result.assert_outcomes(failed=2)
    assert not (project.path / "launched.txt").exists()


@pytest.mark.parametrize("entry", ["test_case.py::test_run*", "test_case.py::test_run", "missing.py::test_x"],
                         ids=["pattern", "parent-selector", "missing"])
def test_nonexact_entry_admits_nothing_and_names_no_item(contract_project, entry):
    project, commit = contract_project
    configure(project, [entry])
    commit()
    result = run(project, "check")
    assert result.ret == 1
    assert "entry names no item: " + entry in result.stdout.str()
    for nodeid in IDS:
        assert nodeid in result.stdout.str()


def test_pattern_metacharacters_in_literal_id_are_not_patterns(contract_project):
    project, commit = contract_project
    configure(project, ["test_case.py::test_run[*]"])
    project.makepyfile(test_case='''
import pytest
from launch_site import launch
@pytest.mark.parametrize("value", [1, 2], ids=["*", "other"])
def test_run(value):
    launch()
''')
    commit()
    result = run(project, "check")
    assert result.ret == 1
    assert "entry names no item" not in result.stdout.str()
    assert "[simulation] test_case.py::test_run[other]" in result.stdout.str()
    assert "[simulation] test_case.py::test_run[*]" not in result.stdout.str()


@pytest.mark.parametrize("count", [1, 3], ids=["list-above-record", "list-below-record"])
def test_check_refuses_either_count_mismatch(contract_project, count):
    project, commit = contract_project
    configure(project, IDS, record_count=count)
    commit()
    result = run(project, "check")
    assert result.ret == 1
    assert f"simulation_listed count 2 differs from admission record {count}" in result.stdout.str()


def test_check_refuses_raising_list_and_record_together(contract_project):
    project, commit = contract_project
    configure(project, IDS, record_count=1)
    base = commit()
    path = project.path / "admission_record.json"
    data = json.loads(path.read_text())
    data["simulation_listed"] = 2
    path.write_text(json.dumps(data))
    commit()
    result = run(project, "check", "--base", base)
    assert result.ret == 1
    assert "simulation_listed admission record may only fall: 1 -> 2" in result.stdout.str()


def test_writer_initializes_and_lowers_entry_count(contract_project):
    project, commit = contract_project
    configure(project, IDS)
    path = project.path / "admission_record.json"
    path.unlink()
    commit()
    assert run(project, "record").ret == 0
    assert json.loads(path.read_text())["simulation_listed"] == 2
    project.makepyfile(test_case='''
import pytest
@pytest.mark.parametrize("value", [1, 2])
def test_run(value): pass
''')
    (project.path / "simulation.txt").write_text(IDS[0] + "\n")
    assert run(project, "record").ret == 0
    assert json.loads(path.read_text())["simulation_listed"] == 1


def test_writer_refuses_raised_entry_count_without_touching_record(contract_project):
    project, commit = contract_project
    configure(project, IDS, record_count=1)
    commit()
    path = project.path / "admission_record.json"
    before = path.read_bytes()
    result = run(project, "record")
    assert result.ret == 1
    assert "simulation_listed admission record may only fall: 1 -> 2" in result.stdout.str()
    assert path.read_bytes() == before


@pytest.mark.parametrize("format,field,content", [
    pytest.param("toml", "node.id", '[[node]]\nid = "test_case.py::test_run[1]"\n[[node]]\nid = "test_case.py::test_run[2]"\n', id="toml-tables"),
    pytest.param("python", "NODES", 'NODES = ("test_case.py::test_run[1]", "test_case.py::test_run[2]")\nraise AssertionError("must not import list")\n', id="python-literal"),
])
def test_simulation_lists_support_other_hand_kept_formats(contract_project, format, field, content):
    project, commit = contract_project
    configure(project, IDS)
    path = project.path / "pyproject.toml"
    path.write_text(path.read_text().replace('format="lines"', f'format="{format}", field="{field}"'))
    (project.path / "simulation.txt").write_text(content)
    commit()
    assert run(project, "check").ret == 0


def test_multiple_files_count_entries_not_unique_ids(contract_project):
    project, commit = contract_project
    configure(project, IDS, record_count=3)
    path = project.path / "pyproject.toml"
    path.write_text(path.read_text().replace(
        'simulation_lists = [{path="simulation.txt", format="lines"}]',
        'simulation_lists = [{path="simulation.txt", format="lines"}, {path="extra.txt", format="lines"}]',
    ))
    (project.path / "extra.txt").write_text(IDS[0] + "\n")
    commit()
    assert run(project, "check").ret == 0
    assert run(project, "record").ret == 0
    assert json.loads((project.path / "admission_record.json").read_text())["simulation_listed"] == 3
