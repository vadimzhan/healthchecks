"""Recover the structure of the code base: size, complexity, hotspots, dependencies.

    python analyze.py --repo PATH --out DIR [--since 2023-12-17 --until 2026-12-17]

Needs radon and, for the diagram, graphviz. Tests and migrations are left out.
"""

from __future__ import annotations

import argparse
import ast
import collections
import csv
import json
import subprocess
from pathlib import Path

from radon.complexity import cc_visit
from radon.metrics import mi_visit
from radon.raw import analyze as raw_visit


def source_files(repo: Path, roots: list[str]) -> list[Path]:
    result = []
    for root in roots:
        for path in sorted((repo / root).rglob("*.py")):
            parts = path.relative_to(repo).parts
            skip = {"tests", "migrations"} & set(parts)
            if not skip and path.name not in ("test.py", "local_settings.py"):
                result.append(path)
    return result


def module_name(path: Path, repo: Path) -> str:
    name = ".".join(path.relative_to(repo).with_suffix("").parts)
    return name.removesuffix(".__init__")


def is_type_checking(node: ast.AST) -> bool:
    return isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test)


def imports(tree: ast.Module, known: set[str]) -> dict[str, str]:
    """Return {module: "top" | "lazy"}. Type-only imports are skipped."""

    found: dict[str, str] = {}

    def visit(node: ast.AST, kind: str) -> None:
        for child in ast.iter_child_nodes(node):
            names = []
            if isinstance(child, ast.Import):
                names = [a.name for a in child.names]
            elif isinstance(child, ast.ImportFrom) and child.module:
                names = [f"{child.module}.{a.name}" for a in child.names]
                names = [n if n in known else child.module for n in names]
            for name in names:
                if name in known and found.get(name) != "top":
                    found[name] = kind
            if not is_type_checking(child):
                nested = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                visit(child, "lazy" if nested else kind)

    visit(tree, "top")
    return found


def strongly_connected(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan's algorithm. A component with two or more nodes is a cycle."""

    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    result = []

    def visit(v: str) -> None:
        index[v] = low[v] = len(index)
        stack.append(v)
        for w in graph[v]:
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            component = []
            while True:
                w = stack.pop()
                component.append(w)
                if w == v:
                    break
            if len(component) > 1:
                result.append(sorted(component))

    for v in graph:
        if v not in index:
            visit(v)
    return result


def package(module: str) -> str:
    parts = module.split(".")
    return ".".join(parts[:2])


def churn(repo: Path, since: str, until: str) -> collections.Counter[str]:
    cmd = ["git", "log", f"--since={since}", f"--until={until}", "--format="]
    out = subprocess.run(
        [*cmd, "--name-only"], cwd=repo, text=True, capture_output=True, check=True
    )
    return collections.Counter(out.stdout.split())


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--roots", nargs="+", default=["hc"])
    p.add_argument("--since", default="2023-12-17")
    p.add_argument("--until", default="2026-12-17")
    args = p.parse_args()
    repo = args.repo.resolve()
    args.out.mkdir(parents=True, exist_ok=True)

    files = source_files(repo, args.roots)
    known = {module_name(f, repo) for f in files}
    changes = churn(repo, args.since, args.until)
    graph: dict[str, set[str]] = {}
    lazy_edges, rows, complexities = 0, [], []
    for f in files:
        text = f.read_text()
        name, rel = module_name(f, repo), str(f.relative_to(repo))
        deps = imports(ast.parse(text), known)
        graph[name] = set(deps) - {name}
        lazy_edges += sum(kind == "lazy" for kind in deps.values())
        blocks = []
        for block in cc_visit(text):
            # Count functions and methods, but not whole classes
            if block.letter in "FM":
                blocks.append(block.complexity)
        complexities += blocks
        rows.append(
            {
                "file": rel,
                "sloc": raw_visit(text).sloc,
                "commits": changes[rel],
                "complexity": sum(blocks),
                "max_complexity": max(blocks, default=0),
                "maintainability": round(mi_visit(text, True), 1),
                "hotspot_score": changes[rel] * sum(blocks),
            }
        )

    rows.sort(key=lambda r: -r["hotspot_score"])
    with (args.out / "hotspots.csv").open("w") as out:
        writer = csv.DictWriter(out, rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    fan_in: collections.Counter[str] = collections.Counter()
    for deps in graph.values():
        fan_in.update(deps)
    edges = {(package(a), package(b)) for a, deps in graph.items() for b in deps}
    edges = {(a, b) for a, b in edges if a != b}
    summary = {
        "files": len(files),
        "sloc": sum(r["sloc"] for r in rows),
        "functions": len(complexities),
        "average_complexity": round(sum(complexities) / len(complexities), 2),
        "functions_over_10": sum(c > 10 for c in complexities),
        "import_edges": sum(len(d) for d in graph.values()),
        "lazy_import_edges": lazy_edges,
        "cycles": strongly_connected(graph),
        "top_fan_in": fan_in.most_common(8),
        "top_fan_out": sorted(
            ((m, len(d)) for m, d in graph.items()), key=lambda x: -x[1]
        )[:8],
        "package_edges": sorted(edges),
    }
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
