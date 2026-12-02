'''Tests for Task 13.3 and Sprint 25 Wave 1B: live Hive OS boot health and the isolated end-to-end OS boot
lifecycle, including atomic Mode 1 onboarding (SC-01), UNONBOARDED no-heal (SC-02), gate conflicts (SC-03) and
recovery diagnostics (SC-04).'''
from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterator, Optional

import hive_team_worktree
import index_builder as ib
import knowledge_linter as kl
import pytest

he = importlib.import_module('hive_enforcer')
hg = importlib.import_module('hive_governance')
rc = importlib.import_module('hive_os_reconciler')
hive_recall = importlib.import_module('hive_recall')
hs = importlib.import_module('hive_sterilization')
pv = importlib.import_module('l1_post_verify')

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
HIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
LIVE_INDEX = HIVE_ROOT / '.agents' / 'knowledge' / 'INDEX.md'
LIVE_SUBPROJECTS = ('3d', 'Baseline', 'DespiecePRO', 'HAOS', 'Omada')
IDEA_TITLES = {
    'Baseline': '# IDEA.md: Baseline Architecture',
    'DespiecePRO': '# DespiecePro - Universal Architectural Surface',
    'HAOS': '# IDEA.md: HAOS Governance',
    'Omada': '# IDEA.md: Omada Local Network Governance',
    '3d': '# IDEA.md: 3D Lab CAD',
}
ARTIFACTS = ('Read .scratchpad/l1_orders.txt and write .scratchpad/l1_response.md.\n'
             'Peer work runs via hive_team.py on team/* branches.\n')
GOOD_CLAUDE = '# Gov\n\n' + ARTIFACTS
GOOD_AGENTS = '# Map\n\n| Path | Scope |\n| --- | --- |\n| .claude/rules/core.md | src/** |\n' + ARTIFACTS
GHOST = 'C:/Users/nonexistent/ghost/handbook.md'
DRIFTED_CLAUDE = '<task>\n# Gov\n\nSee `' + GHOST + '`.\n' + ARTIFACTS
BLOATED_IDEA = '# Idea\n\n## Current Status\n' + ''.join('- step %d\n' % n for n in range(15))
COMMIT = 'git commit -m "wip"'
APP_ORDER = '<task>\nTARGETS:\n- src/app.py\n</task>\n'
CONFIG_ORDER = ('<task>\nUpgrade governance.\nTARGETS:\n- CLAUDE.md\n- AGENTS.md\n- `.claude/rules/core.md`\n</task>\n')
MODE1_FILES = ('CLAUDE.md', 'AGENTS.md', '.claude/rules/core.md')
VAULT = 'VAULT DISTRIBUTION RULE VIOLATION'


@pytest.fixture(autouse=True)
def isolate_engine_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    '''l1_post_verify reloads knowledge_linter into sys.modules; restore the shared engines after every test.'''
    for name in ('knowledge_linter', 'index_builder', 'hive_os_reconciler'):
        if name in sys.modules:
            monkeypatch.setitem(sys.modules, name, sys.modules[name])


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('ascii'))
    return path


def loop_docs(root: Path) -> Path:
    write(root / 'IDEA.md', '# Idea\n\n## Current Status\n- ok\n')
    write(root / 'TASKS.md', '# Tasks\n\n- [ ] next\n')
    write(root / 'AUDIT.md', '# Audit\n\n- Audit Requirement: green\n')
    return root


def governed(root: Path, claude: str = GOOD_CLAUDE) -> Path:
    write(root / 'CLAUDE.md', claude)
    write(root / 'AGENTS.md', GOOD_AGENTS)
    write(root / '.claude' / 'rules' / 'core.md', '# Core\n')
    return loop_docs(root)


def task(*targets: object) -> str:
    return '<task>\nTARGETS:\n' + ''.join('- %s\n' % target for target in targets) + '</task>\n'


def launch(project: Path, orders: str) -> Optional[str]:
    write(project / '.scratchpad' / 'l1_orders.txt', orders)
    cmdline = 'claude --add-dir "%s" -p .scratchpad/l1_orders.txt' % project
    return hg.launch_violation([str(project)], cmdline, str(project))


def run(command: str, cwd: Path) -> object:
    return he.check_run_command({'CommandLine': command, 'Cwd': str(cwd)}, None)


def state(project: Path, hive: Path) -> dict:
    return rc.reconcile_workspace(str(project), auto_heal=False, hive_root=str(hive))


@pytest.fixture
def hive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv('HIVE_ENFORCE_OS_UPGRADE', raising=False)
    root = tmp_path / 'The_Hive'
    write(root / 'INFRASTRUCTURE.yml', '# synthetic\n')
    write(root / '.agents' / 'knowledge' / 'INDEX.md', 'stale\n')
    return root


@pytest.fixture
def live_index_guard() -> Iterator[bytes]:
    before = LIVE_INDEX.read_bytes()
    yield before
    assert LIVE_INDEX.read_bytes() == before


def upgrade_stage(hive: Path) -> Path:
    '''Onboarded project with PROTOCOL_DRIFT, DEAD_REF and a bloated IDEA.md.'''
    project = governed(hive / 'Proj', DRIFTED_CLAUDE)
    write(project / 'IDEA.md', BLOATED_IDEA)
    write(project / 'src' / 'app.py', 'VALUE = 1\n')
    assert rc.find_hive_root(str(project)) == str(hive)
    return project


@pytest.mark.parametrize('name', LIVE_SUBPROJECTS)
def test_live_subproject_boots_healthy(name: str) -> None:
    workspace = HIVE_ROOT / name
    outcome = rc.reconcile_workspace(str(workspace), auto_heal=False)
    assert (outcome['state'], outcome['findings'], outcome['missing']) == ('HEALTHY', [], [])
    assert hg.governance_alert(str(workspace)) is None
    assert hg.commit_violation(COMMIT, str(workspace)) is None
    assert not (workspace / '.agents' / 'rules').exists()


@pytest.mark.parametrize('root', [
    'c' + str(HIVE_ROOT)[1:],
    'C' + str(HIVE_ROOT)[1:],
])
def test_live_index_check_in_sync_for_both_drive_cases(root: str) -> None:
    command = [sys.executable, str(SCRIPTS_DIR / 'index_builder.py'), '--root', root, '--check', '--json']
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(completed.stdout)
    assert (report['status'], report['exit_code'], report['findings']) == ('IN_SYNC', 0, [])


def test_boot_unonboarded_alerts_onboarding(hive: Path, live_index_guard: bytes) -> None:
    project = hive / 'Bare'
    write(project / 'src' / 'app.py', 'VALUE = 1\n')
    outcome = state(project, hive)
    assert outcome['state'] == 'UNONBOARDED'
    assert outcome['missing'] == ['CLAUDE.md', 'AGENTS.md', '.claude/rules/', 'IDEA.md', 'TASKS.md', 'AUDIT.md']
    alert = hg.governance_alert(str(project))
    assert alert is not None and 'ONBOARDING REQUIRED' in alert
    assert hg.ALERT_HEADER in alert and str(project) in alert
    assert 'Missing Components: CLAUDE.md, AGENTS.md, .claude/rules/' in alert


def test_boot_upgrade_required_heals_and_blocks(hive: Path, live_index_guard: bytes) -> None:
    project = upgrade_stage(hive)
    before = state(project, hive)
    assert before['state'] == 'UPGRADE_REQUIRED'
    assert {item.code for item in before['findings']} >= {'PROTOCOL_DRIFT', 'DEAD_REF'}
    alert = hg.governance_alert(str(project))
    assert alert is not None and 'OS UPGRADE REQUIRED' in alert
    assert alert.startswith(hg.UPGRADE_HEADER) and hg.UPGRADE_DIRECTIVE in alert
    assert kl.check_idea_health(str(project / 'IDEA.md')) == []
    assert sorted((project / '.scratchpad' / 'archive').glob('IDEA_status_archive_*.md'))
    assert not (project / '.agents').exists()
    assert (hive / '.agents' / 'knowledge' / 'INDEX.md').read_bytes() != b'stale\n'
    after = state(project, hive)
    assert after['state'] == 'UPGRADE_REQUIRED'
    assert sorted({item.code for item in after['findings']}) == ['DEAD_REF', 'PROTOCOL_DRIFT']
    denied = launch(project, APP_ORDER)
    assert denied is not None and denied.startswith(hg.UPGRADE_HEAD)
    assert 'src' in denied and 'app.py' in denied
    blocked = hg.commit_violation(COMMIT, str(project))
    assert blocked is not None and blocked.startswith(hg.UPGRADE_HEAD)
    assert 'commit in a workspace with outdated governance' in blocked


def test_boot_remediation_reaches_healthy(hive: Path, live_index_guard: bytes) -> None:
    project = upgrade_stage(hive)
    assert hg.governance_alert(str(project)) is not None
    assert hg.task_targets(CONFIG_ORDER) == ['CLAUDE.md', 'AGENTS.md', '.claude/rules/core.md']
    assert launch(project, CONFIG_ORDER) is None
    retired = launch(project, task('.agents/rules/core.md'))
    assert retired is not None and retired.startswith(hg.UPGRADE_HEAD) and '.agents/rules/core.md' in retired
    write(project / 'CLAUDE.md', GOOD_CLAUDE)
    outcome = state(project, hive)
    assert (outcome['state'], outcome['missing'], outcome['findings']) == ('HEALTHY', [], [])
    assert launch(project, APP_ORDER) is None
    assert hg.commit_violation(COMMIT, str(project)) is None
    assert hg.governance_alert(str(project)) is None


def test_sc01_atomic_mode1_onboarding_end_to_end(hive: Path, live_index_guard: bytes) -> None:
    '''SC-01: UNONBOARDED without .env -> OS helpers allowed, non-helpers denied -> partial Mode 1 denied ->
    atomic Mode 1 allowed -> l1_post_verify PASS -> HEALTHY -> ONBOARDED in index_builder.'''
    project = loop_docs(hive / 'Fresh')
    write(project / 'src' / 'app.py', 'VALUE = 1\n')
    assert not (project / '.env').exists()
    helpers = ['python %s --json' % path for path in hs.APPROVED_HELPER_PATHS]
    helpers += ['python %s reconcile %s --no-heal --json' % (hs.RECONCILER_PATH, project),
                'python -m pytest tests -q', 'pytest -q tests']
    for command in helpers:
        verdict = run(command, project)
        assert VAULT not in str(verdict), command
        assert verdict is None or 'l1_launcher.py' in command, command
    for command in ('python src/app.py', 'docker compose ps',
                    'python %s reconcile %s' % (hs.RECONCILER_PATH, project),
                    'python %s --json; python src/app.py' % hs.APPROVED_HELPER_PATHS[5],
                    'python %s --json && docker ps' % hs.APPROVED_HELPER_PATHS[5]):
        assert VAULT in str(run(command, project)), command
    for partial in (task(project / 'CLAUDE.md'), task(project / '.claude' / 'rules' / 'core.md'),
                    task(project / 'CLAUDE.md', project / '.claude' / 'rules' / 'core.md')):
        reason = launch(project, partial)
        assert reason is not None and reason.startswith(hg.UNCONFIGURED_REASON_HEAD), partial
        assert 'AGENTS.md' in reason and 'one atomic order' in reason
    atomic = task(*(project / name for name in MODE1_FILES))
    assert launch(project, atomic) is None
    write(project / 'CLAUDE.md', GOOD_CLAUDE)
    write(project / 'AGENTS.md', GOOD_AGENTS)
    write(project / '.claude' / 'rules' / 'core.md', '# Core\n')
    assert pv.verify_targets(str(project), atomic) == []
    assert kl.lint_workspace(str(project))['verdict'] == 'PASS'
    assert (state(project, hive)['state'], hg.governance_alert(str(project))) == ('HEALTHY', None)
    assert ('Fresh', 'ONBOARDED') in [row[:2] for row in ib.subproject_rows(str(hive))]


def test_sc02_healthy_workspace_emits_no_alert_and_bare_lint_is_empty(hive: Path, live_index_guard: bytes) -> None:
    '''SC-02: a HEALTHY workspace with a valid root AGENTS.md has zero alerts and findings; a bare one has none.'''
    project = governed(hive / 'Calm')
    assert hg.governance_alert(str(project)) is None
    assert (state(project, hive)['findings'], kl.check_agents_md(str(project))) == ([], [])
    bare = write(hive / 'Bare' / 'notes.txt', 'plain\n').parent
    assert kl.check_agents_md(str(bare)) == []


def test_sc03_partial_or_nested_mode1_targets_are_denied(hive: Path) -> None:
    '''SC-03: nested subdir/AGENTS.md and retired .agents/rules/ targets are APPLICATION, never Mode 1 config.'''
    project = loop_docs(hive / 'Half')
    assert hg.artifact_kind(str(project / 'AGENTS.md'), str(project)) == hg.CONFIG
    for target in ('docs/AGENTS.md', '.agents/rules/core.md'):
        assert hg.artifact_kind(str(project / target), str(project)) == hg.APPLICATION
        reason = launch(project, task(project / 'CLAUDE.md', project / target, project / '.claude' / 'rules' / 'a.md'))
        assert reason is not None and target in reason.replace('\\', '/')
    write(project / 'CLAUDE.md', GOOD_CLAUDE)
    assert hg.missing_claude_config(str(project)) == ['AGENTS.md', '.claude/rules/']
    reason = launch(project, task(project / '.claude' / 'rules' / 'a.md'))
    assert reason is not None and 'missing AGENTS.md' in reason
    assert launch(project, task(project / 'AGENTS.md', project / '.claude' / 'rules' / 'a.md')) is None


@pytest.mark.parametrize('suffix, allowed', [
    (' reconcile C:/The_Hive/3d --no-heal --json', True),
    (' reconcile C:/The_Hive/3d', False),
    (' --no-heal', False),
    (' reconcile C:/The_Hive/3d; echo --no-heal', False),
    (' reconcile C:/The_Hive/3d && echo --no-heal', False),
    (' reconcile C:/The_Hive/3d\necho --no-heal', False),
    (' reconcile C:/The_Hive/3d # --no-heal', False),
])
def test_sc03_read_only_reconciler_sterilization(suffix: str, allowed: bool) -> None:
    '''SC-03: the reconciler runs only as reconcile ... --no-heal inside one shell statement.'''
    verdict = hs.check_terminal_sterilization('python ' + hs.RECONCILER_PATH + suffix)
    assert (verdict is None) is allowed, verdict


@pytest.mark.parametrize('command', [
    'python -B {path} reconcile C:/The_Hive/3d --no-heal',
    'python C:/elsewhere/hive_os_reconciler.py reconcile C:/The_Hive/3d --no-heal',
])
def test_sc03_reconciler_interpreter_options_and_foreign_paths_denied(command: str) -> None:
    '''SC-03: interpreter options or a non-canonical reconciler path never reach the allowlist.'''
    assert hs.check_terminal_sterilization(command.format(path=hs.RECONCILER_PATH)) is not None
    assert len(hs.APPROVED_HELPER_PATHS) == 9
    assert hs.CANONICAL_HELPER_SCRIPTS == ('hive_retro.py', 'hive_doctor.py', 'hive_eval.py', 'hive_arbiter.py',
                                           'hive_team.py')
    skill = [Path(path).name for path in hs.APPROVED_HELPER_PATHS if 'l1-order-compiler' in path]
    assert skill == ['snapshot_manager.py', 'l1_launcher.py']
    assert [Path(path).parent for path in hs.APPROVED_HELPER_PATHS[4:]] == [Path(hs.HIVE_SCRIPTS_DIR)] * 5


def test_sc03_dynamic_rules_load_from_claude_rules(tmp_path: Path) -> None:
    '''SC-03: load_dynamic_rules reads .claude/rules/*.md (heading rules included) and ignores retired .agents/rules/.'''
    base = len(he.load_dynamic_rules(None))
    multi = tmp_path / 'multi'
    specs = (('1.1', 'core_call', r'core_trading_binance/.*\.py'), ('1.2', 'hft_call', r'quant_research/hft_xgboost/.*\.py'),
             ('1.2', 'swing_call', r'quant_research/swing_breakout/.*\.py'), ('1.3', 'vision_call', r'HFT_Vision_CNN/.*\.py'))
    body = ''.join('## %s. Rule\n[ENFORCER_DENY_REGEX_FILETYPES: "%s"]\n[ENFORCER_DENY_REGEX: "%s"]\n\n' % (rid, ft, call)
                   for rid, call, ft in specs)
    write(multi / '.claude' / 'rules' / 'multi.md', '# Multi\n\n' + body)
    write(multi / '.agents' / 'rules' / 'legacy.md', '9.9. Legacy\n[ENFORCER_DENY_REGEX: "legacy_call"]\n')
    pairs = he.load_dynamic_rules(str(multi))[base:]
    assert [(rule['rule_id'], rule['filetypes_pattern']) for rule in pairs] == [
        ('1.1', r'core_trading_binance/.*\.py'), ('1.2', r'quant_research/hft_xgboost/.*\.py'),
        ('1.2', r'quant_research/swing_breakout/.*\.py'), ('1.3', r'HFT_Vision_CNN/.*\.py')]
    write(tmp_path / '.claude' / 'rules' / 'gate.md', '# Gate\n\n## 2.1. Ban\n[ENFORCER_DENY_REGEX: "forbidden_call"]\n')
    write(tmp_path / '.agents' / 'rules' / 'legacy.md', '9.9. Legacy\n[ENFORCER_DENY_REGEX: "legacy_call"]\n')
    loaded = he.load_dynamic_rules(str(tmp_path))[base:]
    assert [(rule['rule_id'], rule['pattern'], rule['filetypes_pattern']) for rule in loaded] == [
        ('2.1', 'forbidden_call', '.*')]


@pytest.mark.parametrize('name', sorted(IDEA_TITLES))
def test_sc04_extract_idea_summary_on_live_ideas(name: str) -> None:
    '''SC-04: bottom HTML-comment, top Variant D and inline XML IDEA.md layouts yield clean titled summaries.'''
    summary = hive_recall.extract_idea_summary((HIVE_ROOT / name / 'IDEA.md').read_text(encoding='utf-8'))
    assert summary.startswith(IDEA_TITLES[name]), summary
    assert '-->' not in summary and '<' not in summary


def test_sc04_invalid_governance_fails_post_verify_and_upgrade(hive: Path, live_index_guard: bytes) -> None:
    '''SC-04: invalid AGENTS.md or CLAUDE.md PROTOCOL_DRIFT -> PostVerifyError records and UPGRADE_REQUIRED.'''
    project = governed(hive / 'Broken')
    write(project / 'AGENTS.md', '---\ntrigger: always_on\n---\n' + GOOD_AGENTS)
    write(project / 'CLAUDE.md', '# Gov\n')
    records = pv.verify_targets(str(project), task(project / 'AGENTS.md', project / 'CLAUDE.md'))
    assert {record['error_type'] for record in records} == {pv.POST_VERIFY_ERROR}
    assert all('[FAIL] PostVerifyError: ' in record['posix'] for record in records)
    outcome = state(project, hive)
    assert outcome['state'] == 'UPGRADE_REQUIRED'
    assert sorted({item.code for item in outcome['findings']}) == ['AGENTS_MD_INVALID', 'PROTOCOL_DRIFT']
    assert all(re.match(r'^.+:\d+:\d+: \[[A-Z_]+\] ', line) for line in outcome['posix'])
