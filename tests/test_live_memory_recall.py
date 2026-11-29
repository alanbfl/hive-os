'''Wave A6a-0 SC-01..SC-04: cold-process lessons_manager loading and ASCII stderr diagnostics in hive_recall.'''
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import hive_recall

SCRIPTS = Path(__file__).resolve().parent.parent
LESSONS_MANAGER = SCRIPTS / 'lessons_manager.py'
RECALL_DIR = Path(hive_recall.__file__).resolve().parent
LIVE_MEMORY = Path(hive_recall.HIVE_ROOT_DIR) / '.agents' / 'knowledge' / 'LIVE_MEMORY.md'
ORIGINAL_LOADER = hive_recall.load_lessons_manager
HEADER = '[HIVE LIVE MEMORY'
PINNED_RULE = 'Pinned ALAN regression rule for cold recall.'
COLD_SCRIPT = '''
import json, os, sys
sys.path.insert(0, {recall_dir!r})
assert 'lessons_manager' not in sys.modules
import hive_recall
assert 'lessons_manager' not in sys.modules
module = hive_recall.load_lessons_manager()
assert module is not None and sys.modules['lessons_manager'] is module
root = os.environ.get('COLD_ROOT') or hive_recall.HIVE_ROOT_DIR
summary = hive_recall.get_live_memory_summary(None, root=root)
payload = {{'workspacePaths': [os.environ.get('COLD_WORKSPACE') or root]}}
message = hive_recall.process_pre_invocation(payload)['injectSteps'][0]['ephemeralMessage']
print(json.dumps({{'summary': summary, 'injected': {header!r} in message}}))
'''


def run_cold(env_extra):
    env = {key: value for key, value in os.environ.items() if not key.startswith('PYTHON')}
    env.update(env_extra)
    code = COLD_SCRIPT.format(recall_dir=str(RECALL_DIR), header=HEADER)
    return subprocess.run([sys.executable, '-I', '-c', code], capture_output=True, text=True, env=env, timeout=120)


def make_root(tmp_path, with_memory=True):
    knowledge = tmp_path / '.agents' / 'knowledge'
    knowledge.mkdir(parents=True)
    if with_memory:
        (knowledge / 'LIVE_MEMORY.md').write_text(
            '# The Hive Live Memory\n\n## Live Rules\n\n'
            '- [GLOBAL|cold-recall|ALAN] 2026-11-29 | ' + PINNED_RULE + '\n', encoding='ascii', newline='\n')
    return tmp_path


def assert_warning_line(stderr):
    lines = stderr.strip().splitlines()
    assert len(lines) == 1
    assert stderr.isascii()
    assert lines[0].startswith(str(Path(hive_recall.__file__).resolve()) + ':1:1: [WARNING] ')


@pytest.fixture
def clean_modules(monkeypatch):
    monkeypatch.delitem(sys.modules, 'lessons_manager', raising=False)
    yield
    sys.modules.pop('lessons_manager', None)


def test_sc01_cold_subprocess_loads_and_injects_pinned_rules(tmp_path):
    '''SC-01: -I subprocess without lessons_manager loads it, returns pinned ALAN rules under 2048 bytes, injects block.'''
    root = make_root(tmp_path)
    result = run_cold({'HIVE_ROOT': str(root), 'HIVE_SCRIPTS_DIR': str(SCRIPTS), 'COLD_ROOT': str(root)})
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert HEADER in data['summary'] and PINNED_RULE in data['summary']
    assert len(data['summary'].encode('ascii')) < 2048
    assert data['injected'] is True
    assert result.stderr == ''


def test_sc01_live_memory_file_loads_cold_without_mutation():
    '''SC-01: the real LIVE_MEMORY.md loads in a cold -I subprocess and stays byte-identical.'''
    before = hashlib.sha256(LIVE_MEMORY.read_bytes()).hexdigest()
    result = run_cold({'COLD_WORKSPACE': str(SCRIPTS)})
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data['summary'].startswith(HEADER)
    assert len(data['summary'].encode('ascii')) < 2048
    assert data['injected'] is True
    assert result.stderr == ''
    assert hashlib.sha256(LIVE_MEMORY.read_bytes()).hexdigest() == before


def test_sc02_missing_live_memory_is_silent(tmp_path, capsys, clean_modules):
    '''SC-02: missing LIVE_MEMORY.md returns empty string with zero stderr output.'''
    root = make_root(tmp_path, with_memory=False)
    assert hive_recall.get_live_memory_summary(None, root=root) == ''
    assert capsys.readouterr().err == ''


def test_sc02_preloaded_module_returned_without_exec(tmp_path, capsys, monkeypatch):
    '''SC-02: an already-loaded lessons_manager is returned directly and the disk file is never executed.'''
    sentinel = type(sys)('lessons_manager')
    sentinel.format_live_memory = lambda *args, **kwargs: ''
    monkeypatch.setitem(sys.modules, 'lessons_manager', sentinel)
    broken = tmp_path / 'lessons_manager.py'
    broken.write_text('raise RuntimeError("must not execute")\n', encoding='ascii')
    assert hive_recall.load_lessons_manager(str(broken)) is sentinel
    assert capsys.readouterr().err == ''


def test_sc03_failed_exec_leaves_no_poisoned_module(tmp_path, capsys, clean_modules):
    '''SC-03: a module raising at import is removed from sys.modules and a later valid load succeeds.'''
    broken = tmp_path / 'lessons_manager.py'
    broken.write_text('raise RuntimeError("boom")\n', encoding='ascii')
    assert hive_recall.load_lessons_manager(str(broken)) is None
    assert 'lessons_manager' not in sys.modules
    assert 'boom' in capsys.readouterr().err
    module = hive_recall.load_lessons_manager(str(LESSONS_MANAGER))
    assert module is not None and hasattr(module, 'format_live_memory')
    assert sys.modules['lessons_manager'] is module


def test_sc03_base_exception_cleans_registration(tmp_path, clean_modules):
    '''SC-03: a BaseException during exec_module removes the provisional entry before propagating.'''
    broken = tmp_path / 'lessons_manager.py'
    broken.write_text('raise KeyboardInterrupt()\n', encoding='ascii')
    with pytest.raises(KeyboardInterrupt):
        hive_recall.load_lessons_manager(str(broken))
    assert 'lessons_manager' not in sys.modules


@pytest.mark.parametrize('source', ['def broken(:\n', 'raise ValueError("bad \\u00e9")\n', 'VALUE = 1\n'])
def test_sc04_broken_module_warns_once_in_ascii(tmp_path, capsys, clean_modules, source):
    '''SC-04: syntax error, runtime error or missing format_live_memory yields one ASCII POSIX warning and None.'''
    broken = tmp_path / 'lessons_manager.py'
    broken.write_text(source, encoding='ascii')
    assert hive_recall.load_lessons_manager(str(broken)) is None
    assert_warning_line(capsys.readouterr().err)
    assert 'lessons_manager' not in sys.modules


def test_sc04_missing_file_warns_and_recall_continues(tmp_path, capsys, clean_modules, monkeypatch):
    '''SC-04: an unreadable lessons_manager path warns once and process_pre_invocation still returns its blocks.'''
    root = make_root(tmp_path)
    absent = str(tmp_path / 'absent.py')
    monkeypatch.setattr(hive_recall, 'load_lessons_manager', lambda: ORIGINAL_LOADER(absent))
    assert hive_recall.get_live_memory_summary(None, root=root) == ''
    assert_warning_line(capsys.readouterr().err)
    message = hive_recall.process_pre_invocation({'workspacePaths': [str(root)]})['injectSteps'][0]['ephemeralMessage']
    assert '[L0 SOVEREIGN ARCHITECT IDENTITY]' in message
    assert '[SOVEREIGN ARCHITECT RECALL - WORKSPACE STATE]' in message


def test_sc04_format_failure_warns_and_returns_empty(tmp_path, capsys, monkeypatch):
    '''SC-04: format_live_memory raising yields one ASCII warning and an empty summary.'''
    root = make_root(tmp_path)
    broken = type(sys)('lessons_manager')

    def explode(*args, **kwargs):
        raise RuntimeError('render failed')

    broken.format_live_memory = explode
    monkeypatch.setitem(sys.modules, 'lessons_manager', broken)
    assert hive_recall.get_live_memory_summary(None, root=root) == ''
    err = capsys.readouterr().err
    assert_warning_line(err)
    assert 'render failed' in err
