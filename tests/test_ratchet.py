from io import BytesIO
import json
import sys
from zipfile import ZipFile

from pytest_admission import ratchet
from pytest_admission.ratchet import Ceiling, concentration, evaluate, latest_records
from pytest_admission.timing import FixtureInstance, ItemTiming, TierKey, TierRecord, dump_record


KEY = TierKey("reference", "xdist-8x-auto", False)


def observation(seconds, run_id, **extra):
    options = {"commit": "subject", "complete": True, "wall_seconds": 1000, "core_count": 4,
               "session_seconds": seconds}
    options.update(extra)
    return TierRecord("D", KEY, str(run_id), finished_ns=run_id, **options)


def test_frozen_tolerance_does_not_float_with_the_latest_window(capsys):
    initial = [observation(100, n) for n in range(1, 6)]
    assert evaluate(initial, "D", KEY, None) == 3
    proposal = capsys.readouterr().out.split("PROPOSED CEILING: ")[1].splitlines()[0]
    assert json.loads(proposal)["seconds"] == 100
    assert json.loads(proposal)["tolerance"] == 0

    ceiling = Ceiling(100, 0)
    latest = [observation(seconds, n) for n, seconds in enumerate([90, 95, 120, 120, 130], 6)]
    assert evaluate(latest_records(initial + latest, "D", KEY), "D", KEY, ceiling) == 1
    assert "OVER CEILING: median 120 s; ceiling 100 s; frozen tolerance 0 s" in capsys.readouterr().out
    assert evaluate(latest_records(initial, "D", KEY), "D", KEY, ceiling) == 0
    assert "WITHIN CEILING: median 100 s" in capsys.readouterr().out


def test_lower_suggestion_uses_range_of_its_own_window(capsys):
    records = [observation(seconds, n) for n, seconds in enumerate([88, 89, 90, 92, 94], 1)]
    assert evaluate(records, "D", KEY, Ceiling(100, 1)) == 0
    proposal = capsys.readouterr().out.split("PROPOSED CEILING: ")[1].splitlines()[0]
    row = json.loads(proposal)
    assert (row["seconds"], row["tolerance"]) == (90, 6)


def test_short_history_ignores_cached_partial_other_commit_and_other_key(capsys):
    records = [observation(100, n) for n in range(1, 5)]
    assert evaluate(latest_records(records, "D", KEY), "D", KEY, Ceiling(100, 0)) == 3
    assert f"NOT EVALUATED: 4 of 5 records for D {KEY}" in capsys.readouterr().out
    records = records[:2] + [observation(100, 5, cached=True), observation(100, 6, complete=False),
                             observation(100, 7, commit="other"), observation(100, 8, part_count=2),
                             observation(100, 9, commit="")]
    records[1].key = TierKey(KEY.host, "serial", False)
    records.append(observation(100, 10))
    assert evaluate(latest_records(records, "D", KEY, "subject"), "D", KEY, Ceiling(100, 0)) == 3
    assert f"NOT EVALUATED: 2 of 5 records for D {KEY}" in capsys.readouterr().out


def test_shards_one_fixture_one_run_not_wall_time():
    fixture = FixtureInstance("conftest.py::expensive", "", -1)
    left = observation(1, 1, part=1, part_count=2, tests={"a": ItemTiming("passed", 10, 2, (fixture,), 10)},
                       fixtures={fixture: [10]})
    right = observation(1, 1, part=2, part_count=2, tests={"b": ItemTiming("passed", 14, 3, (fixture,), 14)},
                        fixtures={fixture: [14]})
    run, = latest_records([left, right], "D", KEY)
    assert run.attributed_seconds == 19  # 2 s session + 5 s bodies + one 12 s estimated setup
    assert run.wall_seconds == 1000
    assert [run.tests[node].setup_seconds for node in ("a", "b")] == [6, 6]
    assert latest_records([left], "D", KEY) == []
    assert latest_records([left, right, left], "D", KEY) == [run]
    conflicting = observation(2, 1, part=1, part_count=2, tests=left.tests, fixtures=left.fixtures)
    assert latest_records([left, right, conflicting], "D", KEY) == []


def test_concentration_enforces_only_at_threshold(capsys):
    run = observation(0, 1, tests={f"t{i}": ItemTiming("passed", 0, 0.5) for i in range(99)})
    run.tests["t0"].body_seconds = 9
    assert concentration(run) == (("test t0", 9), [])
    run.tests["t99"] = ItemTiming("passed", 0, 0.5)
    assert concentration(run) == (("test t0", 9), [("test t0", 9)])
    assert evaluate([run] * 5, "D", KEY, Ceiling(100, 0)) == 1
    assert "OVER CONCENTRATION CAP: 9 s test t0" in capsys.readouterr().out


def test_concentration_uses_whole_fixture_setup_not_individual_shares():
    instance = FixtureInstance("conftest.py::cache", "", 0)
    tests = {f"test_{n}": ItemTiming("passed", 0.05, 1, (instance,), .05) for n in range(100)}
    run = observation(0, 1, tests=tests, fixtures={instance: [5]})
    largest, offenders = concentration(run)
    assert largest == ("fixture conftest.py::cache [, 0]", 5)
    assert offenders == [largest]


def test_cli_demands_a_new_ruling_with_named_tests_for_a_raise(contract_project):
    project, commit = contract_project
    project.makepyprojecttoml('''
[tool.pytest-admission.ceilings]
path = "ceilings.json"
[tool.pytest-admission.tier_records]
directory = "state"
''')
    path = project.path / "ceilings.json"
    row = Ceiling(100, 0).row("D", KEY)
    path.write_text(json.dumps({"ceilings": [row]}))
    base = commit()
    state = project.path / "state"
    state.mkdir()
    for n in range(1, 6):
        (state / f"tier-record-{n}.json").write_text(dump_record(observation(105, n)))

    def ratchet():
        return project.run(sys.executable, "-m", "pytest_admission.cli", "ratchet", "--base", base,
                           "--tier", "D", "--host", KEY.host, "--execution-mode", KEY.execution_mode)

    row["seconds"] = 105
    path.write_text(json.dumps({"ceilings": [row]}))
    result = ratchet()
    assert result.ret == 1
    assert "needs a new ruling naming the tests" in result.stdout.str()
    row["rulings"] = [{"from": 100, "to": 105, "decision": "developer decision", "tests": ["test_new"]}]
    path.write_text(json.dumps({"ceilings": [row]}))
    assert ratchet().ret == 0

    row.update(seconds=100, tolerance=5, rulings=[])
    path.write_text(json.dumps({"ceilings": [row]}))
    result = ratchet()
    assert result.ret == 1
    assert "tolerance is frozen" in result.stdout.str()

    for n, seconds in enumerate([87, 89, 90, 91, 93], 6):
        (state / f"tier-record-{n}.json").write_text(dump_record(observation(seconds, n)))
    # The measured proposal remains valid when a newer run moves the window.
    (state / "tier-record-11.json").write_text(dump_record(observation(93, 11)))
    row.update(seconds=90, tolerance=6)
    path.write_text(json.dumps({"ceilings": [row]}))
    assert ratchet().ret == 0

    row.update(tolerance=5)
    path.write_text(json.dumps({"ceilings": [row]}))
    assert ratchet().ret == 1


def test_hosted_history_uses_completion_not_creation_order(monkeypatch):
    # Run 1 started earlier but finished after run 2. Only its artifact
    # can contain a timing record newer than the current window's cutoff.
    workflow_runs = [
        {"id": 2, "conclusion": "success", "updated_at": "2026-01-01T00:00:02Z"},
        {"id": 1, "conclusion": "failure", "updated_at": "2026-01-01T00:00:10Z"},
        {"id": 3, "conclusion": "cancelled", "updated_at": "2026-01-01T00:00:11Z"},
    ]
    archive = BytesIO()
    written = observation(10, 1767225609000000000)
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("timing/tier-record-example.json", dump_record(written))

    def respond(request, timeout):
        path = request.full_url.split("?")[0]
        if path.endswith("/workflows/test.yml/runs"):
            return BytesIO(json.dumps({"workflow_runs": workflow_runs}).encode())
        if path.endswith("/runs/1/artifacts"):
            return BytesIO(json.dumps({"artifacts": [
                {"id": 8, "name": "tier-record-D-reference-1", "expired": False},
            ]}).encode())
        if path.endswith("/artifacts/8/zip"):
            return BytesIO(archive.getvalue())
        raise AssertionError(f"unneeded Actions request: {path}")

    monkeypatch.setattr(ratchet, "urlopen", respond)
    batches = list(ratchet.github_records("owner/repo", "test.yml", tier="D", token="example",
                                        oldest_needed=lambda: 1767225608000000000))
    assert batches == [[written]]
