"""Reviewer probes for chunk 2a.2 (uncommitted)."""

import pytest


def _configure(project):
    project.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch", "launch_site:Runner.launch"]
simulation_list = []
''')


def test_lambda_helper_in_project_does_not_crash_collection(admission_project):
    project = admission_project
    _configure(project)
    project.makepyfile('''
from launch_site import launch

helper = lambda: launch()

def test_lambda():
    helper()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    assert "INTERNALERROR" not in result.stderr.str() + result.stdout.str()
    assert result.ret == pytest.ExitCode.USAGE_ERROR


def test_instance_call_of_declared_method_sink_is_simulation_bearing(admission_project):
    project = admission_project
    _configure(project)
    project.makepyfile('''
from launch_site import Runner

def test_instance():
    runner = Runner()
    runner.launch()
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
