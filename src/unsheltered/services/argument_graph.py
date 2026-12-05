"""Read-only Argument graph: nodes, typed edges, cycles, orphans, DOT/Mermaid."""
from __future__ import annotations

from typing import Any, Dict, List

ALLOWED = {"supports", "refutes", "premise", "condition", "inference"}


def build_graph(project: Dict[str, Any]) -> Dict[str, Any]:
    args = project.get("arguments", []) or []
    nodes = {str(a.get("id")): {"id": str(a.get("id")), "claim": a.get("claim"),
                               "relation": a.get("relation"),
                               "uncertainty": a.get("uncertainty"),
                               "finding_ids": a.get("finding_ids", []),
                               "evidence_ids": a.get("evidence_ids", [])}
             for a in args if a.get("id")}
    edges = []
    for a in args:
        parent = a.get("parent_id")
        if parent:
            edges.append({"from": str(parent), "to": str(a.get("id")),
                          "relation": a.get("relation") if a.get("relation") in ALLOWED else "supports"})
    # A parent may not exist; report it as orphan edge rather than altering data.
    orphan_edges = [e for e in edges if e["from"] not in nodes]
    incoming = {n: 0 for n in nodes}
    for e in edges:
        if e["to"] in incoming:
            incoming[e["to"]] += 1
    roots = sorted(n for n, count in incoming.items() if count == 0)
    orphans = sorted(n for n in nodes if incoming.get(n, 0) == 0 and n not in roots)
    # cycle detection on parent->child edges
    adj = {n: [] for n in nodes}
    for e in edges:
        if e["from"] in adj and e["to"] in adj:
            adj[e["from"]].append(e["to"])
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in nodes}
    cycles = []
    def visit(n, stack):
        color[n] = GRAY
        stack.append(n)
        for nxt in adj[n]:
            if color[nxt] == GRAY:
                cycles.append(stack[stack.index(nxt):] + [nxt])
            elif color[nxt] == WHITE:
                visit(nxt, stack)
        stack.pop()
        color[n] = BLACK
    for n in nodes:
        if color[n] == WHITE:
            visit(n, [])
    return {"nodes": list(nodes.values()), "edges": edges, "roots": roots,
            "orphan_nodes": orphans, "orphan_edges": orphan_edges,
            "cycles": cycles, "invalid_relations": [e for e in edges if e["relation"] not in ALLOWED]}


def to_mermaid(graph: Dict[str, Any]) -> str:
    lines = ["flowchart TD"]
    for n in graph["nodes"]:
        label = (n.get("claim") or n["id"]).replace('"', "'")
        lines.append('  %s["%s"]' % (n["id"], label))
    for e in graph["edges"]:
        arrow = "-->" if e["relation"] in ("supports", "premise", "condition", "inference") else "-.->|refutes|"
        if e["relation"] != "refutes":
            lines.append("  %s %s %s" % (e["from"], arrow, e["to"]))
        else:
            lines.append("  %s -.->|refutes| %s" % (e["from"], e["to"]))
    return "\n".join(lines) + "\n"


def to_dot(graph: Dict[str, Any]) -> str:
    lines = ["digraph arguments {", "  rankdir=LR;"]
    for n in graph["nodes"]:
        label = (n.get("claim") or n["id"]).replace('"', '\\"')
        lines.append('  "%s" [label="%s"];' % (n["id"], label))
    for e in graph["edges"]:
        style = "dashed" if e["relation"] == "refutes" else "solid"
        lines.append('  "%s" -> "%s" [label="%s",style=%s];' % (
            e["from"], e["to"], e["relation"], style))
    lines.append("}")
    return "\n".join(lines) + "\n"
