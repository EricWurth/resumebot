"""Finds `.commit()` calls on a session a function was handed as a parameter (services flush; the owner of the work
commits, CLAUDE.md "A transaction is held only for its database work"). Pure: it reads source text only."""

import ast
from collections import Counter


def _assigned_names(node: ast.AST) -> set[str]:
    """Names a function body binds itself (assignment, `with ... as`, `for`): a parameter it rebinds is not 'handed'."""
    found: set[str] = set()
    for child in ast.walk(node):
        targets: list[ast.AST] = []
        if isinstance(child, ast.Assign):
            targets = list(child.targets)
        elif isinstance(child, (ast.AnnAssign, ast.AugAssign, ast.For, ast.AsyncFor)):
            targets = [child.target]
        elif isinstance(child, (ast.With, ast.AsyncWith)):
            targets = [item.optional_vars for item in child.items if item.optional_vars is not None]
        for target in targets:
            found.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
    return found


def _parameters(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    args = func.args
    names = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    names += [a.arg for a in (args.vararg, args.kwarg) if a is not None]
    return {n for n in names if n not in ("self", "cls")}


def find_handed_commits(source: str) -> Counter[str]:
    """Count, by qualified function name, the `.commit()` calls on one of that function's own parameters."""
    found: Counter[str] = Counter()

    def visit(node: ast.AST, scope: list[str], handed: set[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                own = (_parameters(child) | handed) - _assigned_names(child)
                visit(child, [*scope, child.name], own)
            elif isinstance(child, ast.ClassDef):
                visit(child, [*scope, child.name], set())
            else:
                call = child
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "commit"
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id in handed
                ):
                    found[".".join(scope)] += 1
                visit(child, scope, handed)

    visit(ast.parse(source), [], set())
    return found
