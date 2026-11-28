"""Generate an architecture / dependency map of ForenziQ from the source code.

Static analysis only (Python ``ast``): nothing is imported or executed, no
third-party packages are needed and nothing leaves the machine.

Outputs (into ``docs/architecture/`` by default):
  * ``architecture.html`` - self-contained interactive dependency graph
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

    for name, m in mods.items():
        m["group"] = group_of(name)
    out_deps = defaultdict(set)
    for a, b in edges:
        out_deps[a].add(b)
    cycles = find_cycles(internal, out_deps, edges)
    return {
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
    L += ([f"- " + " <-> ".join(f"`{m}`" for m in c) for c in data["cycles"]]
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


HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>ForenziQ - architecture</title>
<style>
:root{--bg:#0f1117;--panel:#171a23;--fg:#e6e8ee;--mut:#8b90a0;--line:#2a2f3d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:13px/1.4 system-ui,Segoe UI,sans-serif;display:flex;height:100vh;overflow:hidden}
#side{width:340px;background:var(--panel);border-right:1px solid var(--line);
padding:14px;overflow:auto;flex:none}
h1{font-size:16px;margin:0 0 4px}h2{font-size:13px;margin:16px 0 6px;color:var(--mut);
text-transform:uppercase;letter-spacing:.04em}
input[type=search]{width:100%;padding:7px 9px;background:#0c0e13;border:1px solid var(--line);
color:var(--fg);border-radius:6px}
label{display:flex;gap:6px;align-items:center;margin:4px 0;cursor:pointer}
.sw{width:10px;height:10px;border-radius:50%;display:inline-block;flex:none}
#info code,#info .mod{font-family:Consolas,monospace;font-size:12px}
#info .mod{cursor:pointer;color:#9cc4ff}#info .mod:hover{text-decoration:underline}
#info ul{margin:4px 0;padding-left:18px}.mut{color:var(--mut)}
#g{flex:1;cursor:grab}#g:active{cursor:grabbing}
.node circle{stroke:#0f1117;stroke-width:1.5}.node text{fill:var(--fg);font-size:12px;
pointer-events:none;paint-order:stroke;stroke:#0f1117;stroke-width:3px}
.edge{stroke:#4a5163;stroke-opacity:.55;fill:none}.edge.lazy{stroke-dasharray:3 3}
.dim{opacity:.08}.hl-out{stroke:#ff9f43!important;stroke-opacity:1!important}
.hl-in{stroke:#4dd0e1!important;stroke-opacity:1!important}
.legend div{display:flex;align-items:center;gap:8px;margin:3px 0}
</style></head><body>
<div id="side">
<h1>ForenziQ architecture</h1>
<div class="mut" id="stats"></div>
<h2>Search</h2><input type="search" id="q" placeholder="module name...">
<h2>Groups</h2><div id="groups"></div>
<h2>Options</h2>
<label><input type="checkbox" id="lazy" checked> show lazy imports (dashed)</label>
<label><input type="checkbox" id="tests"> show tests &amp; tools</label>
<label><input type="checkbox" id="hubs"> show utility hubs (i18n, theme, icons...)</label>
<div class="legend mut" style="margin-top:8px">
<div><svg width="30" height="6"><line x1="0" y1="3" x2="30" y2="3" stroke="#ff9f43" stroke-width="2"/></svg> imports (outgoing)</div>
<div><svg width="30" height="6"><line x1="0" y1="3" x2="30" y2="3" stroke="#4dd0e1" stroke-width="2"/></svg> imported by (incoming)</div>
<div>node size = lines of code</div></div>
<h2>Detail</h2><div id="info" class="mut">Click a node. Drag to move, scroll to zoom.</div>
</div>
<svg id="g"><g id="vp"><g id="E"></g><g id="N"></g></g></svg>
<script>
const DATA = __DATA__;
const COLORS={"entry":"#ffd166","core":"#5b8def","core.s30":"#b07cff","core.adump":"#ef6f8f",
"gui":"#3ecf8e","tests":"#8b90a0","tools":"#8b90a0"};
const groupOf=m=>DATA.modules[m].group;
const mods=DATA.modules, allE=DATA.edges;
const hidden=new Set(["tests","tools"]);
const HUBS=new Set(["core.i18n","core.s30.i18n","gui.theme","gui.iconset","core.version","core.settings"]);
let nodes=[],edges=[],sel=null;
const svg=document.getElementById("g"),vp=document.getElementById("vp"),
NS="http://www.w3.org/2000/svg",E=document.getElementById("E"),N=document.getElementById("N");
const pos={};
function short(m){return m.replace(/^core\./,"").replace(/^gui\./,"")}
function rebuild(){
  const showLazy=document.getElementById("lazy").checked;
  const showHubs=document.getElementById("hubs").checked;
  nodes=Object.keys(mods).filter(m=>!hidden.has(groupOf(m))&&(showHubs||!HUBS.has(m)));
  let ns=new Set(nodes);
  edges=allE.filter(e=>ns.has(e.src)&&ns.has(e.dst)&&(showLazy||!e.lazy));
  const linked=new Set(edges.flatMap(e=>[e.src,e.dst]));
  nodes=nodes.filter(m=>linked.has(m)||mods[m].lines>5);  // drop empty __init__ files
  ns=new Set(nodes);
  layout();
  draw();fit();
}
function radius(m){return 4+Math.sqrt(mods[m].lines)/4}
function draw(){
  E.innerHTML="";N.innerHTML="";
  edges.forEach(e=>{const p=document.createElementNS(NS,"path");
    p.setAttribute("class","edge"+(e.lazy?" lazy":""));p.dataset.s=e.src;p.dataset.d=e.dst;
    p.setAttribute("marker-end","url(#arr)");E.appendChild(p);e.el=p});
  nodes.forEach(m=>{const g=document.createElementNS(NS,"g");g.setAttribute("class","node");
    g.dataset.m=m;const c=document.createElementNS(NS,"circle");c.setAttribute("r",radius(m));
    c.setAttribute("fill",COLORS[groupOf(m)]||"#999");const t=document.createElementNS(NS,"text");
    t.textContent=short(m);t.setAttribute("dx",radius(m)+3);t.setAttribute("dy",3);
    const ti=document.createElementNS(NS,"title");ti.textContent=m+" ("+mods[m].lines+" lines)";
    g.append(c,t,ti);N.appendChild(g);
    g.addEventListener("mousedown",ev=>startDrag(ev,m));
    g.addEventListener("click",ev=>{ev.stopPropagation();select(m)})});
  tick();
}
function tick(){
  edges.forEach(e=>{const a=pos[e.src],b=pos[e.dst];const dx=b.x-a.x,dy=b.y-a.y,
    d=Math.hypot(dx,dy)||1,r=radius(e.dst)+4;
    const ex=b.x-dx/d*r,ey=b.y-dy/d*r,cx=(a.x+ex)/2-dy*.12,cy=(a.y+ey)/2+dx*.12;
    e.el.setAttribute("d",`M${a.x},${a.y}Q${cx},${cy} ${ex},${ey}`)});
  N.childNodes.forEach(g=>{const p=pos[g.dataset.m];g.setAttribute("transform",`translate(${p.x},${p.y})`)});
}
// Layered layout: one band per group, rows wrapped, order by neighbour barycentre.
const BANDS=[["entry"],["gui"],["core"],["core.s30","core.adump"]];
const SIDE={"tests":0,"tools":1};
function layout(){
  const DX=150,DY=80,GAP=70,ROWS={"core.s30":4,"core.adump":3};const ROW=8;
  const nb={};nodes.forEach(m=>nb[m]=[]);
  edges.forEach(e=>{nb[e.src].push(e.dst);nb[e.dst].push(e.src)});
  const groups={};nodes.forEach(m=>(groups[groupOf(m)]=groups[groupOf(m)]||[]).push(m));
  Object.values(groups).forEach(a=>a.sort());
  const order={};
  // initial index, then a few barycentre sweeps
  const place=()=>{let y=0;
    BANDS.forEach(band=>{let x0=0,rows=0;
      const bw=band.reduce((s,g)=>s+Math.min(ROWS[g]||ROW,(groups[g]||[]).length)*DX,0)+GAP*2*(band.length-1);
      x0=(ROW*DX-bw)/2;
      band.forEach(g=>{const list=groups[g]||[],W=ROWS[g]||ROW;const cols=Math.min(W,list.length);
        list.forEach((m,i)=>{const r=Math.floor(i/W),c=i%W,
          n=Math.min(W,list.length-r*W),off=(cols-n)/2;
          pos[m]={x:x0+(c+off)*DX,y:y+r*DY}});
        x0+=Math.max(cols,1)*DX+GAP*2;rows=Math.max(rows,Math.ceil(list.length/W))});
      if(rows)y+=rows*DY+GAP});
    Object.entries(SIDE).forEach(([g,side])=>{(groups[g]||[]).forEach((m,i)=>{
      pos[m]={x:side?ROW*DX+DX*1.5:-DX*2.5,y:i*DY*.8}})})};
  place();
  for(let it=0;it<8;it++){
    Object.values(groups).forEach(list=>{
      list.forEach(m=>{const ns=nb[m];order[m]=ns.length?ns.reduce((s,n)=>s+pos[n].x,0)/ns.length:pos[m].x});
      list.sort((a,b)=>order[a]-order[b])});
    place()}
  // stagger labels inside a row so neighbours don't collide
  nodes.forEach((m,i)=>{pos[m].y+=(Math.round(pos[m].x/DX)%2)*18});
}
function fit(){
  const xs=nodes.map(m=>pos[m].x),ys=nodes.map(m=>pos[m].y);
  if(!xs.length)return;
  const x0=Math.min(...xs)-40,x1=Math.max(...xs)+140,y0=Math.min(...ys)-40,y1=Math.max(...ys)+40;
  const W=svg.clientWidth,H=svg.clientHeight,k=Math.min(W/(x1-x0),H/(y1-y0),1.6);
  view={x:(W-(x1-x0)*k)/2-x0*k,y:(H-(y1-y0)*k)/2-y0*k,k};applyView();
}
// pan / zoom
var view={x:0,y:0,k:1};const applyView=()=>vp.setAttribute("transform",`translate(${view.x},${view.y}) scale(${view.k})`);
svg.addEventListener("wheel",ev=>{ev.preventDefault();const f=ev.deltaY<0?1.12:1/1.12;
  const r=svg.getBoundingClientRect(),mx=ev.clientX-r.left,my=ev.clientY-r.top;
  view.x=mx-(mx-view.x)*f;view.y=my-(my-view.y)*f;view.k*=f;applyView()},{passive:false});
let drag=null;
function toWorld(ev){const r=svg.getBoundingClientRect();
  return{x:(ev.clientX-r.left-view.x)/view.k,y:(ev.clientY-r.top-view.y)/view.k}}
function startDrag(ev,m){ev.stopPropagation();drag={m};pos[m].fixed=true}
svg.addEventListener("mousedown",ev=>{drag={pan:true,sx:ev.clientX-view.x,sy:ev.clientY-view.y}});
window.addEventListener("mousemove",ev=>{if(!drag)return;
  if(drag.pan){view.x=ev.clientX-drag.sx;view.y=ev.clientY-drag.sy;applyView()}
  else{const w=toWorld(ev);pos[drag.m].x=w.x;pos[drag.m].y=w.y;tick()}});
window.addEventListener("mouseup",()=>{drag=null});
svg.addEventListener("click",()=>select(null));
function select(m){
  sel=m;const info=document.getElementById("info");
  if(!m){N.childNodes.forEach(g=>g.classList.remove("dim"));
    edges.forEach(e=>e.el.classList.remove("dim","hl-out","hl-in"));
    info.innerHTML="Click a node. Drag to move, scroll to zoom.";info.className="mut";return}
  const near=new Set([m]);
  edges.forEach(e=>{const o=e.src==m,i=e.dst==m;e.el.classList.toggle("hl-out",o);
    e.el.classList.toggle("hl-in",i);e.el.classList.toggle("dim",!o&&!i);
    if(o)near.add(e.dst);if(i)near.add(e.src)});
  N.childNodes.forEach(g=>g.classList.toggle("dim",!near.has(g.dataset.m)));
  const d=mods[m],out=allE.filter(e=>e.src==m),inc=allE.filter(e=>e.dst==m);
  const li=(arr,k)=>arr.length?"<ul>"+arr.map(e=>`<li><span class="mod" data-m="${e[k]}">${e[k]}</span>${e.lazy?' <span class="mut">(lazy)</span>':""}</li>`).join("")+"</ul>":'<div class="mut">-</div>';
  info.className="";
  info.innerHTML=`<div><b><code>${m}</code></b></div><div class="mut">${d.path} &middot; ${d.lines} lines</div>
  ${d.doc?`<p>${d.doc.replace(/</g,"&lt;")}</p>`:""}
  ${d.classes.length?`<div><b>Classes</b>: ${d.classes.map(c=>`<code>${c.name}</code>`).join(", ")}</div>`:""}
  ${d.functions.length?`<div><b>Functions</b>: ${d.functions.slice(0,20).map(f=>`<code>${f}</code>`).join(", ")}${d.functions.length>20?" ...":""}</div>`:""}
  <h2>Imports (${out.length})</h2>${li(out,"dst")}<h2>Imported by (${inc.length})</h2>${li(inc,"src")}`;
  info.querySelectorAll(".mod").forEach(s=>s.onclick=()=>{if(pos[s.dataset.m])select(s.dataset.m)});
}
// controls
const gbox=document.getElementById("groups");
const gcount={};Object.keys(mods).forEach(m=>{const g=groupOf(m);gcount[g]=(gcount[g]||0)+1});
Object.keys(COLORS).filter(g=>gcount[g]).forEach(g=>{const l=document.createElement("label");
  l.innerHTML=`<input type="checkbox" ${hidden.has(g)?"":"checked"}><span class="sw" style="background:${COLORS[g]}"></span>${g} <span class="mut">(${gcount[g]})</span>`;
  l.querySelector("input").onchange=ev=>{ev.target.checked?hidden.delete(g):hidden.add(g);
    document.getElementById("tests").checked=!hidden.has("tests");rebuild()};
  gbox.appendChild(l);if(g=="tests"||g=="tools")l.classList.add("tt")});
document.getElementById("lazy").onchange=rebuild;
document.getElementById("hubs").onchange=rebuild;
document.getElementById("tests").onchange=ev=>{["tests","tools"].forEach(g=>ev.target.checked?hidden.delete(g):hidden.add(g));
  gbox.querySelectorAll(".tt input").forEach(i=>i.checked=ev.target.checked);rebuild()};
document.getElementById("q").oninput=ev=>{const q=ev.target.value.toLowerCase();
  if(!q){select(sel);if(!sel)N.childNodes.forEach(g=>g.classList.remove("dim"));return}
  N.childNodes.forEach(g=>g.classList.toggle("dim",!g.dataset.m.toLowerCase().includes(q)))};
const tot=Object.values(mods).reduce((s,m)=>s+m.lines,0);
document.getElementById("stats").textContent=`${Object.keys(mods).length} modules · ${allE.length} imports · ${tot.toLocaleString()} lines`+(DATA.cycles.length?` · ${DATA.cycles.length} cycle(s)`:"");
const defs=document.createElementNS(NS,"defs");defs.innerHTML='<marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0L10,5L0,10z" fill="#5a6275"/></marker>';
svg.prepend(defs);
window.addEventListener("load",rebuild);
</script></body></html>
"""


def write_html(data: dict, path: Path):
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    path.write_text(HTML.replace("__DATA__", payload), encoding="utf-8")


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


if __name__ == "__main__":
    main()
