"""Explicit subprocess harness using this checkout's source."""

from pathlib import Path

import pytest


pytest_plugins = ["pytester"]


@pytest.fixture
def admission_project(pytester, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.delenv("ADMISSION_TEST_VENUE", raising=False)
    pytester.makepyfile(
        launch_site='''
from pathlib import Path

def launch():
    Path("launched.txt").write_text("launched", encoding="utf-8")
    return 42

class Runner:
    @staticmethod
    def launch():
        return launch()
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
simulation_list = ["*.py::*"]
[tool.pytest-admission.relax]
env = "ADMISSION_TEST_VENUE"
values = ["toolchain"]
''')
    return pytester
