'''Tests for Task 13.1 and Sprint 25 Wave 1B: knowledge_linter PROTOCOL_DRIFT and AGENTS_MD_* findings, and the
Hive OS Layer 0 reconciler (SC-02 UNONBOARDED never healed, SC-04 invalid AGENTS.md is UPGRADE_REQUIRED).'''
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import hive_team_worktree
import knowledge_linter as kl
import pytest

rc = importlib.import_module('hive_os_reconciler')

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
HIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
LIVE_INDEX = HIVE_ROOT / '.agents' / 'knowledge' / 'INDEX.md'
LAUNCHER_DIR = Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts'
PEER = 'Peer work runs via hive_team.py on team/* branches.\n'
ARTIFACTS = 'Read .scratchpad/l1_orders.txt and write .scratchpad/l1_response.md.\n' + PEER
GOOD_CLAUDE = '# Gov\n\n' + ARTIFACTS
GHOST = 'C:/Users/nonexistent/ghost/handbook.md'
MISSING = 'missing required session artifact reference: '
GOOD_AGENTS = '# Map\n\n| Path | Scope |\n| --- | --- |\n| .claude/rules/core.md | src/** |\n' + PEER


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('ascii'))
    return path


def reconcile(workspace: str, **options: Any) -> dict[str, Any]:
    return rc.reconcile_workspace(workspace, **options)


def drift(path: Path) -> list[tuple[int, str]]:
    return [(item.line, item.message) for item in kl.check_claude_protocol(str(path))]


def governed(root: Path, claude: str = GOOD_CLAUDE) -> Path:
    write(root / 'CLAUDE.md', claude)
    write(root / 'AGENTS.md', GOOD_AGENTS)
    write(root / '.claude' / 'rules' / 'core.md', '# Core\n')
    write(root / 'IDEA.md', '# Idea\n\n## Current Status\n- ok\n')
    write(root / 'TASKS.md', '# Tasks\n\n- [ ] next\n')
    write(root / 'AUDIT.md', '# Audit\n\n- Audit Requirement: green\n')
    return root


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for path in sorted(root.rglob('*')) if path.is_file()}


def assert_clean_text(path: Path) -> None:
    data = path.read_bytes()
    assert data and all(byte < 128 for byte in data) and b'\r' not in data


def test_protocol_flags_variant_d_wrappers(tmp_path):
    text = ('A standing instruction from the user: go.\n<context>\nrun\n</context>\n<task>\nx\n</task>\n'
            '<constraints>\n- NO_CHATTER\n</constraints>\n' + ARTIFACTS)
    found = drift(write(tmp_path / 'CLAUDE.md', text))
    assert [line for line, _ in found] == [1, 2, 5, 8]
    assert all(message.startswith('raw Variant D envelope wrapper: ') for _, message in found)


def test_protocol_flags_obsolete_order_flow_markers(tmp_path):
    found = drift(write(tmp_path / 'CLAUDE.md', '# Gov\n\nInbox: TASKS.md\nStatus: STATUS.md\n' + ARTIFACTS))
    assert found == [(3, 'obsolete order flow marker: inbox: tasks.md'),
                     (4, 'obsolete order flow marker: status: status.md')]


@pytest.mark.parametrize('present, absent', [
    (['l1_orders.txt'], ['l1_response.md']),
    (['l1_response.md'], ['l1_orders.txt']),
    ([], ['l1_orders.txt', 'l1_response.md']),
])
def test_protocol_flags_missing_session_artifacts(tmp_path, present, absent):
    found = drift(write(tmp_path / 'CLAUDE.md', '# Gov\n\nSee ' + ' '.join(present) + '.\n' + PEER))
    assert found == [(1, MISSING + name) for name in absent]


def test_protocol_passes_live_despiecepro_and_absent_file(tmp_path):
    assert kl.check_claude_protocol(str(HIVE_ROOT / 'DespiecePRO' / 'CLAUDE.md')) == []
    assert kl.check_claude_protocol(str(tmp_path / 'absent.md')) == []


def test_lint_workspace_reports_protocol_drift(tmp_path):
    write(tmp_path / 'CLAUDE.md', '# Gov\n')
    report = kl.lint_workspace(str(tmp_path))
    assert report['verdict'] == 'FAIL'
    assert [item['code'] for item in report['findings']] == ['AGENTS_MD_MISSING'] + ['PROTOCOL_DRIFT'] * 4


def test_knowledge_linter_single_canonical_copy():
    '''SC-01: knowledge_linter.py lives only in the Hive scripts folder, pure ASCII LF under 420 lines.'''
    source = (SCRIPTS_DIR / 'knowledge_linter.py').read_bytes()
    assert not (LAUNCHER_DIR / 'knowledge_linter.py').exists()
    assert len(source.splitlines()) < 420 and b'\r' not in source and max(source) < 128


def test_heal_compacts_bloated_audit(tmp_path):
    root = governed(tmp_path / 'Proj')
    sections = ''.join('## Run %03d\n' % run + ''.join('- check %d.%d\n' % (run, step) for step in range(8))
                       for run in range(60))
    audit = write(root / 'AUDIT.md', '# Audit\n\n- Audit Requirement: green\n\n' + sections)
    assert rc.count_lines(str(audit)) >= 450
    outcome = reconcile(str(root))
    assert 'loop_compacted' in outcome['healed'] and rc.count_lines(str(audit)) < 450
    assert_clean_text(audit)


def test_heal_compacts_bloated_idea_status(tmp_path):
    root = governed(tmp_path / 'Proj')
    idea = write(root / 'IDEA.md', '# Idea\n\n## Current Status\n' + ''.join('- step %d\n' % n for n in range(15)))
    outcome = reconcile(str(root))
    assert 'idea_compacted' in outcome['healed'] and outcome['state'] == 'HEALTHY'
    assert kl.check_idea_health(str(idea)) == []
    archives = sorted((root / '.scratchpad' / 'archive').glob('IDEA_status_archive_*.md'))
    assert archives
    for path in [idea, *archives]:
        assert_clean_text(path)


@pytest.mark.parametrize('dropped', ['CLAUDE.md', 'AGENTS.md', '.claude/rules/core.md'])
def test_sc02_unonboarded_skips_heal_with_zero_mutations(tmp_path, dropped):
    '''SC-02: auto_heal=True on an UNONBOARDED workspace returns healed=[] and leaves every byte on disk unchanged.'''
    hive = tmp_path / 'hive'
    write(hive / 'INFRASTRUCTURE.yml', '# synthetic\n')
    index = write(hive / '.agents' / 'knowledge' / 'INDEX.md', 'stale\n')
    root = governed(hive / 'Proj')
    write(root / 'IDEA.md', '# Idea\n\n## Current Status\n' + ''.join('- step %d\n' % n for n in range(15)))
    write(root / 'AUDIT.md', '# Audit\n\n' + ''.join('- Audit Requirement: line %d\n' % n for n in range(460)))
    (root / dropped).unlink()
    before = snapshot(hive)
    outcome = reconcile(str(root), auto_heal=True)
    assert (outcome['state'], outcome['healed'], outcome['findings']) == ('UNONBOARDED', [], [])
    assert outcome['missing'] == [dropped if dropped != '.claude/rules/core.md' else '.claude/rules/']
    assert snapshot(hive) == before and index.read_bytes() == b'stale\n'
    assert not (root / '.agents').exists() and not (root / '.scratchpad').exists()


@pytest.mark.parametrize('agents, code', [
    ('# Map\n' + 'x' * 4096 + '\n' + PEER, 'AGENTS_MD_BLOAT'),
    ('---\ntrigger: always_on\n---\n# Map\n' + PEER, 'AGENTS_MD_INVALID'),
    ('# Map\r\n- rule\r\n' + PEER, 'AGENTS_MD_INVALID'),
    ('# Map\n- `.claude/rules/ghost.md`\n' + PEER, 'DEAD_REF'),
])
def test_sc04_invalid_agents_md_is_upgrade_required(tmp_path, agents, code):
    '''SC-04: an AGENTS.md defect classifies an onboarded workspace UPGRADE_REQUIRED with one POSIX finding.'''
    root = governed(tmp_path / 'Proj')
    write(root / 'AGENTS.md', agents)
    outcome = reconcile(str(root))
    assert (outcome['state'], outcome['missing'], outcome['healed']) == ('UPGRADE_REQUIRED', [], [])
    assert [item.code for item in outcome['findings']] == [code]
    assert outcome['posix'][0].startswith(str(root / 'AGENTS.md') + ':') and ': [%s] ' % code in outcome['posix'][0]


def test_heal_refreshes_stale_index_only_inside_synthetic_hive(tmp_path):
    live_before = LIVE_INDEX.read_bytes()
    hive = tmp_path / 'hive'
    write(hive / 'INFRASTRUCTURE.yml', '# synthetic\n')
    root = governed(hive / 'Proj')
    index = write(hive / '.agents' / 'knowledge' / 'INDEX.md', 'stale\n')
    assert rc.find_hive_root(str(root)) == str(hive)
    first = reconcile(str(root))
    assert 'index_refreshed' in first['healed'] and index.read_bytes() != b'stale\n'
    assert_clean_text(index)
    assert 'index_refreshed' not in reconcile(str(root))['healed']
    assert LIVE_INDEX.read_bytes() == live_before


def test_outside_hive_never_touches_live_index(tmp_path):
    live_before = LIVE_INDEX.read_bytes()
    root = governed(tmp_path / 'Proj')
    assert rc.find_hive_root(str(root)) is None
    outcome = reconcile(str(root))
    assert (outcome['state'], outcome['healed']) == ('HEALTHY', [])
    assert LIVE_INDEX.read_bytes() == live_before


def test_state_root(tmp_path):
    write(tmp_path / 'INFRASTRUCTURE.yml', '# synthetic\n')
    for target in (tmp_path, tmp_path / 'absent'):
        outcome = reconcile(str(target))
        assert (outcome['state'], outcome['missing'], outcome['healed'], outcome['findings']) == ('ROOT', [], [], [])


def test_state_unonboarded(tmp_path):
    root = tmp_path / 'Proj'
    write(root / 'CLAUDE.md', GOOD_CLAUDE)
    outcome = reconcile(str(root))
    assert (outcome['state'], outcome['findings']) == ('UNONBOARDED', [])
    assert outcome['missing'] == ['AGENTS.md', '.claude/rules/', 'IDEA.md', 'TASKS.md', 'AUDIT.md']
    assert sorted(path.name for path in root.rglob('*')) == ['CLAUDE.md']


@pytest.mark.parametrize('claude, code', [
    ('# Gov\n\nSee `' + GHOST + '`.\n' + ARTIFACTS, 'DEAD_REF'),
    ('<task>\n' + ARTIFACTS, 'PROTOCOL_DRIFT'),
])
def test_state_upgrade_required(tmp_path, claude, code):
    outcome = reconcile(str(governed(tmp_path / 'Proj', claude)))
    assert (outcome['state'], outcome['missing']) == ('UPGRADE_REQUIRED', [])
    assert [item.code for item in outcome['findings']] == [code]
    assert outcome['posix'] == [item.posix() for item in outcome['findings']]


def test_state_healthy(tmp_path):
    root = governed(tmp_path / 'Proj')
    outcome = reconcile(str(root))
    assert (outcome['state'], outcome['missing'], outcome['healed']) == ('HEALTHY', [], [])
    assert (outcome['findings'], outcome['posix']) == ([], [])
    assert not (root / '.agents').exists()


def test_cli_exit_codes_and_no_heal(tmp_path, capsys):
    healthy = governed(tmp_path / 'Good')
    assert rc.main(['reconcile', str(healthy), '--json']) == 0
    assert '"state": "HEALTHY"' in capsys.readouterr().out
    pending = governed(tmp_path / 'Pending')
    idea = write(pending / 'IDEA.md', '# Idea\n\n## Current Status\n' + ''.join('- step %d\n' % n for n in range(15)))
    before = idea.read_bytes()
    assert rc.main(['reconcile', str(pending), '--no-heal']) == 1
    out = capsys.readouterr().out
    assert '[STATUS_BLOAT]' in out and '[UPGRADE_REQUIRED]' in out
    assert idea.read_bytes() == before
    bare = tmp_path / 'Bare'
    write(bare / 'CLAUDE.md', GOOD_CLAUDE)
    assert rc.main(['reconcile', str(bare)]) == 1
    assert '[UNONBOARDED]' in capsys.readouterr().out
    assert rc.main(['reconcile', str(tmp_path / 'absent')]) == 0
    assert '[ROOT]' in capsys.readouterr().out
