'''Tests for scripts/lessons_manager.py.'''
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import lessons_manager as lm
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent

SCRIPT = SCRIPTS_DIR / 'lessons_manager.py'
CANONICAL_SCOPES = {
    'PLATFORM:WINDOWS:PERMISSIONS',
    'PLATFORM:WINDOWS:ENCODING',
    'L1:PROMPT:ORDERS',
    'ARCHITECTURE:HYPER_MODULAR',
    'VERIFICATION:REALITY_GROUNDING',
}


def ledger_lines(root):
    return lm.ledger_path(root).read_text(encoding='ascii').splitlines()


def run_cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                          text=True, encoding='utf-8', check=False)


def test_add_creates_ledger_with_header(tmp_path):
    assert lm.add_lesson('platform:windows', 'Use os.replace  for atomic writes.',
                         root=tmp_path, today='2026-01-01')
    lines = ledger_lines(tmp_path)
    assert lines[0] == '# The Hive Lessons Ledger'
    assert '## Atomic Format' in lines
    assert lines[-1] == '- [PLATFORM:WINDOWS] 2026-01-01 | Use os.replace for atomic writes.'
    assert not list(lm.ledger_path(tmp_path).parent.glob('.lessons-*.tmp'))


def test_add_is_idempotent(tmp_path):
    assert lm.add_lesson('A:B', 'Same lesson.', root=tmp_path, today='2026-01-01')
    assert not lm.add_lesson('a:b', 'Same   lesson.', root=tmp_path, today='2026-02-01')
    assert len(lm.read_lessons(lm.ledger_path(tmp_path))) == 1


def test_add_groups_entries_by_scope(tmp_path):
    lm.add_lesson('X', 'first x', root=tmp_path, today='2026-01-01')
    lm.add_lesson('Y', 'first y', root=tmp_path, today='2026-01-02')
    lm.add_lesson('X', 'second x', root=tmp_path, today='2026-01-03')
    lessons = lm.read_lessons(lm.ledger_path(tmp_path))
    assert [(item.scope, item.lesson) for item in lessons] == [
        ('X', 'first x'), ('X', 'second x'), ('Y', 'first y')]


@pytest.mark.parametrize('scope', ['', 'bad scope', 'A::B', 'A:', 'caf\u00e9'])
def test_add_rejects_invalid_scope(tmp_path, scope):
    with pytest.raises(lm.LedgerError):
        lm.add_lesson(scope, 'text', root=tmp_path)


@pytest.mark.parametrize('lesson', ['   ', 'caf\u00e9 lesson'])
def test_add_rejects_empty_or_non_ascii_lesson(tmp_path, lesson):
    with pytest.raises(lm.LedgerError):
        lm.add_lesson('A', lesson, root=tmp_path)


def test_query_filters_by_scope_prefix(tmp_path):
    for scope in ('PLATFORM:WINDOWS:PERMISSIONS', 'PLATFORM:LINUX', 'L1:PROMPT', 'L10:OTHER'):
        lm.add_lesson(scope, 'lesson for ' + scope, root=tmp_path, today='2026-01-01')
    assert {item.scope for item in lm.query_lessons('PLATFORM', root=tmp_path)} == {
        'PLATFORM:WINDOWS:PERMISSIONS', 'PLATFORM:LINUX'}
    assert [item.scope for item in lm.query_lessons('L1', root=tmp_path)] == ['L1:PROMPT']
    assert [item.scope for item in lm.query_lessons('platform:windows:', root=tmp_path)] == [
        'PLATFORM:WINDOWS:PERMISSIONS']
    assert len(lm.query_lessons(None, limit=10, root=tmp_path)) == 4


def test_query_limit_and_recency(tmp_path):
    for day in range(1, 8):
        lm.add_lesson('S', f'lesson {day}', root=tmp_path, today=f'2026-01-0{day}')
    default = lm.query_lessons('S', root=tmp_path)
    assert [item.lesson for item in default] == [f'lesson {day}' for day in (7, 6, 5, 4, 3)]
    assert [item.lesson for item in lm.query_lessons('S', limit=2, root=tmp_path)] == [
        'lesson 7', 'lesson 6']
    assert lm.query_lessons('S', limit=0, root=tmp_path) == []
    with pytest.raises(lm.LedgerError):
        lm.query_lessons('S', limit=-1, root=tmp_path)


def test_query_missing_ledger_returns_empty(tmp_path):
    assert lm.query_lessons('ANY', root=tmp_path) == []


def test_format_order_block():
    lessons = [lm.Lesson('A:B', '2026-01-01', 'one'), lm.Lesson('C', '2026-01-02', 'two')]
    assert lm.format_lessons(lessons, 'order') == '<lessons>\n- [A:B] one\n- [C] two\n</lessons>'
    assert lm.format_lessons([], 'order') == '<lessons>\n</lessons>'


def test_format_raw_and_json():
    lessons = [lm.Lesson('A', '2026-01-01', 'one')]
    assert lm.format_lessons(lessons, 'raw') == '- [A] 2026-01-01 | one'
    assert json.loads(lm.format_lessons(lessons, 'json')) == [
        {'scope': 'A', 'date': '2026-01-01', 'lesson': 'one'}]
    with pytest.raises(lm.LedgerError):
        lm.format_lessons(lessons, 'xml')


@pytest.mark.parametrize('fmt', lm.FORMATS)
def test_cli_add_and_query_every_format(tmp_path, fmt):
    added = run_cli('add', '--scope', 'TOOLS:CLI', '--lesson', 'CLI lesson.', '--root', str(tmp_path))
    assert added.returncode == 0 and added.stdout.startswith('ADDED [TOOLS:CLI]')
    again = run_cli('add', '--scope', 'TOOLS:CLI', '--lesson', 'CLI lesson.', '--root', str(tmp_path))
    assert again.returncode == 0 and again.stdout.startswith('SKIPPED duplicate')
    result = run_cli('query', '--scope', 'TOOLS', '--limit', '3', '--format', fmt, '--root', str(tmp_path))
    assert result.returncode == 0
    output = result.stdout.strip()
    if fmt == 'order':
        assert output == '<lessons>\n- [TOOLS:CLI] CLI lesson.\n</lessons>'
    elif fmt == 'raw':
        assert output.startswith('- [TOOLS:CLI] ') and output.endswith(' | CLI lesson.')
    else:
        assert [item['lesson'] for item in json.loads(output)] == ['CLI lesson.']


def test_cli_rejects_invalid_scope(tmp_path):
    result = run_cli('add', '--scope', 'bad scope', '--lesson', 'x', '--root', str(tmp_path))
    assert result.returncode == 2
    assert 'invalid scope' in result.stderr


def test_canonical_ledger_contains_foundational_lessons():
    path = lm.ledger_path()
    raw = path.read_bytes()
    assert all(byte < 128 for byte in raw)
    assert b'\r\n' not in raw
    lessons = lm.read_lessons(path)
    assert CANONICAL_SCOPES <= {item.scope for item in lessons}
    block = lm.format_lessons(lm.query_lessons('PLATFORM:WINDOWS', root=lm.HIVE_ROOT), 'order')
    assert 'WinError 5' in block and 'encoding=utf-8' in block
