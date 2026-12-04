import sys
from textwrap import dedent

from pytest_admission.killmatrix import Mutant, run_matrix


SOURCE = "src/subject/__init__.py"
TESTS = "tests/test_subject.py"


def _run_one(tmp_path, monkeypatch, test_source, *, test_file=TESTS):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    root = tmp_path / "original"
    source = root / SOURCE
    source.parent.mkdir(parents=True)
    source.write_text("def value():\n    return 1\n", encoding="utf-8")
    tests = root / test_file
    tests.parent.mkdir(parents=True)
    tests.write_text(dedent(test_source), encoding="utf-8")
    mutant = Mutant("subject.value.1", SOURCE, 2, "value-returns-2", "def value():\n    return 2\n", 2)
    node = f"{test_file}::test_value"
    report = run_matrix(
        root, [mutant], package="subject", type_check=[sys.executable, "-c", "pass"],
        attributed_seconds={node: 1}, cache_path=tmp_path / "pairs.sqlite", scratch=tmp_path,
    )
    pair, = report["pairs"]
    return pair["validity"], pair["outcome"]


def test_wrong_tree_child_cannot_be_excused_by_copied_parent_activation(tmp_path, monkeypatch):
    original_src = tmp_path / "original" / "src"
    assert _run_one(tmp_path, monkeypatch, f"""
        import os
        import subprocess
        import sys

        from subject import value

        def test_value():
            local = value()
            env = os.environ.copy()
            if local != 1:
                env['PYTHONPATH'] = {str(original_src)!r}
            child = subprocess.check_output(
                [sys.executable, '-c', 'from subject import value; print(value())'],
                env=env, text=True,
            )
            assert local == int(child)
    """) == ("invalid", "no kill")


def test_mutated_assertion_in_fixture_finalizer_is_a_kill(tmp_path, monkeypatch):
    assert _run_one(tmp_path, monkeypatch, """
        import pytest
        from subject import value

        @pytest.fixture
        def invariant():
            yield 1
            assert value() == 1

        def test_value(invariant):
            assert invariant == 1
    """) == ("observed", "kill")


def test_subject_named_test_directory_is_not_wrong_tree_import(tmp_path, monkeypatch):
    assert _run_one(tmp_path, monkeypatch, """
        from subject import value

        def test_value():
            assert value() == 1
    """, test_file="tests/subject/test_value.py") == ("observed", "kill")
