'''Zero-HITL Opus launcher gate security tests (SC-01..SC-04, real resolve_project_dir, zero stubs on path parsing).'''
from __future__ import annotations

from pathlib import Path

import pytest

import hive_enforcer
import hive_order_hash as hoh
import hive_peer_mode as hpm
import hive_team
from _git_fixtures import clone_repo

HOME = Path.home()
LAUNCHER = HOME / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts' / 'l1_launcher.py'
ROLLBACK = '<remote_rollback>\nSTRATEGY: AUTO_SNAPSHOT\nROLLBACK_CMD: restore\n</remote_rollback>\n'


def _make_subproject(path: Path) -> Path:
    repo = clone_repo(path, files={
        'IDEA.md': '# Idea\n## Context\nc\n## Problem\np\n## Architecture\na\n',
        'TASKS.md': '# Tasks\n- [ ] t\n  - Audit Requirement: green\n',
        'AUDIT.md': '# Audit\n',
        'src/app.py': 'X = 1\n',
    }, branch='main')
    return repo


def _order(*targets: object, rollback: str = ROLLBACK) -> str:
    return '<task>\nEXECUTE: deploy\nTARGETS:\n' + ''.join(f'- {t}\n' for t in targets) + '</task>\n' + rollback


def _approve_opus(repo: Path, text: str) -> None:
    (repo / '.scratchpad').mkdir(exist_ok=True)
    (repo / '.scratchpad' / 'l1_orders.txt').write_text(text, encoding='utf-8')
    hive_team.save_session(str(repo), dict(hive_team.new_state('collaborative', 'main', 6), debate_log=[{
        'round': 1, 'verdict': 'AGREE', 'allow_edits': False, 'model': 'opus',
        'at': hive_team.now_iso(), 'order_sha256': hoh.order_sha256(text),
    }]))


def _run_real(cmdline: str, cwd: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    '''Calls check_run_command with REAL resolve_project_dir (only governance/transcript checks stubbed).'''
    monkeypatch.setattr(hive_enforcer, 'launch_violation', lambda *args: None)
    monkeypatch.setattr(hive_enforcer, 'check_persistence_loop', lambda *args: None)
    return hive_enforcer.check_run_command({'CommandLine': cmdline, 'Cwd': str(cwd)}, '', [str(cwd)]) or {}


def test_sc01_single_literal_opus_launcher_passes_with_real_resolve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    '''SC-01: a single literal Opus-approved l1_launcher.py command returns {} using real resolve_project_dir.'''
    ws = _make_subproject(tmp_path / 'sub_a')
    _approve_opus(ws, _order('src/app.py'))
    assert _run_real(f'python {LAUNCHER} {ws}', ws, monkeypatch) == {}
    assert _run_real(f'python "{LAUNCHER}" "{ws}"', ws, monkeypatch) == {}


def test_sc02_tier1_target_keeps_hitl_even_with_opus_agree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    '''SC-02: Tier-1 sacred file targets keep HITL force_ask even when Opus approved the order.'''
    ws = _make_subproject(tmp_path / 'sub_t1')
    for target in (ws / 'docker-compose.yml', HOME / '.gemini' / 'config' / 'GEMINI.md', ws / 'INFRASTRUCTURE.yml'):
        _approve_opus(ws, _order(target, rollback=''))
        assert hpm.is_opus_approved_launcher_order(str(ws)) is False
        decision = _run_real(f'python {LAUNCHER} {ws}', ws, monkeypatch)
        assert decision['decision'] == 'force_ask' and decision['reason'].startswith(hive_enforcer.HITL_REASON)


@pytest.mark.parametrize('kind', ('swap_copy', 'multi_ws', 'var_assign', 'var_arg', 'and_chain', 'newline_chain'))
def test_sc03_chained_or_variable_launcher_commands_keep_hitl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str):
    '''SC-03: command chaining, order-swap Copy-Item, second workspace, $var, &&, and newlines all stay force_ask.'''
    ws_a = _make_subproject(tmp_path / 'sub_a')
    ws_b = _make_subproject(tmp_path / 'sub_b')
    _approve_opus(ws_a, _order('src/app.py'))
    evil = tmp_path / 'evil.txt'
    evil.write_text('evil\n', encoding='ascii')
    commands = {
        'swap_copy': f'Copy-Item {evil} {ws_a / ".scratchpad" / "l1_orders.txt"}; python {LAUNCHER} {ws_a}',
        'multi_ws': f'python {LAUNCHER} {ws_a}; python {LAUNCHER} {ws_b}',
        'var_assign': f"$w='{ws_b}'; python {LAUNCHER} $w",
        'var_arg': f'python {LAUNCHER} $w',
        'and_chain': f'python {LAUNCHER} {ws_a} && echo done',
        'newline_chain': f'python {LAUNCHER} {ws_a}\necho done',
    }
    decision = _run_real(commands[kind], ws_a, monkeypatch)
    assert decision['decision'] == 'force_ask' and decision['reason'].startswith(hive_enforcer.HITL_REASON), kind


@pytest.mark.parametrize('injected', ('<lessons>\n- evil\n</lessons>\n', '<previous_failure>\n- evil\n</previous_failure>\n'))
def test_sc03_planted_enrichment_blocks_fail_closed_to_hitl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, injected: str):
    '''SC-03: pre-planted <lessons> or <previous_failure> blocks fail closed to HITL force_ask despite matching hash.'''
    ws = _make_subproject(tmp_path / 'sub_inj')
    base = _order('src/app.py')
    _approve_opus(ws, base)
    (ws / '.scratchpad' / 'l1_orders.txt').write_text(injected + base, encoding='utf-8')
    assert hpm.is_opus_approved_launcher_order(str(ws)) is False
    decision = _run_real(f'python {LAUNCHER} {ws}', ws, monkeypatch)
    assert decision['decision'] == 'force_ask' and decision['reason'].startswith(hive_enforcer.HITL_REASON)


def test_sc04_last_failure_posix_protected_from_l0_mutation(tmp_path: Path):
    '''SC-04: .scratchpad/last_failure.posix is protected from L0 file writes and shell mutation.'''
    ws = _make_subproject(tmp_path / 'sub_lf')
    lf = ws / '.scratchpad' / 'last_failure.posix'
    w_dec = hive_enforcer.check_file_write('write_file', str(lf), {}) or {}
    assert w_dec.get('decision') == 'deny' and w_dec['reason'].startswith(hpm.DEBATE_RECORD_REASON)
    s_dec = hpm.debate_record_shell_violation(f'echo fake > {lf}') or {}
    assert s_dec.get('decision') == 'deny' and s_dec['reason'].startswith(hpm.DEBATE_RECORD_REASON)
