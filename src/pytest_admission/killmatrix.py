"""Measure mutation evidence in disposable checkouts; never delete tests.

The mutmut handoff is a JSON array of Mutant objects: mutmut's ID, its
checkout-relative source path and original line, the mutated function's hash,
the full replacement source, and an executable line in that replacement that
witnesses activation. For mutations with conditional evaluation, the witness
must execute on the mutated path itself, not on entry to its enclosing line.
"""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Literal


@dataclass(frozen=True)
class Mutant:
    id: str
    path: str
    line: int
    function_hash: str
    replacement: str
    activation_line: int


@dataclass(frozen=True)
class Pair:
    mutant: str
    nodeid: str
    validity: Literal["observed", "invalid", "incomplete"]
    outcome: Literal["kill", "no kill"]


_PHASES = {"setup", "call", "teardown"}


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _write_json(path, value):
    path.write_text(_json(value) + "\n", encoding="utf-8")


def _line_context(nodeid, phase):
    return _json([nodeid, phase])


def _module_origin(package, src):
    module = sys.modules.get(package)
    if module is None:
        return "unseen"
    file = getattr(module, "__file__", None)
    paths = [file] if file else getattr(module, "__path__", ())
    expected = src.joinpath(*package.split("."))
    return "local" if paths and all(
        (p := Path(path).resolve()).is_relative_to(expected) or p == expected.with_suffix(".py")
        for path in paths
    ) else "wrong"


class _Worker:
    def __init__(self, coverage, src, package):
        self.coverage = coverage
        self.src = src
        self.package = package
        self.reports = defaultdict(dict)
        self.origins = defaultdict(set)

    def phase(self, item, phase):
        context = _line_context(item.nodeid, phase)
        self.coverage.switch_context(context)
        # coverage.py's subprocess patch loads the serialized configuration in
        # the child. Give it a static context matching the launching phase.
        self.coverage.set_option("run:context", context)
        inherited = os.environ["COVERAGE_PROCESS_CONFIG"]
        os.environ["COVERAGE_PROCESS_CONFIG"] = self.coverage.config.serialize()
        self.origins[item.nodeid].add(_module_origin(self.package, self.src))
        try:
            return (yield)
        finally:
            self.origins[item.nodeid].add(_module_origin(self.package, self.src))
            os.environ["COVERAGE_PROCESS_CONFIG"] = inherited
            self.coverage.set_option("run:context", None)
            self.coverage.switch_context("")


def _pytest_worker(workdir, package, selectors):
    import coverage
    import pytest

    class Plugin(_Worker):
        @pytest.hookimpl(wrapper=True, tryfirst=True)
        def pytest_runtest_setup(self, item):
            return (yield from self.phase(item, "setup"))

        @pytest.hookimpl(wrapper=True, tryfirst=True)
        def pytest_runtest_call(self, item):
            return (yield from self.phase(item, "call"))

        @pytest.hookimpl(wrapper=True, tryfirst=True)
        def pytest_runtest_teardown(self, item):
            return (yield from self.phase(item, "teardown"))

        @pytest.hookimpl(wrapper=True)
        def pytest_runtest_makereport(self, item, call):
            report = yield
            outcome = report.outcome
            if report.failed and call.excinfo is not None and call.excinfo.errisinstance(AssertionError):
                outcome = "assertion"
            self.reports[item.nodeid][report.when] = outcome
            return report

    root = Path.cwd()
    cov = coverage.Coverage(config_file=str(workdir / "coveragerc"))
    plugin = Plugin(cov, root / "src", package)
    cov.start()
    try:
        return int(pytest.main([
            "-q", "-o", "addopts=", "-o", "maxfail=0", "--rootdir", str(root), "--", *selectors,
        ], plugins=[plugin]))
    finally:
        cov.stop()
        cov.save()
        _write_json(workdir / "reports.json", {
            node: {"phases": phases, "origins": sorted(plugin.origins[node])}
            for node, phases in plugin.reports.items()
        })


def _checkout(root, copy):
    # Copy project configuration, conftests, tests and data too; the parent
    # interpreter supplies dependencies, not the original editable source.
    shutil.copytree(root, copy, symlinks=True, ignore=shutil.ignore_patterns(
        ".git", ".venv", "__pycache__", ".pytest_cache",
    ))


def _env(copy):
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    for key in ("COVERAGE_PROCESS_START", "COVERAGE_PROCESS_CONFIG", "COVERAGE_FILE", "COVERAGE_RCFILE"):
        env.pop(key, None)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (
        str(copy / "src"), str(Path(__file__).resolve().parents[1]), env.get("PYTHONPATH"),
    )))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _measure(copy, directory, package, selectors):
    import coverage

    # Track all copied source for footprints, but track external code only
    # when coverage identifies its executing module as the subject package.
    src = copy / "src"
    rc = directory / "coveragerc"
    data_file = directory / ".coverage"
    rc.write_text(
        "[run]\npatch = subprocess, _exit\nparallel = true\n"
        f"data_file = {data_file}\n"
        f"source_dirs = {src}\nsource_pkgs = {package}\n",
        encoding="utf-8",
    )
    log = directory / "pytest.log"
    with log.open("wb") as output:
        proc = subprocess.run(
            [sys.executable, "-m", __name__, "--worker", str(directory), package, *selectors],
            cwd=copy, env=_env(copy), stdout=output, stderr=subprocess.STDOUT,
        )
    cov = coverage.Coverage(config_file=str(rc))
    cov.combine()
    data = cov.get_data()
    footprints = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    wrong_nodes = set()
    wrong_outside_phase = False
    for file in data.measured_files():
        resolved = Path(file).resolve()
        contexts_by_line = data.contexts_by_lineno(file)
        if not resolved.is_relative_to(src):
            for contexts in contexts_by_line.values():
                for context in contexts:
                    if context:
                        node, _ = json.loads(context)
                        wrong_nodes.add(node)
                    else:
                        wrong_outside_phase = True
            continue
        path = resolved.relative_to(copy).as_posix()
        for line, contexts in contexts_by_line.items():
            for context in contexts:
                if context:
                    node, phase = json.loads(context)
                    footprints[node][phase][path].add(line)
    reports_path = directory / "reports.json"
    reports = json.loads(reports_path.read_text()) if reports_path.exists() else {}
    for node, report in reports.items():
        if wrong_outside_phase or node in wrong_nodes:
            report["origins"].append("wrong")
    return proc.returncode, reports, footprints


def _completed(phases):
    if phases.get("setup") == "assertion":
        # Pytest does not invoke the call phase when setup raises.
        return phases.keys() == {"setup", "teardown"} and phases["teardown"] in {"passed", "assertion"}
    return phases.keys() == _PHASES and all(outcome in {"passed", "assertion"} for outcome in phases.values())


def _pair(mutant, node, status, reports, footprints):
    report = reports.get(node, {})
    witnessed = any(mutant.activation_line in files.get(mutant.path, ())
                    for files in footprints.get(node, {}).values())
    # The witness can come entirely from a Python child; reject contradictory
    # origin evidence even if a different process hit the copied mutation.
    if not witnessed or "wrong" in report.get("origins", ()):
        return Pair(mutant.id, node, "invalid", "no kill")
    phases = report.get("phases", {})
    if status not in (0, 1) or not _completed(phases):
        return Pair(mutant.id, node, "incomplete", "no kill")
    return Pair(mutant.id, node, "observed", "kill" if "assertion" in phases.values() else "no kill")


def removal_candidates(pairs, attributed_seconds):
    """Return candidates in removal order, preserving the corpus kill union."""
    kills = defaultdict(set)
    held = set()
    for pair in pairs:
        if pair.validity != "observed":
            held.add(pair.nodeid)
        else:
            detected = kills[pair.nodeid]
            if pair.outcome == "kill":
                detected.add(pair.mutant)
    counts = Counter(mutant for mutants in kills.values() for mutant in mutants)
    order = sorted(kills.keys() - held, key=lambda node: (-attributed_seconds[node], node))
    removed = []
    for node in order:
        if all(counts[mutant] > 1 for mutant in kills[node]):
            removed.append(node)
            counts.subtract(kills[node])
    return removed


def _pair_keys(root, footprints):
    file_hashes = {}

    def digest(path):
        if path not in file_hashes:
            file_hashes[path] = sha256((root / path).read_bytes()).hexdigest()
        return file_hashes[path]

    for node, phases in footprints.items():
        paths = {path for files in phases.values() for path in files}
        yield node, [digest(node.split("::", 1)[0]), [(path, digest(path)) for path in sorted(paths)]]


def run_matrix(root, mutants, *, package, type_check, attributed_seconds, cache_path,
               selectors=(".",), scratch=None):
    """Run the baseline and measure every reaching pair for each accepted mutant.

    The type checker receives the copied checkout as its cwd; exit 1 excludes
    the mutant, other nonzero exits refuse the run. Paths/commands should use
    the copied project (relative paths) and the caller's installed tools.
    """
    root = Path(root).resolve()
    cache_path = Path(cache_path)
    scratch = Path(scratch or os.environ.get("TMPDIR", "/tmp")).resolve()
    if scratch.is_relative_to(root):
        raise ValueError("kill-matrix scratch must be outside the checkout")
    pairs, excluded, eligible = [], [], set()
    with closing(sqlite3.connect(cache_path)) as cache, TemporaryDirectory(
        prefix="kill-matrix-", dir=scratch,
    ) as temp:
        cache.execute("CREATE TABLE IF NOT EXISTS pairs (key TEXT PRIMARY KEY, result TEXT NOT NULL)")
        workdir = Path(temp)
        copy = workdir / "checkout"
        _checkout(root, copy)
        baseline = workdir / "baseline"
        baseline.mkdir()
        status, reports, footprints = _measure(copy, baseline, package, selectors)
        if status:
            log = (baseline / "pytest.log").read_text(errors="replace")
            raise ValueError(f"unmutated pytest exited {status}:\n{log}")
        shutil.rmtree(copy)
        eligible.update(node for node, report in reports.items()
                        if report["phases"].keys() == _PHASES
                        and all(outcome == "passed" for outcome in report["phases"].values()))
        keys = dict(_pair_keys(root, footprints))
        targets = defaultdict(set)
        project = Path("src", *package.split("."))
        for mutant in mutants:
            path = Path(mutant.path)
            if (path.as_posix() != mutant.path or path.is_absolute() or ".." in path.parts
                    or not (path.is_relative_to(project) or path == project.with_suffix(".py"))):
                raise ValueError(f"mutant {mutant.id}: expected a source path in {package}")
            targets[mutant.path].add(mutant.line)

        reaches = defaultdict(set)
        for node, phases in footprints.items():
            for files in phases.values():
                for path in files.keys() & targets.keys():
                    for line in files[path] & targets[path]:
                        reaches[path, line].add(node)

        for mutant in mutants:
            _checkout(root, copy)
            try:
                target = (copy / mutant.path).resolve(strict=True)
                if not target.is_relative_to(copy / "src"):
                    raise ValueError(f"mutant {mutant.id}: source path escapes the copied src")
                target.write_text(mutant.replacement, encoding="utf-8")
                checked = subprocess.run(type_check, cwd=copy, env=_env(copy), capture_output=True, text=True)
                if checked.returncode == 1:
                    excluded.append(mutant.id)
                    continue
                if checked.returncode:
                    raise ValueError(
                        f"mutant {mutant.id}: type checker exited {checked.returncode}:\n"
                        f"{checked.stdout}{checked.stderr}"
                    )
                for node in sorted(reaches.get((mutant.path, mutant.line), ())):
                    key = sha256(_json([
                        3, package, mutant.id, mutant.path, mutant.line, mutant.activation_line,
                        mutant.function_hash, node, keys[node],
                    ]).encode()).hexdigest()
                    row = cache.execute("SELECT result FROM pairs WHERE key = ?", (key,)).fetchone()
                    if row is not None:
                        result = Pair(**json.loads(row[0]))
                    else:
                        with TemporaryDirectory(dir=workdir) as pair_dir:
                            result = _pair(mutant, node, *_measure(copy, Path(pair_dir), package, [node]))
                        with cache:
                            cache.execute("INSERT INTO pairs VALUES (?, ?)", (key, _json(asdict(result))))
                    pairs.append(result)
            finally:
                shutil.rmtree(copy)

    removed = removal_candidates(
        (pair for pair in pairs if pair.nodeid in eligible), attributed_seconds,
    )
    return {
        "pairs": [asdict(pair) for pair in pairs],
        "excluded": excluded,
        "removable": removed,
        "footprints": {
            node: {phase: {path: sorted(lines) for path, lines in files.items()}
                   for phase, files in footprints.get(node, {}).items()}
            for node in reports
        },
    }


def add_parser(commands):
    parser = commands.add_parser("kill-matrix", help="Measure mutation kills and test redundancy")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--package", required=True, help="Import name of the package under src/")
    parser.add_argument("--mutants", type=Path, required=True, help="JSON mutmut handoff (see killmatrix.Mutant)")
    parser.add_argument("--seconds", type=Path, required=True, help="JSON mapping of node ID to attributed seconds")
    parser.add_argument("--cache", type=Path, required=True, help="Persistent pair-cache SQLite file")
    parser.add_argument("--output", type=Path, required=True, help="Write the matrix report as JSON")
    parser.add_argument("--scratch", type=Path, help="Disposable checkout parent (defaults to TMPDIR)")
    parser.add_argument("--type-check", required=True, help="Type-checker argv as a JSON array; run in the copied checkout")
    parser.add_argument("selectors", nargs="*", help="Pytest paths or node IDs (default: whole checkout)")


def run_cli(args):
    try:
        mutants = [Mutant(**row) for row in json.loads(args.mutants.read_text())]
        result = run_matrix(
            args.root, mutants, package=args.package, type_check=json.loads(args.type_check),
            attributed_seconds=json.loads(args.seconds.read_text()), cache_path=args.cache,
            selectors=args.selectors or (".",), scratch=args.scratch,
        )
        _write_json(args.output, result)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        print(f"kill-matrix: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] != ["--worker"]:
        raise SystemExit("use pytest-admission kill-matrix")
    raise SystemExit(_pytest_worker(Path(sys.argv[2]), sys.argv[3], sys.argv[4:]))
