'''W3a Linux Portability & Repo Hygiene tests (SC-01..SC-04).

Verifies:
- Shared default_hive_root('nt'|'posix') in hooks/hive_common.py and hive_paths.py (no os.name monkeypatch).
- Linux protection: hive_peer_mode.is_protected_path('/opt/the_hive/scripts/x.py') returns True under POSIX default.
- Ley 6.9 has_absolute_path_arg: accepts Windows & POSIX multi-segment paths, blocks relative paths, switches, and URLs.
- ABSOLUTE_TARGET_REGEX: accepts /tmp/a.py and /opt/the_hive/scripts/x.py, rejects /a.py, //srv/x, and relative paths.
- Repo hygiene: .gitattributes enforces LF, .gitignore excludes *.db*, and all modified modules stay ASCII/LF under ceilings.
'''
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
HOOKS = SCRIPTS / 'hooks'
for folder in (str(HOOKS), str(SCRIPTS)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import hive_common
import hive_enforcer
import hive_order_gates
import hive_paths
import hive_peer_mode
import hive_recall
import hive_sterilization
import hive_team_audit
import hive_worktree_guard


def test_sc01_default_roots_and_dynamic_paths_work_across_nt_and_posix(monkeypatch):
    '''SC-01: explicit os_name resolves Windows and POSIX defaults cleanly and honors HIVE_ROOT/HIVE_SCRIPTS_DIR.'''
    monkeypatch.delenv('HIVE_ROOT', raising=False)
    monkeypatch.delenv('HIVE_SCRIPTS_DIR', raising=False)
    assert hive_common.default_hive_root('nt') == 'C:\\The_Hive'
    assert hive_common.default_hive_root('posix') == '/opt/the_hive'
    assert str(hive_paths.default_hive_root('nt')).replace('/', '\\') == 'C:\\The_Hive'
    assert str(hive_paths.default_hive_root('posix')).replace('\\', '/') == '/opt/the_hive'
    assert hive_worktree_guard.hive_root('posix') == '/opt/the_hive'
    assert hive_sterilization.default_scripts_dir('posix').replace('\\', '/') == '/opt/the_hive/scripts'
    assert hive_order_gates.CANONICAL_AST_CHECKER.endswith(
        os.path.join('.gemini', 'config', 'skills', 'ast-quality-auditor', 'scripts', 'ast_checker.py'))
    assert hive_enforcer.GEMINI_PATH.endswith(os.path.join('.gemini', 'config', 'GEMINI.md'))
    if os.name == 'nt':
        assert 'C:\\The_Hive\\scripts\\hive_team.py' in hive_recall.L0_HARD_CONSTRAINTS
        assert 'C:\\The_Hive\\scripts\\hive_arbiter.py' in hive_team_audit.PEER_DIRECTIVE
        assert 'C:\\The_Hive\\scripts' in hive_enforcer.OS_PROTECTION_REASON
    else:
        assert '/opt/the_hive/scripts/hive_team.py' in hive_recall.L0_HARD_CONSTRAINTS
        assert '/opt/the_hive/scripts/hive_arbiter.py' in hive_team_audit.PEER_DIRECTIVE
        assert '/opt/the_hive/scripts' in hive_enforcer.OS_PROTECTION_REASON


def test_sc02_env_overrides_win_over_os_defaults(monkeypatch):
    '''SC-02: HIVE_ROOT and HIVE_SCRIPTS_DIR override OS defaults without touching filesystem state.'''
    monkeypatch.setenv('HIVE_ROOT', '/srv/custom_hive')
    assert hive_common.default_hive_root('nt') == '/srv/custom_hive'
    assert str(hive_paths.default_hive_root('nt')).replace('\\', '/') == '/srv/custom_hive'
    assert hive_worktree_guard.hive_root('nt') == '/srv/custom_hive'
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', '/srv/custom_scripts')
    assert hive_sterilization.default_scripts_dir('nt') == '/srv/custom_scripts'


@pytest.mark.parametrize('cmd, allowed', [
    ('aider --message "fix /opt/the_hive/scripts/a.py"', True),
    ('aider --message "fix /home/hive/proj/app.py"', True),
    ('aider --message "fix /tmp/a.py"', True),
    ('aider --dir=/srv/app/src', True),
    (r'aider --message "fix C:\The_Hive\app.py"', True),
    ('aider --message "fix D:/work/app.py"', True),
    ('aider --message "fix bug"', False),
    ('aider --message "check https://a.com/?next=/x/y/"', False),
    ('aider --message "check http://example.com/a/b/c"', False),
    ('aider --message "run /c flag"', False),
    ('aider -m "fix bug re:/"', False),
    ('$null | claude --dangerously-skip-permissions --model sonnet --add-dir /opt/the_hive/scripts -p "hi"', True),
    ('$null | claude --dangerously-skip-permissions --model sonnet --add-dir relative_dir -p "hi"', False),
])
def test_sc03_ley69_absolute_path_accepts_posix_and_blocks_url_spoofing(cmd, allowed):
    '''SC-03: Ley 6.9 accepts real Windows/POSIX paths and rejects relative commands, switches, and URL spoofs.'''
    assert hive_common.has_absolute_path_arg(cmd) is allowed
    dec = hive_enforcer.check_run_command({'CommandLine': cmd}, '')
    if not allowed:
        assert dec is not None and dec['decision'] == 'deny' and 'Ley 6.9' in dec['reason']
    else:
        assert dec is None or 'Ley 6.9' not in str(dec.get('reason', ''))


@pytest.mark.parametrize('target, valid', [
    ('/tmp/a.py', True),
    ('/opt/the_hive/scripts/x.py', True),
    ('/home/hive/proj/src/app.py', True),
    (r'C:\The_Hive\scripts\a.py', True),
    ('D:/proj/a.py', True),
    ('/a.py', False),
    ('//srv/share/a.py', False),
    ('src/app.py', False),
])
def test_sc03_order_target_regex_accepts_posix_and_rejects_relative_or_unc(target, valid):
    '''SC-03: ABSOLUTE_TARGET_REGEX accepts POSIX and Windows paths, rejects single-segment, UNC, and relative.'''
    assert bool(re.match(hive_order_gates.ABSOLUTE_TARGET_REGEX, target, re.IGNORECASE)) is valid


def test_sc04_linux_scripts_folder_protection_and_repo_hygiene(monkeypatch):
    '''SC-04: Linux scripts folder is protected against direct file writes; .gitattributes and .gitignore stay clean.'''
    posix_scripts = hive_sterilization.default_scripts_dir('posix')
    monkeypatch.setattr(hive_peer_mode, 'HIVE_SCRIPTS_DIR', posix_scripts)
    assert hive_peer_mode.is_protected_path(posix_scripts + '/x.py') is True
    assert hive_peer_mode.is_protected_path(posix_scripts + '/hooks/hive_enforcer.py') is True

    gitattrs = (SCRIPTS / '.gitattributes').read_text(encoding='ascii')
    assert '* text=auto eol=lf' in gitattrs
    gitignore = (SCRIPTS / '.gitignore').read_text(encoding='ascii')
    for pat in ('*.db', '*.db-wal', '*.db-shm', '*.db-journal'):
        assert pat in gitignore.splitlines()

    for rel, ceiling in (('hive_team.py', 435), ('hive_team_audit.py', 260), ('hooks/hive_recall.py', 500),
                         ('hooks/hive_ssh_probe.py', 400), ('hooks/hive_enforcer.py', 500),
                         ('hooks/hive_order_gates.py', 500), ('hooks/hive_common.py', 100), ('hive_paths.py', 100)):
        raw = (SCRIPTS / rel).read_bytes()
        raw.decode('ascii')
        assert b'\r' not in raw, rel
        assert len(raw.splitlines()) < ceiling, f'{rel}: {len(raw.splitlines())} >= {ceiling}'
