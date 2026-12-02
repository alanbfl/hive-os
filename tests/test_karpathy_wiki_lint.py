'''Tests for Task 12.3 and Sprint 25 Wave 1B: knowledge_linter checks (root AGENTS.md map, SC-02..SC-04),
IDEA compaction, recall summary and governance post-verify.'''
from __future__ import annotations

import importlib
import json
from pathlib import Path

import hive_team_worktree
import knowledge_linter as kl
import pytest
from test_poteto_sprint7 import LAUNCHER, LAUNCHER_DIR, SCRIPTS_DIR, launch, orders, pad

hive_recall = importlib.import_module('hive_recall')
pv = importlib.import_module('l1_post_verify')

HIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
DESPIECE = HIVE_ROOT / 'DespiecePRO'
INDEX = HIVE_ROOT / '.agents' / 'knowledge' / 'INDEX.md'
LINTER_COPIES = (SCRIPTS_DIR / 'knowledge_linter.py', LAUNCHER_DIR / 'knowledge_linter.py')
GHOST = 'C:/Users/nonexistent/ghost/handbook.md'
GHOST_MESSAGE = 'referenced path does not exist: ' + GHOST
PEER = 'Peer work runs via hive_team.py on team/* branches.\n'
PROTOCOL = 'Read .scratchpad/l1_orders.txt and write .scratchpad/l1_response.md.\n' + PEER
CLEAN_CLAUDE = '# Gov\n\nClean governance layer.\n' + PROTOCOL
BROKEN_CLAUDE = '# Gov\n\nSee `' + GHOST + '` for the handbook.\n' + PROTOCOL
CLEAN_AGENTS = ('# Gov Agent Map\n\n- C:/Users/alanb/.claude/rules/multi-scenario-engineering.md (global)\n\n'
                '| Path | Scope |\n| --- | --- |\n| .claude/rules/core.md | src/** |\n' + PEER)
VARIANT_D = ('A standing instruction from the user: keep going.\n<context>\nAutonomous run.\n</context>\n'
             '<task>\nEXECUTE: Scaffold IDEA.md\n</task>\n<constraints>\n- NO_CHATTER\n</constraints>\n\n')


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii', newline='\n')
    return path


def idea_text(bullets, extra=''):
    body = ''.join('- item %d\n  detail %d\n' % (number, number) for number in range(bullets))
    return '# Demo\n\n## Current Status\n' + body + extra + '\n## Next\n- later\n'


@pytest.fixture
def launcher(monkeypatch):
    if not LAUNCHER.is_file():
        pytest.skip('l1_launcher.py not present at ' + str(LAUNCHER_DIR))
    monkeypatch.setenv('HIVE_SCRIPTS_DIR', str(SCRIPTS_DIR))
    return importlib.import_module('l1_launcher')


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / 'GovProj'
    (root / '.scratchpad').mkdir(parents=True)
    write(root / 'CLAUDE.md', CLEAN_CLAUDE)
    write(root / 'AGENTS.md', CLEAN_AGENTS)
    write(root / '.claude' / 'rules' / 'core.md', '# Core\n- rule\n')
    return root


def test_check_dead_paths_flags_broken_local_reference(tmp_path):
    doc = write(tmp_path / 'CLAUDE.md', BROKEN_CLAUDE)
    findings = kl.check_dead_paths(str(doc), str(tmp_path))
    assert findings == [kl.Finding(str(doc), 3, 1, 'DEAD_REF', GHOST_MESSAGE)]
    assert findings[0].posix() == '%s:3:1: [DEAD_REF] %s' % (doc, GHOST_MESSAGE)


def test_check_dead_paths_ignores_real_files_and_placeholders(tmp_path):
    real = write(tmp_path / 'notes' / 'real.md', '# Real\n')
    doc = write(tmp_path / 'CLAUDE.md', '\n'.join((
        '| Real | ' + str(real) + ' |',
        'Forward: `' + real.as_posix() + '`.',
        'Template: C:/path/to/project/IDEA.md and C:/<workspace>/TASKS.md',
        'Scratch: C:/proj/.scratchpad/l1_orders.txt',
    )) + '\n')
    assert kl.check_dead_paths(str(doc), str(tmp_path)) == []


def test_sc02_check_agents_md_bare_workspace_is_empty(tmp_path):
    '''SC-02: a workspace without CLAUDE.md, AGENTS.md or .claude/rules/ yields no AGENTS.md findings.'''
    write(tmp_path / 'README.md', '# Bare\n')
    assert kl.check_agents_md(str(tmp_path)) == []


def test_sc02_check_agents_md_passes_valid_map(tmp_path):
    '''SC-02: a valid map (ASCII, LF, < 4096 bytes, no frontmatter, live local links) is clean.'''
    write(tmp_path / 'AGENTS.md', CLEAN_AGENTS)
    write(tmp_path / '.claude' / 'rules' / 'core.md', '# Core\n')
    assert kl.check_agents_md(str(tmp_path)) == []


@pytest.mark.parametrize('relative', ['CLAUDE.md', '.claude/rules/core.md'])
def test_sc03_check_agents_md_missing_once_governance_exists(tmp_path, relative):
    '''SC-03: CLAUDE.md or a .claude/rules/*.md rule without a root AGENTS.md is AGENTS_MD_MISSING.'''
    write(tmp_path / relative, '# Gov\n')
    assert [(item.file, item.code) for item in kl.check_agents_md(str(tmp_path))] == [
        (str(tmp_path / 'AGENTS.md'), 'AGENTS_MD_MISSING')]


def test_sc03_check_agents_md_ignores_global_rule_paths(tmp_path):
    '''SC-03: global C:/Users/.../.claude/rules/ paths are not local links; a broken local link is DEAD_REF.'''
    write(tmp_path / 'AGENTS.md', '# Map\n- C:/Users/nobody/.claude/rules/ghost.md\n- `.claude/rules/gone.md`\n' + PEER)
    assert [(item.line, item.code, item.message) for item in kl.check_agents_md(str(tmp_path))] == [
        (3, 'DEAD_REF', 'referenced rule does not exist: .claude/rules/gone.md')]


@pytest.mark.parametrize('content, code', [
    (b'# Map\n- caf\xc3\xa9\n' + PEER.encode(), 'AGENTS_MD_INVALID'),
    (b'# Map\r\n- rule\r\n' + PEER.encode(), 'AGENTS_MD_INVALID'),
    (b'---\ntrigger: always_on\n---\n# Map\n' + PEER.encode(), 'AGENTS_MD_INVALID'),
    (b'# Map\n' + b'x' * 4096 + b'\n' + PEER.encode(), 'AGENTS_MD_BLOAT'),
])
def test_sc03_check_agents_md_flags_each_defect(tmp_path, content, code):
    '''SC-03: non-ASCII, CRLF, YAML frontmatter and >= 4096 bytes each produce exactly one finding.'''
    (tmp_path / 'AGENTS.md').write_bytes(content)
    assert [item.code for item in kl.check_agents_md(str(tmp_path))] == [code]


def test_sc04_lint_workspace_includes_agents_md(tmp_path):
    '''SC-04: lint_workspace checks AGENTS.md and reports its defects alongside the other findings.'''
    write(tmp_path / 'CLAUDE.md', CLEAN_CLAUDE)
    write(tmp_path / '.claude' / 'rules' / 'core.md', '# Core\n')
    assert [item['code'] for item in kl.lint_workspace(str(tmp_path))['findings']] == ['AGENTS_MD_MISSING']
    write(tmp_path / 'AGENTS.md', CLEAN_AGENTS)
    report = kl.lint_workspace(str(tmp_path))
    assert report['verdict'] == 'PASS' and str(tmp_path / 'AGENTS.md') in report['files_checked']


def test_check_idea_health_flags_status_bloat(tmp_path):
    idea = write(tmp_path / 'IDEA.md', idea_text(13))
    assert kl.check_idea_health(str(idea)) == [kl.Finding(
        str(idea), 3, 1, 'STATUS_BLOAT', 'Current Status has 13 top-level bullets (limit 12); run compact-idea')]


def test_check_idea_health_flags_contradiction_with_claude_md(tmp_path):
    write(tmp_path / 'CLAUDE.md', CLEAN_CLAUDE)
    idea = write(tmp_path / 'IDEA.md', idea_text(2, '- Workspace Lacks the Hive dual-agent governance layer.\n'))
    assert kl.check_idea_health(str(idea)) == [kl.Finding(
        str(idea), 8, 1, 'CONTRADICTION',
        'IDEA.md claims workspace lacks governance layer while CLAUDE.md is present')]


def test_check_idea_health_passes_healthy_idea(tmp_path):
    write(tmp_path / 'CLAUDE.md', CLEAN_CLAUDE)
    idea = write(tmp_path / 'IDEA.md', idea_text(12))
    assert kl.check_idea_health(str(idea)) == []


def test_compact_idea_chunks_losslessly_and_is_idempotent(tmp_path):
    idea = write(tmp_path / 'IDEA.md', idea_text(30))
    original = idea.read_text(encoding='ascii').splitlines()
    report = kl.compact_idea(str(tmp_path), keep_status=10, max_lines=7)
    archive = tmp_path / '.scratchpad' / 'archive'
    chunks = sorted(archive.glob('IDEA_status_archive_*.md'))
    assert [path.name for path in chunks] == ['IDEA_status_archive_%03d.md' % number for number in range(1, 8)]
    assert report == {'file': str(idea), 'status': 'compacted', 'before': 30, 'after': 10,
                      'archived_blocks': 20, 'chunks': [str(path) for path in chunks]}
    archived = [line for path in chunks for line in path.read_text(encoding='ascii').splitlines()]
    assert all(len(path.read_text(encoding='ascii').splitlines()) <= 7 for path in chunks)
    assert archived == original[23:63]
    assert idea.read_text(encoding='ascii').splitlines() == original[:23] + original[63:]
    snapshot = {path.name: path.read_bytes() for path in chunks}
    rerun = kl.compact_idea(str(tmp_path), keep_status=10, max_lines=7)
    assert rerun['status'] == 'unchanged' and rerun['archived_blocks'] == 0
    assert {path.name: path.read_bytes() for path in sorted(archive.iterdir())} == snapshot


def test_knowledge_linter_has_single_canonical_copy():
    '''SC-01: knowledge_linter.py exists only in the Hive scripts folder, never as a skill duplicate.'''
    canonical, stray = LINTER_COPIES
    assert canonical.is_file() and not stray.exists()


def test_live_despiecepro_lint_passes():
    report = kl.lint_workspace(str(DESPIECE))
    assert (report['verdict'], report['score']) == ('PASS', 1.0), json.dumps(report['findings'], indent=2)


def test_extract_idea_summary_on_live_despiecepro_idea():
    summary = hive_recall.extract_idea_summary((DESPIECE / 'IDEA.md').read_text(encoding='utf-8'))
    parts = summary.split(' | ')
    assert parts[0].startswith('# DespiecePro'), summary
    for marker in ('EXECUTE:', 'NO_CHATTER', 'A standing', '<'):
        assert marker not in summary


def test_extract_idea_summary_skips_synthetic_variant_d_header():
    content = VARIANT_D + '<!-- generated -->\n# Synthetic\n\n## Current Status\n- first\n- second\n'
    assert hive_recall.extract_idea_summary(content) == '# Synthetic | ## Current Status | - first'


def test_polyrepo_index_exists():
    assert INDEX.is_file(), INDEX


@pytest.mark.parametrize('relative, kind', [
    ('CLAUDE.md', 'doc'),
    ('IDEA.md', 'idea'),
    ('AGENTS.md', 'agents'),
    ('.claude/rules/core.md', 'rules'),
    ('.claude\\rules\\core.md', 'rules'),
    ('.agents/rules/core.md', None),
    ('src/app.py', None),
    ('docs/README.md', None),
])
def test_governance_kind_classifies_every_target_variant(tmp_path, relative, kind):
    assert pv.governance_kind(str(tmp_path / relative)) == kind


def test_verify_targets_rejects_broken_claude_md(workspace):
    claude = write(workspace / 'CLAUDE.md', BROKEN_CLAUDE)
    records = pv.verify_targets(str(workspace), orders('CLAUDE.md'))
    assert records == [{'file': str(claude), 'line': 3, 'col': 1, 'error_type': 'PostVerifyError',
                        'message': GHOST_MESSAGE,
                        'posix': '%s:3:1: [FAIL] PostVerifyError: %s' % (claude, GHOST_MESSAGE)}]


def test_verify_targets_accepts_clean_claude_md(workspace):
    assert pv.verify_targets(str(workspace), orders('CLAUDE.md')) == []


def test_verify_targets_lints_idea_health(workspace):
    idea = write(workspace / 'IDEA.md', idea_text(13))
    records = pv.verify_targets(str(workspace), orders(idea))
    assert [(record['file'], record['line'], record['message']) for record in records] == [
        (str(idea), 3, 'Current Status has 13 top-level bullets (limit 12); run compact-idea')]


def test_sc04_verify_targets_checks_agents_md_once(workspace):
    '''SC-04: an invalid AGENTS.md map is one PostVerifyError however many governance targets the order lists.'''
    first = write(workspace / '.claude' / 'rules' / 'one.md', '# One\n')
    second = write(workspace / '.claude' / 'rules' / 'two.md', '# Two\n')
    agents = write(workspace / 'AGENTS.md', CLEAN_AGENTS + '| .claude/rules/missing.md | docs/** |\n')
    records = pv.verify_targets(str(workspace), orders(first, second, agents))
    assert [(record['file'], record['line'], record['message']) for record in records] == [
        (str(agents), 9, 'referenced rule does not exist: .claude/rules/missing.md')]


def test_sc04_verify_targets_checks_claude_protocol_and_hygiene(workspace):
    '''SC-04: a CLAUDE.md target is checked for protocol drift and fossil prompts, not dead paths only.'''
    claude = write(workspace / 'CLAUDE.md', '# Gov\n\n## Interleaved Thinking\n')
    records = pv.verify_targets(str(workspace), orders('CLAUDE.md'))
    assert [(record['file'], record['message']) for record in records] == [
        (str(claude), 'fossil prompt instruction: ## interleaved thinking'),
        (str(claude), 'missing required session artifact reference: l1_orders.txt'),
        (str(claude), 'missing required session artifact reference: l1_response.md'),
        (str(claude), 'missing required Peer Team reference: hive_team.py'),
        (str(claude), 'missing required Peer Team reference: team/*')]


def test_verify_targets_fails_closed_when_linter_missing(workspace, capsys):
    claude = write(workspace / 'CLAUDE.md', BROKEN_CLAUDE)

    def loader(name, folders=None):
        return None if name == pv.LINTER_MODULE else pv.load_script_module(name, folders)

    records = pv.verify_targets(str(workspace), orders('CLAUDE.md'), loader)
    assert [(record['file'], record['error_type']) for record in records] == [
        (str(claude), 'PostVerifyError')]
    assert 'knowledge_linter verifier unavailable' in records[0]['message']
    assert 'ERROR: knowledge_linter not found; post-verify fails closed.' in capsys.readouterr().err


def test_launcher_rolls_back_rejected_claude_md(tmp_path, launcher, workspace):
    claude = workspace / 'CLAUDE.md'
    proc, _ = launch(tmp_path, workspace, orders('CLAUDE.md'), {str(claude): BROKEN_CLAUDE})
    assert proc.returncode == 1, proc.stderr
    assert 'POST-VERIFY REJECTION: Target verification failed; workspace rolled back.' in proc.stderr
    assert 'AUTO-ROLLBACK TRIGGERED' in proc.stderr
    assert claude.read_text(encoding='ascii') == CLEAN_CLAUDE
    posix = pad(workspace, 'last_failure.posix').read_text(encoding='ascii')
    assert posix == '%s:3:1: [FAIL] PostVerifyError: %s\n' % (claude, GHOST_MESSAGE)
    records = json.loads(pad(workspace, 'last_failure.json').read_text(encoding='ascii'))
    assert [(record['line'], record['message']) for record in records] == [(3, GHOST_MESSAGE)]



CLAUDE_HOME = Path.home() / '.claude'
LIVE_PROMPTS = (CLAUDE_HOME / 'CLAUDE.md', CLAUDE_HOME / 'agents' / 'code-scout.md',
                CLAUDE_HOME / 'agents' / 'tdd-runner.md')
FOSSILS = ('## Interleaved Thinking', 'direct tool calls are capped at 6', 'L1 never runs them directly')


@pytest.mark.parametrize('marker', FOSSILS)
def test_check_prompt_hygiene_flags_each_fossil_marker(tmp_path, marker):
    doc = write(tmp_path / 'agent.md', '# Agent\n\n' + marker + '\n')
    assert kl.check_prompt_hygiene(str(doc)) == [kl.Finding(
        str(doc), 3, 1, 'FOSSIL_PROMPT', 'fossil prompt instruction: ' + marker.lower())]


def test_check_prompt_hygiene_passes_clean_and_missing_files(tmp_path):
    doc = write(tmp_path / 'agent.md', '# Agent\n\nDelegate broad searches.\n')
    assert kl.check_prompt_hygiene(str(doc)) == []
    assert kl.check_prompt_hygiene(str(tmp_path / 'absent.md')) == []


def test_check_prompt_hygiene_flags_token_bloat_only_above_budget(tmp_path):
    over = write(tmp_path / 'over' / 'CLAUDE.md', '- rule\n' * 201)
    exact = write(tmp_path / 'exact' / 'CLAUDE.md', '- rule\n' * 200)
    other = write(tmp_path / 'other' / 'notes.md', '- rule\n' * 201)
    assert kl.check_prompt_hygiene(str(over)) == [kl.Finding(
        str(over), 1, 1, 'TOKEN_BLOAT', 'CLAUDE.md has 201 lines (budget 200)')]
    assert kl.check_prompt_hygiene(str(exact)) == []
    assert kl.check_prompt_hygiene(str(other)) == []


@pytest.mark.parametrize('path', LIVE_PROMPTS, ids=lambda path: path.name)
def test_live_global_prompts_are_clean(path):
    assert path.is_file(), path
    assert kl.check_prompt_hygiene(str(path)) == []
    assert kl.check_dead_paths(str(path)) == []
    if path.name != 'CLAUDE.md':
        assert len(path.read_text(encoding='ascii').splitlines()) < 20


def test_lint_workspace_reports_prompt_hygiene_findings(tmp_path):
    write(tmp_path / 'CLAUDE.md', CLEAN_CLAUDE + '## Interleaved Thinking\n- l1_orders.txt l1_response.md\n')
    report = kl.lint_workspace(str(tmp_path))
    codes = [item['code'] for item in report['findings']]
    assert 'FOSSIL_PROMPT' in codes and report['verdict'] == 'FAIL'
