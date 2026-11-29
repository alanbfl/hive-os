"""Test-Count Ratchet brick of the Hive Arbiter: finds existing tests that a delivery removes or newly skips.

hive_arbiter.py re-exports every public name of this module. The arbiter helpers (finding, run_command,
resolve_paths, LINT_TIMEOUT) are resolved at call time from hive_arbiter, so this brick has no top-level import
cycle and a patched hive_arbiter.run_command still drives git_text. The ratchet compares collections.Counter totals
across every changed test file, so a test moved between files keeps its count and a deleted copy is caught.
"""
import ast
import importlib
import os
import re
import subprocess
from collections import Counter

JS_TEST_SUFFIXES = ('.test.mjs', '.test.js', '.test.ts', '.spec.ts', '.spec.js')
PY_TEST = re.compile(r'^(?:test_.*|.*_test)\.py$')
JS_TEST_DECL = re.compile(r'\b(x?)(?:it|test)(\.\w+)?\s*\(\s*([\'"`])((?:(?!\3).)*)\3')
SKIP_MARKS = ('skip', 'skipif', 'skipunless', 'xfail', 'expectedfailure')
SKIP_CALLS = ('pytest.skip', 'pytest.xfail', 'skip', 'unittest.SkipTest', 'SkipTest', 'self.skipTest')
RATCHET_HINT = ' (use --allow-test-deletion after Alan approval if intentional)'


def arbiter():
    """Returns the hive_arbiter module, imported on first use to avoid a top-level import cycle."""
    return importlib.import_module('hive_arbiter')


def dotted(node):
    """Returns the dotted name of a Name/Attribute chain, unwrapping a call, else an empty string."""
    node = node.func if isinstance(node, ast.Call) else node
    if isinstance(node, ast.Attribute):
        return (dotted(node.value) + '.' + node.attr).lstrip('.')
    return node.id if isinstance(node, ast.Name) else ''


def disables_collection(body):
    """True when a module or class body assigns __test__ = False."""
    for item in body:
        if isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant) and item.value.value is False:
            if any(isinstance(target, ast.Name) and target.id == '__test__' for target in item.targets):
                return True
    return False


def collected_class(node):
    """True for a pytest-collected class: named Test* or subclassing TestCase, without __test__ = False."""
    bases = {dotted(base).rsplit('.', 1)[-1] for base in node.bases}
    return (node.name.startswith('Test') or 'TestCase' in bases) and not disables_collection(node.body)


def python_tests(text):
    """Maps collected test* functions and Class.test* methods to (skipped, line); a duplicate stays active if one
    is. Classes not named Test* (unless TestCase subclasses) and modules or classes with __test__ = False are skipped."""
    tests, module = {}, ast.parse(text).body
    if disables_collection(module):
        return tests
    for node in module:
        if isinstance(node, ast.ClassDef) and not collected_class(node):
            continue
        group = [(node.name + '.', item, node.decorator_list) for item in node.body] if isinstance(
            node, ast.ClassDef) else [('', node, [])]
        for prefix, func, inherited in group:
            if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and func.name.startswith('test'):
                marks = {dotted(item).rsplit('.', 1)[-1].lower() for item in list(inherited) + func.decorator_list}
                calls = {dotted(item.func) for item in ast.walk(func) if isinstance(item, ast.Call)}
                skipped = bool(marks.intersection(SKIP_MARKS) or calls.intersection(SKIP_CALLS))
                tests[prefix + func.name] = (skipped and tests.get(prefix + func.name, (True,))[0], func.lineno)
    return tests


def js_test_list(text):
    """Lists every named test()/it() declaration as (name, skipped, line); duplicate titles count individually."""
    return [(match.group(4), bool(match.group(1)) or match.group(2) in ('.skip', '.todo'),
             text.count('\n', 0, match.start()) + 1) for match in JS_TEST_DECL.finditer(text)]


def js_tests(text):
    """Maps named test()/it() declarations to (skipped, line); xit, .skip and .todo count as skipped."""
    tests = {}
    for name, skipped, line in js_test_list(text):
        tests[name] = (skipped and tests.get(name, (True,))[0], line)
    return tests


def occurrences(path, text):
    """Returns the (name, skipped, line) occurrences of one test source; raises SyntaxError or ValueError."""
    if path.lower().endswith('.py'):
        return [(name, skipped, line) for name, (skipped, line) in python_tests(text).items()]
    return js_test_list(text)


def git_text(cwd, *args):
    """Returns the stdout of git -C cwd args, else None on a non-zero exit, timeout or launch failure."""
    host = arbiter()
    try:
        code, stdout, _ = host.run_command(['git', '-C', cwd] + list(args), cwd, host.LINT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return stdout if code == 0 else None


def is_test_file(relpath):
    """True for PY_TEST basenames and JS_TEST_SUFFIXES paths."""
    name = relpath.replace('\\', '/').rsplit('/', 1)[-1].lower()
    return bool(PY_TEST.match(name)) or name.endswith(JS_TEST_SUFFIXES)


def union_test_files(workspace, toplevel, paths, base_ref):
    """Repo-relative test files named by paths, plus every test file the working tree adds, modifies, deletes or
    renames relative to base_ref (git diff --no-renames reports a rename as delete plus add) and untracked ones."""
    names = []
    for path in arbiter().resolve_paths(workspace, paths):
        relpath = os.path.relpath(path, toplevel) if os.path.splitdrive(path)[0].lower() == os.path.splitdrive(
            toplevel)[0].lower() else '..'
        if not relpath.startswith('..'):
            names.append(relpath.replace('\\', '/'))
    for args in (('diff', '--name-only', '--no-renames', '-z', base_ref),
                 ('ls-files', '-z', '--others', '--exclude-standard')):
        names += (git_text(toplevel, *args) or '').split('\0')
    return [name for name in dict.fromkeys(names) if name and is_test_file(name)]


def tally(toplevel, names, base_ref):
    """Returns {kind: (base occurrences, current occurrences)} for kinds py and js; each occurrence is
    (path, name, skipped, line). A file whose base or current source does not parse is left out of both sides."""
    sides = {'py': ([], []), 'js': ([], [])}
    for name in names:
        path = os.path.join(toplevel, name)
        baseline = git_text(toplevel, 'show', base_ref + ':' + name)
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                source = handle.read()
        except OSError:
            source = ''
        try:
            current = occurrences(path, source)
            before = occurrences(path, baseline) if baseline is not None else []
        except (SyntaxError, ValueError):
            continue
        kind = 'py' if name.lower().endswith('.py') else 'js'
        sides[kind][0].extend((path,) + item for item in before)
        sides[kind][1].extend((path,) + item for item in current)
    return sides


def ratchet_findings(before, current):
    """Counter ratchet of one kind: a total drop names each removed test; an active (non-skipped) drop without a
    total drop names each newly skipped test."""
    host = arbiter()
    total_before, total_now = Counter(item[1] for item in before), Counter(item[1] for item in current)
    if sum(total_now.values()) < sum(total_before.values()):
        where = {item[1]: item[0] for item in reversed(before)}
        return [host.finding(where[name], 'test_ratchet', 'existing test removed: %s%s' % (name, RATCHET_HINT))
                for name in sorted(total_before - total_now)]
    active_before = Counter(item[1] for item in before if not item[2])
    active_now = Counter(item[1] for item in current if not item[2])
    if sum(active_now.values()) >= sum(active_before.values()):
        return []
    where = {item[1]: (item[0], item[3]) for item in reversed(current) if item[2]}
    fallback = (before[0][0], 1)
    return [host.finding(where.get(name, fallback)[0], 'test_ratchet', 'existing test disabled or skipped: ' + name,
                         where.get(name, fallback)[1]) for name in sorted(active_before - active_now)]


def check_test_ratchet(workspace, paths, base_ref='HEAD'):
    """Cross-file Test-Count Ratchet: compares Counter totals and active counts of Python and, separately, JS/TS
    tests across the union of test files named by paths and changed against base_ref. A test moved between files
    passes; a deleted file or one deleted duplicate copy is caught. A non-git workspace yields no finding."""
    workspace = os.path.abspath(workspace)
    toplevel = (git_text(workspace, 'rev-parse', '--show-toplevel') or '').strip()
    if not toplevel:
        return []
    toplevel = os.path.abspath(toplevel)
    sides = tally(toplevel, union_test_files(workspace, toplevel, paths, base_ref), base_ref)
    return ratchet_findings(*sides['py']) + ratchet_findings(*sides['js'])
