"""Read-only architecture diagnostics: import graph, cycles, layer violations, migration health."""
from __future__ import annotations

import ast
import json
import os
from typing import Any, Dict, List
from collections import defaultdict

LAYERS = {
    "providers": 0, "transport": 0, "gateway": 1, "services": 2,
    "ui": 3, "web": 4, "cli": 4,
}


def _module_name(path: str, root: str) -> str:
    rel = os.path.relpath(path, root).replace(os.sep, ".")
    if rel.endswith(".py"):
        rel = rel[:-3]
    if rel.endswith(".__init__"):
        rel = rel[:-9]
    return rel


def _layer(name: str):
    parts = name.split(".")
    for p in parts:
        if p in LAYERS:
            return LAYERS[p], p
    return 99, "other"


def build_import_graph(root: str) -> Dict[str, Any]:
    modules = {}
    for base, _dirs, files in os.walk(root):
        if "__pycache__" in base:
            continue
        for f in files:
            if not f.endswith(".py"):
                continue
            path = os.path.join(base, f)
            name = _module_name(path, root)
            modules[name] = path
    edges = []
    base = os.path.basename(os.path.abspath(root))
    for name, path in modules.items():
        try:
            tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.startswith(base + "."):
                    module = module[len(base) + 1:]
                elif module == base:
                    module = ""
                if node.level:
                    owner = name.rsplit(".", 1)[0] if "." in name else ""
                    prefix = owner + "." if owner else ""
                    module = (prefix + module).strip(".")
                for alias in node.names:
                    targets.append((module + "." + alias.name).strip("."))
                    if module:
                        targets.append(module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    target = alias.name
                    if target.startswith("unsheltered."):
                        target = target[len("unsheltered."):]
                    elif target.startswith(base + "."):
                        target = target[len(base) + 1:]
                    targets.append(target)
            for target in targets:
                if target in modules:
                    edges.append({"from": name, "to": target, "kind": "from-import"})
    # internal edges
    internal = [e for e in edges if e["from"] in modules and e["to"] in modules]
    adj = defaultdict(list)
    for e in internal:
        adj[e["from"]].append(e["to"])
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in modules}
    cycles = []
    def visit(n, stack):
        color[n] = GRAY; stack.append(n)
        for nxt in adj[n]:
            if color.get(nxt) == GRAY:
                cycles.append(stack[stack.index(nxt):] + [nxt])
            elif color.get(nxt) == WHITE:
                visit(nxt, stack)
        stack.pop(); color[n] = BLACK
    for n in modules:
        if color[n] == WHITE:
            visit(n, [])
    violations = []
    for e in internal:
        a, _ = _layer(e["from"]); b, _ = _layer(e["to"])
        if a != 99 and b != 99 and a < b:
            violations.append(e)
    return {"root": os.path.abspath(root), "module_count": len(modules),
            "edge_count": len(internal), "edges": internal, "cycles": cycles,
            "layer_violations": violations, "modules": sorted(modules)}


def migration_status(conn) -> Dict[str, Any]:
    rows = conn.execute("SELECT version, checksum, applied_at FROM schema_migrations ORDER BY applied_at").fetchall()
    return {"applied_count": len(rows),
            "versions": [r[0] for r in rows],
            "last": rows[-1][0] if rows else None}


def health_report(conn=None, root: str = "src/unsheltered") -> Dict[str, Any]:
    graph = build_import_graph(root)
    report = {"architecture": {"module_count": graph["module_count"],
                               "edge_count": graph["edge_count"],
                               "cycles": graph["cycles"],
                               "layer_violations": graph["layer_violations"]}}
    if conn is not None:
        report["migrations"] = migration_status(conn)
    report["ok"] = not graph["cycles"] and not graph["layer_violations"]
    return report


def human_report(report: Dict[str, Any]) -> str:
    a = report["architecture"]
    lines = ["UNSHELTERED architecture health",
             "modules: %d" % a["module_count"],
             "edges: %d" % a["edge_count"],
             "cycles: %d" % len(a["cycles"]),
             "layer violations: %d" % len(a["layer_violations"])]
    for c in a["cycles"]:
        lines.append("CYCLE: " + " -> ".join(c))
    for v in a["layer_violations"]:
        lines.append("LAYER: %s -> %s" % (v["from"], v["to"]))
    if "migrations" in report:
        lines.append("migrations: %s" % report["migrations"]["applied_count"])
    lines.append("result: %s" % ("PASS" if report.get("ok") else "ATTENTION"))
    return "\n".join(lines) + "\n"
