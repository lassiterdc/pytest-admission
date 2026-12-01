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

Before collection, `pytest_configure` imports and resolves every declared sink,
then replaces each with a callable that fails with
`pytest-admission: refused sink <configured name>`. No original call is made.
A call from a fixture fails during setup. Originals are restored when pytest
cleans up its configuration, including failed sessions.

The refusal is armed by default in every session. Only an exact, case-sensitive
match between the configured environment variable and one of `values` leaves
the original callables untouched. Missing, empty, misspelt, and other
unrecognised tokens do not relax it. Without `relax`, sinks remain armed.
The plugin is a test guard, not a sandbox: it does not intercept aliases that
were already copied before configuration or launches outside declared sinks.

No table (or no `sinks`) means no declared sinks. Configuration accepts only
`sinks`, `relax`, `project_roots`, and `simulation_list`; `relax` accepts only
`env` and `values`. Unknown keys,
malformed tables, malformed callable names, non-string or duplicate array
entries, missing relaxation fields, and unresolvable/non-callable sinks fail
configuration with an error naming the field or sink. `sinks` may be empty;
`relax.values` must contain at least one non-empty string. Environment variable
names use letters, digits and underscores and cannot start with a digit.

## Collection reach analysis

`project_roots = ["."]` names directories relative to the pytest root (the
default is the whole project). `simulation_list = ["tests/test_model.py::test_run"]`
lists admitted simulation-bearing node IDs; shell-style patterns are accepted,
including for parametrized IDs. The default list is empty. Being listed does
not relax runtime refusal: only the venue token does that.

Collection walks test bodies and every fixture in each item's closure, following
statically resolved Python calls inside those roots. Reaching a declared sink,
or an ambiguous call beneath a declared sink module, places a test in the
`simulation-bearing` tier; otherwise it is `fast`. Unlisted simulation-bearing
tests fail collection admission. Dynamic string-based `getattr` calls are not
resolved: they can remain fast and still be refused at runtime.

Every session writes `.pytest_cache/admission/<session-id>.json`, keyed by node
ID, with `tier`, `sinks`, `routes` (call chains), and `unresolved_calls`. The
artifact is written even when admission fails. Tier is also exposed as the
`admission_tier` item user property. The walk does not execute user calls and is
not a proof of absence of simulation; runtime refusal remains independent.
