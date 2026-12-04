import json
import sys

import pytest

from pytest_admission.config import Source
from pytest_admission.timing import ItemTiming, TierKey, TierRecord, load_records, skipped_everywhere


def test_skipped_everywhere_requires_all_selecting_sources():
    a, b, c = (Source("ci.yml", job) for job in ("a", "b", "c"))
    inventories = {a: ({"skip", "missing", "pass", "fail", "stale"},), b: ({"skip", "stale"},),
                   c: ({"missing", "pass", "fail"},)}
    key = TierKey("host", "serial", False)

    def record(source, finished, tests, **kw):
        return TierRecord("tier", key, str(finished), "subject", finished, True, 1, 1, 0,
                          tests={n: ItemTiming(outcome, 0, 0) for n, outcome in tests.items()},
                          source=source, **kw)

    records = [record(a, 1, {"skip": "passed", "stale": "skipped"}),
               record(a, 2, {"skip": "skipped", "missing": "skipped", "pass": "passed", "fail": "failed"}),
               record(b, 3, {"skip": "skipped", "stale": "skipped"}),
               record(c, 4, {"missing": "skipped"}, cached=True)]
    assert skipped_everywhere(inventories, records) == (["skip"], {"missing": [c], "stale": [a]})


def test_multi_invocation_source_requires_evidence_for_each_selection():
    source = Source("ci.yml", "checks")
    key = TierKey("host", "serial", False)
    inventories = {source: ({"shared", "first"}, {"shared", "second"})}

    def record(finished, tests):
        return TierRecord("tier", key, str(finished), "subject", finished, True, 1, 1, 0,
                          tests={node: ItemTiming(outcome, 0, 0) for node, outcome in tests.items()},
                          source=source)

    first = record(1, {"shared": "passed", "first": "skipped"})
    second = record(2, {"shared": "skipped", "second": "skipped"})
    assert skipped_everywhere(inventories, [second]) == (["second"], {"first": [source], "shared": [source]})
    assert skipped_everywhere(inventories, [first, second]) == (["first", "second"], {})
    retry = record(3, {"shared": "skipped", "first": "passed"})
    assert skipped_everywhere(inventories, [first, second, retry]) == (["second", "shared"], {})


@pytest.mark.parametrize("parallel", [False, True], ids=["serial", "xdist"])
def test_records_real_phase_outcomes_and_fixture_shares(contract_project, monkeypatch, parallel):
    project, commit = contract_project
    project.makepyprojecttoml('''
[tool.pytest-admission.tier_records]
directory = "timing"
''')
    project.makepyfile(test_sample='''
import pytest

@pytest.fixture(scope="module", params=[1, 2])
def shared(request):
    return request.param

def test_first(shared):
    assert shared in (1, 2)

def test_second(shared):
    assert shared < 2

def test_skipped():
    pytest.skip("not in this environment")
''')
    subject = commit()
    monkeypatch.setenv("PYTEST_ADMISSION_TIER", "unit")
    monkeypatch.setenv("PYTEST_ADMISSION_HOST", "reference")
    args = ["-p", "pytest_admission.plugin"]
    if parallel:
        monkeypatch.setenv("PYTEST_ADMISSION_EXECUTION_MODE", "xdist-2")
        args += ["-p", "xdist.plugin", "-n", "2"]
    result = project.runpytest_subprocess(*args)
    result.assert_outcomes(passed=3, failed=1, skipped=1)
    folder = project.path / "timing"
    record, = load_records([folder])
    assert record.complete and record.commit == subject
    assert record.key == TierKey("reference", "xdist-2" if parallel else "serial", False)
    assert record.wall_seconds >= record.session_seconds >= 0
    assert record.tests["test_sample.py::test_second[2]"].outcome == "failed"
    assert record.tests["test_sample.py::test_second[2]"].failing_seconds > 0
    assert record.tests["test_sample.py::test_skipped"].outcome == "skipped"
    for index, param in enumerate((1, 2)):
        first, second = (record.tests[f"test_sample.py::test_{test}[{param}]"] for test in ("first", "second"))
        instance, = first.fixtures
        assert instance == second.fixtures[0]
        assert (instance.definition, instance.scope_node, instance.parameter_index) == (
            "test_sample.py::shared", "test_sample.py", index,
        )
        samples = record.fixtures[instance]
        assert first.fixture_setup_seconds == second.fixture_setup_seconds
        assert first.fixture_setup_seconds + second.fixture_setup_seconds == pytest.approx(sum(samples) / len(samples))
    assert record.attributed_seconds == pytest.approx(record.session_seconds + sum(
        row.setup_seconds + row.body_seconds for row in record.tests.values() if row.outcome == "passed"))

    assert project.runpytest_subprocess("-p", "pytest_admission.plugin", "--collect-only").ret == 0
    assert [record.run_id] == [run.run_id for run in load_records([folder])]


def test_skipped_everywhere_fails_only_after_selecting_sources_report(contract_project, monkeypatch):
    project, commit = contract_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
[tool.pytest-admission.tier_records]
directory = "timing"
[[tool.pytest-admission.jobs]]
name = "ci"
sources = [{workflow="ci.yml", job="a"}, {workflow="ci.yml", job="b"}]
''')
    (project.path / "ci.yml").write_text('''
jobs:
  a:
    steps:
      - run: pytest test_sample.py
  b:
    steps:
      - run: pytest test_sample.py::test_skip
''')
    (project.path / "admission_record.json").write_text(json.dumps({"unmarked_tests": 2, "gaps": []}))
    project.makepyfile(test_sample='''
import os
import pytest

@pytest.mark.skipif(not os.environ.get("RUN_TEST"), reason="optional capability")
def test_skip():
    assert os.environ.get("RUN_TEST") == "yes"

def test_other():
    assert 1 + 1 == 2
''')
    commit()
    monkeypatch.setenv("PYTEST_ADMISSION_TIER", "unit")
    monkeypatch.setenv("PYTEST_ADMISSION_WORKFLOW", "ci.yml")
    monkeypatch.setenv("PYTEST_ADMISSION_JOB", "a")
    project.runpytest_subprocess("-p", "pytest_admission.plugin", "test_sample.py").assert_outcomes(passed=1, skipped=1)

    def check():
        return project.run(sys.executable, "-m", "pytest_admission.cli", "check")

    missing = check()
    assert missing.ret == 0
    assert missing.stdout.str().strip() == "[outcomes] NOT EVALUATED: test_sample.py::test_skip: missing outcomes from ci.yml:b"

    monkeypatch.setenv("PYTEST_ADMISSION_JOB", "b")
    project.runpytest_subprocess("-p", "pytest_admission.plugin", "test_sample.py::test_skip").assert_outcomes(skipped=1)
    refused = check()
    assert refused.ret == 1
    assert refused.stdout.str().strip() == "[outcomes] skipped in every selecting source: test_sample.py::test_skip"

    monkeypatch.setenv("RUN_TEST", "yes")
    project.runpytest_subprocess("-p", "pytest_admission.plugin", "test_sample.py::test_skip").assert_outcomes(passed=1)
    evaluated = check()
    assert evaluated.ret == 0
    assert not evaluated.stdout.str().strip()
