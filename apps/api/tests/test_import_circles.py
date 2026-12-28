"""No two services import each other, directly or through others.

An import inside a function hides such a circle from Python, not from the
person who has to change one of the modules, so those count as well. Only what
is under `if TYPE_CHECKING:` doesn't. The modules inside one package
(`services/scheduler/`) count as one.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

APP = Path(__file__).parents[1] / "app"


def _modules() -> dict[str, Path]:
    out = {}
    for path in APP.rglob("*.py"):
        parts = path.relative_to(APP.parent).with_suffix("").parts
        out[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return out


def _imports(tree: ast.AST, package: str) -> Iterator[str]:
    """Every dotted name imported, `from a import b` as `a.b`."""
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            for other in node.orelse:
                yield from _imports(other, package)
        elif isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parents = package.split(".")
                base = ".".join([*parents[: len(parents) - node.level + 1], *filter(None, [base])])
            yield from (f"{base}.{a.name}" for a in node.names)
        else:
            yield from _imports(node, package)


def _graph() -> dict[str, set[str]]:
    modules = _modules()

    def node_of(name: str) -> str | None:
        while name and name not in modules:
            name = name.rpartition(".")[0]
        parts = name.split(".")
        return ".".join(parts[:3]) if len(parts) >= 3 else None  # the bare packages say nothing

    graph: dict[str, set[str]] = {}
    for name, path in modules.items():
        node = node_of(name)
        if node is None:
            continue
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        found = {node_of(i) for i in _imports(ast.parse(path.read_text(encoding="utf-8")), package)}
        graph.setdefault(node, set()).update(f for f in found if f and f != node)
    return graph


def _circles(graph: dict[str, set[str]]) -> list[list[str]]:
    def reach(start: str) -> set[str]:
        seen: set[str] = set()
        todo = [start]
        while todo:
            for other in graph.get(todo.pop(), ()):
                if other not in seen:
                    seen.add(other)
                    todo.append(other)
        return seen

    reached = {n: reach(n) for n in graph}
    groups = {tuple(sorted(m for m in reached[n] if n in reached.get(m, ()))) for n in graph if n in reached[n]}
    return [list(g) for g in sorted(groups)]


def test_the_check_sees_a_circle() -> None:
    assert _circles({"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}) == [["a", "b", "c"]]
    # Also that it reads imports at all, those inside functions included.
    tree = ast.parse("if TYPE_CHECKING:\n import x\ndef f():\n from app.services import y\n from . import z")
    assert list(_imports(tree, "app.services")) == ["app.services.y", "app.services.z"]
    assert len(_graph()) > 50


def test_no_import_circles() -> None:
    assert _circles(_graph()) == []
