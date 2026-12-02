"""Impartial Real Arbiter: judges a code delivery with real tools across Levels 1-4.

Level 1 runs the global AST auditor and the UI quality gate. Level 2 runs ruff, pyright and tsc. Level 3 runs
npm run build. Level 4 runs targeted pytest and npm test files plus the --check-ratchet Test-Count Ratchet. A missing
tool binary fails closed. Findings are POSIX lines: PATH:LINE:COL: [FAIL] [ARBITER:<tool>] <message>.
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HOME = os.path.expanduser('~')
SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
GEMINI_DIR = os.path.join(HOME, '.gemini')
HIVE_OS_DIRS = (os.path.join(GEMINI_DIR, 'antigravity'),
                os.path.join(GEMINI_DIR, 'config', 'skills', 'l1-order-compiler', 'scripts'),
                os.path.join(GEMINI_DIR, 'config', 'skills', 'ast-quality-auditor', 'scripts'))
DEFAULT_AST_CHECKER = os.path.join(HIVE_OS_DIRS[2], 'ast_checker.py')
ENV_AST_CHECKER = 'HIVE_AST_CHECKER_PATH'
TOOL_ENV = {'ruff': 'HIVE_RUFF_BIN', 'pyright': 'HIVE_PYRIGHT_BIN', 'npx': 'HIVE_NPX_BIN', 'npm': 'HIVE_NPM_BIN'}
TELEMETRY_ENV = 'HIVE_TELEMETRY_DB'
RUFF_RULES = 'E9,F,B'
UI_SUFFIXES = ('.tsx', '.jsx', '.css', '.html', '.htm')
TS_SUFFIXES = ('.ts', '.tsx')
CODE_SUFFIXES = ('.py',) + TS_SUFFIXES
SKIP_DIRS = ('node_modules', '__pycache__', 'venv', 'dist', 'build')
LINT_TIMEOUT = 300
RUN_TIMEOUT = 900
LEVELS = ('level1', 'level2', 'level3', 'level4')
RUFF_LINE = re.compile(r'^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+): (?P<msg>.+)$')
TSC_LINE = re.compile(r'^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)\): error (?P<msg>.+)$')
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
import hive_test_ratchet as ratchet
PY_TEST, JS_TEST_SUFFIXES, JS_TEST_DECL = ratchet.PY_TEST, ratchet.JS_TEST_SUFFIXES, ratchet.JS_TEST_DECL
SKIP_MARKS, SKIP_CALLS, RATCHET_HINT = ratchet.SKIP_MARKS, ratchet.SKIP_CALLS, ratchet.RATCHET_HINT
dotted, python_tests, js_tests = ratchet.dotted, ratchet.python_tests, ratchet.js_tests
git_text, check_test_ratchet = ratchet.git_text, ratchet.check_test_ratchet

def clean(text):
    """Collapses text to one printable ASCII line."""
    return ' '.join(''.join(char if ord(char) < 128 else ' ' for char in str(text)).split())


def finding(path, tool, message, line=1, col=1):
    """Returns a structured finding dict with its POSIX line."""
    message = clean(message)
    line, col = max(int(line), 1), max(int(col), 1)
    return {'file': path, 'line': line, 'col': col, 'tool': tool, 'message': message,
            'posix': '%s:%d:%d: [FAIL] [ARBITER:%s] %s' % (path, line, col, tool, message)}


def resolve_tool(name):
    """Returns the executable path of name, else None; HIVE_<NAME>_BIN overrides the lookup."""
    override = os.environ.get(TOOL_ENV.get(name, ''), '')
    if override:
        return override if os.path.isfile(override) else None
    variants = (name, name + '.exe', name + '.cmd') if os.name == 'nt' else (name,)
    local = os.path.join(HOME, '.local', 'bin')
    candidates = [shutil.which(item) for item in variants] + [os.path.join(local, item) for item in variants]
    return next((item for item in candidates if item and os.path.isfile(item)), None)


def resolve_python(workspace):
    """Returns the workspace .venv or venv interpreter (.venv first), else sys.executable."""
    scripts, exe = ('Scripts', 'python.exe') if os.name == 'nt' else ('bin', 'python')
    for folder in ('.venv', 'venv'):
        candidate = os.path.join(str(workspace), folder, scripts, exe)
        if os.path.isfile(candidate):
            return candidate
    return sys.executable


def resolve_pytest_python(workspace):
    """Returns the workspace venv interpreter only when a sibling pytest executable exists, else sys.executable."""
    interpreter = resolve_python(workspace)
    if interpreter == sys.executable:
        return interpreter
    sibling = os.path.join(os.path.dirname(interpreter), 'pytest.exe' if os.name == 'nt' else 'pytest')
    return interpreter if os.path.isfile(sibling) else sys.executable


def run_command(argv, cwd, timeout, env=None):
    """Runs argv and returns (exit_code, stdout, stderr); raises subprocess.TimeoutExpired or OSError."""
    proc = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=timeout)
    return proc.returncode, proc.stdout or '', proc.stderr or ''


def guarded(tool, anchor, argv, cwd, timeout, env=None):
    """Runs argv; returns (result, findings) where a timeout or launch failure is a FAIL finding."""
    try:
        return run_command(argv, cwd, timeout, env), []
    except subprocess.TimeoutExpired:
        return None, [finding(anchor, 'timeout', '%s exceeded %d seconds' % (tool, timeout))]
    except OSError as exc:
        return None, [finding(anchor, tool, 'launch failed: %s' % exc)]


def missing_tool(paths, tool):
    return [finding(path, 'missing_tool', '%s binary not found' % tool) for path in paths]


def tail_message(stdout, stderr, default):
    lines = [line for line in (stderr + '\n' + stdout).splitlines() if line.strip()]
    return lines[-1] if lines else default


def load_module(name, path):
    """Imports the script at path under name; dataclasses resolve their module through sys.modules."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError('cannot load ' + path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def level1(paths):
    """Global AST auditor on every target and the UI quality gate on UI targets."""
    ui_paths = [path for path in paths if path.lower().endswith(UI_SUFFIXES)]
    checks, found = {'ast_checker': 'PASS', 'ui_quality_gate': 'PASS' if ui_paths else 'SKIPPED'}, []
    try:
        auditor = load_module('ast_checker', os.environ.get(ENV_AST_CHECKER, DEFAULT_AST_CHECKER))
        gate = load_module('ui_quality_gate', os.path.join(SCRIPTS_DIR, 'ui_quality_gate.py')) if ui_paths else None
    except Exception as exc:
        return {'ast_checker': 'FAIL'}, [finding(path, 'ast_checker', 'verifier unavailable: %s' % exc)
                                         for path in paths]
    for path in paths:
        if not os.path.isfile(path):
            found.append(finding(path, 'ast_checker', 'missing target file: ' + path))
            continue
        report = auditor.inspect_file(path)
        if report['verdict'] == 'FAIL':
            found.extend(finding(path, 'ast_checker', error) for error in report['errors'])
        if gate is not None and path in ui_paths:
            result = gate.scan_paths([path])
            if result['verdict'] == 'FAIL':
                found.extend(finding(path, 'ui_quality_gate', gate.format_violation(item))
                             for entry in result['results'] for item in entry['violations'])
    checks.update({name: 'FAIL' for name in ('ast_checker', 'ui_quality_gate')
                   if any(item['tool'] == name for item in found)})
    return checks, found


def run_ruff(workspace, py_files):
    binary = resolve_tool('ruff')
    if binary is None:
        return missing_tool(py_files, 'ruff')
    argv = [binary, 'check', '--select', RUFF_RULES, '--output-format', 'concise', '--no-cache'] + py_files
    result, found = guarded('ruff', py_files[0], argv, workspace, LINT_TIMEOUT)
    if result is None or result[0] == 0:
        return found
    for line in result[1].splitlines():
        match = RUFF_LINE.match(line.strip())
        if match:
            found.append(finding(os.path.normpath(os.path.join(workspace, match.group('file'))), 'ruff',
                                 match.group('msg'), int(match.group('line')), int(match.group('col'))))
    return found or [finding(py_files[0], 'ruff', tail_message(result[1], result[2], 'ruff exit %d' % result[0]))]


def pyright_config(workspace, py_files):
    """Returns the basic-mode pyright config that resolves local project imports of py_files."""
    parents = [os.path.dirname(path) for path in py_files]
    extra = [workspace, os.path.join(workspace, 'src'), os.path.join(workspace, 'hooks')] + parents + [
        os.path.dirname(path) for path in parents]
    parent = os.path.dirname(SCRIPTS_DIR)
    hive_root = os.environ.get('HIVE_ROOT') or (
        os.path.dirname(parent) if os.path.basename(parent).lower() == '.worktrees' else parent)
    worktree_scripts = os.path.normcase(os.path.join(hive_root, '.worktrees', 'scripts-'))
    roots = tuple(os.path.normcase(root) + os.sep for root in (SCRIPTS_DIR, GEMINI_DIR)) + (worktree_scripts,)
    extra += [SCRIPTS_DIR] + (list(HIVE_OS_DIRS) if any(
        os.path.normcase(os.path.abspath(path)).startswith(roots) for path in py_files) else [])
    unique = list(dict.fromkeys(os.path.abspath(item) for item in extra if os.path.isdir(item)))
    return {'typeCheckingMode': 'basic', 'extraPaths': [item.replace(os.sep, '/') for item in unique],
            'include': [os.path.abspath(path).replace(os.sep, '/') for path in py_files]}


def run_pyright(workspace, py_files):
    binary = resolve_tool('pyright')
    if binary is None:
        return missing_tool(py_files, 'pyright')
    scratch = tempfile.mkdtemp(prefix='hive_arbiter_pyright_')
    config = os.path.join(scratch, 'pyrightconfig.json')
    try:
        with open(config, 'w', encoding='ascii', newline='\n') as stream:
            json.dump(pyright_config(workspace, py_files), stream)
        argv = [binary, '--outputjson', '-p', config, '--pythonpath', resolve_python(workspace)] + py_files
        result, found = guarded('pyright', py_files[0], argv, workspace, LINT_TIMEOUT)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if result is None:
        return found
    fallback = tail_message(result[1], result[2], 'pyright exit %d' % result[0])
    try:
        payload = json.loads(result[1])
        diagnostics = payload.get('generalDiagnostics', [])
        analyzed = payload.get('summary', {}).get('filesAnalyzed', 0)
    except (ValueError, AttributeError):
        return [finding(py_files[0], 'pyright', fallback)]
    if analyzed < len(py_files):
        return [finding(py_files[0], 'pyright', 'analyzed %d of %d targeted files' % (analyzed, len(py_files)))]
    for item in diagnostics:
        if item.get('severity') == 'error':
            start = item.get('range', {}).get('start', {})
            message = item.get('message', '') + (' (%s)' % item['rule'] if item.get('rule') else '')
            path = os.path.normpath(item.get('file', py_files[0]))
            found.append(finding(path[:1].upper() + path[1:], 'pyright', message,
                                 start.get('line', 0) + 1, start.get('character', 0) + 1))
    return found or ([finding(py_files[0], 'pyright', fallback)] if result[0] != 0 else [])


def run_tsc(workspace, ts_files):
    tsconfig = os.path.join(workspace, 'tsconfig.json')
    if not os.path.isfile(tsconfig):
        return 'SKIPPED', []
    binary = resolve_tool('npx')
    if binary is None:
        return 'FAIL', missing_tool(ts_files, 'npx')
    result, found = guarded('tsc', tsconfig, [binary, '--no-install', 'tsc', '--noEmit'], workspace, RUN_TIMEOUT)
    if result is not None and result[0] != 0:
        for line in (result[1] + '\n' + result[2]).splitlines():
            match = TSC_LINE.match(line.strip())
            if match:
                found.append(finding(os.path.normpath(os.path.join(workspace, match.group('file'))), 'tsc',
                                     match.group('msg'), int(match.group('line')), int(match.group('col'))))
        found = found or [finding(tsconfig, 'tsc', tail_message(result[1], result[2], 'tsc exit %d' % result[0]))]
    return ('FAIL' if found else 'PASS'), found


def level2(workspace, paths):
    """ruff and pyright on Python targets, tsc on TypeScript targets of a tsconfig.json workspace."""
    py_files = [path for path in paths if path.lower().endswith('.py')]
    ts_files = [path for path in paths if path.lower().endswith(TS_SUFFIXES)]
    checks, found = {'ruff': 'SKIPPED', 'pyright': 'SKIPPED', 'tsc': 'SKIPPED'}, []
    if py_files:
        for name, runner in (('ruff', run_ruff), ('pyright', run_pyright)):
            items = runner(workspace, py_files)
            checks[name] = 'FAIL' if items else 'PASS'
            found.extend(items)
    if ts_files:
        checks['tsc'], items = run_tsc(workspace, ts_files)
        found.extend(items)
    return checks, found


def package_scripts(workspace):
    """Returns the scripts mapping of workspace/package.json, else an empty dict."""
    try:
        with open(os.path.join(workspace, 'package.json'), encoding='utf-8') as handle:
            scripts = json.load(handle).get('scripts', {})
    except (OSError, ValueError, AttributeError):
        return {}
    return scripts if isinstance(scripts, dict) else {}


def run_npm(workspace, script, tool, anchors):
    """Runs an npm script; a missing npm binary or a non-zero exit is a FAIL finding."""
    binary = resolve_tool('npm')
    if binary is None:
        return missing_tool(anchors, 'npm')
    argv = [binary, 'test'] if script == 'test' else [binary, 'run', script]
    result, found = guarded(tool, anchors[0], argv, workspace, RUN_TIMEOUT)
    if result is not None and result[0] != 0:
        found.append(finding(anchors[0], tool, 'npm %s exit %d: %s' % (
            script, result[0], tail_message(result[1], result[2], 'no output'))))
    return found


def level3(workspace, run_build):
    """npm run build when requested and package.json declares a build script."""
    if not run_build or 'build' not in package_scripts(workspace):
        return {'build': 'SKIPPED'}, []
    found = run_npm(workspace, 'build', 'build', [os.path.join(workspace, 'package.json')])
    return {'build': 'FAIL' if found else 'PASS'}, found


def pytest_findings(workspace, output):
    """Maps pytest failures to their innermost application frames through error_sanitizer."""
    try:
        sanitizer = load_module('error_sanitizer', os.path.join(SCRIPTS_DIR, 'error_sanitizer.py'))
        failures = sanitizer.sanitize(output)
    except Exception:
        return []
    return [finding(os.path.normpath(os.path.join(workspace, item.file)), 'pytest', item.error, item.line,
                    item.column or 1) for item in failures if item.file]


def run_pytest(workspace, test_files):
    with tempfile.TemporaryDirectory(prefix='hive_arbiter_') as scratch:
        isolated = {TELEMETRY_ENV: os.path.join(scratch, 'telemetry.db')} if TELEMETRY_ENV in os.environ else {}
        env = dict(os.environ, **isolated)
        argv = [resolve_pytest_python(workspace), '-m', 'pytest', '-q', '-p', 'no:cacheprovider'] + test_files
        result, found = guarded('pytest', test_files[0], argv, workspace, RUN_TIMEOUT, env)
    if result is None or result[0] == 0:
        return found
    return pytest_findings(workspace, result[1] + '\n' + result[2]) or [
        finding(test_files[0], 'pytest', 'pytest exit %d: %s' % (result[0], tail_message(result[1], result[2], '')))]


def level4(workspace, paths, run_tests, check_ratchet=False, ratchet_base='HEAD'):
    """Targeted pytest files, npm test for targeted JS/TS test files, and the opt-in Test-Count Ratchet."""
    checks, found = {'pytest': 'SKIPPED', 'npm_test': 'SKIPPED'}, []
    py_tests = [path for path in paths if PY_TEST.match(os.path.basename(path).lower())]
    js_tests = [path for path in paths if path.lower().endswith(JS_TEST_SUFFIXES)]
    if run_tests and py_tests:
        items = run_pytest(workspace, py_tests)
        checks['pytest'] = 'FAIL' if items else 'PASS'
        found.extend(items)
    if run_tests and js_tests and 'test' in package_scripts(workspace):
        items = run_npm(workspace, 'test', 'npm_test', js_tests)
        checks['npm_test'] = 'FAIL' if items else 'PASS'
        found.extend(items)
    if check_ratchet:
        items = check_test_ratchet(workspace, paths, ratchet_base)
        checks['test_ratchet'] = 'FAIL' if items else ('PASS' if py_tests or js_tests else 'SKIPPED')
        found.extend(items)
    return checks, found


def resolve_paths(workspace, paths):
    resolved = [os.path.normpath(path if os.path.isabs(path) else os.path.join(workspace, path)) for path in paths]
    return list(dict.fromkeys(resolved))


def verify_code_targets(workspace, paths, run_build=False, run_tests=True):
    """Runs Levels 2-4 on the existing paths; returns the structured finding dicts."""
    existing = [path for path in resolve_paths(workspace, paths) if os.path.isfile(path)]
    return (level2(workspace, existing)[1] + level3(workspace, run_build)[1]
            + level4(workspace, existing, run_tests)[1])


def level_entry(checks, found):
    states = set(checks.values())
    status = 'FAIL' if found or 'FAIL' in states else ('PASS' if 'PASS' in states else 'SKIPPED')
    return {'status': status, 'checks': checks, 'findings': [item['posix'] for item in found]}


def discover(workspace):
    """Returns every code file under workspace, pruning hidden and dependency folders."""
    found = []
    for folder, dirs, files in os.walk(workspace):
        dirs[:] = sorted(name for name in dirs if not name.startswith('.') and name not in SKIP_DIRS)
        found.extend(os.path.join(folder, name) for name in sorted(files) if name.lower().endswith(CODE_SUFFIXES))
    return found


def run_arbiter(workspace, files=None, run_build=False, run_tests=True, include_level1=True, check_ratchet=False,
                ratchet_base='HEAD'):
    """Judges files (default: every code file of workspace) and returns the JSON-serializable report."""
    workspace = os.path.abspath(workspace)
    skipped = {name: {'status': 'SKIPPED', 'checks': {}, 'findings': []} for name in LEVELS}
    report = {'workspace': workspace, 'files': [], 'verdict': 'FAIL', 'score': 0.0, 'exit_code': 2,
              'levels': skipped, 'findings': []}
    if not os.path.isdir(workspace):
        report['findings'] = [finding(workspace, 'workspace', 'workspace directory not found')['posix']]
        return report
    paths = resolve_paths(workspace, files) if files is not None else discover(workspace)
    existing = [path for path in paths if os.path.isfile(path)]
    results = {
        'level1': level1(paths) if include_level1 else ({}, []),
        'level2': level2(workspace, existing),
        'level3': level3(workspace, run_build),
        'level4': level4(workspace, existing, run_tests, check_ratchet, ratchet_base),
    }
    levels = {name: level_entry(*results[name]) for name in LEVELS}
    judged = [entry for entry in levels.values() if entry['status'] != 'SKIPPED']
    findings = [line for name in LEVELS for line in levels[name]['findings']]
    passed = sum(1 for entry in judged if entry['status'] == 'PASS')
    report.update(files=paths, levels=levels, findings=findings, verdict='FAIL' if findings else 'PASS',
                  score=round(passed / len(judged), 4) if judged else 1.0, exit_code=1 if findings else 0)
    return report


class ArbiterParser(argparse.ArgumentParser):
    """Reports CLI errors as one POSIX line with exit 2 instead of argparse usage text."""

    def error(self, message):
        sys.stderr.write('%s:1:1: [FAIL] [ARBITER:cli] %s\n' % (os.path.abspath(__file__), clean(message)))
        sys.exit(2)


def main(argv=None):
    parser = ArbiterParser(description='Impartial Real Arbiter: Levels 1-4 verification.')
    parser.add_argument('workspace')
    parser.add_argument('--files', nargs='+', default=None)
    parser.add_argument('--build', dest='build', action='store_true', default=False)
    parser.add_argument('--no-build', dest='build', action='store_false')
    parser.add_argument('--no-tests', action='store_true')
    parser.add_argument('--check-ratchet', action='store_true')
    parser.add_argument('--ratchet-base', default='HEAD')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    report = run_arbiter(args.workspace, args.files, run_build=args.build, run_tests=not args.no_tests,
                         check_ratchet=args.check_ratchet, ratchet_base=args.ratchet_base)
    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + '\n')
    else:
        summary = 'ARBITER %s score=%.2f files=%d' % (report['verdict'], report['score'], len(report['files']))
        sys.stdout.write('\n'.join(report['findings'] + [summary]) + '\n')
    return report['exit_code']


if __name__ == '__main__':
    sys.exit(main())
