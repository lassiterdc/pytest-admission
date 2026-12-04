import json
import sys
from textwrap import dedent

import pytest

from pytest_admission.cli import main
from pytest_admission.killmatrix import Mutant, run_matrix


SOURCE = "src/subject/__init__.py"
TESTS = "tests/test_subject.py"


def put(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(dedent(text).lstrip("\n"), encoding="utf-8")
    return file


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    root = tmp_path / "original"
    put(root, "pytest.ini", "[pytest]\ntestpaths = tests\n")
    put(root, "conftest.py", """
        from pathlib import Path
        import sys

        sys.path.insert(0, str(Path(__file__).parent / 'src'))
    """)
    return root


def type_checker():
    # Synthetic checker: a string return violates this project's contract.
    return [sys.executable, "-c", dedent("""
        import ast
        import pathlib
        import sys

        tree = ast.parse(pathlib.Path(sys.argv[1]).read_text())
        sys.exit(any(isinstance(node, ast.Return) and isinstance(node.value, ast.Constant)
                     and isinstance(node.value.value, str) for node in ast.walk(tree)))
    """), SOURCE]


def test_copied_mutant_distinguishes_kills_survivals_and_no_evidence(checkout, tmp_path):
    original = 'def value(kind):\n    return 1\n'
    source = put(checkout, SOURCE, original)
    put(checkout, "testdata/expected.txt", "1\n")
    put(checkout, TESTS, f"""
        import sys
        import subprocess
        from pathlib import Path
        import pytest

        def test_fast_detector():
            from subject import value
            assert value('kill') == int(Path('testdata/expected.txt').read_text())

        def test_slow_subprocess_detector():
            result = subprocess.check_output([
                sys.executable, '-c', "from subject import value; print(value('kill'))",
            ], text=True)
            assert int(result) == 1

        def test_crash_then_assert():
            from subject import value
            assert value('crash') in (1, 2)

        @pytest.fixture
        def fixture_value():
            from subject import value
            yield value('survive')
            assert value('survive') in (1, 2)

        def test_completed_pass(fixture_value):
            assert fixture_value in (1, 2)

        def test_unactivated():
            from subject import value
            assert value('unactivated') == 1

        def test_wrong_tree(monkeypatch):
            if '_alter' in Path({SOURCE!r}).read_text():
                monkeypatch.syspath_prepend({str(checkout / 'src')!r})
            from subject import value
            assert value('wrong-tree') == 1

        def test_no_reach():
            assert Path('testdata/expected.txt').read_text().strip() == '1'
    """)
    replacement = dedent("""\
        def value(kind):
            if kind == 'unactivated':
                return 2
            return _alter(kind)

        def _alter(kind):
            if kind == 'crash':
                raise RuntimeError('crash after activation')
            return 2
    """)
    mutants = [
        Mutant("subject.x_value__mutmut_1", SOURCE, 2, "altered-function", replacement, 4),
        Mutant("subject.x_value__mutmut_2", SOURCE, 2, "bad-type",
               "def value(kind):\n    return 'not an int'\n", 2),
    ]
    seconds = {f"{TESTS}::{case}": cost for case, cost in (
        ("test_fast_detector", 1), ("test_slow_subprocess_detector", 10),
        ("test_completed_pass", 2), ("test_crash_then_assert", 20),
        ("test_unactivated", 20), ("test_wrong_tree", 20),
    )}
    manifest = tmp_path / "mutants.json"
    manifest.write_text(json.dumps([vars(mutant) for mutant in mutants]))
    times = tmp_path / "times.json"
    times.write_text(json.dumps(seconds))
    report = tmp_path / "report.json"
    assert main([
        "kill-matrix", "--root", str(checkout), "--package", "subject",
        "--mutants", str(manifest), "--seconds", str(times), "--scratch", str(tmp_path),
        "--cache", str(tmp_path / "cache.sqlite"), "--output", str(report),
        "--type-check", json.dumps(type_checker()),
    ]) == 0
    result = json.loads(report.read_text())
    assert result["footprints"][f"{TESTS}::test_completed_pass"] == {
        "setup": {SOURCE: [2]}, "teardown": {SOURCE: [2]},
    }
    assert result["footprints"][f"{TESTS}::test_slow_subprocess_detector"]["call"][SOURCE] == [1, 2]
    assert result["excluded"] == [mutants[1].id]
    assert {(pair["mutant"], pair["nodeid"]): (pair["validity"], pair["outcome"])
            for pair in result["pairs"]} == {
        (mutants[0].id, f"{TESTS}::{case}"): evidence
        for case, evidence in (
            ("test_fast_detector", ("observed", "kill")),
            ("test_slow_subprocess_detector", ("observed", "kill")),
            ("test_crash_then_assert", ("incomplete", "no kill")),
            ("test_completed_pass", ("observed", "no kill")),
            ("test_unactivated", ("invalid", "no kill")),
            ("test_wrong_tree", ("invalid", "no kill")),
        )
    }
    assert result["removable"] == [f"{TESTS}::test_slow_subprocess_detector", f"{TESTS}::test_completed_pass"]
    assert source.read_text() == original


def test_cache_reuses_pair_until_test_or_footprint_changes(checkout, tmp_path):
    put(checkout, SOURCE, """
        from .helper import limit

        def value(kind):
            return int(limit() > 0)
    """)
    put(checkout, "src/subject/helper.py", "def limit():\n    return 1\n")
    calls = tmp_path / "mutated-calls"

    def test_source(predicate):
        put(checkout, TESTS, f"""
            from pathlib import Path
            from subject import value

            def test_value():
                actual = value(None)
                if actual != 1:
                    with Path({str(calls)!r}).open('a') as marker:
                        print(actual, file=marker)
                assert {predicate}
        """)

    test_source("actual == 1")
    mutant = Mutant("subject.x_value__mutmut_1", SOURCE, 4, "subtract-limit", dedent("""\
        from .helper import limit

        def value(kind):
            return 10 - limit()
    """), 4)
    node = f"{TESTS}::test_value"

    def measure():
        result = run_matrix(
            checkout, [mutant], package="subject", type_check=type_checker(),
            attributed_seconds={node: 1}, cache_path=tmp_path / "cache.sqlite", scratch=tmp_path,
        )
        return result["pairs"]

    pair = {"mutant": mutant.id, "nodeid": node, "validity": "observed", "outcome": "kill"}
    assert measure() == [pair]
    assert measure() == [pair]
    assert calls.read_text().splitlines() == ["9"]

    test_source("actual in (1, 9)")
    assert measure() == [pair | {"outcome": "no kill"}]
    put(checkout, "src/subject/helper.py", "def limit():\n    return 2\n")
    assert measure() == [pair]
    assert calls.read_text().splitlines() == ["9", "9", "8"]
