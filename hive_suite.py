'''Full-repo regression brick of The Hive Peer Team finish gate (a helper brick, not a canonical Hive tool).

run_suite(workspace, base) runs the effective test commands of a team/* working tree with no result cache: the base
commands (git show <base>:.hive/suite.json, else auto-detected on the base tree) plus the commands auto-detected on
the working tree plus commands the working tree adds to .hive/suite.json. Baselines and quarantine are read from the
base ref only. Pytest commands always write JUnit XML under --rootdir; every static test under tests/ must appear in
it. A failure outside valid base quarantine is re-run once: a pass is FLAKY, a second failure is SUITE_FAILED.
.hive/suite.json v1: {"version": 1, "commands": [{"id", "argv", "junit", "timeout"}], "quarantine": [{"id":
"<pytest nodeid>", "reason", "expires": "YYYY-MM-DD"}]}.
'''
from __future__ import annotations

import configparser
import datetime as dt
import importlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from hive_team_git import git, git_z
from hive_test_ratchet import JS_TEST_SUFFIXES, PY_TEST, python_tests
import hive_suite_parallel

SUITE_RELATIVE = '.hive/suite.json'
SUITE_VERSION = 1
EXECUTABLES = ('{python}', 'python', 'pytest', 'npm', 'npx', 'node')
JS_RUNNERS = ('npm', 'node')
TESTS_PREFIX = 'tests/'
SKIP_DIRS = ('__pycache__', 'node_modules', 'venv', 'dist', 'build')
DEFAULT_TIMEOUT = 900
DETECTED = ({'id': 'pytest', 'argv': ['{python}', '-m', 'pytest', 'tests', '-q']},
            {'id': 'npm-test', 'argv': ['npm', 'test']}, {'id': 'tsc', 'argv': ['npx', 'tsc', '--noEmit']})
DEFAULT_PYTEST_ARGV = list(DETECTED[0]['argv'])
INI_SOURCES = (('pytest.ini', 'pytest'), ('setup.cfg', 'tool:pytest'), ('pyproject.toml', ''))
DROPPED_ENV = ('PYTEST_ADDOPTS', 'PYTEST_PLUGINS')
MISSING_LIST = 20
PYTEST_NO_TESTS, PYTEST_TEST_FAILURES = 5, 1

Reader = Callable[[str], Optional[str]]
Case = Tuple[str, str, str]


class SuiteConfigError(ValueError):
    '''Malformed or unsupported .hive/suite.json.'''


def line(path: str, severity: str, code: str, message: str) -> str:
    return '%s:1:1: [%s] [SUITE:%s] %s' % (path, severity, code, ' '.join(message.split())[:400])


def is_pytest(argv: Sequence[str]) -> bool:
    return argv[:1] == ['pytest'] or list(argv[1:3]) == ['-m', 'pytest']


def command(item: object, label: str) -> dict:
    '''Validates one suite.json command and returns {id, argv, junit, timeout}.'''
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'].strip():
        raise SuiteConfigError('%s command needs a non-empty string id' % label)
    argv = item.get('argv')
    if not isinstance(argv, list) or not argv or not all(isinstance(part, str) and part for part in argv):
        raise SuiteConfigError('%s command %s needs a non-empty argv list of strings' % (label, item['id']))
    if argv[0] not in EXECUTABLES:
        raise SuiteConfigError('%s command %s runs %s outside the executable whitelist %s'
                               % (label, item['id'], argv[0], ', '.join(EXECUTABLES)))
    junit, timeout = item.get('junit', is_pytest(argv)), item.get('timeout', DEFAULT_TIMEOUT)
    if not isinstance(junit, bool) or isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise SuiteConfigError('%s command %s needs a boolean junit and a positive integer timeout'
                               % (label, item['id']))
    return {'id': item['id'], 'argv': list(argv), 'junit': junit, 'timeout': timeout}


def quarantine_entry(item: object, label: str) -> dict:
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or '::' not in item['id']:
        raise SuiteConfigError('%s quarantine entry needs a pytest nodeid id' % label)
    if not isinstance(item.get('reason'), str) or not item['reason'].strip():
        raise SuiteConfigError('%s quarantine entry %s needs a reason' % (label, item['id']))
    try:
        expires = dt.date.fromisoformat(str(item.get('expires')))
    except ValueError as exc:
        raise SuiteConfigError('%s quarantine entry %s needs an ISO expires date' % (label, item['id'])) from exc
    return {'id': item['id'], 'reason': item['reason'], 'expires': expires}


def parse_suite(text: Optional[str], label: str) -> Optional[dict]:
    '''Parses .hive/suite.json v1; None when absent. Raises SuiteConfigError on malformed JSON or schema.'''
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SuiteConfigError('%s %s is not valid JSON: %s' % (label, SUITE_RELATIVE, exc)) from exc
    if not isinstance(data, dict) or data.get('version') != SUITE_VERSION:
        raise SuiteConfigError('%s %s must be an object with version %d' % (label, SUITE_RELATIVE, SUITE_VERSION))
    items, entries = data.get('commands', []), data.get('quarantine', [])
    if not isinstance(items, list) or not isinstance(entries, list):
        raise SuiteConfigError('%s %s commands and quarantine must be lists' % (label, SUITE_RELATIVE))
    commands = [command(item, label) for item in items]
    if len({item['id'] for item in commands}) != len(commands):
        raise SuiteConfigError('%s %s repeats a command id' % (label, SUITE_RELATIVE))
    return {'commands': commands, 'quarantine': [quarantine_entry(item, label) for item in entries]}


def reader(root: Path, base: Optional[str]) -> Reader:
    '''Reads repo-relative text via git show <base>:path, or from the working tree when base is None.'''
    def read(relpath: str) -> Optional[str]:
        if base is not None:
            code, out = git(root, 'show', '%s:%s' % (base, relpath))
            return out if code == 0 else None
        try:
            return (root / relpath).read_text(encoding='utf-8', errors='replace')
        except OSError:
            return None
    return read


def head_files(root: Path) -> List[str]:
    '''Repo-relative files of the working tree, skipping hidden, cache and dependency folders.'''
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(name for name in dirs if not name.startswith('.') and name not in SKIP_DIRS
                         and not name.endswith('.egg'))
        relative = Path(folder).relative_to(root).as_posix()
        found += [name if relative == '.' else relative + '/' + name for name in sorted(names)]
    return found


def py_test_files(files: Sequence[str]) -> List[str]:
    return [name for name in files if name.startswith(TESTS_PREFIX) and PY_TEST.match(name.rsplit('/', 1)[-1])]


def js_test_files(files: Sequence[str]) -> List[str]:
    return [name for name in files if name.startswith(TESTS_PREFIX) and name.lower().endswith(JS_TEST_SUFFIXES)]


def npm_test_script(text: Optional[str]) -> Optional[str]:
    '''Returns the package.json scripts.test value, else None.'''
    try:
        scripts = json.loads(text).get('scripts') if text is not None else None
    except (ValueError, AttributeError):
        return None
    value = scripts.get('test') if isinstance(scripts, dict) else None
    return value if isinstance(value, str) else None


def detect_commands(files: Sequence[str], read: Reader) -> List[dict]:
    '''pytest when tests/ holds a Python test file, npm test for a non-empty scripts.test, tsc for tsconfig.json.'''
    wanted = (bool(py_test_files(files)), 'package.json' in files and bool((npm_test_script(
        read('package.json')) or '').strip()), 'tsconfig.json' in files)
    return [command(dict(item), 'detected') for item, keep in zip(DETECTED, wanted, strict=True) if keep]


def addopts(read: Reader) -> Dict[str, Optional[str]]:
    '''Pytest addopts per config source; an unparsable source reads as <unparsable>.'''
    values: Dict[str, Optional[str]] = {}
    for name, section in INI_SOURCES:
        text, values[name] = read(name), None
        if text is None:
            continue
        try:
            if section:
                parser = configparser.RawConfigParser()
                parser.read_string(text)
                values[name] = parser.get(section, 'addopts', fallback=None)
            else:
                options = tomllib.loads(text).get('tool', {}).get('pytest', {}).get('ini_options', {})
                value = options.get('addopts') if isinstance(options, dict) else None
                values[name] = ' '.join(value) if isinstance(value, list) else value
        except (configparser.Error, tomllib.TOMLDecodeError, AttributeError):
            values[name] = '<unparsable>'
    return values


def tamper_findings(root: str, base: Optional[dict], head: Optional[dict], base_read: Reader,
                    head_read: Reader) -> List[str]:
    '''SUITE_CONFIG_CHANGED for weakened base commands, scripts.test or addopts; QUARANTINE_GROWTH for new or
    extended quarantine entries.'''
    suite_path, found = os.path.join(root, SUITE_RELATIVE), []
    head_commands = {item['id']: item for item in (head or {}).get('commands', [])}
    for item in (base or {}).get('commands', []):
        if head_commands.get(item['id']) != item:
            found.append(line(suite_path, 'FAIL', 'SUITE_CONFIG_CHANGED', 'base command %s removed or altered'
                              % item['id']))
    before = npm_test_script(base_read('package.json'))
    if before is not None and npm_test_script(head_read('package.json')) != before:
        found.append(line(os.path.join(root, 'package.json'), 'FAIL', 'SUITE_CONFIG_CHANGED',
                          'scripts.test changed from base value %r' % before))
    base_opts, head_opts = addopts(base_read), addopts(head_read)
    for name, value in base_opts.items():
        if head_opts[name] != value:
            found.append(line(os.path.join(root, name), 'FAIL', 'SUITE_CONFIG_CHANGED', 'pytest addopts changed '
                              'from %r to %r' % (value, head_opts[name])))
    allowed = {item['id']: item['expires'] for item in (base or {}).get('quarantine', [])}
    for item in (head or {}).get('quarantine', []):
        if item['id'] not in allowed or item['expires'] > allowed[item['id']]:
            found.append(line(suite_path, 'FAIL', 'QUARANTINE_GROWTH', 'quarantine entry %s is new or extended '
                              'beyond base' % item['id']))
    return found


def merge_commands(*groups: Sequence[dict]) -> List[dict]:
    '''Unions command groups in order, dropping repeated ids and repeated argv.'''
    merged, ids, argvs = [], set(), set()
    for item in (entry for group in groups for entry in group):
        if item['id'] not in ids and tuple(item['argv']) not in argvs:
            merged.append(item)
            ids.add(item['id'])
            argvs.add(tuple(item['argv']))
    return merged


def resolve_executable(name: str, root: str) -> Optional[str]:
    arbiter = importlib.import_module('hive_arbiter')
    if name == '{python}':
        return arbiter.resolve_pytest_python(root)
    return arbiter.resolve_python(root) if name == 'python' else arbiter.resolve_tool(name)


def suite_env(root: str) -> Dict[str, str]:
    '''Secret-scrubbed hive_team.peer_env without pytest env injection and without bytecode writes.'''
    env = {key: value for key, value in importlib.import_module('hive_team').peer_env(root, False).items() if key not in DROPPED_ENV}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def parse_junit(path: str) -> Optional[List[Case]]:
    '''Returns (classname, name, passed|failed|skipped) per JUnit testcase, else None when missing or unparsable.'''
    try:
        tree = ElementTree.parse(path)
    except (OSError, ElementTree.ParseError):
        return None
    cases = []
    for case in tree.getroot().iter('testcase'):
        failed = case.find('failure') is not None or case.find('error') is not None
        status = 'failed' if failed else 'skipped' if case.find('skipped') is not None else 'passed'
        cases.append((case.get('classname') or '', case.get('name') or '', status))
    return cases


def execute(item: dict, root: str, env: Dict[str, str]) -> dict:
    '''Runs one command with shell=False and returns {code, cases, tail} or {error}.'''
    executable = resolve_executable(item['argv'][0], root)
    if executable is None:
        return {'error': 'runner binary not found: %s' % item['argv'][0]}
    folder = tempfile.mkdtemp(prefix='hive-suite-')
    xml = os.path.join(folder, 'junit.xml')
    argv = [executable] + item['argv'][1:]
    argv += ['--rootdir=' + root, '-p', 'no:cacheprovider', '--junitxml=' + xml] if item['junit'] else []
    try:
        proc = subprocess.run(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=item['timeout'])
        cases = parse_junit(xml) if item['junit'] else []
        if cases is None:
            return {'error': 'JUnit XML missing or unparsable after exit %d' % proc.returncode}
        tail = ' '.join(((proc.stdout or '') + (proc.stderr or '')).split()[-40:])
        return {'code': proc.returncode, 'tail': tail, 'cases': cases}
    except subprocess.TimeoutExpired:
        return {'error': 'timed out after %ds' % item['timeout']}
    except OSError as exc:
        return {'error': 'launch failed: %s' % exc}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def is_default_pytest(item: dict) -> bool:
    '''True only for the exact auto-detected default pytest command.'''
    return item.get('id') == 'pytest' and item.get('argv') == DEFAULT_PYTEST_ARGV and item.get('junit') is True


def nodeid_key(nodeid: str) -> Tuple[str, str]:
    '''Maps a pytest nodeid to its JUnit (classname, name) pair, preserving :: inside [param].'''
    path, _, rest = nodeid.partition('::')
    head, sep, param = rest.partition('[')
    parts = head.split('::')
    module = (path[:-3] if path.endswith('.py') else path).replace('\\', '/').replace('/', '.')
    return '.'.join([module] + parts[:-1]), parts[-1] + (sep + param if sep else '')


def matches(entry: dict, case: Case) -> bool:
    classname, name = nodeid_key(entry['id'])
    return case[0] == classname and name in (case[1], case[1].split('[', 1)[0])


def judge(item: dict, outcome: dict, quarantine: Sequence[dict]) -> Optional[str]:
    '''Returns None when the command passed (failures inside valid quarantine allowed), else a failure detail.'''
    if 'error' in outcome:
        return outcome['error']
    if not item['junit']:
        return None if outcome['code'] == 0 else 'exit %d: %s' % (outcome['code'], outcome['tail'])
    failed = [case for case in outcome['cases'] if case[2] == 'failed']
    loose = [case for case in failed if not any(matches(entry, case) for entry in quarantine)]
    allowed = outcome['code'] == 0 or (outcome['code'] == PYTEST_TEST_FAILURES and failed and not loose) or (
        outcome['code'] == PYTEST_NO_TESTS and not outcome['cases'])
    if allowed and not loose:
        return None
    names = ['%s::%s' % (case[0], case[1]) for case in loose]
    return ('failing: ' + ', '.join(names[:MISSING_LIST])) if names else 'exit %d: %s' % (
        outcome['code'], outcome['tail'])


def static_tests(files: Sequence[str], read: Reader) -> List[Tuple[str, str]]:
    '''Static (classname, name) pairs of every collected test under tests/; unparsable files are left to pytest.'''
    pairs = []
    for name in py_test_files(files):
        try:
            tests = python_tests(read(name) or '')
        except (SyntaxError, ValueError):
            continue
        module = name[:-3].replace('/', '.')
        for test in tests:
            prefix, _, func = test.rpartition('.')
            pairs.append((module + ('.' + prefix if prefix else ''), func))
    return pairs


def run_commands(root: str, commands: Sequence[dict], quarantine: Sequence[dict], result: dict,
                 parallel_ids: Sequence[str] = (), workers: int = 1, reverse_shards: bool = False) -> List[Case]:
    '''Runs each command, re-running a failure once; appends FLAKY warnings and SUITE_FAILED findings.'''
    env, cases = suite_env(root), []
    for item in commands:
        if workers > 1 and item['id'] in parallel_ids and is_default_pytest(item):
            parallel_cases = hive_suite_parallel.run_parallel_pytest(
                item, root, env, quarantine, result, workers=workers, reverse=reverse_shards,
                execute=execute, judge=judge, line_fn=line, resolve_executable=resolve_executable,
                nodeid_key=nodeid_key)
            if parallel_cases is not None:
                cases += parallel_cases
                continue
        outcome = execute(item, root, env)
        detail = judge(item, outcome, quarantine)
        if detail is not None:
            outcome = execute(item, root, env)
            retry = judge(item, outcome, quarantine)
            code, severity = ('FLAKY', 'WARN') if retry is None else ('SUITE_FAILED', 'FAIL')
            target = result['warnings'] if retry is None else result['findings']
            target.append(line(root, severity, code, 'command %s: %s' % (item['id'], retry or detail)))
        cases += outcome.get('cases') or []
    return cases


def run_suite(workspace: str, base: str, allow_test_deletion: bool = False,
              today: Optional[dt.date] = None) -> dict:
    '''Full-repo regression of the working tree against base; returns {verdict PASS|FAIL|NONE, findings,
    warnings, skipped_count, commands}. No result is ever cached.'''
    root_path = Path(workspace).resolve()
    root, result = str(root_path), {'verdict': 'NONE', 'findings': [], 'warnings': [], 'skipped_count': 0}
    base_read, head_read = reader(root_path, base), reader(root_path, None)
    try:
        base_suite = parse_suite(base_read(SUITE_RELATIVE), 'base')
        head_suite = parse_suite(head_read(SUITE_RELATIVE), 'HEAD')
        workers = hive_suite_parallel.resolve_workers(os.environ)
        reverse_shards = hive_suite_parallel.resolve_shard_order(os.environ)
    except (SuiteConfigError, ValueError) as exc:
        return dict(result, verdict='FAIL', findings=[line(os.path.join(root, SUITE_RELATIVE), 'FAIL',
                                                           'SUITE_CONFIG_INVALID', str(exc))])
    if not allow_test_deletion:
        result['findings'] += tamper_findings(root, base_suite, head_suite, base_read, head_read)
    files = head_files(root_path)
    base_commands = base_suite['commands'] if base_suite else detect_commands(
        git_z(root_path, 'ls-tree', '-r', '--name-only', '-z', base), base_read)
    parallel_ids = tuple(item['id'] for item in base_commands if is_default_pytest(item))
    base_ids = {item['id'] for item in base_commands}
    added = [item for item in (head_suite or {}).get('commands', []) if item['id'] not in base_ids]
    commands = merge_commands(base_commands, detect_commands(files, head_read), added)
    stamp = today or dt.datetime.now(dt.timezone.utc).date()
    quarantine = (base_suite or {}).get('quarantine', [])
    result['findings'] += [line(os.path.join(root, SUITE_RELATIVE), 'FAIL', 'QUARANTINE_EXPIRED', 'quarantine '
                                'entry %s expired on %s' % (entry['id'], entry['expires'].isoformat()))
                           for entry in quarantine if stamp > entry['expires']]
    valid = [entry for entry in quarantine if stamp <= entry['expires']]
    if js_test_files(files) and not any(item['argv'][0] in JS_RUNNERS for item in commands):
        result['warnings'].append(line(root, 'WARN', 'ORPHAN_TEST', 'JS/TS test files without an npm or node '
                                       'test command: ' + ', '.join(js_test_files(files)[:MISSING_LIST])))
    result['commands'] = [item['id'] for item in commands]
    if not commands:
        return dict(result, verdict='FAIL' if result['findings'] else 'NONE')
    cases = run_commands(root, commands, valid, result, parallel_ids=parallel_ids, workers=workers,
                         reverse_shards=reverse_shards)
    executed = {(case[0], case[1].split('[', 1)[0]) for case in cases}
    missing = ['%s::%s' % pair for pair in static_tests(files, head_read) if pair not in executed]
    if missing:
        result['findings'].append(line(root, 'FAIL', 'TEST_NOT_EXECUTED', '%d static tests missing from JUnit XML: %s'
                                       % (len(missing), ', '.join(missing[:MISSING_LIST]))))
    for entry in valid:
        hits = [case for case in cases if matches(entry, case)]
        if hits and all(case[2] == 'passed' for case in hits):
            result['warnings'].append(line(root, 'WARN', 'STALE_QUARANTINE', 'quarantined test %s passes; remove '
                                           'its quarantine entry' % entry['id']))
    result['skipped_count'] = sum(1 for case in cases if case[2] == 'skipped')
    return dict(result, verdict='FAIL' if result['findings'] else 'PASS')
