'''Impartial Real Arbiter: real ruff, pyright and pytest judge clean, broken and failing deliveries.

SC-01 a clean module and a passing targeted test pass Levels 1-4 and l1_post_verify, SC-02 Markdown and text
targets skip Levels 2-4 without running any tool, SC-03 a real ruff F821, a real pyright type mismatch and a
failing targeted test each fail with POSIX diagnostics, and SC-04 missing tool binaries, timeouts, invalid
workspaces and an unloadable or crashing arbiter fail closed without a traceback.
'''
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import hive_arbiter as ha
import hive_sterilization as hs
import hive_team_worktree as htw
import l1_post_verify as pv
import pytest

ARBITER = Path(ha.__file__).resolve()
POSIX_LINE = re.compile(r'^.+:\d+:\d+: \[FAIL\] \[ARBITER:\w+\] .+$')
CLEAN = 'def add(left: int, right: int) -> int:\n    return left + right\n'
PASSING = 'from calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n'
FAILING = 'from calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 6\n'
UNDEFINED = 'def total() -> int:\n    return missing_value + 1\n'
MISMATCH = 'def label(count: int) -> str:\n    return count\n'
PASS_AUDIT = SimpleNamespace(inspect_file=lambda path: {'verdict': 'PASS', 'errors': []})


def workspace(root, files):
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='ascii', newline='\n')
    return root


def orders(*paths):
    return '<task>\nEXECUTE: arbiter fixture.\nTARGETS:\n' + ''.join('- %s\n' % path for path in paths) + '</task>\n'


def cli(*args):
    return subprocess.run([sys.executable, str(ARBITER)] + list(args), capture_output=True, text=True, timeout=600)


def folded(text):
    return os.path.normcase(str(text))


@pytest.fixture(autouse=True)
def isolated_temp_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    '''Route tempfile.mkdtemp and subprocess TMP/TEMP inside tmp_path so parallel Arbiter runs never collide.'''
    folder = tmp_path / 'arbiter_tmp'
    folder.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(folder))
    for key in ('TMP', 'TEMP', 'TMPDIR'):
        monkeypatch.setenv(key, str(folder))
    return folder


def pyright_leftovers():
    return sorted(Path(tempfile.gettempdir()).glob('hive_arbiter_pyright_*'))


def test_sc01_clean_module_and_passing_test_pass_levels_1_to_4(tmp_path):
    '''SC-01: real AST auditor, ruff, pyright and pytest pass a clean delivery with score 1.0 and no findings.'''
    root = workspace(tmp_path, {'calc.py': CLEAN, 'test_calc.py': PASSING})
    report = ha.run_arbiter(str(root), ['calc.py', 'test_calc.py'])
    assert (report['verdict'], report['exit_code'], report['score'], report['findings']) == ('PASS', 0, 1.0, [])
    assert [report['levels'][name]['status'] for name in ha.LEVELS] == ['PASS', 'PASS', 'SKIPPED', 'PASS']
    assert report['levels']['level2']['checks'] == {'ruff': 'PASS', 'pyright': 'PASS', 'tsc': 'SKIPPED'}
    assert report['levels']['level4']['checks'] == {'pytest': 'PASS', 'npm_test': 'SKIPPED'}
    assert report['files'] == [str(root / 'calc.py'), str(root / 'test_calc.py')]
    assert pyright_leftovers() == []
    result = cli(str(root), '--files', 'calc.py', 'test_calc.py', '--json')
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['verdict'] == 'PASS'
    assert ha.verify_code_targets(str(root), ['calc.py', 'test_calc.py']) == []
    assert pv.verify_targets(str(root), orders(root / 'calc.py', root / 'test_calc.py')) == []


def test_sc01_sterilization_approves_canonical_arbiter():
    '''SC-01: L0 may run the canonical C:\\The_Hive\\scripts\\hive_arbiter.py from the terminal.'''
    canonical = (Path(hs.HIVE_SCRIPTS_DIR) / 'hive_arbiter.py').resolve()
    approved = {folded(path) for path in hs.APPROVED_HELPER_PATHS}
    assert folded(canonical) in approved and 'hive_arbiter.py' in hs.CANONICAL_HELPER_SCRIPTS
    assert htw.primary_root(ARBITER.parent) == canonical.parent and canonical.is_file()
    assert hs.check_terminal_sterilization('python %s %s --json' % (canonical, canonical.parent)) is None
    mirror = Path(str(pv.__file__)).resolve().parent / 'hive_arbiter.py'
    assert not mirror.exists()


def test_sc02_text_targets_skip_levels_2_to_4_without_tools(tmp_path, monkeypatch):
    '''SC-02: Markdown and text targets run Level 1 only; no ruff, pyright, tsc or pytest process starts.'''
    root = workspace(tmp_path, {'NOTES.md': '# Notes\n\nPlain prose.\n', 'readme.txt': 'plain text\n'})
    calls = []
    monkeypatch.setattr(ha, 'run_command', lambda *args, **kwargs: calls.append(args) or (0, '', ''))
    report = ha.run_arbiter(str(root), ['NOTES.md', 'readme.txt'], run_build=True)
    assert (report['verdict'], report['exit_code'], report['score'], report['findings']) == ('PASS', 0, 1.0, [])
    assert report['levels']['level1']['status'] == 'PASS'
    assert [report['levels'][name]['status'] for name in ha.LEVELS[1:]] == ['SKIPPED'] * 3
    assert set(report['levels']['level2']['checks'].values()) == {'SKIPPED'}
    assert ha.verify_code_targets(str(root), ['NOTES.md', 'readme.txt'], run_build=True) == []
    assert calls == []


@pytest.mark.parametrize('files, targets, tool, code', [
    ({'broken.py': UNDEFINED}, ['broken.py'], 'ruff', 'F821'),
    ({'typed.py': MISMATCH}, ['typed.py'], 'pyright', 'reportReturnType'),
    ({'calc.py': CLEAN, 'test_calc.py': FAILING}, ['calc.py', 'test_calc.py'], 'pytest', 'assert'),
])
def test_sc03_real_defects_fail_with_posix_diagnostics(tmp_path, files, targets, tool, code):
    '''SC-03: real ruff F821, pyright type mismatch and a failing targeted test each fail with exit 1.'''
    root = workspace(tmp_path, files)
    report = ha.run_arbiter(str(root), targets)
    assert (report['verdict'], report['exit_code']) == ('FAIL', 1)
    assert report['score'] < 1.0 and all(POSIX_LINE.match(line) for line in report['findings'])
    tagged = [line for line in report['findings'] if '[ARBITER:%s]' % tool in line]
    assert tagged and code in tagged[0]
    assert folded(tagged[0]).startswith(folded(root / targets[-1]) + ':')
    assert pyright_leftovers() == []
    result = cli(str(root), '--files', *targets)
    assert result.returncode == 1 and '[ARBITER:%s]' % tool in result.stdout


def test_sc03_post_verify_rejects_ruff_and_pyright_defects(tmp_path):
    '''SC-03: l1_post_verify turns real ruff and pyright findings into PostVerifyError records at their lines.'''
    root = workspace(tmp_path, {'broken.py': UNDEFINED, 'typed.py': MISMATCH})
    records = pv.verify_targets(str(root), orders(root / 'broken.py', root / 'typed.py'))
    assert records and {record['error_type'] for record in records} == {pv.POST_VERIFY_ERROR}
    ruff = [record for record in records if record['message'].startswith('[ARBITER:ruff] ')]
    pyright = [record for record in records if record['message'].startswith('[ARBITER:pyright] ')]
    assert ruff and 'F821' in ruff[0]['message'] and ruff[0]['line'] == 2
    assert any(folded(record['file']) == folded(root / 'typed.py') and record['line'] == 2 for record in pyright)
    assert all(record['posix'].startswith('%s:%d:1: [FAIL] PostVerifyError: [ARBITER:' % (
        record['file'], record['line'])) for record in records)


@pytest.mark.parametrize('tool, files, targets, build', [
    ('ruff', {'calc.py': CLEAN}, ['calc.py'], False),
    ('pyright', {'calc.py': CLEAN}, ['calc.py'], False),
    ('npx', {'app.ts': 'export const total: number = 1;\n', 'tsconfig.json': '{}\n'}, ['app.ts'], False),
    ('npm', {'NOTES.md': '# Notes\n', 'package.json': '{"scripts": {"build": "tsc"}}\n'}, ['NOTES.md'], True),
])
def test_sc04_missing_tool_binary_fails_closed(tmp_path, monkeypatch, tool, files, targets, build):
    '''SC-04: an override to a nonexistent binary yields a missing_tool FAIL finding and exit 1.'''
    root = workspace(tmp_path / 'ws', files)
    monkeypatch.setenv(ha.TOOL_ENV[tool], str(tmp_path / 'absent' / (tool + '.exe')))
    assert ha.resolve_tool(tool) is None
    report = ha.run_arbiter(str(root), targets, run_build=build, run_tests=False)
    expected = '[FAIL] [ARBITER:missing_tool] %s binary not found' % tool
    assert (report['verdict'], report['exit_code']) == ('FAIL', 1)
    assert [line for line in report['findings'] if line.endswith(expected)]
    assert any(item['tool'] == 'missing_tool' for item in ha.verify_code_targets(str(root), targets, run_build=build))


def test_sc04_timeout_is_a_structured_finding(tmp_path, monkeypatch):
    '''SC-04: a tool that exceeds its timeout yields an [ARBITER:timeout] finding instead of a traceback.'''
    root = workspace(tmp_path, {'calc.py': CLEAN})

    def expire(argv, cwd, timeout, env=None):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(ha, 'run_command', expire)
    report = ha.run_arbiter(str(root), ['calc.py'], run_tests=False)
    assert report['exit_code'] == 1
    assert '%s:1:1: [FAIL] [ARBITER:timeout] ruff exceeded %d seconds' % (root / 'calc.py', ha.LINT_TIMEOUT) in (
        report['findings'])


def test_sc04_invalid_workspace_and_cli_errors_exit_2_without_traceback(tmp_path):
    '''SC-04: a missing workspace directory and a CLI usage error exit 2 with one POSIX line.'''
    missing = tmp_path / 'absent'
    report = ha.run_arbiter(str(missing))
    assert (report['verdict'], report['exit_code'], report['score']) == ('FAIL', 2, 0.0)
    assert report['findings'] == ['%s:1:1: [FAIL] [ARBITER:workspace] workspace directory not found' % missing]
    result = cli(str(missing), '--json')
    assert result.returncode == 2 and 'Traceback' not in result.stdout + result.stderr
    assert json.loads(result.stdout)['findings'] == report['findings']
    usage = cli()
    assert usage.returncode == 2 and '[FAIL] [ARBITER:cli]' in usage.stderr and 'Traceback' not in usage.stderr


def test_sc04_unloadable_or_crashing_arbiter_fails_post_verify_closed(tmp_path):
    '''SC-04: l1_post_verify fails closed when hive_arbiter cannot load or crashes on a code target.'''
    root = workspace(tmp_path, {'calc.py': CLEAN})
    target = orders(root / 'calc.py')
    absent = pv.verify_targets(str(root), target, loader=lambda name, *a: None if name == pv.ARBITER_MODULE
                               else PASS_AUDIT)
    assert [record['message'] for record in absent] == ['hive_arbiter verifier unavailable']
    assert absent[0]['posix'] == '%s:1:1: [FAIL] PostVerifyError: hive_arbiter verifier unavailable' % (
        root / 'calc.py')
    crashed = pv.verify_targets(str(root), target, loader=lambda name, *a: SimpleNamespace()
                                if name == pv.ARBITER_MODULE else PASS_AUDIT)
    assert len(crashed) == 1 and crashed[0]['message'].startswith('hive_arbiter verifier failure: AttributeError')


def venv_python(root, folder, with_pytest):
    scripts, exe, runner = ('Scripts', 'python.exe', 'pytest.exe') if os.name == 'nt' else ('bin', 'python', 'pytest')
    bin_dir = root / folder / scripts
    bin_dir.mkdir(parents=True)
    (bin_dir / exe).write_text('', encoding='ascii')
    if with_pytest:
        (bin_dir / runner).write_text('', encoding='ascii')
    return str(bin_dir / exe)


def captured_argv(monkeypatch):
    calls = []

    def fake(argv, cwd, timeout, env=None):
        calls.append(argv)
        return 0, '', ''

    monkeypatch.setattr(ha, 'run_command', fake)
    monkeypatch.setattr(ha, 'resolve_tool', lambda name: name)
    return calls


def test_sc01_workspace_venv_python_drives_pyright_and_pytest(tmp_path, monkeypatch):
    '''SC-01: a .venv python with sibling pytest is returned and used as --pythonpath and pytest argv[0].'''
    interpreter = venv_python(tmp_path, '.venv', True)
    assert ha.resolve_python(str(tmp_path)) == interpreter
    assert ha.resolve_pytest_python(str(tmp_path)) == interpreter
    calls = captured_argv(monkeypatch)
    ha.run_pyright(str(tmp_path), ['calc.py'])
    ha.run_pytest(str(tmp_path), ['test_calc.py'])
    assert calls[0][calls[0].index('--pythonpath') + 1] == interpreter
    assert calls[1][:3] == [interpreter, '-m', 'pytest']


def test_sc02_workspace_without_venv_falls_back_to_sys_executable(tmp_path, monkeypatch):
    '''SC-02: no .venv or venv keeps sys.executable for resolution, pyright and pytest.'''
    assert ha.resolve_python(str(tmp_path)) == sys.executable
    assert ha.resolve_pytest_python(str(tmp_path)) == sys.executable
    calls = captured_argv(monkeypatch)
    ha.run_pyright(str(tmp_path), ['calc.py'])
    ha.run_pytest(str(tmp_path), ['test_calc.py'])
    assert calls[0][calls[0].index('--pythonpath') + 1] == sys.executable
    assert calls[1][0] == sys.executable


def test_sc03_dot_venv_beats_venv_and_bare_venv_keeps_system_pytest(tmp_path, monkeypatch):
    '''SC-03: .venv wins over venv; a venv python without sibling pytest serves pyright but not pytest.'''
    dot = venv_python(tmp_path, '.venv', False)
    venv_python(tmp_path, 'venv', True)
    assert ha.resolve_python(str(tmp_path)) == dot
    assert ha.resolve_pytest_python(str(tmp_path)) == sys.executable
    calls = captured_argv(monkeypatch)
    ha.run_pyright(str(tmp_path), ['calc.py'])
    ha.run_pytest(str(tmp_path), ['test_calc.py'])
    assert calls[0][calls[0].index('--pythonpath') + 1] == dot
    assert calls[1][0] == sys.executable


def test_sc03_plain_venv_folder_is_used_when_dot_venv_is_absent(tmp_path):
    '''SC-03: venv is the second candidate when .venv does not exist.'''
    interpreter = venv_python(tmp_path, 'venv', True)
    assert ha.resolve_python(str(tmp_path)) == interpreter
    assert ha.resolve_pytest_python(str(tmp_path)) == interpreter


def test_sc04_missing_workspace_and_directory_candidate_are_ignored(tmp_path):
    '''SC-04: a nonexistent workspace or a directory in place of the python file yields sys.executable.'''
    assert ha.resolve_python(str(tmp_path / 'absent')) == sys.executable
    assert ha.resolve_pytest_python(str(tmp_path / 'absent')) == sys.executable
    scripts, exe = ('Scripts', 'python.exe') if os.name == 'nt' else ('bin', 'python')
    (tmp_path / '.venv' / scripts / exe).mkdir(parents=True)
    assert ha.resolve_python(str(tmp_path)) == sys.executable
    assert ha.resolve_pytest_python(str(tmp_path)) == sys.executable
