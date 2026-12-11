# pytest-admission

Project-configured admission for pytest. Requires Python 3.11+ and pytest
8.3.4 through 9.x. Licensed under the MIT license in `LICENSE`.

## Install

```sh
python -m pip install pytest-admission
```

The `pytest11` entry point loads the plugin automatically. For a source checkout:

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

CI runs Python 3.11 and 3.12 with both pytest 8.3.4 and the newest available
pytest below 10. Acceptance tests use isolated `pytester` subprocess sessions
and a file-writing stand-in, not a solver or compiler.

## Admission command

```sh
pytest-admission check --base <review-base>
# Source-checkout alternative:
python -m pytest_admission.cli check --base <review-base>
```

The command collects the full project once, never running test bodies or
fixtures. Configured workflow sources have collection-only subprocesses,
started when the command's session configures so they overlap its collection.
It ignores pytest `addopts` and `PYTEST_ADDOPTS` so they cannot
narrow the population. Each failing check prints one line prefixed with its
arm (`selection`, `contract`, `simulation`, or `outcomes`); collection/configuration errors
also fail closed. Exit status is 0 on a clean collection and 1 on failure.
`--base` defaults to `HEAD`; `--root <directory>` selects another project.
The existing `pytest-admission record` command remains the sole admission-record writer.

`pytest-admission jobs [--root <directory>]` collects the project the same
way and prints one JSON object on stdout mapping every collected node ID to the
sorted names of the jobs whose sources select it; a node no job selects maps to
`[]`. A project that declares no jobs maps every node to `[]`. Failures print
their `[selection]` or `[collection]` lines to stderr and exit 1.

Ordinary pytest sessions (including source collections and xdist workers)
install the runtime sink refusal. They do not run reach analysis, admission
checks or source-collection subprocesses. Test runs may opt in to writing a
separate tier timing record, described below.

## Release

Version 0.4.0 is released by pushing tag `v0.4.0` after configuring the
repository's PyPI trusted publisher for `.github/workflows/release.yml` and
the GitHub `pypi` environment. The workflow builds the wheel and source
distribution without publishing credentials, checks the tag against package
metadata, then publishes through PyPI's trusted-publishing action. Tagging
and configuring/approving publication are maintainer actions.

## Declare launch sinks

Put configuration in the `pyproject.toml` at pytest's root directory:

```toml
[tool.pytest-admission]
sinks = ["myproject.launch:compile_model", "myproject.runner:Runner.launch"]

[tool.pytest-admission.relax]
env = "PROJECT_BUILD_VENUE"
values = ["toolchain"]
```

Each sink is `importable.module:qualified.callable`; dotted attributes after the
colon can name methods. Declare the callable at the entry point used by the
project, not a copied alias. Target modules must be importable at session
configuration time (use an installed package or pytest's `pythonpath` setting).
Importing a target module must not itself launch work.

`attribute_sinks` lists a subset of `sinks`, each `module:Class.method`. A call
`X.name(...)` whose receiver `X` the walk cannot resolve, and whose `name` equals
the method name of a listed entry, is a sink event for that entry, so a compile
made through a fixture's returned object places the test in the
`simulation-bearing` tier. Method names are not unique across a project, so the
rule is opt-in per sink; a sink not listed keeps the dotted-prefix behaviour. An
entry absent from `sinks` fails configuration.

Before collection, `pytest_configure` imports and resolves every declared sink
and wraps each one. The refusal acts at the launch, not at the sink's call:
while a declared sink runs, a launch the configuration names fails the calling
test with `pytest-admission: refused launch <launch> in sink <configured name>`
and starts nothing. A sink call that starts no named launch proceeds. A refused
launch inside a fixture fails during setup. Originals are restored when pytest
cleans up its configuration, including failed sessions.

Two keys name the launches:

```toml
[tool.pytest-admission]
launch_executables = ["cmake", "make", "mpirun", "snakemake"]
launch_modules = ["snakemake"]
```

`launch_executables` holds executable base names that start a launch;
`launch_modules` holds Python modules whose `python -m <module>` starts one.
While a declared sink runs without the relaxing token, the refusal first
resolves the program the operating system would execute: a leading `env` and
its `NAME=value` words are skipped. Other wrappers (`nice`, `timeout`,
`bash -c`, `conda run`) are not resolved, so a launch behind one is a residual
these lists cannot close. It then refuses a `subprocess.Popen` (and so `run`,
`call`, `check_call` and `check_output`), `os.exec*`, `os.posix_spawn*` or
`os.system` whose executable base name is in `launch_executables`, unless its
only argument is `--version` or `-version`; a `python -m <module>` with the
module in `launch_modules`; and any `socket.connect` to an address that is not
loopback or a Unix socket. Other processes and loopback connections run.
Outside a declared sink's call nothing is refused. A test that doubles the
launch (for example by monkeypatching `subprocess.run`) inside the sink runs.

A sink keeps the kind it was declared with: a `staticmethod` or `classmethod`
sink is wrapped as one, so an instance call and a class call both work. A
generator, coroutine or async-generator sink is active only while its body
executes: the sink is active during each resumption and not between yields or
while the body is suspended on the event loop, so the consumer's own launches
and other tasks' launches are not refused for a sink they did not call.

Residuals the lists cannot close: a command string run through a shell that
hides the program behind a shell construct (`cd x && cmake`, `FOO=1 cmake`,
`echo hi; cmake`, `bash -c cmake`), `env` options (`env -i cmake`,
`env -u X cmake`; only leading `NAME=value` words are skipped), and
`socket.connect_ex`, which is not intercepted (`connect` and so
`socket.create_connection` are).

The refusal is armed by default in every session. Only an exact, case-sensitive
match between the configured environment variable and one of `values` leaves
the original callables untouched. Missing, empty, misspelt, and other
unrecognised tokens do not relax it. Without `relax`, sinks remain armed.
The plugin is a test guard, not a sandbox: it does not intercept aliases that
were already copied before configuration or launches outside declared sinks.

No table (or no `sinks`) means no declared sinks. Configuration accepts only
`sinks`, `attribute_sinks`, `relax`, `launch_executables`, `launch_modules`, `project_roots`,
`simulation_list`, `registry`, `record`, `simulation_lists`, `jobs`,
`launchers`, `hand_kept_lists`, `ceilings`, and `tier_records`; `relax` accepts only `env` and `values`.
Unknown keys (`relax.scoped` among them), malformed tables, malformed callable
names, non-string or duplicate array entries, missing relaxation fields, and
unresolvable/non-callable sinks fail configuration with an error naming the
field or sink. `sinks` may be empty; `relax.values` must contain at least one
non-empty string. Environment variable names use letters, digits and
underscores and cannot start with a digit. `launch_executables` entries are
bare executable names (no path separator or whitespace); `launch_modules`
entries are dotted module names.

## Collection reach analysis

`project_roots = ["."]` names directories relative to the pytest root (the
default is the whole project). `simulation_list = ["tests/test_model.py::test_run"]`
lists admitted simulation-bearing node IDs; shell-style patterns are accepted,
including for parametrized IDs. The default list is empty. Being listed does
not relax runtime refusal: only the venue token does that.

The admission command's collection walks test bodies and every fixture in each item's closure, following
statically resolved Python calls inside those roots. Reaching a declared sink,
or an ambiguous call beneath a declared sink module, places a test in the
`simulation-bearing` tier; otherwise it is `fast`. Unlisted simulation-bearing
tests fail collection admission. Dynamic string-based `getattr` calls are not
resolved: they can remain fast and still be refused at runtime.

Each admission collection writes `.pytest_cache/admission/<session-id>.json`, keyed by node
ID, with `tier`, `sinks`, `routes` (call chains), and `unresolved_calls`. The
artifact is written even when admission fails. Tier is also exposed as the
`admission_tier` item user property. The walk does not execute user calls and is
not a proof of absence of simulation; runtime refusal remains independent.
Each function's analysis and each module file's top-level imports are cached
for that collection. Every item's depth-first traversal replays those analyses
with its own visited set, preserving route order and unresolved-call counts.

Version 0.3.0 keeps each declared sink's original identity, including its
wrapped reference. Calls to a sink through a helper in the sink's own module
therefore remain simulation-bearing while collection has the refusal armed.
The refusal acts at the launch inside the sink (see above), not at the sink's call.

## Contract admission

Enable the contract check by configuring both project-relative paths:

```toml
[tool.pytest-admission]
registry = "tests/contracts.toml"
record = "tests/admission_record.json"
```

The registry is a TOML `contracts` table keyed by contract name (its values
may hold descriptions), or `contracts = ["name", ...]`. An empty file is an
empty registry. Mark each covered test with `@pytest.mark.contract("name")`.
Unknown names, multiple markers on one item, malformed markers, and registered
names with no collected item fail admission.

Run the whole collection with `pytest-admission check --base <revision>`. Git's committed
`<revision>...HEAD` diff defines added or edited tests; their function spans
include decorators. Unmarked changed definitions fail. `--base` defaults to
`HEAD` for an unchanged-tree run; pass the review base to check a change.
The pytest project root may be a subdirectory of the Git repository; changed
paths are resolved from the repository toplevel, not the project root.
The unmarked count counts collected items, including each parametrized case,
and must equal the record's `unmarked_tests`. It may not rise above the base
record, and removing an unmarked item requires lowering the record in the
same change. A zero record permits no unmarked item.

```sh
pytest-admission record
# Source-checkout alternative:
python -m pytest_admission.record record --root .
```

This command is the only record writer. It collects without running test
bodies or fixtures, initializes a missing record, or lowers the existing
`unmarked_tests` and `simulation_listed` counts. With configured jobs it computes
`gaps` from the same source collections as the check, without needing a committed
record. Later runs refuse added gaps and drop closed ones; without jobs, existing
gaps are preserved. An increased count, added gap, collection error or admission
error leaves the file untouched. Commit the first record before the first check.
Ordinary pytest sessions never rewrite the admission record. Commit the
record together with the tests that lower it.

## Selection coverage

Declare up to six logical jobs, each with one or more workflow sources:

```toml
[[tool.pytest-admission.jobs]]
name = "fast"
capabilities = ["network"]
sources = [{ workflow = ".github/workflows/tests.yml", job = "unit" }]

[[tool.pytest-admission.hand_kept_lists]]
path = "tests/allowlist.toml"
format = "toml"
field = "tests.nodes"
```

A source may instead be a node-ID list, `{ list = "tests/cluster.toml", field = "node.id" }`.
It selects the nodes the list holds, an exact node ID or a pytest parent
selector, and reads the list as a hand-kept list does: `.toml` and `.py` paths
need a `field`, any other path is a lines file and takes none. A list source
runs no collection subprocess, so it carries no workflow arguments.

Each source reads its pytest arguments from that workflow job's `run` steps.
Literal `pytest`, `python -m pytest`, and prefixed commands such as `uv run
pytest` are supported. Workflow/job/step working directories and simple `cd`
commands are respected. `$NAME` and `${NAME}` in pytest arguments resolve from
the same step's `env`, then the job's `env`, then workflow `env` (never the host
environment). Scalar values remain one argument, including quoted marker
expressions. An env value may use `${{ matrix.KEY }}` from a finite
`strategy.matrix`: literal axes, `include` and `exclude` are expanded, and
distinct argument sets are unioned. This supports step env declarations such
as `SHARD: ${{ matrix.shard }}` with `--ci-shard "${SHARD}/${SHARD_COUNT}"`.
Single-quoted or backslash-escaped dollar signs in pytest arguments fail closed
instead of being expanded; ordinary double-quoted references remain supported.
Unknown references, dynamic matrices, other workflow expressions and command
substitutions fail closed. Workflow shell, test bodies and launcher scripts
are never executed by the check; collection does import tests and conftests.
Distinct invocations are collected in fresh subprocesses with their paths,
markers, deselections and plugin options intact. An invocation is its resolved
working directory together with its resolved arguments: identical invocations
share one subprocess across sources and jobs, but equal arguments in different
directories do not. At most `os.cpu_count()` collections run at once (one when
the CPU count is unavailable), and the item hook joins their results.
File-descriptor redirects such as `2>&1`, including before `| tee log`, do not
become positional pytest arguments.
Only an unquoted number directly adjacent to `<` or `>` is an fd prefix.
Numeric pytest arguments separated from the redirect, such as `-n 4 > log`
or `--maxfail 2 > log`, are preserved.

Set `launchers = ["scripts/collect_launcher.py"]` in the main admission table
for a command whose pytest arguments follow `--`. Sources within one logical
job are unioned, then all logical jobs are unioned. Fewer than six jobs permits
only gaps already in the **HEAD-committed** admission record's JSON `gaps`;
six jobs permits no gaps. A second source is not another job. The check does
not rewrite the record, and jobs require the configured registry/record pair.

A `skip` mark or a `skipif` with no condition fails admission.
Conditions may be positional or supplied as `condition=`; a supplied condition
is conditional even when it evaluates to `True` in the collecting environment.
A capability skip uses `@pytest.mark.skipif(condition, capability="network", reason="...")`;
at least one configured logical job must declare that capability.

List formats are `lines` (one ID per nonblank line, `#` comments permitted),
`toml` (a dotted `field` selecting a string array or projecting a string field
from an array of tables, e.g. `field = "node.id"` for `[[node]]` entries),
or `python` (`field` naming one module-level literal tuple/list, read by AST
without importing it). Missing fields and non-string or empty IDs fail closed.
Entries must resolve to collected items; pytest parent selectors, including
unparametrized function IDs, are accepted. Missing positional workflow node
selectors also fail source collection. All checks use the full population
passed to admission, so invoke admission without `-k`, `-m`, or path narrowing.

## Tier records and ratchet

```toml
[tool.pytest-admission.ceilings]
path = "tests/tier_ceilings.json"

[tool.pytest-admission.tier_records]
directory = "~/.local/state/my-project/tier-records"
```

The directory may be relative to the project root or absolute (including
`~`). Set `PYTEST_ADMISSION_TIER` to a tier name when running tests to write a
versioned `tier-record-*.json`. Collection-only runs never write timing.
The record captures the checkout's commit, wall time, cores, session time not
owned by a test, and each test's outcome, setup, body and failing seconds.
Fixture setup is measured separately by definition, scope node and parameter
index. Each distinct fixture's setup is charged once and divided among its
users; if it was set up more than once, use the mean measured setup when
joining the parts. Failing and skipped rows do not enter the tier figure.

| Environment variable | When to set it |
| --- | --- |
| `PYTEST_ADMISSION_HOST` | Use a stable reference-host label instead of the hostname on equivalent hosted runners. |
| `PYTEST_ADMISSION_EXECUTION_MODE` | Defaults to `serial`. Set a common mode for sharded or xdist runs; mandatory with xdist workers. |
| `PYTEST_ADMISSION_SOLVER_PRESENT` | `true` if the tier runs with a solver; defaults to `false`. |
| `PYTEST_ADMISSION_RUN_ID`, `PYTEST_ADMISSION_PART` | For a partitioned run, supply the same run ID to every part and the distinct part number as `1/8`, `2/8`, etc. For a single run both may be omitted. Use a new ID for a new attempt. |
| `PYTEST_ADMISSION_WORKFLOW`, `PYTEST_ADMISSION_JOB` | Set both to the exact workflow path and job ID in `jobs.sources` to use this record in the all-skip check. |
| `PYTEST_ADMISSION_RECORD_DIR` | Override the output directory for this run. |
| `PYTEST_ADMISSION_HISTORY_DIR` | During `check`, read downloaded timing records from this directory instead of the configured directory. |

For example:

```sh
pytest-admission ratchet --tier fast --host ubuntu-latest \
  --execution-mode xdist-8x-auto --base origin/main --records downloaded/
```

`--records` accepts a file or a directory and can be repeated. Without it,
the command reads the configured state directory. For Actions history, pass
`--github-repo OWNER/REPO --github-workflow test.yml` and provide an
Actions-read `GH_TOKEN` or `GITHUB_TOKEN`. Optionally pass `--github-branch`.
Upload files inside artifacts named `tier-record-<tier>-<key>-<run-id>`;
separate shard artifacts may append a part suffix. Pass the current run's
files via `--records` while its workflow is still in progress. Only complete
uncached runs with a commit are eligible. A sharded run needs all parts and a
disjoint node set. Copies of the same record count once. Its largest part
wall time is reported, never ratcheted.
Use `--commit SHA` to count one pinned commit when seeding a new history.

Start the committed ceilings file with `{"ceilings": []}`. The command prints
a `PROPOSED CEILING` JSON row for a new or lower ceiling; it never updates the
file. A row identifies `tier`, `host`, `execution_mode`, and `solver_present`,
and stores the five-run median in `seconds` and that window's range in
`tolerance`. Later windows are compared against the stored sum, not their own
range. Pass `--base` with the review base: raising a ceiling requires appending
a `rulings` entry with `from`, `to`, `decision` and a nonempty array of `tests`;
the tolerance cannot change at an unchanged ceiling.
For the tier and key being checked, a new or changed ceiling must match the
median and range of the five eligible runs that set it. Keep those records
available for review even if newer runs become available.

Exit status 3 means **not evaluated** (no committed ceiling, or fewer than
five records when checking an unchanged ceiling). A ceiling edit without
five supporting records refuses with status 1. With five runs and a ceiling,
a median over the ceiling plus its tolerance refuses with status 1. In a tier
with at least 100 counted tests
and fixture instances, a test body or fixture setup over 1% of the tier figure
also refuses; smaller tiers report the largest item without a cap.
`--report-only` reports these excesses without refusing on time.

With `tier_records` configured, `check` also joins each node's collection
selection to the latest eligible outcomes from each selecting source. When a
job has multiple pytest selections, stage a record for each selection.
A test skipped in every selection that includes it fails admission.
A pass or failure from any selecting source disproves all-skip even if other
sources have no record.
With no such outcome and missing evidence, `check` prints `NOT EVALUATED`
and names the missing sources. Hosted callers should stage the latest records
of all configured sources in the history directory before running this check.

## Exact simulation lists and seed report

```toml
[[tool.pytest-admission.simulation_lists]]
path = "tests/simulation_list.txt"
format = "lines"
```

`simulation_lists` uses the same `lines`, `toml` and `python` declarations
described above, but every entry must equal a collected node ID exactly.
Patterns and parent selectors admit nothing except their literal ID; an entry
naming no item fails. The existing inline `simulation_list` still accepts
shell-style patterns. Neither form disables runtime sink refusal.

```sh
pytest-admission simulation-bearing --root .
pytest-admission record --root .
pytest-admission check --root . --base <review-base>
```

The first command prints only the walk's simulation-bearing IDs, sorted and
one per line. It collects without running fixtures or bodies, runs no contract,
list, selection or count checks, and needs no existing list file or record.
Collection/configuration errors exit 1 rather than producing a partial seed.
Review that output before saving it as the initial list.

The record writer stores the total number of file entries as `simulation_listed`
(duplicates count as entries, including across files; inline patterns do not).
The check requires that count to match the record and refuses a recorded count
above the review-base record. Removing entries therefore requires lowering the
record in the same change. The writer refuses to increase an existing count.
The record may carry `simulation_listed_rise_ruling`, a non-empty string naming
the developer ruling that permits a rise. When the recorded count exceeds the
review-base record's, the check (and `pytest-admission check --base`) admits it
if and only if the record carries that string and the review-base record does
not carry the same string, and prints the ruling beside the two counts. A ruling
string therefore licenses one rise: once it is on the base, a later branch
cannot rise under it again. The writer admits a rise only while the record
already carries a ruling string.
Pre-0.2.0 records without the field can be initialized by the writer.
