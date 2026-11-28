"""Generate an architecture / dependency map of ForenziQ from the source code.

Static analysis only (Python ``ast``): nothing is imported or executed, no
third-party packages are needed and nothing leaves the machine.

Outputs (into ``docs/architecture/`` by default):
  * ``architecture.html`` - self-contained interactive map for non-programmers too
                            (template tools/arch_page.html, texts tools/arch_descriptions.py)
  * ``ARCHITECTURE.md``   - text summary: layers, per-module deps, cycles
  * ``deps.json``         - raw data for other tools

Usage:
    python -X utf8 tools/arch_graph.py [--out DIR]
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_descriptions as desc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("core", "gui")
EXTRA_FILES = ("main.py",)
SKIP_DIRS = {"__pycache__", "build", "dist", "sc6531-dump-analyzer", ".git"}


# ---------------------------------------------------------------- scanning --

def module_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def collect_files() -> list[Path]:
    files = [ROOT / f for f in EXTRA_FILES if (ROOT / f).exists()]
    for pkg in PACKAGES + ("tests", "tools"):
        base = ROOT / pkg
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.py")):
            if not SKIP_DIRS.intersection(p.relative_to(ROOT).parts):
                files.append(p)
    return files


def resolve_relative(mod: str, is_pkg: bool, level: int, target: str | None) -> str:
    parts = mod.split(".")
    if not is_pkg:
        parts = parts[:-1]
    if level > 1:
        parts = parts[: len(parts) - (level - 1)]
    if target:
        parts += target.split(".")
    return ".".join(parts)


class Scanner(ast.NodeVisitor):
    """Collect imports (with laziness), classes and functions of one module."""

    def __init__(self, mod: str, is_pkg: bool):
        self.mod, self.is_pkg = mod, is_pkg
        self.imports: list[tuple[str, bool, int]] = []  # (target, lazy, line)
        self.depth = 0
        self.guard = 0  # inside `if TYPE_CHECKING:`

    def _add(self, target: str, line: int):
        self.imports.append((target, self.depth > 0, line))

    def visit_Import(self, node):
        for a in node.names:
            self._add(a.name, node.lineno)

    def visit_ImportFrom(self, node):
        base = (resolve_relative(self.mod, self.is_pkg, node.level, node.module)
                if node.level else (node.module or ""))
        for a in node.names:
            # `from core import report` may import a submodule; keep both forms,
            # the resolver below picks the longest existing one.
            self._add(f"{base}.{a.name}" if a.name != "*" else base, node.lineno)

    def _scope(self, node):
        self.depth += 1
        self.generic_visit(node)
        self.depth -= 1

    visit_FunctionDef = visit_AsyncFunctionDef = _scope


def scan(path: Path) -> dict:
    src = path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src, filename=str(path))
    mod = module_name(path)
    sc = Scanner(mod, path.name == "__init__.py")
    sc.visit(tree)
    classes, funcs = [], []
    for n in tree.body:
        if isinstance(n, ast.ClassDef):
            methods = sum(isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                          for m in n.body)
            bases = [ast.unparse(b) for b in n.bases]
            classes.append({"name": n.name, "methods": methods, "bases": bases})
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not n.name.startswith("_"):
                funcs.append(n.name)
    doc = (ast.get_docstring(tree) or "").strip().splitlines()
    return {
        "module": mod,
        "path": path.relative_to(ROOT).as_posix(),
        "lines": src.count("\n") + 1,
        "doc": doc[0] if doc else "",
        "classes": classes,
        "functions": funcs,
        "raw_imports": sc.imports,
    }


# ---------------------------------------------------------------- analysis --

SUBPACKAGES = {f"{pkg}.{d.name}" for pkg in PACKAGES for d in (ROOT / pkg).glob("*/")
               if (d / "__init__.py").exists()}


def group_of(mod: str) -> str:
    parts = mod.split(".")
    if ".".join(parts[:2]) in SUBPACKAGES:
        return ".".join(parts[:2])  # core.s30, core.adump
    if parts[0] in ("core", "gui", "tests", "tools"):
        return parts[0]
    return "entry"


def build(files: list[Path]) -> dict:
    mods = {m["module"]: m for m in map(scan, files)}
    internal = set(mods)
    edges: dict[tuple[str, str], dict] = {}
    external: dict[str, set] = defaultdict(set)
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    # bare imports of sibling files (tests/conftest.py, tests/ss_builder.py ...)
    local = {p.stem for p in files}

    for m in mods.values():
        for target, lazy, line in m["raw_imports"]:
            hit = None
            parts = target.split(".")
            for i in range(len(parts), 0, -1):
                cand = ".".join(parts[:i])
                if cand in internal:
                    hit = cand
                    break
            if hit:
                if hit == m["module"]:
                    continue
                e = edges.setdefault((m["module"], hit),
                                     {"lazy": True, "lines": []})
                e["lazy"] = e["lazy"] and lazy
                e["lines"].append(line)
            else:
                top = parts[0]
                if top and top not in stdlib and top not in local | {"__future__"}:
                    external[top].add(m["module"])
        del m["raw_imports"]

    missing = []
    for name, m in mods.items():
        m["group"] = group_of(name)
        d = desc.describe(name, m["group"])
        if d is None:
            missing.append(name)
            m["desc"] = None
        else:
            area, cs, en = d
            m["desc"] = {"area": area, "cs": list(cs), "en": list(en)}
    out_deps = defaultdict(set)
    for a, b in edges:
        out_deps[a].add(b)
    cycles = find_cycles(internal, out_deps, edges)
    return {
        "areas": {k: {"color": c, "cs": list(cs), "en": list(en)} for k, (c, cs, en) in desc.AREAS.items()},
        "flow": [[areas, list(cs), list(en)] for areas, cs, en in desc.FLOW],
        "missing_descriptions": sorted(missing),
        "modules": mods,
        "edges": [{"src": a, "dst": b, **v} for (a, b), v in sorted(edges.items())],
        "external": {k: sorted(v) for k, v in sorted(external.items())},
        "cycles": cycles,
    }


def find_cycles(nodes, out_deps, edges) -> list[list[str]]:
    """Strongly connected components (Tarjan), eager edges only."""
    graph = {n: [d for d in out_deps.get(n, ()) if not edges[(n, d)]["lazy"]]
             for n in nodes}
    index, low, stack, on, res, counter = {}, {}, [], set(), [], [0]

    def strong(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        for w in graph[v]:
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                res.append(sorted(comp))

    sys.setrecursionlimit(10000)
    for n in sorted(nodes):
        if n not in index:
            strong(n)
    return res


# ------------------------------------------------------------------ output --

def write_markdown(data: dict, path: Path):
    mods, edges = data["modules"], data["edges"]
    deps, rdeps = defaultdict(list), defaultdict(list)
    for e in edges:
        tag = e["dst"] + (" *(lazy)*" if e["lazy"] else "")
        deps[e["src"]].append(tag)
        rdeps[e["dst"]].append(e["src"])

    groups = defaultdict(list)
    for name in sorted(mods):
        groups[group_of(name)].append(name)

    L = ["# ForenziQ - architecture map", "",
         "Generated by `tools/arch_graph.py` from static analysis of the source. "
         "Do not edit by hand; regenerate after structural changes.", "",
         "*lazy* = import inside a function (loaded on demand, not at start-up).", ""]

    L += ["## Overview", "", "| Group | Modules | Lines |", "|---|---:|---:|"]
    for g, names in sorted(groups.items()):
        L.append(f"| `{g}` | {len(names)} | {sum(mods[n]['lines'] for n in names):,} |")
    L.append("")

    cross = defaultdict(int)
    for e in edges:
        ga, gb = group_of(e["src"]), group_of(e["dst"])
        if ga != gb:
            cross[(ga, gb)] += 1
    L += ["## Dependencies between groups", "", "| From | To | Imports |", "|---|---|---:|"]
    for (a, b), n in sorted(cross.items()):
        L.append(f"| `{a}` | `{b}` | {n} |")
    L.append("")
    bad = [e for e in edges if group_of(e["src"]).startswith("core")
           and group_of(e["dst"]) == "gui"]
    L += ["**Layering check (core must not import gui):** "
          + ("OK" if not bad else ", ".join(f"`{e['src']}` -> `{e['dst']}`" for e in bad)), ""]

    hubs = sorted(mods, key=lambda n: -len(rdeps[n]))[:12]
    L += ["## Most depended-on modules", "", "| Module | Imported by | Lines |", "|---|---:|---:|"]
    for n in hubs:
        if rdeps[n]:
            L.append(f"| `{n}` | {len(rdeps[n])} | {mods[n]['lines']:,} |")
    L.append("")

    L += ["## Import cycles (eager imports only)", ""]
    L += (["- " + " <-> ".join(f"`{m}`" for m in c) for c in data["cycles"]]
          or ["None."])
    L.append("")

    L += ["## External packages", "", "| Package | Used by |", "|---|---|"]
    for pkg, users in data["external"].items():
        L.append(f"| `{pkg}` | {', '.join(f'`{u}`' for u in users)} |")
    L.append("")

    L += ["## Modules", ""]
    for g, names in sorted(groups.items()):
        L += [f"### {g}", ""]
        for n in names:
            m = mods[n]
            L.append(f"#### `{n}` - {m['path']} ({m['lines']:,} lines)")
            if m.get("desc"):
                area = desc.AREAS[m["desc"]["area"]][2][0]
                L.append(f"**{m['desc']['en'][0]}** ({area}) - {m['desc']['en'][1]}  ")
            if m["doc"]:
                L.append(f"{m['doc']}")
            if m["classes"]:
                L.append("- classes: " + ", ".join(
                    f"`{c['name']}`" + (f"({', '.join(c['bases'])})" if c['bases'] else "")
                    for c in m["classes"]))
            if m["functions"]:
                fs = m["functions"]
                L.append("- functions: " + ", ".join(f"`{f}`" for f in fs[:15])
                         + (f" ... (+{len(fs) - 15})" if len(fs) > 15 else ""))
            if deps[n]:
                L.append("- imports: " + ", ".join(f"`{d}`" if "*" not in d else
                                                   f"`{d.split(' ')[0]}` *(lazy)*"
                                                   for d in sorted(deps[n])))
            if rdeps[n]:
                L.append("- used by: " + ", ".join(f"`{d}`" for d in sorted(rdeps[n])))
            L.append("")
    path.write_text("\n".join(L), encoding="utf-8")


def write_html(data: dict, path: Path):
    page = (Path(__file__).with_name("arch_page.html")).read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    path.write_text(page.replace("__DATA__", payload), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "architecture")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    data = build(collect_files())
    (args.out / "deps.json").write_text(json.dumps(data, indent=1, ensure_ascii=False),
                                        encoding="utf-8")
    write_markdown(data, args.out / "ARCHITECTURE.md")
    write_html(data, args.out / "architecture.html")
    print(f"{len(data['modules'])} modules, {len(data['edges'])} internal imports, "
          f"{len(data['cycles'])} cycle(s) -> {args.out}")
    if data["missing_descriptions"]:
        print("No plain-language description in tools/arch_descriptions.py for: "
              + ", ".join(data["missing_descriptions"]))


if __name__ == "__main__":
    main()
