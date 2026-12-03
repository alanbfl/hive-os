'''Phase 1 tests: safe prune-worktrees, plain-Spanish report checker, and hive_doctor hook matcher guard.'''
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import hive_doctor
import hive_plain_report
import hive_team
import hive_team_audit
import hive_team_worktree
import stop_sentinel


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        capture_output=True, text=True, check=True,
    )


def _init_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / 'scripts'
    repo.mkdir()
    _git(repo, 'init', '-q', '-b', 'main')
    _git(repo, 'config', 'user.email', 'test@hive.local')
    _git(repo, 'config', 'user.name', 'Hive Test')
    (repo / 'app.py').write_text('X = 1\n', encoding='ascii', newline='\n')
    _git(repo, 'add', 'app.py')
    _git(repo, 'commit', '-q', '-m', 'init')
    wt_root = tmp_path / '.worktrees'
    return repo, wt_root


def test_prune_worktrees_happy_path_archives_and_is_idempotent(tmp_path: Path) -> None:
    repo, wt_root = _init_repo(tmp_path)
    created = hive_team_worktree.create_worktree(str(repo), 'demo-clean', str(wt_root))
    wt = Path(created['worktree'])
    (wt / 'app.py').write_text('X = 2\n', encoding='ascii', newline='\n')
    _git(wt, 'add', 'app.py')
    _git(wt, 'commit', '-q', '-m', 'feat: bump')
    _git(repo, 'merge', '--ff-only', 'team/demo-clean')
    sp = wt / '.scratchpad'
    sp.mkdir()
    (sp / 'team_session.json').write_text(json.dumps({'status': 'MERGED'}), encoding='ascii')
    (sp / 'peer_reply.md').write_text('VERDICT: AGREE\n', encoding='ascii')

    dry = hive_team_worktree.prune_merged_worktrees(str(repo), str(wt_root), dry_run=True)
    assert dry['verdict'] == 'DRY_RUN'
    assert len(dry['removed']) == 1 and wt.exists()

    code, res = hive_team.run(hive_team.build_parser().parse_args(
        ['prune-worktrees', str(repo), '--worktrees-root', str(wt_root), '--json']
    ))
    assert code == 0 and res['verdict'] == 'PRUNED'
    assert len(res['removed']) == 1 and not wt.exists()
    assert len(res['archived']) == 1
    archived_reply = Path(res['archived'][0]) / 'peer_reply.md'
    assert archived_reply.is_file()
    assert 'AGREE' in archived_reply.read_text(encoding='ascii')

    again = hive_team_worktree.prune_merged_worktrees(str(repo), str(wt_root))
    assert again['verdict'] == 'NO_OP' and again['removed'] == []


def test_prune_worktrees_skips_dirty_unmerged_locked_active_and_outside(tmp_path: Path) -> None:
    repo, wt_root = _init_repo(tmp_path)

    # 1. Dirty worktree (untracked file outside .scratchpad)
    wt_dirty = Path(hive_team_worktree.create_worktree(str(repo), 'dirty-one', str(wt_root))['worktree'])
    (wt_dirty / 'untracked.txt').write_text('keep me\n', encoding='ascii')

    # 2. Unmerged / squashed worktree
    wt_unmerged = Path(hive_team_worktree.create_worktree(str(repo), 'unmerged-one', str(wt_root))['worktree'])
    (wt_unmerged / 'app.py').write_text('X = 99\n', encoding='ascii')
    _git(wt_unmerged, 'add', 'app.py')
    _git(wt_unmerged, 'commit', '-q', '-m', 'unmerged change')

    # 3. Locked worktree
    wt_locked = Path(hive_team_worktree.create_worktree(str(repo), 'locked-one', str(wt_root))['worktree'])
    _git(repo, 'worktree', 'lock', str(wt_locked))

    # 4. Active session worktree
    wt_active = Path(hive_team_worktree.create_worktree(str(repo), 'active-one', str(wt_root))['worktree'])
    (wt_active / '.scratchpad').mkdir()
    (wt_active / '.scratchpad' / 'team_session.json').write_text(json.dumps({'status': 'ACTIVE'}), encoding='ascii')

    # 5. Worktree outside allowed .worktrees root
    wt_outside = tmp_path / 'elsewhere' / 'outsider'
    wt_outside.parent.mkdir()
    _git(repo, 'worktree', 'add', '-b', 'team/outside-one', str(wt_outside), 'HEAD')

    # 6. Non-team branch inside .worktrees
    wt_other = wt_root / 'scripts-other'
    _git(repo, 'worktree', 'add', '-b', 'feature/not-team', str(wt_other), 'HEAD')

    res = hive_team_worktree.prune_merged_worktrees(str(repo), str(wt_root))
    assert res['verdict'] == 'NO_OP' and res['removed'] == []
    by_branch = {item['branch']: item['reason'] for item in res['skipped']}
    assert by_branch['team/dirty-one'] == 'DIRTY_WORKTREE'
    assert by_branch['team/unmerged-one'] == 'UNMERGED_OR_SQUASHED'
    assert by_branch['team/locked-one'] == 'LOCKED'
    assert by_branch['team/active-one'] == 'ACTIVE_OR_PAUSED_SESSION:ACTIVE'
    assert by_branch['team/outside-one'] == 'OUTSIDE_WORKTREES_ROOT'
    assert by_branch['feature/not-team'] == 'NOT_TEAM_BRANCH'
    assert (wt_dirty / 'untracked.txt').is_file()
    _git(repo, 'worktree', 'unlock', str(wt_locked))


@pytest.mark.parametrize('status, allowed', (
    ('ACTIVE', False),
    ('EDITING', False),
    ('PAUSED_LIMIT', False),
    ('PAUSED_DEAD_LOOP', False),
    ('PAUSED_RATE_LIMIT', False),
    ('PAUSED_WEEKLY_CAP', False),
    ('STOPPED', True),
    ('MERGED', True),
))
def test_prune_session_guard_exhaustive_statuses(tmp_path: Path, status: str, allowed: bool) -> None:
    wt = tmp_path / 'wt'
    sp = wt / '.scratchpad'
    sp.mkdir(parents=True)
    (sp / 'team_session.json').write_text(json.dumps({'status': status}), encoding='ascii')
    reason = hive_team_worktree._session_blocks_prune(wt)
    assert (reason is None) is allowed, (status, reason)


def test_under_root_no_symlink_rejects_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    allowed = tmp_path / '.worktrees'
    allowed.mkdir()
    child = allowed / 'scripts-demo'
    child.mkdir()
    assert hive_team_worktree._under_root_no_symlink(child, allowed) is True
    assert hive_team_worktree._under_root_no_symlink(tmp_path / 'outside', allowed) is False
    monkeypatch.setattr(Path, 'is_symlink', lambda self: self == child)
    assert hive_team_worktree._under_root_no_symlink(child, allowed) is False


def test_plain_spanish_checker_and_peer_directive() -> None:
    good = (
        'Antes limpiabas seis carpetas a mano cada semana; ahora el equipo las borra solo '
        'cuando ya estan guardadas. No fallo nada. No necesitas decidir nada hoy.'
    )
    verdict = hive_plain_report.check_plain_spanish(good)
    assert verdict['ok'] is True and verdict['findings'] == []

    for bad, marker in (
        ('Cambiamos `hive_team.py` hoy.', 'backticks'),
        ('Editamos C:\\The_Hive\\scripts\\app.py para arreglarlo.', 'file path'),
        ('Actualizamos settings.json con exito.', 'extension'),
        ('Revisamos prune_merged_worktrees y paso.', 'identifier'),
        ('El arbiter y pytest salieron verdes.', 'jargon'),
        ('VERDICT: AGREE al final del texto.', 'jargon'),
        (' '.join(['palabra'] * 130), 'budget'),
    ):
        findings = hive_plain_report.plain_spanish_findings(bad)
        assert any(marker in f for f in findings), (bad, findings)

    assert 'C:\\The_Hive' not in hive_team_audit.PEER_DIRECTIVE
    assert 'Antes -> Ahora' in hive_team_audit.PEER_DIRECTIVE


def test_stop_sentinel_warns_on_jargon_without_deadlocking_verbatim(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws = tmp_path / 'proj'
    sp = ws / '.scratchpad'
    sp.mkdir(parents=True)
    resumen = 'Cambiamos `hive_team.py` y corrimos pytest en C:\\The_Hive\\scripts.'
    (sp / 'peer_reply.md').write_text('## Resumen para Alan\n\n' + resumen + '\n\nVERDICT: AGREE\n', encoding='ascii')
    turn = {'discuss': [str(ws)], 'response': '## Resumen para Alan\n\n' + resumen}
    assert stop_sentinel.verbatim_reason(turn, [str(ws)]) is None
    err = capsys.readouterr().err
    assert 'PLAIN_REPORT_JARGON' in err


def test_hive_doctor_checks_pre_tool_matcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hook = tmp_path / 'l1_pre_tool_hook.py'
    hook.write_text('HOOK = 1\n', encoding='ascii')
    settings_path = str(tmp_path / 'settings.json')

    def doc(matcher: str) -> dict:
        return {
            'hooks': {
                'PreToolUse': [{
                    'matcher': matcher,
                    'hooks': [{'type': 'command', 'command': 'python ' + hook.as_posix()}],
                }],
            },
        }

    assert hive_doctor.check_pre_tool_matcher(doc('Read|Edit|Write|MultiEdit|Bash|PowerShell'), '', settings_path) == []
    assert hive_doctor.check_pre_tool_matcher(doc('.*'), '', settings_path) == []
    missing_bash = hive_doctor.check_pre_tool_matcher(doc('Read|Edit'), '', settings_path)
    assert any('MISSING_HOOK_MATCHER' in f and 'Bash' in f for f in missing_bash)
    monkeypatch.setattr(os, 'name', 'nt')
    missing_ps = hive_doctor.check_pre_tool_matcher(doc('Read|Edit|Write|MultiEdit|Bash'), '', settings_path)
    assert any('MISSING_HOOK_MATCHER' in f and 'PowerShell' in f for f in missing_ps)
