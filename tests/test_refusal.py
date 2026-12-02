"""AC-1.1 and AC-1.12 exercise real pytest sessions; the launch is a stub on the test's own PATH."""

import subprocess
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
    result.stdout.fnmatch_lines(["*pytest-admission: refused launch admission-launch-stub in sink launch_site:launch*"])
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
    result.stdout.fnmatch_lines(["*ERROR at setup of test_launch*", "*refused launch admission-launch-stub in sink launch_site:launch*"])
    assert not (project.path / "launched.txt").exists()


def test_all_sinks_armed_without_relax_table(admission_project):
    project = admission_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch", "launch_site:Runner.launch"]
launch_executables = ["admission-launch-stub"]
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
    result.stdout.fnmatch_lines(["*refused launch admission-launch-stub in sink launch_site:launch*",
                                    "*refused launch admission-launch-stub in sink launch_site:Runner.launch*"])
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
    original = lambda: subprocess.run(["admission-cleanup-launch"])
    module.launch = original
    monkeypatch.setitem(sys.modules, module.__name__, module)
    cleanups = []
    popen_init = subprocess.Popen.__init__

    class Config:
        add_cleanup = staticmethod(cleanups.append)

    install_refusals(
        Config(),
        AdmissionConfig(sinks=("admission_cleanup_sink:launch",), launch_executables=("admission-cleanup-launch",)),
    )
    try:
        assert module.launch.__module__ == original.__module__
        assert module.launch.__qualname__ == original.__qualname__
        assert module.launch.__wrapped__ is original
        with pytest.raises(pytest.fail.Exception, match="refused launch admission-cleanup-launch in sink admission_cleanup_sink:launch"):
            module.launch()
        assert subprocess.Popen.__init__ is not popen_init
    finally:
        for cleanup in reversed(cleanups):
            cleanup()
    assert module.launch is original
    assert subprocess.Popen.__init__ is popen_init
    with pytest.raises(FileNotFoundError):
        module.launch()


LAUNCH_CONFIGURATION = '''
[tool.pytest-admission]
sinks = ["launch_site:launch", "launch_site:run", "launch_site:connect"]
launch_executables = ["admission-launch-stub"]
launch_modules = ["snakemake"]
simulation_list = ["*.py::*"]
[tool.pytest-admission.relax]
env = "ADMISSION_TEST_VENUE"
values = ["toolchain"]
'''

# Each case is a command the sink starts; `refused` names the launch it must be refused as.
COMMAND_CASES = [
    pytest.param(["admission-launch-stub"], "admission-launch-stub", id="executable"),
    pytest.param(["/opt/tools/admission-launch-stub", "x"], "admission-launch-stub", id="executable-path"),
    pytest.param(["env", "A=1", "B=2", "admission-launch-stub"], "admission-launch-stub", id="env-executable"),
    pytest.param(["python", "-m", "snakemake", "--profile", "p"], "python -m snakemake", id="python-module"),
    pytest.param(["SYS", "-m", "snakemake"], "python -m snakemake", id="sys-executable-module"),
    pytest.param(["SYS", "-u", "-m", "snakemake.cli"], "python -m snakemake", id="submodule"),
    pytest.param(["env", "A=1", "SYS", "-m", "snakemake"], "python -m snakemake", id="env-python-module"),
]
RUNS = [
    pytest.param(["env", "A=1", "git", "status"], id="env-git"),
    pytest.param(["git", "--version"], id="git-version"),
    pytest.param(["admission-launch-stub", "--version"], id="named-version"),
    pytest.param(["admission-launch-stub", "-version"], id="named-single-dash-version"),
    pytest.param(["SYS", "-c", "print(1)"], id="python-code"),
    pytest.param(["SYS", "-m", "json.tool", "--help"], id="python-unnamed-module"),
]


def command_project(project, cases, name):
    project.makepyprojecttoml(LAUNCH_CONFIGURATION)
    project.makepyfile(f'''
import sys
import pytest
from launch_site import run

CASES = {[c.values[0] for c in cases]!r}

@pytest.mark.parametrize("command", CASES, ids=range(len(CASES)))
def test_{name}(command):
    run([sys.executable if word == "SYS" else word for word in command])
''')


def test_named_launches_are_refused_and_start_nothing(admission_project):
    project = admission_project
    command_project(project, COMMAND_CASES, "refused")
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(failed=len(COMMAND_CASES))
    for launch in sorted({case.values[1] for case in COMMAND_CASES}):
        result.stdout.fnmatch_lines([f"*pytest-admission: refused launch {launch} in sink launch_site:run*"])
    assert not (project.path / "launched.txt").exists()


def test_other_processes_and_version_queries_run(admission_project):
    project = admission_project
    command_project(project, RUNS, "runs")
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=len(RUNS))
    assert "refused" not in result.stdout.str()


def test_every_case_runs_with_the_permitted_token(admission_project, monkeypatch):
    project = admission_project
    monkeypatch.setenv("ADMISSION_TEST_VENUE", "toolchain")
    command_project(project, [COMMAND_CASES[0], COMMAND_CASES[2]] + RUNS, "token")
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=2 + len(RUNS))
    assert (project.path / "launched.txt").read_text() == "launched"


def test_outside_a_sink_nothing_is_refused(admission_project):
    project = admission_project
    project.makepyprojecttoml(LAUNCH_CONFIGURATION)
    project.makepyfile('''
import socket
import subprocess
import sys

def test_launches_outside_any_sink():
    assert subprocess.run(["admission-launch-stub"]).returncode == 0
    assert subprocess.run(["env", "A=1", "admission-launch-stub"]).returncode == 0
    subprocess.run([sys.executable, "-m", "json.tool", "--help"], capture_output=True, check=True)
    with socket.socket() as stream:
        stream.settimeout(0.2)
        stream.connect_ex(("192.0.2.1", 9))
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=1)
    assert (project.path / "launched.txt").read_text() == "launched"


def test_off_machine_connection_is_refused_and_loopback_is_not(admission_project):
    project = admission_project
    project.makepyprojecttoml(LAUNCH_CONFIGURATION)
    project.makepyfile('''
import socket
import pytest
from launch_site import connect

def test_off_machine():
    connect(("192.0.2.1", 9))

@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_loopback(host):
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family) as server:
        try:
            server.bind((host, 0))
        except OSError:
            pytest.skip("loopback family unavailable")
        server.listen()
        connect((host, server.getsockname()[1]))
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    outcomes = result.parseoutcomes()
    assert outcomes.get("failed") == 1
    assert outcomes.get("passed", 0) + outcomes.get("skipped", 0) == 3
    result.stdout.fnmatch_lines(["*pytest-admission: refused launch connection to 192.0.2.1:9 in sink launch_site:connect*"])


def test_sink_with_doubled_launch_runs(admission_project):
    project = admission_project
    project.makepyprojecttoml(LAUNCH_CONFIGURATION)
    project.makepyfile('''
import subprocess
from launch_site import launch

def test_doubled(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: calls.append(args))
    assert launch() == 42
    assert calls == [(["admission-launch-stub"],)]
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=1)
    assert not (project.path / "launched.txt").exists()


def test_refusal_is_released_when_the_sink_returns(admission_project):
    project = admission_project
    project.makepyprojecttoml(LAUNCH_CONFIGURATION)
    project.makepyfile('''
import subprocess
import pytest
from launch_site import launch

def test_refused_then_free():
    with pytest.raises(pytest.fail.Exception):
        launch()
    assert subprocess.run(["admission-launch-stub"]).returncode == 0
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=1)


KINDS_CONFIGURATION = '''
[tool.pytest-admission]
sinks = [
  "launch_site:call", "launch_site:generator", "launch_site:coroutine",
  "launch_site:async_generator", "launch_site:Runner.static_run", "launch_site:Runner.class_run",
]
launch_executables = ["admission-launch-stub"]
simulation_list = ["*.py::*"]
'''

REFUSAL_HELPERS = '''
import os
import shutil
import subprocess
import pytest

STUB = "admission-launch-stub"
STUB_PATH = shutil.which(STUB)

def refused(sink, function, *args, **kwargs):
    with pytest.raises(pytest.fail.Exception, match=f"refused launch {STUB} in sink launch_site:{sink}"):
        function(*args, **kwargs)
'''


def kinds_project(project, body):
    project.makepyprojecttoml(KINDS_CONFIGURATION)
    project.makepyfile(REFUSAL_HELPERS + "from launch_site import *\n" + body)


def test_static_and_class_sinks_keep_their_descriptor_kind(admission_project):
    project = admission_project
    kinds_project(project, '''
import inspect

def test_descriptor_kinds_are_kept():
    assert isinstance(inspect.getattr_static(Runner, "static_run"), staticmethod)
    assert isinstance(inspect.getattr_static(Runner, "class_run"), classmethod)

@pytest.mark.parametrize("access", ["instance", "class"])
def test_launch_free_calls_run(access):
    target = Runner() if access == "instance" else Runner
    assert target.static_run(["git", "--version"]) == 0
    assert target.class_run(["git", "--version"]) == 0

@pytest.mark.parametrize("access", ["instance", "class"])
def test_launching_calls_are_refused(access):
    target = Runner() if access == "instance" else Runner
    refused("Runner.static_run", target.static_run, [STUB])
    refused("Runner.class_run", target.class_run, [STUB])
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=5)
    assert not (project.path / "launched.txt").exists()


def test_generator_sink_is_active_only_while_its_body_runs(admission_project):
    project = admission_project
    kinds_project(project, '''
def test_launch_in_the_body_is_refused():
    refused("generator", lambda: list(generator([STUB])))

def test_values_sends_and_return_pass_through():
    body = generator(["git", "--version"])
    assert next(body) == "first"
    assert body.send("sent") == "sent"
    with pytest.raises(StopIteration) as stop:
        next(body)
    assert stop.value.value == "done"

def test_consumer_between_yields_is_not_refused():
    body = generator(["git", "--version"])
    assert next(body) == "first"
    assert subprocess.run([STUB]).returncode == 0
    body.close()

def test_throw_and_close_reach_the_body():
    body = generator(["git", "--version"])
    next(body)
    with pytest.raises(ValueError, match="thrown"):
        body.throw(ValueError("thrown"))
    other = generator(["git", "--version"])
    next(other)
    other.close()
    with pytest.raises(StopIteration):
        next(other)
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=4)
    assert (project.path / "launched.txt").read_text() == "launched"


def test_coroutine_and_async_generator_sinks_are_refused_in_the_body(admission_project):
    project = admission_project
    kinds_project(project, '''
import asyncio
import inspect

async def collect(agen):
    return [value async for value in agen]

def test_coroutine_launch_is_refused():
    refused("coroutine", asyncio.run, coroutine([STUB]))

def test_coroutine_result_passes_through():
    assert asyncio.run(coroutine(["git", "--version"])) == "done"
    assert inspect.iscoroutinefunction(coroutine)

def test_other_tasks_are_not_refused_while_the_sink_is_suspended():
    async def bystander():
        await asyncio.sleep(0)
        return subprocess.run([STUB]).returncode

    async def main():
        return await asyncio.gather(coroutine(["git", "--version"]), bystander())

    assert asyncio.run(main()) == ["done", 0]

def test_async_generator_launch_is_refused():
    refused("async_generator", asyncio.run, collect(async_generator([STUB])))

def test_async_generator_values_pass_through():
    assert asyncio.run(collect(async_generator(["git", "--version"]))) == ["first"]
    assert inspect.isasyncgenfunction(async_generator)
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=5)


def test_every_launch_primitive_is_refused_in_every_command_form(admission_project):
    project = admission_project
    kinds_project(project, '''
from pathlib import Path

def exec_case(name):
    function = getattr(os, name)
    environ = dict(os.environ)
    path = STUB_PATH if "p" not in name[4:] else STUB
    arguments = {
        "execl": (path, STUB), "execlp": (path, STUB), "execle": (path, STUB, environ),
        "execlpe": (path, STUB, environ), "execv": (path, [STUB]), "execvp": (path, [STUB]),
        "execve": (path, [STUB], environ), "execvpe": (path, [STUB], environ),
    }[name]
    refused("call", call, function, *arguments)

@pytest.mark.parametrize("name", ["execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe"])
def test_exec_family_is_refused_before_replacing_the_process(name):
    exec_case(name)

@pytest.mark.parametrize("command", [STUB, f"env A=1 {STUB}", f"{STUB} --flag"])
def test_shell_strings_are_refused(command):
    refused("call", call, subprocess.run, command, shell=True)
    refused("call", call, os.system, command)

def test_shell_strings_without_a_named_launch_run():
    assert call(subprocess.run, "git --version", shell=True).returncode == 0
    assert call(os.system, "git --version") == 0

def test_posix_spawn_is_refused_and_unnamed_programs_run():
    refused("call", call, os.posix_spawn, STUB_PATH, [STUB], dict(os.environ))
    refused("call", call, os.posix_spawnp, STUB, [STUB], dict(os.environ))
    pid = call(os.posix_spawnp, "git", ["git", "--version"], dict(os.environ))
    assert os.waitpid(pid, 0)[1] == 0

def test_executable_keyword_decides_the_program():
    refused("call", call, subprocess.run, ["innocuous"], executable=STUB_PATH)
    assert call(subprocess.run, [STUB, "--version"], executable=shutil.which("git")).returncode == 0

def test_bytes_and_path_commands_are_judged_like_strings():
    refused("call", call, subprocess.run, [STUB.encode()])
    refused("call", call, subprocess.run, STUB.encode(), shell=True)
    refused("call", call, subprocess.run, [Path(STUB_PATH)])
    assert call(subprocess.run, [b"git", b"--version"]).returncode == 0
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-q")
    result.assert_outcomes(passed=8 + 3 + 1 + 1 + 1 + 1)
    assert not (project.path / "launched.txt").exists()
