"""AC-1.1 exercises real pytest sessions, without launching an external tool."""

import sys
from types import ModuleType

import pytest

from pytest_admission.config import AdmissionConfig
from pytest_admission.refusal import install_refusals


@pytest.mark.parametrize("token", [None, "toolchian", "", "TOOLCHAIN"], ids=["absent", "misspelt", "empty", "case-sensitive"])
def test_unpermitted_token_refuses_without_launch(admission_project, monkeypatch, token):
    project = admission_project
    if token is not None:
        monkeypatch.setenv("ADMISSION_TEST_VENUE", token)
    project.makepyfile('''
from launch_site import launch

def test_launch():
    launch()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*pytest-admission: refused sink launch_site:launch*"])
    assert not (project.path / "launched.txt").exists()


def test_permitted_token_runs_original(admission_project, monkeypatch):
    project = admission_project
    monkeypatch.setenv("ADMISSION_TEST_VENUE", "toolchain")
    project.makepyfile('''
from launch_site import launch

def test_launch():
    assert launch() == 42
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=1)
    assert (project.path / "launched.txt").read_text() == "launched"


def test_fixture_refusal_is_setup_error(admission_project):
    project = admission_project
    project.makepyfile('''
import pytest
from launch_site import launch

@pytest.fixture
def launched():
    return launch()

def test_launch(launched):
    assert False, "call phase must not run"
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*ERROR at setup of test_launch*", "*refused sink launch_site:launch*"])
    assert not (project.path / "launched.txt").exists()


def test_all_sinks_armed_without_relax_table(admission_project):
    project = admission_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch", "launch_site:Runner.launch"]
simulation_list = ["*.py::*"]
''')
    project.makepyfile('''
from launch_site import launch, Runner

def test_function():
    launch()

def test_method():
    Runner.launch()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["*refused sink launch_site:launch*", "*refused sink launch_site:Runner.launch*"])
    assert not (project.path / "launched.txt").exists()


@pytest.mark.parametrize("sink", ["missing_module:run", "launch_site:missing", "launch_site:Path.__doc__"], ids=["module", "attribute", "noncallable"])
def test_invalid_sink_names_target(admission_project, sink):
    project = admission_project
    project.makepyprojecttoml(f'[tool.pytest-admission]\nsinks = ["{sink}"]')
    project.makepyfile('def test_unused():\n    pass')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*sinks*{sink}*"])
    assert not (project.path / "launched.txt").exists()


def test_refusals_restore_originals_at_config_cleanup(monkeypatch):
    module = ModuleType("admission_cleanup_sink")
    original = lambda: 42
    module.launch = original
    monkeypatch.setitem(sys.modules, module.__name__, module)
    cleanups = []

    class Config:
        add_cleanup = staticmethod(cleanups.append)

    install_refusals(Config(), AdmissionConfig(sinks=("admission_cleanup_sink:launch",)))
    try:
        assert module.launch.__module__ == original.__module__
        assert module.launch.__qualname__ == original.__qualname__
        assert module.launch.__wrapped__ is original
        with pytest.raises(pytest.fail.Exception, match="admission_cleanup_sink:launch"):
            module.launch()
    finally:
        for cleanup in reversed(cleanups):
            cleanup()
    assert module.launch is original
    assert module.launch() == 42
