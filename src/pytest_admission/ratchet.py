"""Compare like-for-like complete tier runs, and propose but never write ceilings."""

from dataclasses import asdict, dataclass
from datetime import datetime
from io import BytesIO
import json
from math import fsum
import os
from pathlib import Path, PurePosixPath
from statistics import median
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile

import pytest

from pytest_admission.config import read_config
from pytest_admission.contract import git
from pytest_admission.timing import TierKey, _seconds, complete_records, load_records, parse_record


WINDOW = 5
NOT_EVALUATED = 3


@dataclass(frozen=True)
class Ceiling:
    seconds: float
    tolerance: float
    rulings: tuple[dict, ...] = ()

    def row(self, tier: str, key: TierKey) -> dict:
        return {"tier": tier, **asdict(key), "seconds": self.seconds, "tolerance": self.tolerance,
                "rulings": list(self.rulings)}


def _ordered_records(records, tier, key, commit):
    return sorted(
        (run for run in complete_records(records)
         if run.tier == tier and run.key == key and (commit is None or run.commit == commit)),
        key=lambda run: (run.finished_ns, run.run_id), reverse=True,
    )


def latest_records(records, tier, key, commit=None):
    return _ordered_records(records, tier, key, commit)[:WINDOW]


def _window_ceiling(runs):
    values = [run.attributed_seconds for run in runs]
    return median(values), max(values) - min(values)


def _supporting_run(runs, target):
    costs = [run.attributed_seconds for run in runs]
    for first in range(len(costs) - WINDOW + 1):
        window = costs[first:first + WINDOW]
        if (median(window), max(window) - min(window)) == target:
            return runs[first + WINDOW - 1]
    return None


def parse_ceilings(text):
    try:
        data = json.loads(text)
        result = {}
        for row in data["ceilings"]:
            key = TierKey(row["host"], row["execution_mode"], row["solver_present"])
            bucket = row["tier"], key
            if not all(isinstance(v, str) and v.strip() for v in (bucket[0], key.host, key.execution_mode)):
                raise ValueError("tier, host and execution mode must be non-empty strings")
            if type(key.solver_present) is not bool or bucket in result:
                raise ValueError("expected a distinct tier and key with boolean solver_present")
            rulings = row.get("rulings", [])
            if not isinstance(rulings, list):
                raise ValueError("rulings must be a list")
            for ruling in rulings:
                tests = ruling["tests"]
                if (not isinstance(tests, list) or not tests
                        or not all(isinstance(test, str) and test.strip() for test in tests)
                        or not isinstance(ruling["decision"], str) or not ruling["decision"].strip()
                        or _seconds(ruling["from"]) >= _seconds(ruling["to"])):
                    raise ValueError("a raise ruling needs increasing from/to seconds, a decision and named tests")
            result[bucket] = Ceiling(_seconds(row["seconds"]), _seconds(row["tolerance"]), tuple(rulings))
        return result
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise pytest.UsageError(f"tier ceilings: {exc}") from exc


def check_ceiling_changes(previous, current):
    for (tier, key), old in previous.items():
        bucket = f"{tier} {key}"
        new = current.get((tier, key))
        if new is None:
            raise pytest.UsageError(f"tier ceilings: cannot remove {bucket}")
        if new.rulings[:len(old.rulings)] != old.rulings:
            raise pytest.UsageError(f"tier ceilings: cannot change recorded rulings for {bucket}")
        if new.seconds == old.seconds and new.tolerance != old.tolerance:
            raise pytest.UsageError(f"tier ceilings: tolerance is frozen for {bucket}")
        if new.seconds > old.seconds and not any(
            ruling["from"] == old.seconds and ruling["to"] == new.seconds
            for ruling in new.rulings[len(old.rulings):]
        ):
            raise pytest.UsageError(f"tier ceilings: raising {bucket} needs a new ruling naming the tests")


def concentration(run):
    """Return the largest item and any items exceeding the cap in a large tier."""
    passing = {node: row for node, row in run.tests.items() if row.outcome == "passed"}
    fixtures = {instance for row in passing.values() for instance in row.fixtures}
    items = [(f"test {node}", row.body_seconds) for node, row in passing.items()]
    items.extend((f"fixture {instance.definition} [{instance.scope_node}, {instance.parameter_index}]",
                  fsum(samples) / len(samples)) for instance, samples in run.fixtures.items() if instance in fixtures)
    largest = max(items, key=lambda item: (item[1], item[0]), default=None)
    if len(items) < 100:
        return largest, []
    limit = run.attributed_seconds * 0.01
    return largest, sorted((label, seconds) for label, seconds in items if seconds > limit)


def evaluate(runs, tier, key, ceiling, *, report_only=False):
    """Report from eligible runs in newest-first order; return the shell status."""
    excessive = []
    if runs:
        latest = runs[0]
        largest, excessive = concentration(latest)
        failing = fsum(row.failing_seconds for row in latest.tests.values())
        print(f"LATEST: {latest.attributed_seconds:.6g} attributed s; {latest.wall_seconds:.6g} wall s; "
              f"{failing:.6g} failing s; {latest.core_count} cores; commit {latest.commit}")
        if largest is not None:
            label, seconds = largest
            print(f"LARGEST: {seconds:.6g} s {label}")
        for label, seconds in excessive:
            print(f"OVER CONCENTRATION CAP: {seconds:.6g} s {label}")
    if len(runs) < WINDOW:
        print(f"NOT EVALUATED: {len(runs)} of {WINDOW} records for {tier} {key}")
        return NOT_EVALUATED
    measured, tolerance = _window_ceiling(runs)
    if ceiling is None or measured < ceiling.seconds:
        proposed = Ceiling(measured, tolerance, ceiling.rulings if ceiling else ())
        print("PROPOSED CEILING: " + json.dumps(proposed.row(tier, key), sort_keys=True))
    if ceiling is None:
        print(f"NOT EVALUATED: no committed ceiling for {tier} {key}")
        return NOT_EVALUATED
    refused = measured > ceiling.seconds + ceiling.tolerance
    print(f"{'OVER CEILING' if refused else 'WITHIN CEILING'}: median {measured:.6g} s; "
          f"ceiling {ceiling.seconds:.6g} s; frozen tolerance {ceiling.tolerance:.6g} s")
    return int((refused or bool(excessive)) and not report_only)


def github_records(repository, workflow, *, token, branch=None, tier, oldest_needed=lambda: None):
    """Read Actions artifacts in descending workflow update time."""
    origin = f"https://api.github.com/repos/{quote(repository, safe='/')}"

    def request(path):
        req = Request(origin + path, headers={"Accept": "application/vnd.github+json"})
        # Artifact downloads redirect to signed storage URLs. Do not forward the Actions token.
        req.add_unredirected_header("Authorization", f"Bearer {token}")
        return urlopen(req, timeout=30)

    def pages(path, item_key, **params):
        page = 1
        while True:
            with request(path + "?" + urlencode({**params, "per_page": 100, "page": page})) as response:
                entries = json.load(response)[item_key]
            yield from entries
            if len(entries) < 100:
                break
            page += 1

    filters = {"status": "completed"}
    if branch is not None:
        filters["branch"] = branch
    runs = pages(f"/actions/workflows/{quote(workflow, safe='')}/runs", "workflow_runs", **filters)
    completed = sorted((run for run in runs if run["conclusion"] in ("success", "failure")),
                       key=lambda run: run["updated_at"], reverse=True)
    for run in completed:
        cutoff = oldest_needed()
        if cutoff is not None:
            # A record is written before its job ends; allow for second-granularity API timestamps.
            updated = int(datetime.fromisoformat(run["updated_at"]).timestamp())
            if (updated + 1) * 10**9 < cutoff:
                break
        records = []
        for artifact in pages(f"/actions/runs/{run['id']}/artifacts", "artifacts"):
            if artifact["expired"] or not artifact["name"].startswith(f"tier-record-{tier}-"):
                continue
            try:
                with request(f"/actions/artifacts/{artifact['id']}/zip") as response:
                    data = response.read()
            except HTTPError as exc:
                if exc.code in (404, 410):  # Artifact expired after listing.
                    continue
                raise
            with ZipFile(BytesIO(data)) as archive:
                records.extend(parse_record(archive.read(member).decode("utf-8"), member)
                               for member in archive.namelist()
                               if PurePosixPath(member).match("tier-record-*.json"))
        yield records


def _ceilings(args, config):
    if config.ceilings is None:
        raise pytest.UsageError("ratchet requires tool.pytest-admission.ceilings.path")
    root = args.root.resolve()
    path = (root / config.ceilings).resolve()
    current = parse_ceilings(path.read_text(encoding="utf-8"))
    top = Path(git(root, "rev-parse", "--show-toplevel").strip())
    ancestor = git(top, "merge-base", args.base, "HEAD").strip()
    relative = path.relative_to(top).as_posix()
    previous = (parse_ceilings(git(top, "show", f"{ancestor}:{relative}"))
                if git(top, "ls-tree", ancestor, "--", relative).strip() else {})
    check_ceiling_changes(previous, current)
    return previous, current


def run_cli(args):
    from zipfile import BadZipFile

    try:
        config = read_config(args.root.resolve())
        previous, ceilings = _ceilings(args, config)
        paths = args.records
        if not paths and config.tier_records is not None and config.tier_records.is_dir():
            paths = [config.tier_records]
        records = load_records(paths)
        key = TierKey(args.host, args.execution_mode, args.solver_present)
        bucket = args.tier, key
        ceiling = ceilings.get(bucket)
        old = previous.get(bucket)
        target = None
        if ceiling is not None and (old is None or ceiling.seconds != old.seconds):
            target = ceiling.seconds, ceiling.tolerance

        def ordered_runs():
            return _ordered_records(records, args.tier, key, args.commit)

        if bool(args.github_repo) != bool(args.github_workflow):
            raise pytest.UsageError("set both --github-repo and --github-workflow")
        if args.github_repo:
            token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
            if not token:
                raise pytest.UsageError("set GH_TOKEN (Actions read permission) to read hosted history")

            def oldest_needed():
                runs = ordered_runs()
                if target is not None:
                    supporting = _supporting_run(runs, target)
                    return supporting.finished_ns if supporting is not None else None
                return runs[WINDOW - 1].finished_ns if len(runs) >= WINDOW else None

            for batch in github_records(args.github_repo, args.github_workflow, token=token,
                                        branch=args.github_branch, tier=args.tier, oldest_needed=oldest_needed):
                records.extend(batch)
        runs = ordered_runs()
        if target is not None and _supporting_run(runs, target) is None:
            raise pytest.UsageError(
                f"tier ceilings: {args.tier} {key} needs the median and range of {WINDOW} completed runs"
            )
        return evaluate(runs[:WINDOW], args.tier, key, ceiling, report_only=args.report_only)
    except (OSError, UnicodeError, BadZipFile, pytest.UsageError) as exc:
        print(f"ratchet: {exc}")
        return 1


def add_parser(commands):
    parser = commands.add_parser("ratchet", help="Compare the latest complete tier records with a frozen ceiling")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="HEAD", help="Review base for checking committed ceiling changes")
    parser.add_argument("--tier", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--execution-mode", required=True)
    parser.add_argument("--solver-present", action="store_true")
    parser.add_argument("--records", action="append", type=Path, default=[], metavar="FILE_OR_DIR")
    parser.add_argument("--commit", help="Only count completed records at this commit (for seeding)")
    parser.add_argument("--github-repo", metavar="OWNER/REPO")
    parser.add_argument("--github-workflow", metavar="FILE_OR_ID")
    parser.add_argument("--github-branch")
    parser.add_argument("--report-only", action="store_true", help="Report cost excess without refusing")
