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
    return project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "--collect-only", "-q")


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
    pytest.param('skipif(True, reason="environment")', (), True, id="true-skipif"),
    pytest.param('skipif(reason="never")', (), False, id="conditionless-skipif"),
    pytest.param('skipif(condition=True, reason="environment")', (), True, id="keyword-true-skipif"),
    pytest.param('skipif(capability="gpu", reason="never")', ("gpu",), False, id="conditionless-capability"),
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
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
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


def workflow_invocations(tmp_path, command, *, env=None, job_env=None, step_env=None, matrix=None):
    job = {"steps": [{"env": step_env or {}, "run": command}], "env": job_env or {}}
    if matrix is not None:
        job["strategy"] = {"matrix": matrix}
    (tmp_path / "ci.yml").write_text(json.dumps({"env": env or {}, "jobs": {"unit": job}}))
    return source_invocations(tmp_path, Source("ci.yml", "unit"), ())


@pytest.mark.parametrize("reference", [
    pytest.param('"${SHARD}/${SHARD_COUNT}"', id="braced"),
    pytest.param('"$SHARD/$SHARD_COUNT"', id="unbraced"),
    pytest.param('"${SHARD}/$SHARD_COUNT"', id="mixed"),
])
@pytest.mark.parametrize("job_env,step_env,expected", [
    pytest.param({}, {}, "1/8", id="workflow"),
    pytest.param({"SHARD": 2}, {}, "2/8", id="job"),
    pytest.param({"SHARD": 2}, {"SHARD": 3}, "3/8", id="step"),
])
def test_workflow_env_references_use_nearest_mapping(tmp_path, reference, job_env, step_env, expected):
    invocations = workflow_invocations(
        tmp_path, f"pytest tests --ci-shard {reference}",
        env={"SHARD": 1, "SHARD_COUNT": 8}, job_env=job_env, step_env=step_env,
    )
    assert [invocation.args for invocation in invocations] == [("tests", "--ci-shard", expected)]


@pytest.mark.parametrize("scope", ["step", "job"])
def test_workflow_matrix_env_expands_hhemt_shards(tmp_path, scope):
    environment = {"SHARD": "${{ matrix.shard }}", "SHARD_COUNT": "${{ matrix.shard-count }}"}
    invocations = workflow_invocations(
        tmp_path,
        'pytest tests -n auto --dist loadgroup \\\n'
        '  -m "not slow and not compile_tier and not requires_snakemake_subprocess" \\\n'
        '  --isolated-nodes exclude \\\n'
        '  --ci-shard "${SHARD}/${SHARD_COUNT}" \\\n'
        '  --ci-shard-record ci-shard/nodeids.txt \\\n'
        '  --junitxml=ci-shard/junit.xml -o junit_family=xunit1 || status=$?',
        matrix={"os": ["ubuntu-latest"], "python-version": ["3.12"],
                "shard-count": [8], "shard": list(range(1, 9))},
        **{f"{scope}_env": environment},
    )
    assert [invocation.args for invocation in invocations] == [
        ("tests", "-n", "auto", "--dist", "loadgroup",
         "-m", "not slow and not compile_tier and not requires_snakemake_subprocess",
         "--isolated-nodes", "exclude", "--ci-shard", f"{shard}/8",
         "--ci-shard-record", "ci-shard/nodeids.txt",
         "--junitxml=ci-shard/junit.xml", "-o", "junit_family=xunit1")
        for shard in range(1, 9)
    ]


@pytest.mark.parametrize("matrix,expected", [
    pytest.param({"shard": [1, 2], "count": [2, 3]},
                 ["1/2", "1/3", "2/2", "2/3"], id="cartesian"),
    pytest.param({"include": [{"shard": 1, "count": 2}, {"shard": 2, "count": 2}]},
                 ["1/2", "2/2"], id="include-only"),
    pytest.param({"shard": [1, 2], "include": [{"count": 2}, {"shard": 3, "count": 3}]},
                 ["1/2", "2/2", "3/3"], id="include-merge-and-append"),
    pytest.param({"shard": [1, 2], "count": [2], "exclude": [{"shard": 2}]},
                 ["1/2"], id="exclude"),
    pytest.param({"os": ["linux", "windows"], "shard": [1], "count": [1]},
                 ["1/1"], id="deduplicate-argument-sets"),
])
def test_workflow_matrix_argument_union(tmp_path, matrix, expected):
    invocations = workflow_invocations(
        tmp_path, 'pytest --ci-shard "$SHARD/$COUNT"', matrix=matrix,
        step_env={"SHARD": "${{ matrix.shard }}", "COUNT": "${{ matrix.count }}"},
    )
    assert [invocation.args for invocation in invocations] == [
        ("--ci-shard", value) for value in expected
    ]


@pytest.mark.parametrize("command,environment,matrix", [
    pytest.param("pytest $UNKNOWN", {}, None, id="unknown-env"),
    pytest.param("pytest ${UNKNOWN}", {}, None, id="unknown-braced-env"),
    pytest.param("pytest $(echo tests)", {}, None, id="command-substitution"),
    pytest.param("pytest `echo tests`", {}, None, id="backtick-substitution"),
    pytest.param("pytest $TESTS", {"TESTS": "$(echo tests)"}, None, id="env-command"),
    pytest.param("pytest $TESTS", {"TESTS": "$OTHER"}, None, id="env-recursion"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ github.workspace }}"}, None, id="non-matrix"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ matrix.path }}"}, "${{ fromJSON(inputs.matrix) }}",
                 id="dynamic-matrix"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ matrix.missing }}"}, {"path": ["tests"]},
                 id="unknown-matrix-key"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ matrix.path }}"}, {"path": "${{ inputs.paths }}"},
                 id="dynamic-axis"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ matrix.path }}"}, {"path": []},
                 id="empty-axis"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ matrix.path }}"}, {"path": [["tests"]]},
                 id="non-scalar-axis"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ matrix.path }}"},
                 {"include": [{"path": "tests"}, {"other": "unknown"}]}, id="incomplete-include"),
    pytest.param("pytest $TESTS", {"TESTS": ["tests"]}, None, id="non-scalar-env"),
    pytest.param("pytest $TESTS", {"TESTS": "${{ matrix.path }}"}, {"include": "tests"},
                 id="malformed-include"),
])
def test_workflow_env_and_matrix_fail_closed(tmp_path, command, environment, matrix):
    with pytest.raises(pytest.UsageError, match="workflow source"):
        workflow_invocations(tmp_path, command, step_env=environment, matrix=matrix)


def test_workflow_env_never_falls_back_to_process(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTS", "tests")
    with pytest.raises(pytest.UsageError, match="workflow source"):
        workflow_invocations(tmp_path, "pytest $TESTS")


def test_workflow_env_preserves_one_quoted_argument(tmp_path):
    invocations = workflow_invocations(tmp_path, 'pytest -m "$MARKERS"', step_env={"MARKERS": "fast and not slow"})
    assert invocations[0].args == ("-m", "fast and not slow")


def test_matrix_env_sources_cover_the_union_under_pytester(contract_project):
    project, commit = contract_project
    project_config(project, count=6)
    population(project)
    (project.path / "ci.yml").write_text(json.dumps({"jobs": {"shard": {
        "strategy": {"matrix": {"include": [
            {"node": "test_population.py::test_selected"},
            {"node": "test_population.py::test_gap"},
        ]}},
        "steps": [{"env": {"NODE": "${{ matrix.node }}"}, "run": 'pytest "$NODE"'}],
    }}}))
    commit()
    assert run(project).ret == 0


@pytest.mark.parametrize("argument", [
    pytest.param("'$X'", id="single-quoted"),
    pytest.param("'${X}'", id="single-quoted-braced"),
    pytest.param(r"\$X", id="escaped"),
    pytest.param(r"\${X}", id="escaped-braced"),
    pytest.param(r'"\$X"', id="double-quoted-escaped"),
    pytest.param(r'"\${X}"', id="double-quoted-escaped-braced"),
    pytest.param('prefix\'$X\'"$X"', id="mixed-literal-and-active"),
    pytest.param(r'prefix\$X"$X"', id="mixed-escaped-and-active"),
])
def test_workflow_literal_dollar_references_fail_closed(tmp_path, argument):
    with pytest.raises(pytest.UsageError, match="workflow source"):
        workflow_invocations(tmp_path, f"pytest {argument}", step_env={"X": "tests"})


@pytest.mark.parametrize("cpus,limit", [(1, 1), (2, 2), (None, 1)], ids=["serial", "parallel", "unknown-cpus"])
def test_source_invocations_deduplicate_and_obey_cpu_cap(tmp_path, monkeypatch, cpus, limit):
    from collections import Counter
    from threading import Event, Lock
    from types import SimpleNamespace

    from pytest_admission import selection
    from pytest_admission.workflow_args import Invocation

    invocations = (
        Invocation(("tests",), "one"),
        Invocation(("tests",), "one"),
        Invocation(("tests",), "./one"),
        Invocation(("tests",), "two"),
        Invocation(("other",), "one"),
    )
    admission = SimpleNamespace(
        jobs=[SimpleNamespace(sources=["first", "second"])], launchers=(),
    )
    monkeypatch.setattr(selection, "source_invocations", lambda *args: invocations)
    monkeypatch.setattr(selection.os, "cpu_count", lambda: cpus)
    started = Event()
    release = Event()
    lock = Lock()
    calls = []
    active = 0
    peak = 0

    def run(command, *, cwd, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            calls.append((cwd.resolve(), tuple(command[3:command.index("--collect-only")])))
            if active == limit:
                started.set()
        assert release.wait(10), "collection results were not joined"
        with lock:
            active -= 1
        return SimpleNamespace(returncode=0, stdout=selection.SOURCE_PREFIX + json.dumps([
            f"{cwd.resolve().name}::{command[3]}",
        ]), stderr="")

    monkeypatch.setattr(selection.subprocess, "run", run)
    collections = selection.SourceCollections(tmp_path, admission)
    try:
        assert started.wait(10), "collections did not start before joining"
        release.set()
        assert collections.selected() == {"one::tests", "two::tests", "one::other"}
    finally:
        release.set()
        collections.close()
    assert Counter(calls) == Counter({
        ((tmp_path / "one").resolve(), ("tests",)): 1,
        ((tmp_path / "two").resolve(), ("tests",)): 1,
        ((tmp_path / "one").resolve(), ("other",)): 1,
    })
    assert peak == limit
