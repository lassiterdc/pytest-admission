"""AC-1.2: fixture reach and staged static/runtime disagreement."""

import json
import sys

import pytest


def configure(project, listed=False, extra=""):
    project.makepyprojecttoml(f'''
[tool.pytest-admission]
sinks = ["launch_site:launch"]
launch_executables = ["admission-launch-stub"]
simulation_list = { '["*.py::*"]' if listed else '[]' }
{extra}
''')


def artifact(project):
    files = list((project.path / ".pytest_cache" / "admission").glob("*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text())


@pytest.mark.parametrize("kind", ["argument", "autouse", "usefixtures", "parametrize"])
def test_fixture_callee_route_fails_admission(admission_project, kind):
    project = admission_project
    configure(project)
    project.makepyfile(helper='''
from launch_site import launch as invoke

def intermediary():
    invoke()
''')
    decorator = '@pytest.mark.usefixtures("simulation")' if kind == "usefixtures" else ""
    if kind == "parametrize":
        decorator = '@pytest.mark.parametrize("simulation", [1], indirect=True)'
    argument = "simulation" if kind in ("argument", "parametrize") else ""
    project.makepyfile(f'''
import pytest
from helper import intermediary

@pytest.fixture(autouse={kind == 'autouse'})
def simulation():
    intermediary()

{decorator}
def test_reaches({argument}):
    pass
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*simulation_list missing simulation-bearing tests:*"])
    record, = artifact(project).values()
    assert record["tier"] == "simulation-bearing"
    assert record["sinks"] == ["launch_site:launch"]
    route, = record["routes"]
    assert route[-2:] == ["helper:intermediary", "launch_site:launch"]
    assert route[0].endswith(":simulation")
    assert not (project.path / "launched.txt").exists()


def test_staged_string_getattr_is_fast_but_refused(admission_project):
    project = admission_project
    configure(project)
    project.makepyfile('''
import launch_site

def test_dynamic():
    name = "launch"
    getattr(launch_site, name)()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*pytest-admission: refused launch admission-launch-stub in sink launch_site:launch*"])
    record, = artifact(project).values()
    assert record["tier"] == "fast"
    assert record["sinks"] == []
    assert record["unresolved_calls"] >= 1
    assert not (project.path / "launched.txt").exists()


def test_listed_direct_sink_still_refused(admission_project):
    project = admission_project
    configure(project, listed=True)
    project.makepyfile('''
from launch_site import launch

def test_direct():
    launch()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    result.assert_outcomes(failed=1)
    record, = artifact(project).values()
    assert record["routes"][0][-1] == "launch_site:launch"


def test_unresolved_sink_candidate_is_simulation_bearing(admission_project):
    project = admission_project
    configure(project)
    project.makepyfile('''
import launch_site

def test_candidate():
    launch_site.unknown()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    record, = artifact(project).values()
    assert record["tier"] == "simulation-bearing"


def test_unrelated_unresolved_calls_are_counted(admission_project):
    project = admission_project
    configure(project)
    project.makepyfile('''
def test_fast():
    assert len([1]) == 1
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    result.assert_outcomes(passed=1)
    record, = artifact(project).values()
    assert record["tier"] == "fast"
    assert record["unresolved_calls"] == 1


@pytest.mark.parametrize("extra,key", [
    ('simulation_list = "bad"', "simulation_list"),
    ('project_roots = []', "project_roots"),
    ('project_roots = ["missing"]', "project_roots"),
])
def test_invalid_walk_configuration(admission_project, extra, key):
    project = admission_project
    project.makepyprojecttoml('[tool.pytest-admission]\n' + extra)
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*{key}:*"])


def test_project_root_bounds_transitive_walk(admission_project):
    project = admission_project
    directory = project.path / "only_tests"
    directory.mkdir()
    configure(project, extra='project_roots = ["only_tests"]')
    project.makepyfile(helper='''
from launch_site import launch

def intermediary():
    launch()
''')
    (directory / "test_root.py").write_text('''
from helper import intermediary

def test_outside_root():
    intermediary()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    result.assert_outcomes(failed=1)
    record, = artifact(project).values()
    assert record["tier"] == "fast"


def test_recursive_helper_terminates_walk(admission_project):
    project = admission_project
    configure(project)
    project.makepyfile('''
import launch_site

def recursive():
    recursive()
    launch_site.launch()

def test_recursive():
    recursive()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    record, = artifact(project).values()
    assert record["routes"][0][-1] == "launch_site:launch"


def test_each_function_and_module_parsed_once(tmp_path, monkeypatch):
    import ast
    import importlib.util
    from types import SimpleNamespace

    from pytest_admission.walk import ReachWalk

    source = '''import math

def shared():
    shared()
    missing()
    math.launch()

def fixture():
    shared()

def first():
    shared()

def second():
    shared()
'''
    path = tmp_path / "cached_walk_case.py"
    path.write_text(source)
    spec = importlib.util.spec_from_file_location("cached_walk_case", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parsed = []
    original = ast.parse

    def counting_parse(text, *args, **kwargs):
        parsed.append(text)
        return original(text, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", counting_parse)
    closure = SimpleNamespace(name2fixturedefs={
        "fixture": [SimpleNamespace(func=module.fixture)],
    })
    walk = ReachWalk((tmp_path,), ("math:launch",))
    records = []
    for func in (module.first, module.second, module.first):
        item = SimpleNamespace(obj=func, fixturenames=["fixture"], _fixtureinfo=closure)
        records.append(walk.item(item).as_dict())
    assert len(parsed) == 5  # Four functions and their shared module.
    assert parsed.count(source) == 1
    assert len(walk.analysis) == 4
    assert records[0] == records[2]
    for record in records:
        assert record["tier"] == "simulation-bearing"
        assert record["sinks"] == ["math:launch"]
        assert record["unresolved_calls"] == 1
        assert len(record["routes"]) == 1
        assert record["routes"][0][-2:] == ["cached_walk_case:shared", "math:launch"]
    assert records[0]["routes"][0][0] == "cached_walk_case:first"
    assert records[1]["routes"][0][0] == "cached_walk_case:second"


@pytest.mark.parametrize("callee", ["launch", "helper"], ids=["imported-sink", "same-module-helper"])
def test_armed_sink_identity_survives_collection(admission_project, callee):
    """A helper's global sink must remain recognisable while refusal is armed."""
    project = admission_project
    configure(project)
    with (project.path / "launch_site.py").open("a") as stream:
        stream.write("\ndef helper():\n    launch()\n")
    project.makepyfile(f'''
from launch_site import {callee} as sink

def test_first():
    sink()

def test_later():
    sink()
''')
    result = project.run(
        sys.executable, "-m", "pytest_admission.cli", "check", "--root", str(project.path),
    )
    assert result.ret == 1
    result.stdout.fnmatch_lines([
        "*[simulation]*test_first*",
        "*[simulation]*test_later*",
    ])
    records = artifact(project)
    assert len(records) == 2
    for record in records.values():
        assert record["tier"] == "simulation-bearing"
        assert record["sinks"] == ["launch_site:launch"]
        assert record["routes"][0][-1] == "launch_site:launch"
    assert not (project.path / "launched.txt").exists()


@pytest.mark.parametrize("kind", ["argument", "autouse", "usefixtures", "parametrize"])
def test_cached_and_uncached_walk_match_every_item(admission_project, kind):
    project = admission_project
    configure(project, listed=True)
    project.makepyfile(helper='''
from launch_site import launch

def recursive():
    recursive()
    missing()
    launch()
''')
    decorator = '@pytest.mark.usefixtures("simulation")' if kind == "usefixtures" else ""
    if kind == "parametrize":
        decorator = '@pytest.mark.parametrize("simulation", [1, 2], indirect=True)'
    argument = "simulation" if kind in ("argument", "parametrize") else ""
    project.makepyfile(f'''
import pytest
from helper import recursive

@pytest.fixture(autouse={kind == "autouse"})
def simulation():
    recursive()

def test_first():
    recursive()

{decorator}
def test_later({argument}):
    pass
''')
    project.makepyfile(parity_probe='''
from pathlib import Path
import pytest
from pytest_admission.walk import ReachWalk

class NoCache(dict):
    def __contains__(self, key):
        return False

@pytest.hookimpl(wrapper=True)
def pytest_collection_modifyitems(config, items):
    roots = (Path(config.rootpath).resolve(),)
    sinks = ("launch_site:launch",)
    reference = ReachWalk(roots, sinks)
    reference.analysis = NoCache()
    reference.module_imports = NoCache()
    expected = {item.nodeid: reference.item(item).as_dict() for item in items}
    for order in (items, list(reversed(items))):
        cached = ReachWalk(roots, sinks)
        for item in order:
            assert cached.item(item).as_dict() == expected[item.nodeid], item.nodeid
    print(f"parity checked {len(items)} items in both orders")
    return (yield)
''')
    result = project.runpytest_subprocess(
        "-p", "pytest_admission.plugin", "-p", "admission_checks",
        "-p", "parity_probe", "--collect-only", "-q", "-s",
    )
    assert result.ret == 0
    count = 3 if kind == "parametrize" else 2
    result.stdout.fnmatch_lines([f"*parity checked {count} items in both orders*"])
