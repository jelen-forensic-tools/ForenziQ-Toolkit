"""Architecture rules, checked with the static analysis of tools/arch_graph.py.

Nothing is imported or executed - the source is only parsed.
"""
import importlib.util
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def arch():
    spec = importlib.util.spec_from_file_location(
        "arch_graph", os.path.join(ROOT, "tools", "arch_graph.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.build(mod.collect_files())


def _edges(arch, src_group, dst_group):
    mods = arch["modules"]
    return [f"{e['src']} -> {e['dst']} (line {e['lines'][0]})" for e in arch["edges"]
            if mods[e["src"]]["group"] == src_group
            and mods[e["dst"]]["group"] == dst_group]


def test_core_does_not_import_gui(arch):
    """Business logic must stay usable (and testable) without the GUI."""
    bad = [x for g in ("core", "core.s30", "core.adump") for x in _edges(arch, g, "gui")]
    assert not bad, "core imports gui:\n" + "\n".join(bad)


def test_app_code_does_not_import_tests_or_tools(arch):
    bad = [x for src in ("entry", "core", "core.s30", "core.adump", "gui")
           for dst in ("tests", "tools") for x in _edges(arch, src, dst)]
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("pkg", ["core.s30", "core.adump"])
def test_subpackages_are_self_contained(arch, pkg):
    """core/s30 mirrors the standalone sc6531-dump-analyzer; core/adump is a set of
    standalone filesystem readers. Neither may depend on the rest of the app."""
    mods = arch["modules"]
    bad = [f"{e['src']} -> {e['dst']}" for e in arch["edges"]
           if mods[e["src"]]["group"] == pkg and mods[e["dst"]]["group"] != pkg]
    assert not bad, "\n".join(bad)


def test_no_import_cycles(arch):
    assert not arch["cycles"], "import cycles: " + "; ".join(
        " <-> ".join(c) for c in arch["cycles"])


def test_architecture_docs_are_current(arch):
    """docs/architecture must describe the current module structure.

    Only modules and import edges are compared (not line counts), so the check
    fails only on structural changes. Fix: python -X utf8 tools/arch_graph.py
    """
    path = os.path.join(ROOT, "docs", "architecture", "deps.json")
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)

    def shape(d):
        return (sorted(d["modules"]),
                sorted((e["src"], e["dst"], e["lazy"]) for e in d["edges"]))

    saved_mods, saved_edges = shape(saved)
    cur_mods, cur_edges = shape(arch)
    diff = ([f"+ module {m}" for m in sorted(set(cur_mods) - set(saved_mods))]
            + [f"- module {m}" for m in sorted(set(saved_mods) - set(cur_mods))]
            + [f"+ import {a} -> {b}{' (lazy)' if l else ''}"
               for a, b, l in sorted(set(cur_edges) - set(saved_edges))]
            + [f"- import {a} -> {b}{' (lazy)' if l else ''}"
               for a, b, l in sorted(set(saved_edges) - set(cur_edges))])
    assert not diff, ("docs/architecture is out of date - run "
                      "`python -X utf8 tools/arch_graph.py`:\n" + "\n".join(diff))


def test_every_module_has_a_plain_description(arch):
    """The map in docs/architecture is read by non-programmers: every app module needs a
    title and a one-line explanation in tools/arch_descriptions.py (MODULES)."""
    assert not arch["missing_descriptions"], (
        "add to tools/arch_descriptions.py: " + ", ".join(arch["missing_descriptions"]))
