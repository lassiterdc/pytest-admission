"""DR-4 and AC-1.4 exercise real collection, never bodies or launchers."""

import json

import pytest

from pytest_admission.config import Source
from pytest_admission.workflow_args import source_invocations


def project_config(project, count=1, launcher=False, capabilities=()):
    text = '''[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
launchers = ["scripts/launcher.py"]
'''
    for number in range(count):
        sources = '[{workflow="ci.yml", job="shard"}'
        if launcher:
            sources += ', {workflow="ci.yml", job="isolated"}'
        sources += ']'
        text += f'''\n[[tool.pytest-admission.jobs]]
name = "job{number}"
capabilities = {json.dumps(list(capabilities))}
sources = {sources}
'''
    project.makepyprojecttoml(text)
    (project.path / "ci.yml").write_text('''jobs:
  shard:
    steps:
      - run: python -m pytest test_population.py --deselect test_population.py::test_gap
  isolated:
    steps:
      - run: python scripts/launcher.py --mode isolated -- test_population.py::test_gap
''')


def population(project, gaps=()):
    project.makepyfile(test_population='''
def test_selected():
    raise AssertionError("collection must not run tests")
def test_gap():
    raise AssertionError("collection must not run tests")
''')
    (project.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": 2, "gaps": list(gaps)}))


def run(project):
    return project.runpytest_subprocess("-p", "pytest_admission.plugin", "--collect-only", "-q")


@pytest.mark.parametrize("count,recorded,success", [
    pytest.param(1, True, True, id="stage-one-recorded-gap"),
    pytest.param(1, False, False, id="stage-one-new-gap"),
    pytest.param(6, True, False, id="stage-two-forbids-recorded-gap"),
])
def test_selection_stages(contract_project, count, recorded, success):
    project, commit = contract_project
    population(project, ["test_population.py::test_gap"] if recorded else [])
    project_config(project, count)
    commit()
    result = run(project)
    assert result.ret == (0 if success else pytest.ExitCode.USAGE_ERROR)
    if not success:
        result.stderr.fnmatch_lines([f"*selection stage {2 if count == 6 else 1}:*test_gap*"])


@pytest.mark.parametrize("count", [1, 6], ids=["stage-one", "stage-two"])
def test_launcher_source_closes_gap_without_rewriting_record(contract_project, count):
    project, commit = contract_project
    population(project, ["test_population.py::test_gap"])
    project_config(project, count, launcher=True)
    commit()
    path = project.path / "admission_record.json"
    before = path.read_bytes()
    assert run(project).ret == 0
    assert path.read_bytes() == before


def test_working_record_cannot_authorize_new_gap(contract_project):
    project, commit = contract_project
    population(project)
    project_config(project)
    commit()
    (project.path / "admission_record.json").write_text(json.dumps({
        "unmarked_tests": 2, "gaps": ["test_population.py::test_gap"],
    }))
    result = run(project)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*selection stage 1:*test_gap*"])


@pytest.mark.parametrize("marker,capabilities,success", [
    pytest.param('skip(reason="never")', (), False, id="skip"),
    pytest.param('skipif(True, reason="never")', (), False, id="true-skipif"),
    pytest.param('skipif(True, capability="gpu", reason="gpu")', (), False, id="no-provider"),
    pytest.param('skipif(True, capability="gpu", reason="gpu")', ("gpu",), True, id="provider"),
    pytest.param('skipif(False, reason="available")', (), True, id="conditional"),
])
def test_skip_refusals(contract_project, marker, capabilities, success):
    project, commit = contract_project
    population(project, ["test_population.py::test_gap"])
    project.makepyfile(test_population=f'''
import pytest
@pytest.mark.{marker}
def test_selected(): pass
def test_gap(): pass
''')
    project_config(project, capabilities=capabilities)
    commit()
    result = run(project)
    assert result.ret == (0 if success else pytest.ExitCode.USAGE_ERROR)
    if not success:
        assert "skip" in result.stderr.str()


def test_missing_workflow_positional_node_fails(contract_project):
    project, commit = contract_project
    population(project)
    project_config(project)
    (project.path / "ci.yml").write_text('jobs:\n  shard:\n    steps:\n      - run: pytest test_population.py::test_missing\n')
    commit()
    result = run(project)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*source collection failed*", "*test_missing*"])


def test_per_source_marker_and_plugin_options(contract_project):
    project, commit = contract_project
    population(project, ["test_population.py::test_gap"])
    project_config(project)
    project.makeconftest('''
def pytest_addoption(parser):
    parser.addoption("--selection-mode")
def pytest_collection_modifyitems(config, items):
    if config.getoption("selection_mode") == "omit-gap":
        items[:] = [item for item in items if item.name != "test_gap"]
''')
    (project.path / "ci.yml").write_text('jobs:\n  shard:\n    steps:\n      - run: pytest test_population.py --selection-mode omit-gap -m "not unavailable"\n')
    commit()
    assert run(project).ret == 0


@pytest.mark.parametrize("command,args", [
    ('uv run pytest tests -m "fast and not slow" --deselect tests/t.py::test_x',
     ("tests", "-m", "fast and not slow", "--deselect", "tests/t.py::test_x")),
    ('python scripts/launcher.py --mode isolated -- tests -m fast', ("tests", "-m", "fast")),
])
def test_workflow_arguments_are_not_duplicated_in_config(tmp_path, command, args):
    (tmp_path / "ci.yml").write_text("jobs:\n  unit:\n    steps:\n      - run: " + command + "\n")
    invocations = source_invocations(tmp_path, Source("ci.yml", "unit"), ("scripts/launcher.py",))
    assert len(invocations) == 1
    assert invocations[0].args == args


@pytest.mark.parametrize("command", ["pytest $TESTS", "python scripts/launcher.py tests"])
def test_unresolvable_source_refuses(tmp_path, command):
    (tmp_path / "ci.yml").write_text("jobs:\n  unit:\n    steps:\n      - run: " + command + "\n")
    with pytest.raises(pytest.UsageError, match="workflow source"):
        source_invocations(tmp_path, Source("ci.yml", "unit"), ("scripts/launcher.py",))


@pytest.mark.parametrize("redirect", ["2>&1", "2>&1 | tee log"], ids=["stderr", "stderr-pipe"])
def test_workflow_redirect_does_not_become_pytest_argument(tmp_path, redirect):
    (tmp_path / "ci.yml").write_text(
        "jobs:\n  unit:\n    steps:\n      - run: pytest tests " + redirect + "\n"
    )
    invocations = source_invocations(tmp_path, Source("ci.yml", "unit"), ())
    assert len(invocations) == 1
    assert invocations[0].args == ("tests",)


@pytest.mark.parametrize("condition", ["False", '"False"'], ids=["boolean", "expression"])
def test_keyword_skipif_condition_is_conditional(admission_project, condition):
    project = admission_project
    project.makepyfile(test_keyword=f'''
import pytest
@pytest.mark.skipif(condition={condition}, reason="conditional availability")
def test_available(): pass
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=1)
    assert result.ret == 0


@pytest.mark.parametrize("options,expected", [
    pytest.param("-n 4 > log", ("-n", "4"), id="worker-count"),
    pytest.param("--maxfail 2 > log", ("--maxfail", "2"), id="maxfail"),
    pytest.param('--maxfail "2" > log', ("--maxfail", "2"), id="quoted-number"),
])
def test_workflow_redirect_preserves_numeric_arguments(tmp_path, options, expected):
    (tmp_path / "ci.yml").write_text(
        "jobs:\n  unit:\n    steps:\n      - run: pytest tests " + options + "\n"
    )
    invocations = source_invocations(tmp_path, Source("ci.yml", "unit"), ())
    assert len(invocations) == 1
    assert invocations[0].args == ("tests", *expected)
