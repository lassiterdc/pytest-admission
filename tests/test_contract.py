"""DR-3/AC-1.3: independent arms and real committed definition diffs."""

import json

import pytest


def run(project, *args):
    return project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", *args)


def record(project, count):
    (project.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": count, "gaps": []}))


@pytest.mark.parametrize("source,names,count,message", [
    pytest.param('import pytest\n@pytest.mark.contract("absent")\ndef test_a(): pass', [], 0, "unregistered contract", id="unregistered"),
    pytest.param('import pytest\n@pytest.mark.contract("a")\n@pytest.mark.contract("b")\ndef test_a(): pass', ["a", "b"], 0, "multiple contracts", id="multiple"),
    pytest.param('def test_a(): pass', ["unused"], 1, "contract has no item", id="orphan"),
])
def test_population_arms_are_independent(contract_project, source, names, count, message):
    project, commit = contract_project
    project.makepyfile(test_case=source)
    (project.path / "contracts.toml").write_text("contracts = " + json.dumps(names))
    record(project, count)
    commit()
    result = run(project)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    text = result.stderr.str()
    assert message in text
    for other in {"unregistered contract", "multiple contracts", "contract has no item", "changed test has no contract", "unmarked count"} - {message}:
        assert other not in text


def test_registered_contract_passes(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case='import pytest\n@pytest.mark.contract("a")\ndef test_a(): pass')
    (project.path / "contracts.toml").write_text('[contracts.a]\ndescription = "observable behavior"\n')
    commit()
    run(project).assert_outcomes(passed=1)


def test_unchanged_unmarked_equal_record_passes(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    record(project, 1)
    base = commit()
    (project.path / "notes.txt").write_text("a non-test change")
    commit()
    run(project, "--base", base).assert_outcomes(passed=1)


@pytest.mark.parametrize("edit", ["added", "body", "decorator", "deleted-line", "method", "async"], ids=str)
def test_changed_definition_requires_contract(contract_project, edit):
    project, commit = contract_project
    initial = "def test_old():\n    value = 1\n    assert value == 1\n"
    if edit == "method":
        initial = "class TestGroup:\n    def test_old(self):\n        assert 1 == 1\n"
    if edit == "async":
        initial = "async def test_old():\n    assert 1 == 1\n"
    project.makepyfile(test_case=initial)
    record(project, 1)
    base = commit()
    if edit == "added":
        source = "def test_new(): pass\n"
    elif edit == "decorator":
        source = "import pytest\n@pytest.mark.usefixtures()\n" + initial
    elif edit == "deleted-line":
        source = "def test_old():\n    assert True\n"
    else:
        source = initial.replace("1", "2")
    project.makepyfile(test_case=source)
    commit()
    result = run(project, "--base", base, "--collect-only")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "changed test has no contract" in result.stderr.str()
    assert "unmarked count" not in result.stderr.str()


def test_new_unmarked_test_exceeds_count(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    record(project, 1)
    base = commit()
    project.makepyfile(test_case="def test_old(): pass\ndef test_new(): pass")
    commit()
    result = run(project, "--base", base)
    assert "unmarked count 2 differs from admission record 1" in result.stderr.str()
    assert "changed test has no contract" in result.stderr.str()


@pytest.mark.parametrize("recorded", [0, 2], ids=["zero-forbids-unmarked", "lower-record-required"])
def test_count_must_equal_record(contract_project, recorded):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    record(project, recorded)
    commit()
    result = run(project)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert f"unmarked count 1 differs from admission record {recorded}" in result.stderr.str()


def test_raising_committed_record_is_refused(contract_project):
    project, commit = contract_project
    project.makepyfile(test_case="def test_old(): pass")
    record(project, 0)
    base = commit()
    record(project, 1)
    commit()
    assert "admission record may only fall: 0 -> 1" in run(project, "--base", base).stderr.str()


def test_lowered_record_in_same_change_passes(contract_project):
    project, commit = contract_project
    # makepyfile strips the final newline; removing its last test would then
    # change test_old's newline too, legitimately triggering the changed arm.
    path = project.path / "test_case.py"
    path.write_text("def test_old(): pass\ndef test_removed(): pass\n")
    record(project, 2)
    base = commit()
    path.write_text("def test_old(): pass\n")
    record(project, 1)
    commit()
    run(project, "--base", base).assert_outcomes(passed=1)


@pytest.mark.parametrize("marker", ['@pytest.mark.contract()', '@pytest.mark.contract(3)', '@pytest.mark.contract(name="a")'])
def test_malformed_marker_fails(contract_project, marker):
    project, commit = contract_project
    project.makepyfile(test_case=f"import pytest\n{marker}\ndef test_a(): pass")
    commit()
    assert "invalid contract marker" in run(project).stderr.str()


@pytest.mark.parametrize("setting", ['registry = 3\nrecord = "r.json"', 'registry = "r.toml"', 'registry = "../escape"\nrecord = "r.json"'])
def test_invalid_contract_configuration(admission_project, setting):
    admission_project.makepyprojecttoml("[tool.pytest-admission]\n" + setting)
    result = run(admission_project)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "registry" in result.stderr.str()


def test_changed_unmarked_test_under_subdirectory_root(contract_project):
    project, commit = contract_project
    sub = project.path / "sub"
    sub.mkdir()
    config = sub / "pyproject.toml"
    config.write_text(
        '[tool.pytest-admission]\n'
        'registry = "contracts.toml"\n'
        'record = "admission_record.json"\n'
    )
    (sub / "contracts.toml").write_text("contracts = []\n")
    path = sub / "admission_record.json"
    path.write_text('{"unmarked_tests": 1, "gaps": []}\n')
    (sub / "test_old.py").write_text("def test_old(): pass\n")
    base = commit()
    (sub / "test_new.py").write_text("def test_new(): pass\n")
    path.write_text('{"unmarked_tests": 2, "gaps": []}\n')
    commit()

    result = run(
        project, "-c", str(config), "--rootdir", str(sub),
        "--base", base, "--collect-only", str(sub),
    )
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "changed test has no contract: test_new.py::test_new" in result.stderr.str()
    assert "unmarked count" not in result.stderr.str()
