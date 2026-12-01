"""The package must remain independent of its first adopting project."""

from pathlib import Path


def test_no_project_identifier_in_package_source():
    root = Path(__file__).resolve().parents[1] / "src" / "pytest_admission"
    sources = sorted(root.rglob("*.py"))
    assert sources
    offenders = [str(path.relative_to(root)) for path in sources
                 if "hhemt" in path.read_text(encoding="utf-8").casefold()]
    assert not offenders, f"Project identifier occurs in package source: {offenders}"
