"""Routers use services, never the other way round (#165)."""

import ast
from pathlib import Path

SERVICES = Path(__file__).parents[1] / "app" / "services"


def _imports(path: Path) -> set[str]:
    """Every module a file imports, also inside functions."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path}: this test only follows absolute imports"
            names |= {f"{node.module}.{a.name}" for a in node.names}
    return names


def test_no_service_imports_a_router():
    files = sorted(SERVICES.rglob("*.py"))
    assert len(files) > 30
    found = {
        f"{f.relative_to(SERVICES)}: {name}"
        for f in files
        for name in _imports(f)
        if name == "app.routers" or name.startswith("app.routers.")
    }
    assert not found
