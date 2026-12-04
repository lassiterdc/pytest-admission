"""Collection admission, the admission record, the tier ratchet and the kill matrix."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

from pytest_admission import killmatrix, plugin, ratchet, record
from pytest_admission.timing import OUTCOME_NOTICES


class CheckCollection:
    def __init__(self, seed=False):
        self.failures = []
        self.seed = seed
        self.config = None

    @pytest.hookimpl(tryfirst=True)
    def pytest_configure(self, config):
        self.config = config
        config.stash[plugin.CHECK_FAILURES] = self.failures
        config.stash[plugin.SEED_MODE if self.seed else plugin.CHECK_MODE] = True

    def pytest_collectreport(self, report):
        if report.failed:
            self.failures.append(("collection", " ".join(str(report.longrepr).split())))

    def pytest_internalerror(self, excrepr):
        self.failures.append(("internal", " ".join(str(excrepr).split())))


def check(root: Path, base: str, *, seed: bool = False) -> int:
    collector = CheckCollection(seed)
    captured = StringIO()
    # Ignore project addopts and PYTEST_ADDOPTS: neither may narrow the census.
    from unittest.mock import patch
    import os

    with patch.dict(os.environ, {"PYTEST_ADDOPTS": ""}), redirect_stdout(captured), redirect_stderr(captured):
        status = pytest.main(
            ["--collect-only", "-p", "no:terminal", "-o", "addopts=",
             "--rootdir", str(root), "--base", base, str(root)],
            plugins=[collector] if record._autoloads_plugin() else [collector, plugin],
        )
    for arm, message in collector.failures:
        lines = message.splitlines()
        if lines and lines[0].startswith("pytest-admission:") and len(lines) > 1:
            lines = lines[1:]
        for line in lines:
            if line.strip() and not line.startswith("reach artifact:"):
                print(f"[{arm}] {line.strip()}")
    if collector.config is not None:
        for notice in collector.config.stash.get(OUTCOME_NOTICES, []):
            print(f"[outcomes] {notice}")
    if status not in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
        if not collector.failures:
            detail = " ".join(captured.getvalue().split()) or f"pytest exited {int(status)}"
            print(f"[collection] {detail}")
        return 1
    if seed and not collector.failures:
        records = collector.config.stash.get(plugin.REACH_RECORDS, {})
        for nodeid in sorted(records):
            if records[nodeid]["tier"] == "simulation-bearing":
                print(nodeid)
    return int(bool(collector.failures))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pytest-admission")
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="Check the whole collection without running tests")
    check_parser.add_argument("--base", default="HEAD", help="Review base revision (default: HEAD)")
    check_parser.add_argument("--root", type=Path, default=Path.cwd())
    record_parser = commands.add_parser("record", help="Initialize or lower the admission record")
    record_parser.add_argument("--root", type=Path, default=Path.cwd())
    seed_parser = commands.add_parser("simulation-bearing", help="Print exact simulation-bearing node IDs")
    seed_parser.add_argument("--root", type=Path, default=Path.cwd())
    ratchet.add_parser(commands)
    killmatrix.add_parser(commands)
    args = parser.parse_args(argv)
    if args.command == "record":
        return record.main(["record", "--root", str(args.root)])
    if args.command == "ratchet":
        return ratchet.run_cli(args)
    if args.command == "kill-matrix":
        return killmatrix.run_cli(args)
    return check(args.root.resolve(), getattr(args, "base", "HEAD"), seed=args.command == "simulation-bearing")


if __name__ == "__main__":
    raise SystemExit(main())
