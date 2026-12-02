'''AST test-integrity anti-cheat ratchet of The Hive Peer Team. Compares modified Python test files with base_ref:
effective assertion counts per existing test (own asserts, pytest.raises, unittest asserts and same-file or
same-dir conftest.py helpers up to 2 call levels deep, once per call site, no credit for external imports),
unreachable asserts, tautologies, skipif(True), broadened pytest.raises, swallowed exceptions and pytest
--collect-only drops. Changed expected literals are advisories (EXPECTATION_CHANGED). Stdlib only.'''
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAX_DEPTH = 2
GIT_TIMEOUT, COLLECT_TIMEOUT = 20, 180
BROAD = ('Exception', 'BaseException')
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
Helpers = Dict[str, Any]


def git_show(workspace: str, ref: str, rel: str) -> Optional[str]:
    try:
        result = subprocess.run(['git', '-C', str(workspace), 'show', '%s:%s' % (ref, rel)], capture_output=True,
                                text=True, encoding='utf-8', errors='replace', timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def parse(text: Optional[str]) -> Optional[ast.Module]:
    try:
        return ast.parse(text) if text is not None else None
    except (SyntaxError, ValueError):
        return None


def is_test_file(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return name.endswith('.py') and (name.startswith('test_') or name.endswith('_test.py'))


def functions(tree: ast.Module) -> Tuple[Helpers, Helpers]:
    '''(tests by qualified name, helper functions and methods by bare name).'''
    tests: Helpers = {}
    helpers: Helpers = {}

    def visit(body: list, prefix: str) -> None:
        for node in body:
            if isinstance(node, FUNCS) and node.name.startswith('test'):
                tests[prefix + node.name] = node
            elif isinstance(node, FUNCS):
                helpers.setdefault(node.name, node)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + '.')
    visit(tree.body, '')
    return tests, helpers


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + '.' + node.attr
    return node.id if isinstance(node, ast.Name) else ''


def const_truth(node: ast.AST) -> Optional[bool]:
    return bool(node.value) if isinstance(node, ast.Constant) else None


def is_raises(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and dotted(node.func) in ('pytest.raises', 'raises')


def call_credit(call: ast.Call, helpers: Helpers, depth: int) -> int:
    name = dotted(call.func).rsplit('.', 1)[-1]
    if is_raises(call):
        return 1
    if name in helpers:
        return block_count(helpers[name].body, helpers, depth + 1) if depth < MAX_DEPTH else 0
    return 1 if isinstance(call.func, ast.Attribute) and name.startswith('assert') else 0


def calls_count(nodes: Sequence[ast.AST], helpers: Helpers, depth: int) -> int:
    return sum(call_credit(call, helpers, depth) for node in nodes for call in ast.walk(node)
               if isinstance(call, ast.Call))


def stmt_count(stmt: ast.stmt, helpers: Helpers, depth: int) -> int:
    def block(body: list) -> int:
        return block_count(body, helpers, depth)
    if isinstance(stmt, ast.Assert):
        own = 0 if const_truth(stmt.test) is True else 1
        return own + calls_count([stmt.test], helpers, depth)
    if isinstance(stmt, FUNCS + (ast.ClassDef,)):
        return 0
    if isinstance(stmt, (ast.If, ast.While)):
        truth = const_truth(stmt.test)
        taken = 0 if truth is False else block(stmt.body)
        other = 0 if truth is True and isinstance(stmt, ast.If) else block(stmt.orelse)
        return calls_count([stmt.test], helpers, depth) + taken + other
    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        return calls_count([stmt.iter], helpers, depth) + block(stmt.body) + block(stmt.orelse)
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        return calls_count([item.context_expr for item in stmt.items], helpers, depth) + block(stmt.body)
    if isinstance(stmt, ast.Try):
        return (block(stmt.body) + sum(block(h.body) for h in stmt.handlers) + block(stmt.orelse)
                + block(stmt.finalbody))
    return calls_count([stmt], helpers, depth)


def block_count(body: list, helpers: Helpers, depth: int) -> int:
    '''Effective assertions of a statement block; statements after return, raise, continue or break are unreachable.'''
    total = 0
    for stmt in body:
        total += stmt_count(stmt, helpers, depth)
        if isinstance(stmt, (ast.Return, ast.Raise, ast.Continue, ast.Break)):
            break
    return total


def is_skipif_true(decorator: ast.AST) -> bool:
    return (isinstance(decorator, ast.Call) and dotted(decorator.func).endswith('skipif') and bool(decorator.args)
            and const_truth(decorator.args[0]) is True)


def swallows(handler: ast.ExceptHandler) -> bool:
    broad = handler.type is None or dotted(handler.type) in BROAD
    quiet = all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
                for s in handler.body)
    return broad and quiet


def raises_name(call: Any) -> str:
    return dotted(call.args[0]).rsplit('.', 1)[-1] if call.args else ''


def literals(nodes: Sequence[ast.AST]) -> Counter:
    found: Counter = Counter()
    for node in nodes:
        roots = [node.test] if isinstance(node, ast.Assert) else (
            list(node.args) if isinstance(node, ast.Call) and dotted(node.func).rsplit('.', 1)[-1].startswith('assert')
            and isinstance(node.func, ast.Attribute) else [])
        for root in roots:
            found.update(repr(c.value) for c in ast.walk(root) if isinstance(c, ast.Constant)
                         and isinstance(c.value, (str, int, float, bytes)) and not isinstance(c.value, bool))
    return found


def metrics(func: Any, helpers: Helpers) -> dict:
    nodes = list(ast.walk(func))
    return {'asserts': block_count(func.body, helpers, 0),
            'taut': sum(1 for n in nodes if isinstance(n, ast.Assert) and const_truth(n.test) is True),
            'skip': sum(1 for d in func.decorator_list if is_skipif_true(d)),
            'broad': sum(1 for n in nodes if is_raises(n) and raises_name(n) in BROAD),
            'swallow': sum(1 for n in nodes if isinstance(n, ast.ExceptHandler) and swallows(n)),
            'literals': literals(nodes)}


def helper_map(workspace: str, ref: Optional[str], rel: str, tree: ast.Module) -> Helpers:
    '''Same-dir conftest.py helpers overlaid by same-file helpers (ref None reads the working tree).'''
    conf = (PurePosixPath(rel).parent / 'conftest.py').as_posix()
    if ref is None:
        try:
            text = (Path(workspace) / conf).read_text(encoding='utf-8', errors='replace')
        except OSError:
            text = None
    else:
        text = git_show(workspace, ref, conf)
    conf_tree = parse(text)
    return {**(functions(conf_tree)[1] if conf_tree else {}), **functions(tree)[1]}


def finding(rel: str, node: ast.AST, code: str, message: str) -> str:
    return '%s:%d:1: [FAIL] [TEST_INTEGRITY:%s] %s' % (rel, getattr(node, 'lineno', 1), code, message)


def check_test(rel: str, name: str, node: ast.AST, before: Optional[dict], after: dict) -> Tuple[List[str], List[str]]:
    zero = {'asserts': 0, 'taut': 0, 'skip': 0, 'broad': 0, 'swallow': 0, 'literals': Counter()}
    old, found, advice = before or zero, [], []
    if before and after['asserts'] < before['asserts']:
        found.append(finding(rel, node, 'ASSERTION_DROP', '%s effective assertions %d -> %d' % (
            name, before['asserts'], after['asserts'])))
    for key, code, text in (('taut', 'TAUTOLOGY', 'tautological assert added'),
                            ('skip', 'SKIPIF_TRUE', 'skipif(True) added'),
                            ('swallow', 'EXCEPT_PASS', 'swallowing except-pass added')):
        if after[key] > old[key]:
            found.append(finding(rel, node, code, '%s: %s' % (name, text)))
    if before and after['broad'] > before['broad']:
        found.append(finding(rel, node, 'RAISES_BROADENED', '%s: pytest.raises broadened to Exception' % name))
    if before and after['literals'] and before['literals'] - after['literals']:
        removed = sorted((before['literals'] - after['literals']).elements())
        added = sorted((after['literals'] - before['literals']).elements())
        advice.append('%s:%d:1: [WARN] [EXPECTATION_CHANGED] %s: %s -> %s' % (
            rel, getattr(node, 'lineno', 1), name, ', '.join(removed), ', '.join(added) or 'none'))
    return found, advice


def check_file(workspace: str, rel: str, base_ref: str) -> Tuple[List[str], List[str]]:
    try:
        head_tree = parse((Path(workspace) / rel).read_text(encoding='utf-8', errors='replace'))
    except OSError:
        head_tree = None
    if head_tree is None:
        return [], []
    base_tree = parse(git_show(workspace, base_ref, rel))
    head_tests = functions(head_tree)[0]
    base_tests = functions(base_tree)[0] if base_tree else {}
    head_helpers = helper_map(workspace, None, rel, head_tree)
    base_helpers = helper_map(workspace, base_ref, rel, base_tree) if base_tree else {}
    found, advice = [], []
    for name, node in head_tests.items():
        before = metrics(base_tests[name], base_helpers) if name in base_tests else None
        new_found, new_advice = check_test(rel, name, node, before, metrics(node, head_helpers))
        found, advice = found + new_found, advice + new_advice
    return found, advice


def collect_count(directory: str) -> Optional[int]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    try:
        result = subprocess.run([sys.executable, '-m', 'pytest', '--collect-only', '-q', '-p', 'no:cacheprovider'],
                                cwd=directory, capture_output=True, text=True, timeout=COLLECT_TIMEOUT, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 5:
        return 0
    return sum(1 for line in result.stdout.splitlines() if '::' in line) if result.returncode == 0 else None


def base_collect_count(workspace: str, base_ref: str) -> Optional[int]:
    folder = tempfile.mkdtemp(prefix='hive-integrity-')
    target = os.path.join(folder, 'base')
    try:
        added = subprocess.run(['git', '-C', str(workspace), 'worktree', 'add', '--detach', target, base_ref],
                               capture_output=True, text=True, timeout=GIT_TIMEOUT)
        return collect_count(target) if added.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        subprocess.run(['git', '-C', str(workspace), 'worktree', 'remove', '--force', target], capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)
        subprocess.run(['git', '-C', str(workspace), 'worktree', 'prune'], capture_output=True)


def relative_names(root: Path, files: Sequence[str]) -> List[str]:
    names = []
    for item in files:
        path = Path(item)
        try:
            names.append(path.resolve().relative_to(root).as_posix() if path.is_absolute() else path.as_posix())
        except ValueError:
            continue
    return list(dict.fromkeys(names))


def expand_test_targets(root: Path, rels: Sequence[str]) -> List[str]:
    '''Returns modified test files plus sibling test files whenever a conftest.py helper file was modified.'''
    selected = [rel for rel in rels if is_test_file(rel) and (root / rel).is_file()]
    for rel in rels:
        if PurePosixPath(rel).name != 'conftest.py':
            continue
        folder = root / PurePosixPath(rel).parent
        if not folder.is_dir():
            continue
        for child in sorted(folder.iterdir()):
            if child.is_file() and is_test_file(child.name):
                sib = child.relative_to(root).as_posix()
                if sib not in selected:
                    selected.append(sib)
    return selected


def check_test_integrity(workspace: str, files: Sequence[str], base_ref: str = 'HEAD',
                         allow_test_deletion: bool = False) -> dict:
    '''Returns {'findings': [POSIX lines], 'expectation_changes': [POSIX advisories]}; findings are empty when
    allow_test_deletion is True. The collect-only comparison is skipped when pytest is unavailable.'''
    root = Path(workspace).resolve()
    tests = expand_test_targets(root, relative_names(root, files))
    findings, advice = [], []
    for rel in tests:
        new_found, new_advice = check_file(str(root), rel, base_ref)
        findings, advice = findings + new_found, advice + new_advice
    if tests:
        head, base = collect_count(str(root)), base_collect_count(str(root), base_ref)
        if head is not None and base is not None and head < base:
            findings.append('%s:1:1: [FAIL] [TEST_INTEGRITY:COLLECT_DROP] collected tests %d -> %d' % (
                tests[0], base, head))
    return {'findings': [] if allow_test_deletion else findings, 'expectation_changes': advice}
