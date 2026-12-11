"""AC-A1-2: a rise in simulation_listed is admitted only under a ruling the merge base lacks."""

import json
import sys

import pytest

from test_simulation_list import IDS, configure, run

RULING = "G1 Q2, run example"


def set_record(project, **fields):
    path = project.path / "admission_record.json"
    data = json.loads(path.read_text())
    data.update(fields)
    for key in [key for key, value in fields.items() if value is None]:
        del data[key]
    path.write_text(json.dumps(data))


def base_then_rise(contract_project, *, base_fields=None, rise_fields=None):
    """Commit a base recording 1 listed entry, then a branch listing 2 with its own record."""
    project, commit = contract_project
    configure(project, IDS, record_count=1)
    set_record(project, **(base_fields or {}))
    base = commit()
    set_record(project, simulation_listed=2, **(rise_fields or {}))
    commit()
    return project, base


def test_rise_without_ruling_is_refused(contract_project):
    project, base = base_then_rise(contract_project)
    result = run(project, "check", "--base", base)
    assert result.ret == 1
    assert "simulation_listed admission record may only fall: 1 -> 2" in result.stdout.str()


def test_rise_with_ruling_the_base_lacks_is_admitted(contract_project):
    project, base = base_then_rise(contract_project, rise_fields={"simulation_listed_rise_ruling": RULING})
    result = run(project, "check", "--base", base)
    assert result.ret == 0, result.stdout.str()
    assert "may only fall" not in result.stdout.str()


def test_rise_is_refused_again_when_the_base_holds_the_same_ruling(contract_project):
    project, base = base_then_rise(
        contract_project,
        base_fields={"simulation_listed_rise_ruling": RULING},
        rise_fields={"simulation_listed_rise_ruling": RULING},
    )
    result = run(project, "check", "--base", base)
    assert result.ret == 1
    assert "simulation_listed admission record may only fall: 1 -> 2" in result.stdout.str()


def test_rise_under_a_different_ruling_than_the_base_holds_is_admitted(contract_project):
    project, base = base_then_rise(
        contract_project,
        base_fields={"simulation_listed_rise_ruling": RULING},
        rise_fields={"simulation_listed_rise_ruling": RULING + " again"},
    )
    assert run(project, "check", "--base", base).ret == 0


def test_base_ruling_alone_does_not_license_a_rise(contract_project):
    # The ruling must be on the branch's own record, not only the base's.
    project, base = base_then_rise(
        contract_project,
        base_fields={"simulation_listed_rise_ruling": RULING},
        rise_fields={"simulation_listed_rise_ruling": None},
    )
    assert run(project, "check", "--base", base).ret == 1


def test_ruling_does_not_license_a_larger_list_than_the_record(contract_project):
    # The count-equals-record check is unchanged by the ruling.
    project, base = base_then_rise(contract_project, rise_fields={"simulation_listed_rise_ruling": RULING})
    set_record(project, simulation_listed=1)
    result = run(project, "check", "--base", base)
    assert result.ret == 1
    assert "simulation_listed count 2 differs from admission record 1" in result.stdout.str()


@pytest.mark.parametrize("value", ["", "   ", 3, None, ["x"]], ids=["empty", "blank", "int", "null", "list"])
def test_ruling_must_be_a_non_empty_string(contract_project, value):
    project, base = base_then_rise(contract_project)
    path = project.path / "admission_record.json"
    data = json.loads(path.read_text())
    data["simulation_listed_rise_ruling"] = value
    path.write_text(json.dumps(data))
    result = run(project, "check", "--base", base)
    assert result.ret == 1
    assert "simulation_listed_rise_ruling must be a non-empty string" in result.stdout.str()


def test_writer_refuses_a_rise_while_the_record_carries_no_ruling(contract_project):
    project, commit = contract_project
    configure(project, IDS, record_count=1)
    commit()
    path = project.path / "admission_record.json"
    before = path.read_bytes()
    result = run(project, "record")
    assert result.ret == 1
    assert "simulation_listed admission record may only fall: 1 -> 2" in result.stdout.str()
    assert path.read_bytes() == before


def test_writer_admits_a_rise_while_the_record_carries_a_ruling_and_keeps_it(contract_project):
    project, commit = contract_project
    configure(project, IDS, record_count=1)
    set_record(project, simulation_listed_rise_ruling=RULING)
    commit()
    assert run(project, "record").ret == 0
    data = json.loads((project.path / "admission_record.json").read_text())
    assert data["simulation_listed"] == 2
    assert data["simulation_listed_rise_ruling"] == RULING


def test_writer_ruling_licenses_only_the_list_count(contract_project):
    # unmarked_tests keeps its falling-only rule even under a ruling.
    project, commit = contract_project
    configure(project, IDS, record_count=2)
    set_record(project, simulation_listed_rise_ruling=RULING, unmarked_tests=0)
    commit()
    result = run(project, "record")
    assert result.ret == 1
    assert "unmarked_tests admission record may only fall: 0 -> 2" in result.stdout.str()


def test_check_prints_the_ruling_beside_both_counts(contract_project):
    project, base = base_then_rise(contract_project, rise_fields={"simulation_listed_rise_ruling": RULING})
    result = run(project, "check", "--base", base)
    assert result.ret == 0
    output = result.stdout.str() + result.stderr.str()
    assert RULING in output and "1" in output and "2" in output
