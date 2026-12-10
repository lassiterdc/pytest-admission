"""Timing records and the collection-time outcome check for configured job sources."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from math import fsum, isfinite
import json
import os
from pathlib import Path
import socket
from time import perf_counter, time_ns
from uuid import uuid4

import pytest

from pytest_admission.config import ListSource, Source
from pytest_admission.contract import git
from pytest_admission.selection import SOURCE_COLLECTIONS, collect_source
from pytest_admission.workflow_args import source_invocations


@dataclass(frozen=True, order=True)
class FixtureInstance:
    definition: str
    scope_node: str
    parameter_index: int  # -1 for an unparametrized fixture


@dataclass
class ItemTiming:
    outcome: str
    setup_seconds: float
    body_seconds: float
    fixtures: tuple[FixtureInstance, ...] = ()
    fixture_setup_seconds: float = 0.0

    @property
    def failing_seconds(self) -> float:
        return self.setup_seconds + self.body_seconds if self.outcome == "failed" else 0.0


@dataclass(frozen=True, order=True)
class TierKey:
    host: str
    execution_mode: str
    solver_present: bool

    def __str__(self) -> str:
        return f"{self.host}/{self.execution_mode}/{'solver' if self.solver_present else 'no-solver'}"


@dataclass
class TierRecord:
    tier: str
    key: TierKey
    run_id: str
    commit: str
    finished_ns: int
    complete: bool
    wall_seconds: float
    core_count: int
    session_seconds: float
    tests: dict[str, ItemTiming] = field(default_factory=dict)
    fixtures: dict[FixtureInstance, list[float]] = field(default_factory=dict)
    source: Source | None = None
    part: int = 1
    part_count: int = 1
    cached: bool = False

    @property
    def attributed_seconds(self) -> float:
        return self.session_seconds + fsum(
            row.setup_seconds + row.body_seconds for row in self.tests.values() if row.outcome == "passed"
        )


def _seconds(value):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError("expected non-negative finite seconds")
    return value


def _identity(value):
    fixture = FixtureInstance(**value)
    if (not isinstance(fixture.definition, str) or not isinstance(fixture.scope_node, str)
            or type(fixture.parameter_index) is not int or fixture.parameter_index < -1):
        raise ValueError("invalid fixture identity")
    return fixture


def dump_record(record: TierRecord) -> str:
    data = {name: value for name, value in vars(record).items() if name not in ("fixtures", "tests")}
    data.update(
        version=1,
        key=asdict(record.key),
        source=None if record.source is None else asdict(record.source),
        fixtures=[{"instance": asdict(instance), "seconds": samples}
                  for instance, samples in sorted(record.fixtures.items())],
        tests={node: {**asdict(row), "failing_seconds": row.failing_seconds}
               for node, row in sorted(record.tests.items())},
    )
    return json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n"


def parse_record(text: str, label: str) -> TierRecord:
    try:
        raw = json.loads(text)
        if raw.pop("version") != 1:
            raise ValueError("unsupported version")
        key = TierKey(**raw.pop("key"))
        source = raw.pop("source")
        source = Source(**source) if source is not None else None
        tests = {}
        for node, row in raw.pop("tests").items():
            outcome = row["outcome"]
            if outcome not in ("passed", "failed", "skipped"):
                raise ValueError(f"{node}: invalid outcome")
            setup = _seconds(row["setup_seconds"])
            fixture_setup = _seconds(row["fixture_setup_seconds"])
            if fixture_setup > setup:
                raise ValueError(f"{node}: fixture share exceeds setup seconds")
            tests[node] = ItemTiming(outcome, setup, _seconds(row["body_seconds"]),
                                     tuple(_identity(instance) for instance in row["fixtures"]), fixture_setup)
        fixtures = {}
        for row in raw.pop("fixtures"):
            instance = _identity(row["instance"])
            samples = [_seconds(value) for value in row["seconds"]]
            if not samples or instance in fixtures:
                raise ValueError("expected samples for each distinct fixture instance")
            fixtures[instance] = samples
        record = TierRecord(**raw, key=key, source=source, tests=tests, fixtures=fixtures)
        strings = (record.tier, record.key.host, record.key.execution_mode, record.run_id,
                   *((source.workflow, source.job) if source is not None else ()))
        if not all(isinstance(value, str) and value.strip() for value in strings):
            raise ValueError("tier, key, run ID and source fields must not be empty")
        if not isinstance(record.commit, str):
            raise ValueError("commit must be a string")
        if any(type(value) is not bool for value in (key.solver_present, record.complete, record.cached)):
            raise ValueError("expected boolean solver, completion and cache flags")
        if any(type(value) is not int or value < 1 for value in
               (record.core_count, record.finished_ns, record.part, record.part_count)) or record.part > record.part_count:
            raise ValueError("invalid core count, finish time or partition")
        _seconds(record.session_seconds)
        _seconds(record.wall_seconds)
        return record
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise pytest.UsageError(f"tier record {label}: {exc}") from exc


def load_records(paths) -> list[TierRecord]:
    files = set()
    for path in paths:
        if path.is_dir():
            files.update(file.resolve() for file in path.rglob("tier-record-*.json"))
        else:
            files.add(path.resolve())
    try:
        return [parse_record(path.read_text(encoding="utf-8"), str(path)) for path in sorted(files)]
    except (OSError, UnicodeError) as exc:
        raise pytest.UsageError(f"tier records: {exc}") from exc


def _rows_with_shares(tests, fixture_samples):
    users = {}
    for row in tests.values():
        for instance in row.fixtures:
            users[instance] = users.get(instance, 0) + 1
    # Repeated setups are measurements of the same instance, not extra costs.
    shares = {instance: fsum(samples) / len(samples) / users[instance]
              for instance, samples in fixture_samples.items() if instance in users}
    result = {}
    for node, row in tests.items():
        fixture_setup = fsum(shares.get(instance, 0) for instance in row.fixtures)
        setup = row.setup_seconds - row.fixture_setup_seconds + fixture_setup
        result[node] = ItemTiming(row.outcome, setup, row.body_seconds, row.fixtures, fixture_setup)
    return result


def complete_records(records):
    """Yield complete uncached observations, each with one cost per fixture instance."""
    groups = {}
    for record in records:
        key = record.tier, record.key, record.source, record.run_id
        parts = groups.setdefault(key, {})
        previous = parts.setdefault(record.part, record)
        if previous != record:
            parts[record.part] = None  # Conflicting copies cannot identify a complete observation.
    for parts in groups.values():
        head = parts.get(1)
        if (head is None or not head.commit or len(parts) != head.part_count
                or any(part is None or not 1 <= index <= head.part_count
                       or not part.complete or part.cached or part.commit != head.commit
                       or part.part_count != head.part_count for index, part in parts.items())):
            continue
        if len(parts) == 1:
            yield head
            continue
        tests = {}
        fixtures = {}
        for part in parts.values():
            # Parts of a single observation must be a partition, not retries or overlapping selections.
            if tests.keys() & part.tests.keys():
                break
            tests.update(part.tests)
            for instance, samples in part.fixtures.items():
                fixtures.setdefault(instance, []).extend(samples)
        else:
            yield TierRecord(
                head.tier, head.key, head.run_id, head.commit, max(part.finished_ns for part in parts.values()),
                True, max(part.wall_seconds for part in parts.values()), head.core_count,
                fsum(part.session_seconds for part in parts.values()),
                _rows_with_shares(tests, fixtures), fixtures, head.source,
            )


@dataclass
class _TestState:
    reports: dict = field(default_factory=dict)
    fixtures: set[FixtureInstance] = field(default_factory=set)


class TierRecorder:
    """Record worker phase reports on the controller; do not time collection-only runs."""

    def __init__(self, config, directory):
        self.directory = directory
        self.worker = hasattr(config, "workerinput")
        self.active = {}
        self.samples = {}
        self.pending_samples = []
        self.states = {}
        self.windows = []
        self.collection = None
        self.inconsistent = False
        self.phase_fixture_seconds = 0.0
        self.child_seconds = 0.0
        self.root = config.rootpath
        if self.worker:
            return
        env = os.environ
        tier = env["PYTEST_ADMISSION_TIER"]
        host = env.get("PYTEST_ADMISSION_HOST", socket.gethostname())
        mode = env.get("PYTEST_ADMISSION_EXECUTION_MODE")
        workers = config.getoption("numprocesses", None)
        if workers and not mode:
            raise pytest.UsageError("set PYTEST_ADMISSION_EXECUTION_MODE for parallel tier records")
        solver = env.get("PYTEST_ADMISSION_SOLVER_PRESENT", "false")
        if solver not in ("true", "false"):
            raise pytest.UsageError("PYTEST_ADMISSION_SOLVER_PRESENT must be true or false")
        workflow, job = env.get("PYTEST_ADMISSION_WORKFLOW"), env.get("PYTEST_ADMISSION_JOB")
        if bool(workflow) != bool(job):
            raise pytest.UsageError("set both PYTEST_ADMISSION_WORKFLOW and PYTEST_ADMISSION_JOB")
        try:
            part, count = map(int, env.get("PYTEST_ADMISSION_PART", "1/1").split("/"))
            if not 1 <= part <= count:
                raise ValueError
        except ValueError as exc:
            raise pytest.UsageError("PYTEST_ADMISSION_PART must be a partition such as 1/8") from exc
        run_id = env.get("PYTEST_ADMISSION_RUN_ID")
        if count > 1 and not run_id:
            raise pytest.UsageError("partitioned tier records require PYTEST_ADMISSION_RUN_ID")
        self.record = TierRecord(
            tier, TierKey(host, mode or "serial", solver == "true"),
            run_id or uuid4().hex,
            git(config.rootpath, "rev-parse", "HEAD").strip(), 0, False, 0.0,
            os.cpu_count() or 1, 0.0, source=Source(workflow, job) if workflow and job else None,
            part=part, part_count=count,
        )

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionstart(self):
        self.started = perf_counter()

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_fixture_setup(self, fixturedef, request):
        instance = FixtureInstance(f"{fixturedef.baseid}::{fixturedef.argname}", request.node.nodeid,
                                   request.param_index if hasattr(request, "param") else -1)
        self.active[fixturedef] = instance
        started = perf_counter()
        children = self.child_seconds
        try:
            return (yield)
        finally:
            elapsed = perf_counter() - started
            exclusive = max(0.0, elapsed - (self.child_seconds - children))
            self.child_seconds = children + elapsed
            self.phase_fixture_seconds += exclusive
            self.pending_samples.append((asdict(instance), exclusive))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        request = getattr(item, "_request", None)
        used = {self.active[definition] for definition in request._fixture_defs.values()
                if definition in self.active} if request else set()
        report.admission_timing = (
            [asdict(fixture) for fixture in used], self.pending_samples,
            max(0.0, report.duration - self.phase_fixture_seconds),
        )
        self.phase_fixture_seconds = 0.0
        self.pending_samples = []
        return report

    def pytest_runtest_logreport(self, report):
        if self.worker or not hasattr(report, "admission_timing"):
            return
        fixtures, samples, exclusive = report.admission_timing
        state = self.states.setdefault(report.nodeid, _TestState())
        state.fixtures.update(FixtureInstance(**instance) for instance in fixtures)
        state.reports[report.when] = report.outcome, exclusive
        for instance, seconds in samples:
            self.samples.setdefault(FixtureInstance(**instance), []).append(seconds)
        self.windows.append((report.start, report.stop))

    def pytest_collection_finish(self, session):
        if not self.worker and not session.config.getoption("numprocesses", None):
            self.collection = {item.nodeid for item in session.items}

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, ids):
        received = set(ids)
        if self.collection is not None and received != self.collection:
            self.inconsistent = True
        self.collection = received

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, exitstatus):
        if self.worker:
            return
        record = self.record
        record.wall_seconds = perf_counter() - self.started
        record.finished_ns = time_ns()
        record.complete = (exitstatus in (0, 1, 5) and not self.inconsistent and self.collection is not None
                           and self.collection == {node for node, state in self.states.items()
                                                   if "teardown" in state.reports})
        record.session_seconds = max(0.0, record.wall_seconds - _busy_seconds(self.windows))
        record.fixtures = self.samples
        for node, state in self.states.items():
            outcomes = {outcome for outcome, _ in state.reports.values()}
            outcome = "failed" if "failed" in outcomes else "skipped" if "skipped" in outcomes else "passed"
            record.tests[node] = ItemTiming(outcome, state.reports.get("setup", (None, 0.0))[1],
                                            state.reports.get("call", (None, 0.0))[1], tuple(sorted(state.fixtures)))
        record.tests = _rows_with_shares(record.tests, record.fixtures)
        path = self.directory / f"tier-record-{record.finished_ns}-{uuid4().hex}.json"
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(dump_record(record), encoding="utf-8")
        temporary.replace(path)


def _busy_seconds(windows):
    """Wall-clock covered by any phase, without counting concurrent phases twice."""
    total = end = 0.0
    for start, stop in sorted(windows):
        total += max(0.0, stop - max(start, end))
        end = max(end, stop)
    return total


def start_recorder(config, admission):
    if not os.environ.get("PYTEST_ADMISSION_TIER") or config.option.collectonly:
        return
    override = os.environ.get("PYTEST_ADMISSION_RECORD_DIR")
    if override:
        directory = Path(override).expanduser().resolve()
    elif admission.tier_records is not None:
        directory = admission.tier_records
    else:
        raise pytest.UsageError("tier timing needs tier_records.directory or PYTEST_ADMISSION_RECORD_DIR")
    config.pluginmanager.register(TierRecorder(config, directory), "admission-tier-timing")


class SourceInventories:
    """Share collections with the existing selection check, retaining source identity."""

    def __init__(self, root, admission):
        invocations = {}
        source_keys = {}
        for job in admission.jobs:
            for source in job.sources:
                if isinstance(source, ListSource) or source in source_keys:
                    continue
                keys = source_keys[source] = set()
                for invocation in source_invocations(root, source, admission.launchers):
                    key = ((root / invocation.directory).resolve(), invocation.args)
                    keys.add(key)
                    invocations.setdefault(key, invocation)
        executor = ThreadPoolExecutor(max_workers=os.cpu_count() or 1)
        self.executor = executor
        self.futures = {key: executor.submit(collect_source, root, invocation)
                        for key, invocation in invocations.items()}
        self.source_keys = source_keys

    def inventories(self):
        return {source: tuple(self.futures[key].result() for key in keys)
                for source, keys in self.source_keys.items()}

    def selected(self):
        return set().union(*(future.result() for future in self.futures.values()))

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)


def start_outcome_sources(config, admission):
    collections = SourceInventories(config.rootpath, admission)
    config.stash[SOURCE_COLLECTIONS] = collections
    config.add_cleanup(collections.close)


def skipped_everywhere(inventories, records, *, nodeids=None):
    """Return everywhere-skipped nodes and missing evidence for undecidable nodes."""
    selections = {
        source: {frozenset(nodes) for nodes in invocations}
        for source, invocations in inventories.items()
    }
    latest = {}
    for record in complete_records(records):
        expected = selections.get(record.source)
        if not expected:
            continue
        # Each step in a multi-invocation job needs its own outcome evidence.
        selection = frozenset(record.tests) if len(expected) > 1 else next(iter(expected))
        if selection not in expected:
            continue
        key = record.source, selection
        previous = latest.get(key)
        if previous is None or (record.finished_ns, record.run_id) > (previous.finished_ns, previous.run_id):
            latest[key] = record
    evaluated = set()
    skipped = set()
    missing = {}
    for source, invocations in selections.items():
        for selection in invocations:
            record = latest.get((source, selection))
            for node in selection:
                if nodeids is not None and node not in nodeids:
                    continue
                row = record.tests.get(node) if record is not None else None
                if row is None:
                    missing.setdefault(node, set()).add(source)
                elif row.outcome == "skipped":
                    skipped.add(node)
                else:
                    evaluated.add(node)
    return sorted(skipped - evaluated - missing.keys()), {
        node: sorted(missing[node], key=lambda source: (source.workflow, source.job))
        for node in sorted(missing.keys() - evaluated)
    }


OUTCOME_NOTICES = pytest.StashKey[list[str]]()


def check_outcomes(config, items, admission):
    collections = config.stash.get(SOURCE_COLLECTIONS, None)
    if collections is None:
        return  # Configure-time source errors have already been reported.
    nodeids = {item.nodeid for item in items}
    path = Path(os.environ.get("PYTEST_ADMISSION_HISTORY_DIR", str(admission.tier_records)))
    records = load_records([path]) if path.exists() else []
    skipped, missing = skipped_everywhere(collections.inventories(), records, nodeids=nodeids)
    config.stash[OUTCOME_NOTICES] = [
        f"NOT EVALUATED: {node}: missing outcomes from " + ", ".join(
            f"{source.workflow}:{source.job}" for source in sources)
        for node, sources in missing.items()
    ]
    if skipped:
        raise pytest.UsageError("pytest-admission: tier outcomes:\n" + "\n".join(
            f"skipped in every selecting source: {node}" for node in skipped))
