"""Extract statically resolvable pytest arguments; never execute workflow shell."""

from dataclasses import dataclass
from itertools import product
from pathlib import Path
import re
import shlex

import pytest
import yaml

from pytest_admission.config import Source

# Match quoted/escaped text intact; only the named arm is an unquoted fd prefix.
_FD_PREFIX = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?P<fd>(?<![^\s;&|])[0-9]+)(?=[<>])""")
_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_MATRIX_REFERENCE = re.compile(r"\$\{\{\s*matrix\.([A-Za-z_][A-Za-z0-9_-]*)\s*\}\}")



@dataclass(frozen=True)
class Invocation:
    args: tuple[str, ...]
    directory: str = "."


def source_invocations(root: Path, source: Source, launchers: tuple[str, ...]) -> tuple[Invocation, ...]:
    label = f"{source.workflow}:{source.job}"
    try:
        workflow = yaml.safe_load((root / source.workflow).read_text(encoding="utf-8"))
        job = workflow["jobs"][source.job]
        defaults = workflow.get("defaults", {}).get("run", {})
        defaults = defaults | job.get("defaults", {}).get("run", {})
        invocations = []
        for step in job.get("steps", []):
            if "run" not in step:
                continue
            directory = step.get("working-directory", defaults.get("working-directory", "."))
            environment = workflow.get("env", {}) | job.get("env", {}) | step.get("env", {})
            for line in step["run"].replace("\\\n", " ").splitlines():
                # Remove fd prefixes before shlex loses operator adjacency.
                line = _FD_PREFIX.sub(lambda match: "" if match.group("fd") else match.group(), line)
                line = _protect_literal_dollars(line)
                # Shell control operators delimit commands, including uv's prefix.
                lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|<>")
                lexer.whitespace_split = True
                command = []
                for token in [*lexer, ";"]:
                    if token and all(char in ";&|<>" for char in token):
                        if command:
                            if command[0] == "cd" and len(command) == 2:
                                directory = str(Path(directory) / command[1].replace("\0", "$"))
                            else:
                                args = _pytest_args(command, launchers)
                                if args is not None:
                                    variants = _argument_variants(args, environment, job)
                                    location = (root / directory).resolve()
                                    if not location.is_relative_to(root.resolve()):
                                        raise ValueError("working-directory must remain inside the project")
                                    for variant in variants:
                                        invocation = Invocation(variant, directory)
                                        if invocation not in invocations:
                                            invocations.append(invocation)
                        command = []
                    else:
                        command.append(token)
        if not invocations:
            raise ValueError("source has no pytest command or configured launcher")
        return tuple(invocations)
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError, AttributeError, ValueError) as exc:
        raise pytest.UsageError(f"pytest-admission: workflow source {label}: {exc}") from exc


def _protect_literal_dollars(line: str) -> str:
    """Keep dollar quoting provenance until after shlex tokenizes the command.

    NUL cannot occur in shell input, so it unambiguously marks a dollar that
    must not be expanded. Only pytest arguments carrying it are refused.
    """
    if "\0" in line:
        raise ValueError("workflow shell contains NUL")
    characters = list(line)
    quote = None
    index = 0
    while index < len(characters):
        char = characters[index]
        if quote == "'":
            if char == "'":
                quote = None
            elif char == "$":
                characters[index] = "\0"
        elif char == "\\" and index + 1 < len(characters):
            following = characters[index + 1]
            if following == "$":
                characters[index + 1] = "\0"
            if quote is None or following in '$`"\\':
                index += 1
        elif char == quote:
            quote = None
        elif quote is None and char in "'\"":
            quote = char
        index += 1
    return "".join(characters)


def _scalar(value) -> str:
    if not isinstance(value, (str, int, float, bool)):
        raise ValueError("env and matrix values must be scalar")
    return str(value).lower() if isinstance(value, bool) else str(value)


def _matrix_rows(job) -> list[dict]:
    """Apply finite matrix axes, exclusions, and non-overwriting inclusions."""
    matrix = job.get("strategy", {}).get("matrix")
    if not isinstance(matrix, dict):
        raise ValueError("matrix must be a finite mapping")
    axes = {key: values for key, values in matrix.items() if key not in ("include", "exclude")}
    for values in axes.values():
        if not isinstance(values, list) or not values:
            raise ValueError("matrix axes must be non-empty literal arrays")
        for value in values:
            _scalar(value)
    originals = [dict(zip(axes, values)) for values in product(*axes.values())] if axes else []
    exclusions = matrix.get("exclude", [])
    inclusions = matrix.get("include", [])
    for entries in (exclusions, inclusions):
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            raise ValueError("matrix include/exclude must be arrays of mappings")
        for entry in entries:
            for value in entry.values():
                _scalar(value)
    originals = [row for row in originals if not any(
        all(row.get(key) == value for key, value in excluded.items()) for excluded in exclusions
    )]
    rows = [row.copy() for row in originals]
    extras = []
    for included in inclusions:
        matched = False
        for original, row in zip(originals, rows):
            if all(key not in original or original[key] == value for key, value in included.items()):
                row.update(included)
                matched = True
        if not matched:
            extras.append(included.copy())
    rows.extend(extras)
    if not rows:
        raise ValueError("matrix has no finite combinations")
    return rows


def _argument_variants(args: list[str], environment: dict, job) -> list[tuple[str, ...]]:
    if any("\0" in arg for arg in args):
        raise ValueError("pytest arguments contain a single-quoted or escaped dollar")
    names = {match.group(1) or match.group(2) for arg in args for match in _ENV_REFERENCE.finditer(arg)}
    values = {name: _scalar(environment[name]) for name in names}
    rows = _matrix_rows(job) if any(_MATRIX_REFERENCE.search(value) for value in values.values()) else [{}]
    variants = []
    for row in rows:
        resolved = {}
        for name, value in values.items():
            value = _MATRIX_REFERENCE.sub(lambda match: _scalar(row[match.group(1)]), value)
            if "$" in value or "`" in value:
                raise ValueError("env value contains an unresolved shell/workflow expression")
            resolved[name] = value
        expanded = tuple(_ENV_REFERENCE.sub(lambda match: resolved[match.group(1) or match.group(2)], arg)
                         for arg in args)
        if any("$" in arg or "`" in arg for arg in expanded):
            raise ValueError("pytest arguments contain an unresolved shell/workflow expression")
        if expanded not in variants:
            variants.append(expanded)
    return variants


def _pytest_args(command: list[str], launchers: tuple[str, ...]) -> list[str] | None:
    for index, token in enumerate(command):
        if token.removeprefix("./") in launchers:
            suffix = command[index + 1:]
            if "--" not in suffix:
                raise ValueError("configured launcher requires a -- separator")
            return suffix[suffix.index("--") + 1:]
        if token == "pytest" or Path(token).name in ("pytest", "pytest.exe"):
            return command[index + 1:]
    return None
