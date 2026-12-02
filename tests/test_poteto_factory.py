'''Task 10.3 integration suite for the five Poteto factory pillars of the L1 launcher and loop compactor.'''
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hive_team_worktree
from test_poteto_sprint7 import LAUNCHER_DIR, SCRIPTS_DIR, launch, launcher, orders, pad, telemetry, workspace

__all__ = ('launcher', 'workspace')

AUDITOR_DIR = Path.home() / '.gemini' / 'config' / 'skills' / 'ast-quality-auditor' / 'scripts'
AUDITOR = AUDITOR_DIR / 'ast_checker.py'
COMPACTOR = SCRIPTS_DIR / 'loop_compactor.py'
COMPACTOR_STRAY = LAUNCHER_DIR / 'loop_compactor.py'
PROJECT_DIR = hive_team_worktree.primary_root(SCRIPTS_DIR).parent / 'DespiecePRO'
REAL_RUN = subprocess.run
HASH, AT = '#', '@'
NOQA = HASH + ' no' + 'qa'
TYPE_IGNORE = HASH + ' type' + ': ignore'
TS_IGNORE = AT + 'ts' + '-ignore'
ANY_CAST = 'as ' + 'any'
MARKER = 'allow-' + 'escape-hatch'
HATCH_PREFIX = 'no_escape_hatches: line 2: forbidden escape hatch ('
ORIGINAL = 'value = 1\n'
CLEAN = 'def total(a, b):\n    return a + b\n'
BROKEN = 'def broken(:\n    return\n'
ALERT_PANEL = "export function Panel() {\n  window.alert('saved');\n  return null;\n}\n"
HEX_PANEL = "export const Badge = () => <span style={{ color: '" + HASH + "ff0000' }}>x</span>;\n"
WRITE_RESPONSE = ("import sys\n"
                  "with open(sys.argv[1], 'w', newline='\\n') as handle:\n"
                  "    handle.write('direct report\\n')\n"
                  "print('stream noise')\n")
WRITE_STDOUT = "print('streamed report')\n"
BUDGET = 450


@pytest.fixture
def auditor(monkeypatch):
    monkeypatch.syspath_prepend(str(AUDITOR_DIR))
    return importlib.import_module('ast_checker')


@pytest.fixture
def compactor(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    return importlib.import_module('loop_compactor')


def fake_child(monkeypatch, launcher, root, code):
    '''Replaces the PowerShell call with a python child whose stdout is redirected into l1_stream.tmp.'''
    response = Path(launcher.response_path(str(root)))
    stream = Path(launcher.stream_path(str(root)))
    seen = []

    def run(command, *args, **kwargs):
        seen.append(command)
        with open(stream, 'wb') as handle:
            return REAL_RUN([sys.executable, '-c', code, str(response)], stdout=handle, stderr=subprocess.STDOUT)

    monkeypatch.setattr(launcher.subprocess, 'run', run)
    return response, stream, seen


class TestLockFreeResponse:
    def test_direct_write_during_execute_survives(self, launcher, monkeypatch, tmp_path):
        root = tmp_path / 'ws'
        response, stream, seen = fake_child(monkeypatch, launcher, root, WRITE_RESPONSE)
        exit_code, duration, found = launcher.execute(str(root), launcher.build_macro(str(root), 'sonnet'))
        assert exit_code == 0 and found == [] and duration >= 0
        assert len(seen) == 1 and seen[0][0] == 'powershell'
        assert response.read_bytes() == b'direct report\n'
        assert not stream.exists()

    def test_stdout_only_run_is_promoted(self, launcher, monkeypatch, tmp_path):
        root = tmp_path / 'ws'
        response, stream, _ = fake_child(monkeypatch, launcher, root, WRITE_STDOUT)
        exit_code, _, found = launcher.execute(str(root), 'unused')
        assert exit_code == 0 and found == []
        assert launcher.read_response(str(response)).strip() == 'streamed report'
        assert not stream.exists()

    def test_empty_response_is_replaced_by_stream(self, launcher, monkeypatch, tmp_path):
        root = tmp_path / 'ws'
        code = "import sys\nopen(sys.argv[1], 'w').close()\nprint('streamed report')\n"
        response, stream, _ = fake_child(monkeypatch, launcher, root, code)
        launcher.execute(str(root), 'unused')
        assert launcher.read_response(str(response)).strip() == 'streamed report'
        assert not stream.exists()


def audit(auditor, tmp_path, suffix, line):
    path = tmp_path / ('sample' + suffix)
    head = 'import os' if suffix == '.py' else 'const ok = 1;'
    path.write_text(head + '\n' + line + '\n', encoding='ascii')
    return auditor.inspect_file(str(path))


class TestNoEscapeHatches:
    @pytest.mark.parametrize('line, match', [('import os  ' + NOQA, NOQA), ('x = f()  ' + TYPE_IGNORE, TYPE_IGNORE)],
                             ids=['py-lint-hatch', 'py-type-hatch'])
    def test_python_suppressions_flagged(self, auditor, tmp_path, line, match):
        result = audit(auditor, tmp_path, '.py', line)
        assert result['checks']['no_escape_hatches'] is False and result['verdict'] == 'FAIL'
        assert any(error.startswith(HATCH_PREFIX + match + ')') for error in result['errors']), result['errors']

    @pytest.mark.parametrize('suffix', ['.ts', '.tsx'])
    @pytest.mark.parametrize('line, match', [('// ' + TS_IGNORE, TS_IGNORE), ('const v = y ' + ANY_CAST + ';', ANY_CAST)],
                             ids=['ts-comment-hatch', 'ts-cast-hatch'])
    def test_typescript_suppressions_flagged(self, auditor, tmp_path, suffix, line, match):
        result = audit(auditor, tmp_path, suffix, line)
        assert result['checks']['no_escape_hatches'] is False
        assert any(error.startswith(HATCH_PREFIX + match + ')') for error in result['errors']), result['errors']

    @pytest.mark.parametrize('suffix, line', [
        ('.py', 'import os  ' + NOQA + '  ' + HASH + ' ' + MARKER),
        ('.py', 'x = f()  ' + TYPE_IGNORE + '  ' + HASH + ' ' + MARKER),
        ('.ts', '// ' + TS_IGNORE + ' ' + MARKER),
        ('.tsx', 'const v = y ' + ANY_CAST + '; // ' + MARKER),
    ])
    def test_allow_marker_is_honored(self, auditor, tmp_path, suffix, line):
        result = audit(auditor, tmp_path, suffix, line)
        assert result['checks']['no_escape_hatches'] is True
        assert not any(error.startswith('no_escape_hatches') for error in result['errors'])

    def test_markdown_is_not_checked(self, auditor, tmp_path):
        line = ' '.join([NOQA, TYPE_IGNORE, TS_IGNORE, 'x ' + ANY_CAST])
        result = audit(auditor, tmp_path, '.md', line)
        assert result['checks']['no_escape_hatches'] is None
        assert not any(error.startswith('no_escape_hatches') for error in result['errors'])

    def test_this_suite_scores_clean(self, auditor):
        result = auditor.inspect_file(__file__)
        assert result['score'] == 1.0 and result['verdict'] == 'PASS', result['errors']


class TestMechanicalVerification:
    def test_broken_python_target_rolls_back(self, tmp_path, workspace):
        app = workspace / 'src' / 'app.py'
        proc, _ = launch(tmp_path, workspace, orders('src/app.py'), {str(app): BROKEN})
        assert proc.returncode == 1, proc.stderr
        assert 'POST-VERIFY REJECTION' in proc.stderr and 'AUTO-ROLLBACK TRIGGERED' in proc.stderr
        assert app.read_text(encoding='ascii') == ORIGINAL
        posix = pad(workspace, 'last_failure.posix').read_text(encoding='ascii')
        assert posix.startswith(str(app) + ':1:1: [FAIL] PostVerifyError: ast_parse')
        records = json.loads(pad(workspace, 'last_failure.json').read_text(encoding='ascii'))
        assert records and all(record['error_type'] == 'PostVerifyError' for record in records)
        assert telemetry(tmp_path)[0] == ['FAIL_EXIT_CODE']

    @pytest.mark.parametrize('body, rule', [(ALERT_PANEL, 'no_native_dialogs'), (HEX_PANEL, 'no_inline_hex_in_tsx')],
                             ids=['native-alert', 'raw-hex'])
    def test_ui_violation_on_tsx_target_fails(self, tmp_path, workspace, body, rule):
        panel = workspace / 'web' / 'Panel.tsx'
        proc, _ = launch(tmp_path, workspace, orders(panel), {str(panel): body})
        assert proc.returncode == 1, proc.stderr
        assert 'POST-VERIFY REJECTION' in proc.stderr
        assert not panel.exists()
        posix = pad(workspace, 'last_failure.posix').read_text(encoding='ascii')
        assert '[UI_GATE] ' + rule + ': ' in posix
        assert telemetry(tmp_path)[0] == ['FAIL_EXIT_CODE']


class TestRecoveryDistillation:
    def test_fail_then_pass_distills_and_clears(self, tmp_path, workspace):
        app = workspace / 'src' / 'app.py'
        text = orders('src/app.py')
        proc, fed = launch(tmp_path, workspace, text, {str(app): BROKEN})
        assert proc.returncode == 1, proc.stderr
        assert '<previous_failure>' not in fed
        first = pad(workspace, 'last_failure.posix').read_text(encoding='ascii').splitlines()[0]
        assert pad(workspace, 'last_failure.json').is_file()
        proc, fed = launch(tmp_path, workspace, text, {str(app): CLEAN})
        assert proc.returncode == 0, proc.stderr
        assert '<previous_failure>' in fed and first in fed
        assert 'RECOVERY DISTILLED' in proc.stderr
        assert not pad(workspace, 'last_failure.posix').exists()
        assert not pad(workspace, 'last_failure.json').exists()
        log = pad(workspace, 'recovery_distillations.log').read_bytes()
        assert all(byte < 0x80 for byte in log) and b'\r' not in log
        lines = log.decode('ascii').splitlines()
        assert len(lines) == 1 and lines[0].endswith(' task=Sprint7 demo recovered_from=' + first)
        proc, fed = launch(tmp_path, workspace, text, {str(app): CLEAN})
        assert proc.returncode == 0, proc.stderr
        assert '<previous_failure>' not in fed and 'PREVIOUS FAILURE INJECTED' not in proc.stderr
        assert len(pad(workspace, 'recovery_distillations.log').read_text(encoding='ascii').splitlines()) == 1
        assert app.read_text(encoding='ascii') == CLEAN
        assert telemetry(tmp_path)[0] == ['FAIL_EXIT_CODE', 'PASS', 'PASS']


def synthetic_audit():
    lines = ['<context>', 'Synthetic audit log.', '</context>', '<task>', 'EXECUTE: audit', '</task>',
             '<requirements>', '- Record initial onboarding entry', '- Pure ASCII and English only']
    for index in range(60):
        lines += ['- Audit Requirement: Document Task R%03d end-state.' % index,
                  '  - Files: file_r%03d.py (pure ASCII).' % index,
                  '  - Verdict: PASS for R%03d.' % index, '  - Findings: none for R%03d.' % index]
    lines += ['</requirements>', '<constraints>', '- Keep it ASCII', '</constraints>', '']
    for index in range(40):
        lines += ['## [2026-11-%02d] Section S%03d' % (index % 28 + 1, index), '',
                  '- Check a S%03d' % index, '- Check b S%03d' % index, '- Verdict S%03d: PASS' % index, '']
    return lines


def synthetic_tasks():
    lines = ['# Tasks', '<context>', 'Synthetic roadmap.', '</context>', '', '## Roadmap', '']
    for index in range(80):
        if index % 10 == 0:
            lines += ['- [ ] **Task O%02d open**' % index, '  - Pending step O%02d' % index,
                      '  - Audit Requirement: O%02d must pass.' % index]
        lines += ['- [x] **Task D%03d done**' % index, '  - Step a D%03d' % index, '  - Step b D%03d' % index,
                  '  - Audit Requirement: D%03d verified green.' % index, '  - Note D%03d' % index, '']
    return lines


def seed(root, name, lines):
    path = root / name
    path.write_text('\n'.join(lines) + '\n', encoding='ascii', newline='\n')
    return path


def chunk_lines(root, name):
    return [live_lines(path) for path in sorted((root / '.scratchpad' / 'archive').glob(name[:-3] + '_archive_*.md'))]


def live_lines(path):
    return path.read_text(encoding='ascii').splitlines()


def block_after(lines, start):
    block = [lines[start]]
    for line in lines[start + 1:]:
        if not line.startswith((' ', '\t')):
            break
        block.append(line)
    return block


class TestLoopCompactor:
    @pytest.fixture
    def seeded(self, compactor, tmp_path):
        root = tmp_path / 'proj'
        root.mkdir()
        audit_lines, task_lines = synthetic_audit(), synthetic_tasks()
        assert len(audit_lines) > BUDGET and len(task_lines) > BUDGET
        seed(root, 'AUDIT.md', audit_lines)
        seed(root, 'TASKS.md', task_lines)
        report = compactor.compact_workspace(str(root))
        return root, report, {'AUDIT.md': audit_lines, 'TASKS.md': task_lines}

    def test_both_documents_compact_under_budget(self, seeded):
        root, report, originals = seeded
        for name, original in originals.items():
            entry = report[name]
            assert entry['status'] == 'compacted' and entry['before'] == len(original) and entry['archived_blocks'] > 0
            assert entry['after'] == len(live_lines(root / name)) < BUDGET
            assert (root / '.scratchpad' / 'archive' / (name[:-3] + '_archive_001.md')).is_file()

    def test_open_tasks_and_recent_requirements_survive(self, seeded):
        root, _, originals = seeded
        tasks = live_lines(root / 'TASKS.md')
        for start, line in enumerate(originals['TASKS.md']):
            if line.startswith('- [ ]'):
                kept = block_after(originals['TASKS.md'], start)
                assert tasks[tasks.index(line):tasks.index(line) + len(kept)] == kept
        assert '  - Audit Requirement: D079 verified green.' in tasks
        assert '  - Audit Requirement: D000 verified green.' not in tasks
        audit_text = (root / 'AUDIT.md').read_text(encoding='ascii')
        assert '- Audit Requirement: Document Task R059 end-state.' in audit_text
        assert '- Audit Requirement: Document Task R000 end-state.' not in audit_text
        assert '## [2026-11-12] Section S039' in audit_text and '<requirements>' in audit_text

    def test_compaction_is_lossless(self, seeded):
        root, _, originals = seeded
        for name, original in originals.items():
            kept = set(live_lines(root / name)) | set(sum(chunk_lines(root, name), []))
            assert [line for line in original if line.strip() and line not in kept] == [], name

    def test_rerun_is_idempotent(self, compactor, seeded):
        root, first, originals = seeded
        archives = {name: chunk_lines(root, name) for name in originals}
        lives = {name: (root / name).read_bytes() for name in originals}
        assert [entry['status'] for entry in compactor.compact_workspace(str(root)).values()] == ['unchanged'] * 2
        for name, original in originals.items():
            seed(root, name, original)
        replay = compactor.compact_workspace(str(root))
        assert [entry['after'] for entry in replay.values()] == [entry['after'] for entry in first.values()]
        assert {name: chunk_lines(root, name) for name in originals} == archives
        assert {name: (root / name).read_bytes() for name in originals} == lives

    def test_chunks_spill_split_and_rerun(self, compactor, tmp_path):
        doc, folder = str(tmp_path / 'AUDIT.md'), tmp_path / '.scratchpad' / 'archive'
        small, spill, big = ['- a1', '- a2', '- a3'], ['- c1', '- c2', '- c3'], ['- b%02d' % i for i in range(25)]
        for block, sizes in ((small, [7]), (spill, [7, 6]), (big, [7, 6, 9, 9, 9, 1])):
            assert compactor.append_archive(doc, [block], 10) == 1
            assert [len(lines) for lines in chunk_lines(tmp_path, 'AUDIT.md')] == sizes
        assert sorted(path.name for path in folder.iterdir()) == ['AUDIT_archive_%03d.md' % n for n in range(1, 7)]
        snapshot = chunk_lines(tmp_path, 'AUDIT.md')
        assert [line for line in sum(snapshot, []) if line.startswith('- ')] == small + spill + big
        assert not compactor.append_archive(doc, [small, spill, big], 10) and chunk_lines(tmp_path, 'AUDIT.md') == snapshot

    def test_legacy_monolith_migrates_losslessly(self, compactor, tmp_path):
        folder, legacy = tmp_path / '.scratchpad' / 'archive', ['- [x] legacy %02d' % i for i in range(25)]
        folder.mkdir(parents=True)
        seed(folder, 'TASKS_archive.md', legacy)
        assert compactor.compact_workspace(str(tmp_path), 10)['TASKS.md']['status'] == 'missing'
        assert not (folder / 'TASKS_archive.md').exists()
        assert chunk_lines(tmp_path, 'TASKS.md') == [legacy[:9], legacy[9:18], legacy[18:]]
        assert compactor.append_archive(str(tmp_path / 'TASKS.md'), [['- [x] fresh'], legacy[2:3]], 10) == 1
        chunks = chunk_lines(tmp_path, 'TASKS.md')
        assert chunks == [legacy[:9], legacy[9:18], legacy[18:], chunks[3]] and chunks[3][-1] == '- [x] fresh'

    def test_small_documents_unchanged(self, compactor, tmp_path):
        seed(tmp_path, 'AUDIT.md', ['<requirements>', '- Audit Requirement: one', '</requirements>'])
        seed(tmp_path, 'TASKS.md', ['# Tasks', '- [ ] open', '- [x] done'])
        report = compactor.compact_workspace(str(tmp_path))
        assert report == {name: {'status': 'unchanged', 'before': 3, 'after': 3, 'archived_blocks': 0}
                          for name in ('AUDIT.md', 'TASKS.md')}
        assert not (tmp_path / '.scratchpad').exists()

    def test_cli_missing_workspace_exits_2(self, tmp_path):
        missing = tmp_path / 'absent'
        proc = REAL_RUN([sys.executable, str(COMPACTOR), str(missing)], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2
        assert str(missing) + ':1:1: [ERROR] workspace directory not found' in proc.stderr

    def test_single_canonical_copy(self):
        assert COMPACTOR.is_file() and not COMPACTOR_STRAY.exists()

    @pytest.mark.parametrize('name', ['AUDIT.md', 'TASKS.md'])
    def test_real_project_documents_within_budget(self, name):
        raw = (PROJECT_DIR / name).read_bytes()
        assert len(raw.splitlines()) < BUDGET
        assert all(byte < 0x80 for byte in raw)

    def test_real_tasks_keeps_task_10_3(self):
        lines = (PROJECT_DIR / 'TASKS.md').read_text(encoding='ascii').splitlines()
        starts = [i for i, line in enumerate(lines) if line.startswith(('- [ ]', '- [x]')) and 'Task 10.3' in line]
        assert len(starts) == 1 and any('Audit Requirement:' in line for line in block_after(lines, starts[0]))

    def test_real_archive_chunks_clean(self, auditor):
        paths = sorted((PROJECT_DIR / '.scratchpad' / 'archive').glob('*.md'))
        assert paths and not {'AUDIT_archive.md', 'TASKS_archive.md'} & {path.name for path in paths}
        for path in paths:
            raw = path.read_bytes()
            assert path.stem[-3:].isdigit() and len(raw.splitlines()) < BUDGET and b'\r' not in raw, path
            assert all(byte < 0x80 for byte in raw) and auditor.inspect_file(str(path))['verdict'] == 'PASS', path


def test_suite_file_invariants():
    raw = Path(__file__).read_bytes()
    assert len(raw.splitlines()) < 360
    assert all(byte < 0x80 for byte in raw)
    assert b'\r' not in raw
