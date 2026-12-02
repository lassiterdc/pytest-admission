"""Explicit subprocess harness using this checkout's source."""

import os
from pathlib import Path
import stat

import pytest


pytest_plugins = ["pytester"]


@pytest.fixture
def admission_project(pytester, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.delenv("ADMISSION_TEST_VENUE", raising=False)
    # Explicit command-session mode for legacy arm tests that also exercise
    # runtime refusal. Ordinary-session probes deliberately omit this plugin.
    pytester.makepyfile(admission_checks='''
import pytest
from pytest_admission.plugin import CHECK_MODE

@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    config.stash[CHECK_MODE] = True
''')
    # The fixture sink starts a launch executable that is a stub on the test's own
    # PATH, so a refusal test never runs a real tool.
    stub_directory = pytester.path / "stub_bin"
    stub_directory.mkdir()
    stub = stub_directory / "admission-launch-stub"
    stub.write_text("#!/bin/sh\nprintf launched > launched.txt\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{stub_directory}{os.pathsep}{os.environ['PATH']}")
    pytester.makepyfile(
        launch_site='''
import asyncio
import socket
import subprocess

def run(command):
    return subprocess.run(command).returncode

def connect(address):
    socket.create_connection(address, timeout=1).close()

def launch():
    subprocess.run(["admission-launch-stub"], check=True)
    return 42

def call(function, *args, **kwargs):
    return function(*args, **kwargs)

def generator(command):
    subprocess.run(command)
    received = yield "first"
    yield received
    return "done"

async def coroutine(command):
    await asyncio.sleep(0)
    subprocess.run(command)
    return "done"

async def async_generator(command):
    await asyncio.sleep(0)
    subprocess.run(command)
    yield "first"

class Runner:
    @staticmethod
    def launch():
        return launch()

    @staticmethod
    def static_run(command):
        return subprocess.run(command).returncode

    @classmethod
    def class_run(cls, command):
        assert cls is Runner
        return subprocess.run(command).returncode
'''
    )
    pytester.makeconftest('''
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
''')
    pytester.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch"]
launch_executables = ["admission-launch-stub"]
simulation_list = ["*.py::*"]
[tool.pytest-admission.relax]
env = "ADMISSION_TEST_VENUE"
values = ["toolchain"]
''')
    return pytester


@pytest.fixture
def contract_project(admission_project):
    """A real Git history is part of the changed-definition contract."""
    project = admission_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
''')
    (project.path / "contracts.toml").write_text('contracts = []\n')
    (project.path / "admission_record.json").write_text('{"unmarked_tests": 0, "gaps": []}\n')
    project.run("git", "init", "-q")
    project.run("git", "config", "user.email", "tests@example.invalid")
    project.run("git", "config", "user.name", "Admission Tests")
    (project.path / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")

    def commit():
        assert project.run("git", "add", ".").ret == 0
        assert project.run("git", "commit", "-qm", "test snapshot").ret == 0
        return project.run("git", "rev-parse", "HEAD").stdout.str().strip()

    return project, commit
