"""Conservative, non-executing call reach analysis for collected Python items."""

import ast
from dataclasses import asdict, dataclass, field
import inspect
from pathlib import Path
import sys
import textwrap
from types import ModuleType


@dataclass
class Reach:
    tier: str = "fast"
    sinks: list[str] = field(default_factory=list)
    routes: list[list[str]] = field(default_factory=list)
    unresolved_calls: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


class ReachWalk:
    def __init__(self, roots: tuple[Path, ...], sinks: tuple[str, ...]):
        self.roots = roots
        self.sinks = {sink.replace(":", "."): sink for sink in sinks}

    def item(self, item) -> Reach:
        result = Reach()
        seen = set()

        def visit(func, route):
            func = inspect.unwrap(func)
            if inspect.ismethod(func):
                func = func.__func__
            if not inspect.isfunction(func) or func in seen:
                return
            seen.add(func)
            try:
                path = Path(inspect.getsourcefile(func)).resolve()
                if not any(path.is_relative_to(root) for root in self.roots):
                    return
                tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
            except (TypeError, OSError, SyntaxError):
                result.unresolved_calls += 1
                return
            definition = tree.body[0]
            if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = definition.body
            else:
                # inspect.getsource(lambda) returns its enclosing statement,
                # not a FunctionDef. Multiple lambdas cannot be distinguished
                # safely from that source alone.
                lambdas = [node for node in ast.walk(tree) if isinstance(node, ast.Lambda)]
                if func.__name__ != "<lambda>" or len(lambdas) != 1:
                    result.unresolved_calls += 1
                    return
                body = [lambdas[0].body]
            name = f"{func.__module__}:{func.__qualname__}"
            chain = route + [name]
            bindings = dict(func.__globals__)
            # Local imports and simple aliases are resolved symbolically, never imported.
            symbols = {}
            try:
                module_tree = ast.parse(path.read_text(encoding="utf-8"))
                imports = [
                    node for node in module_tree.body
                    if isinstance(node, (ast.Import, ast.ImportFrom))
                ]
            except (OSError, UnicodeError, SyntaxError):
                imports = []
            for node in [*imports, *ast.walk(tree)]:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        symbols[alias.asname or alias.name.split('.')[0]] = (
                            alias.name if alias.asname else alias.name.split('.')[0]
                        )
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if node.level:
                        package = func.__module__.split('.')[:-node.level]
                        module = '.'.join(package + ([module] if module else []))
                    for alias in node.names:
                        symbols[alias.asname or alias.name] = f"{module}.{alias.name}"

            def resolve(expr):
                if isinstance(expr, ast.Name):
                    if expr.id in symbols:
                        dotted = symbols[expr.id]
                        parts = dotted.split('.')
                        obj = None
                        for split in range(len(parts), 0, -1):
                            obj = sys.modules.get('.'.join(parts[:split]))
                            if obj is not None:
                                for part in parts[split:]:
                                    obj = inspect.getattr_static(obj, part, None)
                                break
                        return dotted, obj
                    obj = bindings.get(expr.id)
                    if isinstance(obj, ModuleType):
                        return obj.__name__, obj
                    if inspect.isfunction(obj) or inspect.isclass(obj):
                        return f"{obj.__module__}.{obj.__qualname__}", obj
                    return expr.id, obj
                if isinstance(expr, ast.Attribute):
                    prefix, owner = resolve(expr.value)
                    return f"{prefix}.{expr.attr}", inspect.getattr_static(owner, expr.attr, None)
                if isinstance(expr, ast.Call):
                    dotted, constructor = resolve(expr.func)
                    # A constructor result has a known class identity without
                    # executing it. Do not assume ordinary factories return
                    # an instance of their own callable.
                    if inspect.isclass(constructor):
                        return dotted, constructor
                return "", None

            # Only the callable body is walked: decorators, defaults and nested
            # definitions are not executed when this function is called.
            def calls(nodes):
                for node in nodes:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                        continue
                    if isinstance(node, ast.Assign):
                        dotted, _ = resolve(node.value)
                        for target in node.targets:
                            if isinstance(target, ast.Name) and dotted:
                                symbols[target.id] = dotted
                    if isinstance(node, ast.Call):
                        yield node
                    yield from calls(ast.iter_child_nodes(node))

            for call in calls(body):
                dotted, target = resolve(call.func)
                sink = self.sinks.get(dotted)
                if sink is None and target is None and isinstance(call.func, ast.Attribute):
                    # An opaque attribute beneath a declared sink's module is a
                    # sink candidate; unrelated dynamic calls remain unresolved.
                    prefix = dotted.rpartition('.')[0]
                    candidates = [value for key, value in self.sinks.items()
                                  if prefix and key.startswith(prefix + '.')]
                else:
                    candidates = []
                if sink is not None or candidates:
                    for reached in ([sink] if sink is not None else candidates):
                        if reached not in result.sinks:
                            result.sinks.append(reached)
                        result.routes.append(chain + [reached])
                    result.tier = "simulation-bearing"
                elif inspect.isfunction(target) or inspect.ismethod(target):
                    visit(target, chain)
                elif target is None:
                    result.unresolved_calls += 1

        visit(item.obj, [])
        fixture_info = getattr(item, "_fixtureinfo", None)
        if fixture_info is not None:
            for name in item.fixturenames:
                definitions = fixture_info.name2fixturedefs.get(name)
                if definitions:
                    # Include overridden implementations too: a fixture can
                    # explicitly request its overridden predecessor by name.
                    for definition in definitions:
                        visit(definition.func, [])
        return result
