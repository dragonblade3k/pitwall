"""Fill {{path:symbol}} tokens in README.template.md with live line ranges (path (Lx-Ly))."""
import ast
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def span(path: str, symbol: str) -> str:
    src = open(os.path.join(ROOT, path), encoding="utf-8").read()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
            return f"L{node.lineno}-L{node.end_lineno}"
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == symbol for t in node.targets):
            return f"L{node.lineno}-L{node.end_lineno}"
    raise SystemExit(f"symbol {symbol} not found in {path}")


def main():
    tpl = open(os.path.join(ROOT, "README.template.md"), encoding="utf-8").read()
    out = re.sub(r"\{\{([^:}]+):([A-Za-z_][A-Za-z0-9_]*)\}\}", lambda m: f"`{m.group(1)}` ({span(m.group(1), m.group(2))})", tpl)
    open(os.path.join(ROOT, "README.md"), "w", encoding="utf-8").write(out)
    print("README.md written")


if __name__ == "__main__":
    sys.exit(main())
