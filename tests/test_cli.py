"""Exercise command exits in isolated real-project subprocesses."""

import json
import re
import sys
import tomllib
from pathlib import Path

import pytest


def run(project, *args):
    return project.run(sys.executable, "-m", "pytest_admission.cli", *args)


def set_count(project, count):
    (project.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": count, "gaps": []}))


def test_clean_collection_never_runs_bodies_or_fixtures(contract_project):
    project, commit = contract_project
    project.makepyfile('''
import pytest
@pytest.fixture
def forbidden():
    raise AssertionError("fixture executed")
def test_clean(forbidden):
    raise AssertionError("body executed")
''')
    set_count(project, 1)
    commit()
    result = run(project, "check")
    assert result.ret == 0
    assert not result.stdout.str().strip()


@pytest.mark.parametrize("source,names,count,arm", [
    pytest.param("@pytest.mark.contract('missing')\ndef test_case(): pass", [], 0, "unregistered contract", id="unregistered"),
    pytest.param("@pytest.mark.contract('a')\n@pytest.mark.contract('b')\ndef test_case(): pass", ["a", "b"], 0, "multiple contracts", id="multiple"),
    pytest.param("def test_case(): pass", ["unused"], 1, "contract has no item", id="unused"),
    pytest.param("def test_case(): pass", [], 0, "unmarked count", id="count"),
    pytest.param("@pytest.mark.skip(reason='never')\ndef test_case(): pass", [], 1, "unconditional skip", id="skip"),
])
def test_check_failing_arms(contract_project, source, names, count, arm):
    project, commit = contract_project
    project.makepyfile("import pytest\n" + source)
    (project.path / "contracts.toml").write_text("contracts = " + json.dumps(names))
    set_count(project, count)
    commit()
    result = run(project, "check")
    assert result.ret == 1
    lines = result.stdout.str().splitlines()
    assert len(lines) == 1
    assert arm in lines[0]
    assert lines[0].startswith("[selection]" if arm == "unconditional skip" else "[contract]")


def test_base_is_forwarded(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    set_count(project, 1)
    base = commit()
    project.makepyfile(test_case="def test_new(): pass")
    commit()
    assert run(project, "check").ret == 0
    result = run(project, "check", "--base", base)
    assert result.ret == 1
    assert "[contract] changed test has no contract:" in result.stdout.str()
    assert "test_new" in result.stdout.str()


def test_all_checks_reported_in_one_population_collection(admission_project):
    project = admission_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch"]
registry = "contracts.toml"
record = "admission_record.json"
''')
    (project.path / "contracts.toml").write_text('contracts = []')
    set_count(project, 0)
    project.makepyfile('''
import pytest
from launch_site import launch
with open("collections.txt", "a") as stream:
    stream.write("collected\\n")
@pytest.mark.skip(reason="never")
@pytest.mark.contract("unknown")
def test_bad():
    launch()
''')
    project.run("git", "init", "-q")
    project.run("git", "config", "user.email", "tests@example.invalid")
    project.run("git", "config", "user.name", "Admission Tests")
    project.run("git", "add", ".")
    project.run("git", "commit", "-qm", "baseline")
    result = run(project, "check")
    assert result.ret == 1
    lines = result.stdout.str().splitlines()
    assert len(lines) == 3
    assert {line.split()[0] for line in lines} == {"[selection]", "[contract]", "[simulation]"}
    assert (project.path / "collections.txt").read_text() == "collected\n"
    assert not (project.path / "launched.txt").exists()


def test_addopts_cannot_narrow_collection(contract_project, monkeypatch):
    project, commit = contract_project
    project.makepyfile(test_cases='''
import pytest
def test_good(): pass
@pytest.mark.skip(reason="never")
def test_bad(): pass
''')
    set_count(project, 2)
    with (project.path / "pyproject.toml").open("a") as stream:
        stream.write('\n[tool.pytest.ini_options]\naddopts = "-k good"\n')
    commit()
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k good")
    assert run(project, "check").ret == 1


@pytest.mark.parametrize("source", ["def test_broken(:", "import module_that_does_not_exist"], ids=["syntax", "import"])
def test_collection_errors_fail_closed(admission_project, source):
    project = admission_project
    project.makepyfile(source)
    result = run(project, "check")
    assert result.ret == 1
    assert "[collection]" in result.stdout.str()


def test_configuration_error_is_one_line(admission_project):
    project = admission_project
    project.makepyprojecttoml('[tool.pytest-admission]\nsinks = 7')
    result = run(project, "check")
    assert result.ret == 1
    assert len(result.stdout.str().splitlines()) == 1
    assert "sinks" in result.stdout.str()


def test_record_subcommand_preserved(contract_project):
    project, commit = contract_project
    project.makepyfile("def test_clean(): pass")
    set_count(project, 1)
    commit()
    assert run(project, "record").ret == 0
    assert json.loads((project.path / "admission_record.json").read_text())["unmarked_tests"] == 1


def test_console_entrypoint_targets_dispatcher():
    metadata = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    assert metadata["project"]["scripts"]["pytest-admission"] == "pytest_admission.cli:main"
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", metadata["project"]["version"])


def test_source_collections_start_before_population_collection(contract_project):
    project, commit = contract_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
[[tool.pytest-admission.jobs]]
name = "unit"
sources = [{workflow="ci.yml", job="unit"}]
''')
    (project.path / "ci.yml").write_text("jobs:\n  unit:\n    steps:\n      - run: pytest\n")
    project.makeconftest('''
from threading import Event
import pytest
from pytest_admission import selection

source_started = Event()
population_started = Event()
original = selection.collect_source

def overlapping_source(root, invocation):
    source_started.set()
    assert population_started.wait(10), "population did not overlap source"
    return original(root, invocation)

@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if not config.getoption("admission_source"):
        patch = pytest.MonkeyPatch()
        patch.setattr(selection, "collect_source", overlapping_source)
        config.add_cleanup(patch.undo)
''')
    project.makepyfile(test_overlap='''
from conftest import source_started, population_started
from pathlib import Path

# Source-mode subprocesses do not start another collection.
if not Path("population_collected").exists():
    assert source_started.wait(10), "source did not start at configure"
    Path("population_collected").touch()
    population_started.set()

def test_selected():
    raise AssertionError("collection must not run bodies")
''')
    set_count(project, 1)
    commit()
    assert run(project, "check").ret == 0
    assert (project.path / "population_collected").exists()


def test_simulation_seed_is_sorted_walk_only_report(admission_project, monkeypatch):
    project = admission_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch"]
registry = "missing-contracts.toml"
record = "missing-record.json"
simulation_lists = [{path="missing-list.txt", format="lines"}]
[[tool.pytest-admission.jobs]]
name = "never-start-source"
sources = [{workflow="missing-workflow.yml", job="missing"}]
[tool.pytest.ini_options]
addopts = "-k fast"
''')
    project.makepyfile(test_seed='''
import pytest
from launch_site import launch
@pytest.fixture
def launcher():
    launch()
def test_z():
    launch()
@pytest.mark.skip(reason="seed does not check skip marks")
def test_a(launcher):
    raise AssertionError("must not run")
def test_fast():
    raise AssertionError("must not run")
''')
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k fast")
    result = run(project, "simulation-bearing", "--root", str(project.path))
    assert result.ret == 0
    expected = ["test_seed.py::test_a", "test_seed.py::test_z"]
    assert result.stdout.str().splitlines() == expected
    artifacts = list((project.path / ".pytest_cache" / "admission").glob("*.json"))
    assert len(artifacts) == 1
    records = json.loads(artifacts[0].read_text())
    assert sorted(node for node, reach in records.items() if reach["tier"] == "simulation-bearing") == expected
    assert not (project.path / "launched.txt").exists()
    assert not (project.path / "missing-record.json").exists()


@pytest.mark.parametrize("source", ["def test_bad(:", "import missing_seed_module"], ids=["syntax", "import"])
def test_simulation_seed_collection_errors_fail_closed(admission_project, source):
    project = admission_project
    project.makepyfile(test_bad=source)
    result = run(project, "simulation-bearing")
    assert result.ret == 1
    assert "[collection]" in result.stdout.str()


def test_simulation_seed_fast_population_prints_nothing(admission_project):
    project = admission_project
    project.makepyfile("def test_fast(): pass")
    result = run(project, "simulation-bearing")
    assert result.ret == 0
    assert not result.stdout.str().strip()
