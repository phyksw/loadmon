# -*- coding: utf-8 -*-
"""The package must be complete for what it does: every import of the program's own modules that runs when a module is loaded points
at a file that is shipped, every name taken from one of its own modules exists there, and the hand-written parts (pipeline, command
line, chart recognition, design reading) never point at a missing module.  (The engine keeps a few imports inside functions of
branches the pipeline does not use; those are counted, not hidden.)"""
import ast
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "lensrestore"
HAND = ("pipeline.py", "__main__.py", "performance.py", "sidelobe.py", "__init__.py", "names.py", "setup_env.py", "chartfind/", "design/", "ui/")


def _files():
    out = {}
    for p in PKG.rglob("*.py"):
        parts = ("lensrestore",) + p.relative_to(PKG).with_suffix("").parts
        out[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = p
    return out


def _own_imports(tree):
    """(line, module, names, loaded_with_the_module) of every import of the program's own modules"""
    def walk(node, lazy):
        for c in ast.iter_child_nodes(node):
            inner = lazy or isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            if isinstance(c, ast.Import):
                for a in c.names:
                    if a.name.split(".")[0] == "lensrestore":
                        yield c.lineno, a.name, [], not lazy
            elif isinstance(c, ast.ImportFrom) and c.level == 0 and c.module and c.module.split(".")[0] == "lensrestore":
                yield c.lineno, c.module, [a.name for a in c.names], not lazy
            yield from walk(c, inner)
    yield from walk(tree, False)


def _top_names(path):
    """names a module defines or imports at its top level (also inside top-level if / try blocks)"""
    out = set()

    def walk(body):
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(n.name)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                out.update((a.asname or a.name).split(".")[0] for a in n.names)
            elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                    out.update(x.id for x in ast.walk(t) if isinstance(x, ast.Name))
            elif isinstance(n, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                for part in ("body", "orelse", "finalbody"):
                    walk(getattr(n, part, []) or [])
                for h in getattr(n, "handlers", []) or []:
                    walk(h.body)
    walk(ast.parse(path.read_text(encoding="utf-8")).body)
    return out


def _missing():
    files = _files()
    out = []
    for mod_name, p in sorted(files.items()):
        rel = p.relative_to(PKG).as_posix()
        for line, mod, names, eager in _own_imports(ast.parse(p.read_text(encoding="utf-8"))):
            if mod not in files:
                out.append((rel, line, mod, eager))
    return out


def test_nothing_missing_when_a_module_is_loaded():
    eager = [m for m in _missing() if m[3]]
    assert not eager, "imports of modules that are not shipped, at load time: %s" % eager


def test_hand_written_parts_are_complete():
    bad = [m for m in _missing() if m[0].startswith(HAND) or "/" not in m[0]]
    assert not bad, "the hand-written parts import modules that are not shipped: %s" % bad


def test_unused_branches_of_the_engine_stay_few():
    lazy = sorted({(m[0], m[2]) for m in _missing() if not m[3]})
    assert all(f.startswith("engine/") for f, _ in lazy)
    assert len(lazy) <= 24, "more engine branches point at modules that are not shipped than before (%d): %s" % (len(lazy), lazy)


def test_every_name_taken_from_an_own_module_exists_there():
    files = _files()
    tops = {}
    bad = []
    for mod_name, p in sorted(files.items()):
        rel = p.relative_to(PKG).as_posix()
        for line, mod, names, _eager in _own_imports(ast.parse(p.read_text(encoding="utf-8"))):
            if mod not in files:
                continue                                              # counted by the tests above
            if mod not in tops:
                tops[mod] = _top_names(files[mod])
            for n in names:
                if n != "*" and n not in tops[mod] and (mod + "." + n) not in files:
                    bad.append((rel, line, mod, n))
    assert not bad, "names imported from modules that do not define them: %s" % bad[:20]
