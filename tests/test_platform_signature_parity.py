"""Signature parity: every keyword mcp/server.py passes to a platform function
must be accepted by that function on every platform (AST-based, runs on any OS)."""

import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "extra"
PLATFORMS = ("windows", "linux", "macos")

# (server callee name, module file, function name, class name or None)
TARGETS = [
    ("launch_app", "shell.py", "launch_app", None),
    ("snap_layout", "focus.py", "snap_layout", None),
    ("task_indicate_status", "indicators.py", "task_indicate_status", None),
]


def _server_keywords(callee: str) -> set:
    tree = ast.parse((SRC / "mcp" / "server.py").read_text(encoding="utf-8"))
    kws = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
            if name == callee:
                kws.update(k.arg for k in node.keywords if k.arg)
    return kws


def _accepted(path: Path, func: str, cls):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    scopes = [tree]
    if cls:
        scopes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == cls]
    found = []
    for scope in scopes:
        for node in ast.walk(scope):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func:
                a = node.args
                names = {x.arg for x in a.args + a.kwonlyargs}
                found.append((names, a.kwarg is not None))
    return found


class PlatformSignatureParity(unittest.TestCase):
    def test_server_keywords_accepted_by_every_platform(self):
        for callee, fname, func, cls in TARGETS:
            wanted = _server_keywords(callee)
            self.assertTrue(wanted, f"server.py never calls {callee}")
            for plat in PLATFORMS:
                path = SRC / "core" / "platform" / plat / fname
                defs = _accepted(path, func, cls)
                self.assertTrue(defs, f"{plat}/{fname}: {func} not found")
                for names, has_kwargs in defs:
                    missing = wanted - names
                    self.assertTrue(
                        has_kwargs or not missing,
                        f"{plat}/{fname}:{func} lacks keyword(s) {sorted(missing)}",
                    )


if __name__ == "__main__":
    unittest.main()
