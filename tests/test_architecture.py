import ast
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LAYERS = {
    "models": frozenset({"core", "services", "qt_ui", "ui", "PySide6", "shiboken6", "tkinter", "_tkinter"}),
    "core": frozenset({"services", "qt_ui", "ui", "PySide6", "shiboken6", "tkinter", "_tkinter"}),
    "services": frozenset({"qt_ui", "ui", "PySide6", "shiboken6", "tkinter", "_tkinter"}),
    "ui": frozenset({"qt_ui", "PySide6", "shiboken6"}),
    "qt_ui": frozenset({"ui", "tkinter", "_tkinter"}),
}
ENTRY_POINTS = frozenset({"main", "main_qt"})


def import_roots(tree: ast.AST) -> set[str]:
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".", 1)[0])
    return roots


class ArchitectureTests(unittest.TestCase):
    def test_application_layers_do_not_import_upper_layers_or_alternative_ui(self) -> None:
        for layer, forbidden in LAYERS.items():
            paths = tuple((PROJECT_ROOT / layer).rglob("*.py"))
            self.assertTrue(paths, f"Missing application layer: {layer}")
            for path in paths:
                with self.subTest(module=str(path.relative_to(PROJECT_ROOT))):
                    tree = ast.parse(path.read_bytes(), filename=str(path))
                    violations = import_roots(tree) & (forbidden | ENTRY_POINTS)
                    self.assertFalse(violations, f"Forbidden imports: {sorted(violations)}")

    def test_import_scan_checks_nested_imports_without_confusing_relative_imports(self) -> None:
        tree = ast.parse(
            "import core.hashing as hashing\n"
            "from models.scan_result import FileRecord\n"
            "from . import sibling\n"
            "def nested():\n"
            "    from PySide6 import QtCore\n"
            "    import tkinter\n"
        )
        self.assertEqual(import_roots(tree), {"core", "models", "PySide6", "tkinter"})
