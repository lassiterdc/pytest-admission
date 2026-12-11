"""AC-A1-1: attribute_sinks places an unresolved-receiver call to a listed method name."""

import json

import pytest

from pytest_admission.config import read_config


SINK = "sim_site:Sim.compile_x"


def configure(project, sinks, attribute_sinks=None):
    declared = "" if attribute_sinks is None else f"attribute_sinks = {json.dumps(attribute_sinks)}\n"
    project.makepyprojecttoml(f'''
[tool.pytest-admission]
sinks = {json.dumps(sinks)}
{declared}simulation_list = []
''')
    project.makepyfile(sim_site='''
class Sim:
    def compile_x(self):
        return "compiled"

    def other(self):
        return "other"

    def plain(self):
        return "plain"
''')


def artifact(project):
    files = list((project.path / ".pytest_cache" / "admission").glob("*.json"))
    assert len(files) == 1
    record, = json.loads(files[0].read_text()).values()
    return record


def run(project):
    return project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "-q",
                                        "--collect-only")


def write_test(project, call):
    project.makepyfile(test_case=f'''
import pytest

@pytest.fixture
def sim():
    return object()

def test_it(sim):
    {call}
''')


def test_listed_method_name_on_unresolved_receiver_is_simulation_bearing(admission_project):
    configure(admission_project, [SINK], [SINK])
    write_test(admission_project, "sim.compile_x()")
    result = run(admission_project)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*simulation_list missing simulation-bearing tests:*"])
    record = artifact(admission_project)
    assert record["tier"] == "simulation-bearing"
    assert record["sinks"] == [SINK]
    assert all(route[-1] == SINK for route in record["routes"])
    assert record["routes"][0][0].endswith(":test_it")


def test_same_body_without_attribute_sinks_stays_fast(admission_project):
    configure(admission_project, [SINK])
    write_test(admission_project, "sim.compile_x()")
    assert run(admission_project).ret == pytest.ExitCode.OK
    record = artifact(admission_project)
    assert record["tier"] == "fast"
    assert record["sinks"] == []


def test_unlisted_method_names_are_not_matched(admission_project):
    configure(admission_project, [SINK, "sim_site:Sim.other"], [SINK])
    write_test(admission_project, "sim.other()\n    sim.plain()")
    assert run(admission_project).ret == pytest.ExitCode.OK
    assert artifact(admission_project)["tier"] == "fast"


def test_each_listed_entry_matches_only_its_own_method_name(admission_project):
    configure(admission_project, [SINK, "sim_site:Sim.other"], [SINK, "sim_site:Sim.other"])
    write_test(admission_project, "sim.other()")
    run(admission_project)
    assert artifact(admission_project)["sinks"] == ["sim_site:Sim.other"]


def test_resolved_receiver_is_not_rematched_by_name(admission_project):
    configure(admission_project, [SINK], [SINK])
    admission_project.makepyfile(test_case='''
from sim_site import Sim

def test_it():
    Sim().plain()
''')
    assert run(admission_project).ret == pytest.ExitCode.OK
    assert artifact(admission_project)["tier"] == "fast"


@pytest.mark.parametrize("body,key", [
    pytest.param('sinks = ["sim_site:Sim.compile_x"]\nattribute_sinks = ["sim_site:Sim.other"]',
                 "not listed in sinks", id="absent-from-sinks"),
    pytest.param('sinks = ["sim_site:launch"]\nattribute_sinks = ["sim_site:launch"]',
                 "Class.method", id="no-class-qualifier"),
    pytest.param('sinks = ["sim_site:Sim.compile_x"]\nattribute_sinks = "sim_site:Sim.compile_x"',
                 "attribute_sinks", id="not-array"),
])
def test_invalid_attribute_sinks_is_usage_error(tmp_path, body, key):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest-admission]\n" + body + "\n")
    with pytest.raises(pytest.UsageError) as error:
        read_config(tmp_path)
    assert "attribute_sinks" in str(error.value)
    assert key in str(error.value)


def test_attribute_sinks_is_read_and_defaults_empty(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest-admission]\nsinks = ["a:B.c", "a:d"]\nattribute_sinks = ["a:B.c"]\n')
    assert read_config(tmp_path).attribute_sinks == ("a:B.c",)
    (tmp_path / "pyproject.toml").write_text('[tool.pytest-admission]\nsinks = ["a:B.c"]\n')
    assert read_config(tmp_path).attribute_sinks == ()
