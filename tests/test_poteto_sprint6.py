'''Tests for Task 10.1: launcher modularization, lock-free stream capture and the no_escape_hatches audit.'''
from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

LAUNCHER_DIR = Path(os.environ.get(
    'HIVE_L1_LAUNCHER_DIR',
    str(Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts')))
AUDITOR_DIR = Path.home() / '.gemini' / 'config' / 'skills' / 'ast-quality-auditor' / 'scripts'
SCRIPTS_DIR = Path(__file__).resolve().parent.parent
LAUNCHER = LAUNCHER_DIR / 'l1_launcher.py'
ENRICHER = LAUNCHER_DIR / 'l1_order_enricher.py'
AUDITOR = AUDITOR_DIR / 'ast_checker.py'
REAL_RUN = subprocess.run

MOVED = ('load_script_module', 'load_error_sanitizer', 'insert_lessons', 'enrich_orders', 'inject_lessons',
         'inject_previous_failure', 'blast_radius_paths', 'stub_name', 'count_lines', 'generate_stubs',
         'STUB_MIN_LINES', 'LESSONS_LIMIT', 'ENV_HIVE_SCRIPTS', 'DEFAULT_HIVE_SCRIPTS')
WRAPPED = ('load_error_sanitizer', 'inject_lessons', 'generate_stubs')
REASON_TAIL = ' - fix the underlying type or lint error instead of suppressing it'
HASH, AT, MARKER = '#', '@', 'allow-escape-hatch'
PY_HATCHES = [
    ('x = f()  ' + HASH + ' type' + ': ignore', HASH + ' type' + ': ignore'),
    ('x = f()  ' + HASH + 'type:' + 'ignore', HASH + 'type:' + 'ignore'),
    ('x = f()  ' + HASH + '  type:  ignore[attr-defined]', HASH + '  type:  ignore'),
    ('import os  ' + HASH + ' no' + 'qa', HASH + ' no' + 'qa'),
    ('import os  ' + HASH + 'no' + 'qa: F401', HASH + 'no' + 'qa'),
    ('import os  ' + HASH + ' NO' + 'QA', HASH + ' NO' + 'QA'),
]
JS_HATCHES = [
    ('// ' + AT + 'ts' + '-ignore', AT + 'ts' + '-ignore'),
    ('// ' + AT + 'ts-expect-error', AT + 'ts-expect-error'),
    ('// ' + AT + 'ts-nocheck', AT + 'ts-nocheck'),
    ('// eslint' + '-disable-next-line no-console', 'eslint' + '-disable'),
    ('console.log(1); // eslint' + '-disable-line', 'eslint' + '-disable'),
    ('/* eslint' + '-disable */', 'eslint' + '-disable'),
    ('const v = y as ' + 'any;', 'as ' + 'any'),
    ('let v: ' + 'any = 1;', ': ' + 'any'),
    ('function f(a:' + 'any) {}', ':' + 'any'),
]
JS_SUFFIXES = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs')
UNCHECKED_SUFFIXES = ('.md', '.yml', '.yaml', '.json', '.txt', '.css', '.html')
WRITE_RESPONSE = ("import sys\n"
                  "with open(sys.argv[1], 'w') as handle:\n"
                  "    handle.write('direct report\\n')\n"
                  "print('stream noise')\n")
WRITE_STDOUT = "print('streamed report')\n"


@pytest.fixture
def launcher(monkeypatch):
    if not LAUNCHER.is_file():
        pytest.skip('l1_launcher.py not present at ' + str(LAUNCHER_DIR))
    monkeypatch.syspath_prepend(str(LAUNCHER_DIR))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    return importlib.import_module('l1_launcher')


@pytest.fixture
def enricher(launcher):
    return importlib.import_module('l1_order_enricher')


@pytest.fixture
def auditor(monkeypatch):
    monkeypatch.syspath_prepend(str(AUDITOR_DIR))
    return importlib.import_module('ast_checker')


def pad_paths(launcher, workspace):
    return Path(launcher.response_path(str(workspace))), Path(launcher.stream_path(str(workspace)))


def child_run(monkeypatch, launcher, workspace, code, seen):
    '''Runs a real python child with stdout redirected into l1_stream.tmp, as the macro redirect does.'''
    response, stream = pad_paths(launcher, workspace)

    def run(command, *args, **kwargs):
        seen.append({'command': command, 'response': response.exists(), 'stream': stream.exists()})
        with open(stream, 'wb') as handle:
            return REAL_RUN([sys.executable, '-c', code, str(response)], stdout=handle,
                            stderr=subprocess.STDOUT)

    monkeypatch.setattr(launcher.subprocess, 'run', run)


def test_stream_path_and_macro_redirect(launcher, tmp_path):
    workspace = str(tmp_path / 'ws')
    assert launcher.stream_path(workspace) == os.path.join(workspace, '.scratchpad', 'l1_stream.tmp')
    macro = launcher.build_macro(workspace, 'sonnet')
    assert "> '" + launcher.stream_path(workspace) + "' 2>&1" in macro
    assert launcher.response_path(workspace) not in macro
    assert "--model 'sonnet'" in macro
    assert os.path.join(workspace, '.scratchpad', 'l1_orders.txt') in macro


def test_macro_template_never_redirects_to_response(launcher):
    assert "> '{stream}'" in launcher.MACRO_TEMPLATE
    assert "'{response}'" not in launcher.MACRO_TEMPLATE


def test_patched_macro_template_changes_build_macro(launcher, monkeypatch, tmp_path):
    workspace = str(tmp_path / 'ws')
    monkeypatch.setattr(launcher, 'MACRO_TEMPLATE', 'run {model} > {stream} ; keep {response}')
    expected = 'run opus > %s ; keep %s' % (launcher.stream_path(workspace), launcher.response_path(workspace))
    assert launcher.build_macro(workspace, 'opus') == expected


def test_child_writes_response_directly(launcher, monkeypatch, tmp_path):
    workspace = tmp_path / 'ws'
    seen = []
    child_run(monkeypatch, launcher, workspace, WRITE_RESPONSE, seen)
    code, duration, found = launcher.execute(str(workspace), launcher.build_macro(str(workspace), 'sonnet'))
    response, stream = pad_paths(launcher, workspace)
    assert code == 0 and duration >= 0.0 and found == []
    assert response.read_text(encoding='ascii') == 'direct report\n'
    assert not stream.exists()
    macro = seen[0]['command'][-1]
    assert str(stream) in macro and str(response) not in macro


def test_stdout_is_promoted_when_response_missing(launcher, monkeypatch, tmp_path):
    workspace = tmp_path / 'ws'
    child_run(monkeypatch, launcher, workspace, WRITE_STDOUT, [])
    code, _, found = launcher.execute(str(workspace), 'macro')
    response, stream = pad_paths(launcher, workspace)
    assert code == 0 and found == []
    assert launcher.read_response(str(response)).strip() == 'streamed report'
    assert not stream.exists()


def test_stdout_is_promoted_over_empty_response(launcher, monkeypatch, tmp_path):
    workspace = tmp_path / 'ws'
    code_text = "import sys\nopen(sys.argv[1], 'w').close()\nprint('fallback text')\n"
    child_run(monkeypatch, launcher, workspace, code_text, [])
    launcher.execute(str(workspace), 'macro')
    response, stream = pad_paths(launcher, workspace)
    assert launcher.read_response(str(response)).strip() == 'fallback text'
    assert not stream.exists()


def test_stale_files_removed_before_launch(launcher, monkeypatch, tmp_path):
    workspace = tmp_path / 'ws'
    response, stream = pad_paths(launcher, workspace)
    response.parent.mkdir(parents=True)
    response.write_text('stale report untested\n', encoding='ascii')
    stream.write_text('stale stream\n', encoding='ascii')
    seen = []
    child_run(monkeypatch, launcher, workspace, 'pass\n', seen)
    code, _, found = launcher.execute(str(workspace), 'macro')
    assert seen[0]['response'] is False and seen[0]['stream'] is False
    assert code == 0 and found == []
    assert not response.exists() or 'stale' not in response.read_text(encoding='ascii')
    assert not stream.exists()


def test_exit_code_and_disclaimers_are_reported(launcher, monkeypatch, tmp_path):
    workspace = tmp_path / 'ws'
    code_text = "import sys\nprint('Feature untested.')\nsys.exit(3)\n"
    child_run(monkeypatch, launcher, workspace, code_text, [])
    code, _, found = launcher.execute(str(workspace), 'macro')
    assert code == 3 and found == ['untested']


def test_execute_with_fake_run_writing_response(launcher, monkeypatch, tmp_path):
    workspace = tmp_path / 'ws'
    response, stream = pad_paths(launcher, workspace)

    def run(*args, **kwargs):
        response.write_text('All checks green.\n', encoding='ascii')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launcher.subprocess, 'run', run)
    assert launcher.execute(str(workspace), 'macro')[0] == 0
    assert response.read_text(encoding='ascii') == 'All checks green.\n'
    assert not stream.exists()


def write_child(tmp_path, code):
    script = tmp_path / 'child.py'
    script.write_text(code, encoding='ascii')
    return script


@pytest.mark.parametrize('code, expected', [(WRITE_RESPONSE, 'direct report'), (WRITE_STDOUT, 'streamed report')],
                         ids=['direct-write', 'stdout-fallback'])
def test_real_powershell_redirect_is_lock_free(launcher, tmp_path, code, expected):
    assert shutil.which('powershell') is not None
    workspace = tmp_path / 'ws'
    response, stream = pad_paths(launcher, workspace)
    script = write_child(tmp_path, code)
    macro = "& '%s' '%s' '%s' > '%s' 2>&1" % (sys.executable, script, response, stream)
    exit_code, _, found = launcher.execute(str(workspace), macro)
    assert exit_code == 0 and found == []
    assert launcher.read_response(str(response)).strip() == expected
    assert not stream.exists()


@pytest.mark.parametrize('name', MOVED)
def test_symbols_reexported(launcher, enricher, name):
    assert hasattr(enricher, name)
    assert hasattr(launcher, name)
    if name not in WRAPPED:
        assert getattr(launcher, name) is getattr(enricher, name)


def test_patched_loader_is_honored(launcher, monkeypatch, tmp_path):
    names = []
    sentinel = SimpleNamespace(slice_file=lambda path: 'stub of ' + os.path.basename(path) + '\n')

    def load(name, folders=None):
        names.append(name)
        return None if name == launcher.LESSONS_MODULE else sentinel

    monkeypatch.setattr(launcher, 'load_script_module', load)
    assert launcher.load_error_sanitizer() is sentinel
    orders = tmp_path / 'l1_orders.txt'
    text = '<context>\n</context>\n<task>\nGO\n</task>\n'
    orders.write_text(text, encoding='ascii')
    assert launcher.inject_lessons(str(orders), text) == text
    big = tmp_path / 'big.py'
    big.write_text('x = 1\n' * (launcher.STUB_MIN_LINES + 1), encoding='ascii')
    assert launcher.generate_stubs(str(tmp_path), '<blast_radius>\n- ' + str(big) + '\n</blast_radius>') == 1
    assert names == [launcher.SANITIZER_MODULE, launcher.LESSONS_MODULE, launcher.SLICER_MODULE]
    stubs = list((tmp_path / '.scratchpad' / 'stubs').iterdir())
    assert [stub.read_text(encoding='utf-8') for stub in stubs] == ['stub of big.py\n']


def test_enricher_accepts_explicit_loader(enricher):
    calls = []
    assert enricher.load_error_sanitizer(loader=lambda name: calls.append(name) or 'module') == 'module'
    assert calls == ['error_sanitizer']


def audit(auditor, tmp_path, suffix, lines):
    path = tmp_path / ('sample' + suffix)
    path.write_text('\n'.join(lines) + '\n', encoding='ascii')
    return auditor.inspect_file(str(path))


def reason(line, match):
    return 'line %d: forbidden escape hatch (%s)%s' % (line, match, REASON_TAIL)


def test_checks_tuple_lists_new_check(auditor):
    assert auditor.CHECKS[-1] == 'no_escape_hatches'
    assert auditor.HATCH_PY_SUFFIXES == ('.py',)
    assert set(JS_SUFFIXES) <= set(auditor.HATCH_JS_SUFFIXES)


@pytest.mark.parametrize('line, match', PY_HATCHES)
def test_python_hatch_caught(auditor, tmp_path, line, match):
    result = audit(auditor, tmp_path, '.py', ['import os', line])
    assert result['checks']['no_escape_hatches'] is False
    assert result['verdict'] == 'FAIL'
    assert 'no_escape_hatches: ' + reason(2, match) in result['errors']
    assert any(error.startswith('no_escape_hatches: line 2: forbidden escape hatch (') for error in result['errors'])


@pytest.mark.parametrize('suffix', JS_SUFFIXES)
@pytest.mark.parametrize('line, match', JS_HATCHES)
def test_js_hatch_caught(auditor, tmp_path, suffix, line, match):
    result = audit(auditor, tmp_path, suffix, ['const ok = 1;', line])
    assert result['checks']['no_escape_hatches'] is False
    assert 'no_escape_hatches: ' + reason(2, match) in result['errors']


@pytest.mark.parametrize('line', [line for line, _ in PY_HATCHES])
def test_python_marker_suppresses(auditor, tmp_path, line):
    result = audit(auditor, tmp_path, '.py', ['import os', line + '  ' + HASH + ' ' + MARKER])
    assert result['checks']['no_escape_hatches'] is True


@pytest.mark.parametrize('line', [line for line, _ in JS_HATCHES])
def test_js_marker_suppresses(auditor, tmp_path, line):
    result = audit(auditor, tmp_path, '.ts', ['const ok = 1;', line + ' // ' + MARKER])
    assert result['checks']['no_escape_hatches'] is True


def test_first_hit_is_reported(auditor, tmp_path):
    lines = ['const ok = 1;', 'let a: ' + 'any = 1;', '// ' + AT + 'ts' + '-ignore']
    result = audit(auditor, tmp_path, '.ts', lines)
    assert [e for e in result['errors'] if e.startswith('no_escape_hatches')] == [
        'no_escape_hatches: ' + reason(2, ': ' + 'any')]


@pytest.mark.parametrize('suffix, lines', [
    ('.py', ['import os', 'x: int = 1', 'label = "type ignore and many more"']),
    ('.ts', ['const x: number = 1;', 'let m: anyMap = make();', 'const s = "as many";']),
    ('.js', ['const company = 1;', 'export default company;']),
])
def test_clean_files_pass(auditor, tmp_path, suffix, lines):
    result = audit(auditor, tmp_path, suffix, lines)
    assert result['checks']['no_escape_hatches'] is True
    assert result['verdict'] == 'PASS' and result['score'] == 1.0


@pytest.mark.parametrize('suffix', UNCHECKED_SUFFIXES)
def test_other_files_not_applicable(auditor, tmp_path, suffix):
    result = audit(auditor, tmp_path, suffix, ['note', HASH + ' type' + ': ignore', AT + 'ts' + '-ignore', 'x as ' + 'any'])
    assert result['checks']['no_escape_hatches'] is None
    assert not any(error.startswith('no_escape_hatches') for error in result['errors'])
    applicable = [value for value in result['checks'].values() if value is not None]
    assert result['score'] == round(sum(applicable) / len(applicable), 4)


@pytest.mark.parametrize('path', [AUDITOR, ENRICHER, LAUNCHER], ids=['ast_checker', 'enricher', 'launcher'])
def test_self_inspection_passes(auditor, path):
    result = auditor.inspect_file(str(path))
    assert result['checks']['no_escape_hatches'] is True
    assert result['score'] == 1.0 and result['verdict'] == 'PASS', result['errors']


@pytest.mark.parametrize('path, budget', [(ENRICHER, 220), (LAUNCHER, 500), (AUDITOR, 220),
                                          (Path(__file__), 480)],
                         ids=['enricher', 'launcher', 'ast_checker', 'tests'])
def test_file_invariants(path, budget):
    raw = path.read_bytes()
    assert len(raw.splitlines()) < budget
    assert all(byte < 0x80 for byte in raw)
    assert b'\r' not in raw
