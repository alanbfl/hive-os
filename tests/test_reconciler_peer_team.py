'''Wave P2 Order 2B SC-01..SC-04: Peer Team governance markers (hive_team.py, team/*) in knowledge_linter.py,
hive_os_reconciler.py and l1_post_verify.py across the 5 onboarded subprojects, the stop_sentinel.py reactive
background-task yield, and the QUALITY_BACKLOG.md record of queued EXP-003 and parked Wave P3.'''
from __future__ import annotations

import importlib
import re
import shutil
import sys
from pathlib import Path
from typing import Any, cast

import hive_doctor
import hive_eval_experiment
import hive_team_worktree
import index_builder as ib
import knowledge_linter as kl
import pytest
import telemetry_db
from test_poteto_sprint7 import orders

rc = importlib.import_module('hive_os_reconciler')
pv = importlib.import_module('l1_post_verify')
stop_sentinel = importlib.import_module('stop_sentinel')

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
HIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
KNOWLEDGE = HIVE_ROOT / '.agents' / 'knowledge'
SUBPROJECTS = ('HAOS', 'Omada', 'Baseline', '3d', 'DespiecePRO')
GOVERNANCE_DOCS = ('CLAUDE.md', 'AGENTS.md')
LOOP_DOCS = ('IDEA.md', 'TASKS.md', 'AUDIT.md')
ARTIFACTS = 'Read .scratchpad/l1_orders.txt and write .scratchpad/l1_response.md.\n'
PEER = 'Peer work runs via hive_team.py on team/* branches.\n'
GOOD_CLAUDE = '# Gov\n\n' + ARTIFACTS + PEER
GOOD_AGENTS = '# Map\n\n| Path | Scope |\n| --- | --- |\n| .claude/rules/core.md | src/** |\n' + PEER
DRIFT = 'missing required Peer Team reference: '
MARKER_SCRUB = {'hive_team.py': 'peer tooling', 'team/*': 'peer branches'}
VARIANTS = [(doc, marker) for doc in GOVERNANCE_DOCS for marker in kl.PEER_TEAM_MARKERS]


@pytest.fixture(autouse=True)
def isolate_engine_modules(monkeypatch):
    '''l1_post_verify reloads knowledge_linter into sys.modules; restore the shared engines after every test.'''
    for name in ('knowledge_linter', 'index_builder', 'hive_os_reconciler'):
        if name in sys.modules:
            monkeypatch.setitem(sys.modules, name, sys.modules[name])


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('ascii'))
    return path


def governed(root: Path, claude: str = GOOD_CLAUDE, agents: str = GOOD_AGENTS) -> Path:
    write(root / 'CLAUDE.md', claude)
    write(root / 'AGENTS.md', agents)
    write(root / '.claude' / 'rules' / 'core.md', '# Core\n')
    write(root / 'IDEA.md', '# Idea\n\n## Current Status\n- ok\n')
    write(root / 'TASKS.md', '# Tasks\n\n- [ ] next\n')
    write(root / 'AUDIT.md', '# Audit\n\n- Audit Requirement: green\n')
    return root


def drift_findings(root: Path) -> list[Any]:
    return list(cast(list, rc.reconcile_workspace(str(root), auto_heal=False)['findings']))


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for path in sorted(root.rglob('*')) if path.is_file()}


def live_docs() -> dict[str, bytes]:
    return {str(HIVE_ROOT / name / doc): (HIVE_ROOT / name / doc).read_bytes()
            for name in SUBPROJECTS for doc in GOVERNANCE_DOCS}


def copy_governance(name: str, target: Path) -> Path:
    source = HIVE_ROOT / name
    target.mkdir(parents=True)
    for doc in GOVERNANCE_DOCS + LOOP_DOCS:
        if (source / doc).is_file():
            shutil.copyfile(source / doc, target / doc)
    shutil.copytree(source / '.claude' / 'rules', target / '.claude' / 'rules')
    return target


def scrub(path: Path, marker: str) -> None:
    """Replace every case-insensitive occurrence of marker, with any absolute path prefix, by a neutral phrase."""
    text = path.read_bytes().decode('ascii')
    pattern = re.compile(r'(?:[A-Za-z]:[\\/][\\/\w.-]*[\\/])?' + re.escape(marker), re.I)
    assert pattern.search(text)
    path.write_bytes(pattern.sub(MARKER_SCRUB[marker], text).encode('ascii'))


def stop_payload(**overrides) -> dict:
    data = {'terminationReason': 'NO_TOOL_CALL', 'fullyIdle': True, 'continuationActive': False}
    data.update(overrides)
    return data


def test_sc01_peer_markers_declared_and_linter_lean():
    '''SC-01: PEER_TEAM_MARKERS names hive_team.py and team/*, and knowledge_linter.py stays under 420 lines.'''
    assert kl.PEER_TEAM_MARKERS == ('hive_team.py', 'team/*')
    source = (SCRIPTS_DIR / 'knowledge_linter.py').read_bytes()
    assert len(source.splitlines()) < 420 and b'\r' not in source and source.decode('ascii')


def test_sc01_synthetic_workspace_with_peer_markers_is_healthy(tmp_path):
    '''SC-01: CLAUDE.md and AGENTS.md declaring both markers plus the session artifacts pass and are HEALTHY.'''
    root = governed(tmp_path / 'Proj')
    assert kl.check_claude_protocol(str(root / 'CLAUDE.md')) == [] and kl.check_agents_md(str(root)) == []
    assert kl.lint_workspace(str(root))['verdict'] == 'PASS'
    outcome = rc.reconcile_workspace(str(root), auto_heal=False)
    assert (outcome['state'], outcome['findings'], outcome['healed']) == ('HEALTHY', [], [])


@pytest.mark.parametrize('name', SUBPROJECTS)
def test_sc01_live_subprojects_are_healthy_and_upgraded(name):
    '''SC-01: each live onboarded subproject is HEALTHY under --no-heal and its CLAUDE.md and AGENTS.md carry the
    Peer Team workflow within budget (ASCII, LF, CLAUDE.md < 200 lines, AGENTS.md < 4096 bytes, no frontmatter).'''
    root = HIVE_ROOT / name
    before = live_docs()
    outcome = rc.reconcile_workspace(str(root), auto_heal=False)
    assert (outcome['state'], outcome['findings'], outcome['healed']) == ('HEALTHY', [], [])
    assert live_docs() == before
    for doc in GOVERNANCE_DOCS:
        raw = (root / doc).read_bytes()
        text = raw.decode('ascii').lower()
        assert b'\r' not in raw and all(marker in text for marker in kl.PEER_TEAM_MARKERS)
        assert 'l1_orders.txt' in text and 'l1_response.md' in text and 'discuss' in text
    assert len((root / 'CLAUDE.md').read_bytes().splitlines()) < 200
    agents = (root / 'AGENTS.md').read_bytes()
    assert len(agents) < kl.AGENTS_MAX_BYTES and not agents.startswith(b'---')


def test_sc01_live_doctor_passes_all_five_subprojects():
    '''SC-01: live hive_doctor.run_doctor audits the 5 onboarded subprojects with score 1.0, PASS, and empty findings.'''
    before = live_docs()
    onboarded = {row[0] for row in ib.subproject_rows(str(HIVE_ROOT)) if row[1] == 'ONBOARDED'}
    assert onboarded == set(SUBPROJECTS)
    report = hive_doctor.run_doctor(str(HIVE_ROOT), str(Path.home()))
    assert (report['exit_code'], report['score'], report['verdict']) == (0, 1.0, 'PASS')
    assert report['subprojects_checked'] == len(SUBPROJECTS) and report['findings'] == []
    assert live_docs() == before


@pytest.mark.parametrize('overrides', ({'fullyIdle': False}, {'executionNum': 1}, {'continuationActive': True}))
def test_sc01_sc02_stop_sentinel_yields_allow_without_telemetry(overrides):
    '''SC-01/SC-02: fullyIdle false, integer executionNum > 0, or continuationActive true allow at once and record
    zero PEER_DEBATE_MISSED rows, so background tasks sleep without a Stop loop.'''
    assert stop_sentinel.yields_at_once(stop_payload(**overrides)) is True
    assert stop_sentinel.decide(stop_payload(**overrides)) == {'decision': 'allow'}
    assert telemetry_db.get_peer_events(event_type='PEER_DEBATE_MISSED') == []


def test_sc02_bare_workspace_is_noop(tmp_path):
    '''SC-02: a bare workspace without governance files yields zero AGENTS.md and protocol findings.'''
    assert kl.check_agents_md(str(tmp_path)) == []
    assert kl.check_claude_protocol(str(tmp_path / 'CLAUDE.md')) == []
    assert list(tmp_path.iterdir()) == []


def test_sc02_healthy_reconcile_no_heal_mutates_nothing(tmp_path):
    '''SC-02: reconcile --no-heal on a HEALTHY upgraded workspace exits 0 with zero findings and zero writes.'''
    root = governed(tmp_path / 'Proj')
    before = snapshot(root)
    assert rc.main(['reconcile', str(root), '--no-heal']) == 0
    assert rc.reconcile_workspace(str(root), auto_heal=False)['findings'] == []
    assert snapshot(root) == before


@pytest.mark.parametrize('doc, marker', VARIANTS)
def test_sc03_missing_marker_is_drift_upgrade_required_and_post_verify_error(tmp_path, doc, marker):
    '''SC-03: dropping one Peer Team marker from CLAUDE.md or AGENTS.md, with l1_orders.txt and l1_response.md
    present, is one PROTOCOL_DRIFT, UPGRADE_REQUIRED, and one PostVerifyError on that target.'''
    root = governed(tmp_path / 'Proj')
    scrub(root / doc, marker)
    assert 'l1_orders.txt' in (root / 'CLAUDE.md').read_text(encoding='ascii')
    outcome = rc.reconcile_workspace(str(root), auto_heal=False)
    assert (outcome['state'], outcome['missing']) == ('UPGRADE_REQUIRED', [])
    assert [(item.file, item.code, item.message) for item in drift_findings(root)] == [
        (str(root / doc), 'PROTOCOL_DRIFT', DRIFT + marker)]
    records = pv.verify_targets(str(root), orders(root / doc))
    assert [(record['file'], record['error_type'], record['message']) for record in records] == [
        (str(root / doc), 'PostVerifyError', DRIFT + marker)]


def test_sc03_both_docs_missing_both_markers_report_four_findings(tmp_path):
    '''SC-03: CLAUDE.md and AGENTS.md without any Peer Team marker yield 4 PROTOCOL_DRIFT findings in order.'''
    root = governed(tmp_path / 'Proj', '# Gov\n\n' + ARTIFACTS, GOOD_AGENTS.replace(PEER, ''))
    found = [(Path(item.file).name, item.message) for item in drift_findings(root)]
    assert found == [(doc, DRIFT + marker) for doc in ('AGENTS.md', 'CLAUDE.md') for marker in kl.PEER_TEAM_MARKERS]


@pytest.mark.parametrize('execution_num', (True, 0, -2, '1'))
def test_sc03_non_integer_execution_num_does_not_yield(execution_num):
    '''SC-03: bool True, zero, negative, and string executionNum on fullyIdle true are not continuation turns.'''
    assert stop_sentinel.is_continuation(execution_num) is False
    assert stop_sentinel.yields_at_once(stop_payload(executionNum=execution_num)) is False


@pytest.mark.parametrize('name', SUBPROJECTS)
@pytest.mark.parametrize('doc, marker', VARIANTS)
def test_sc04_scrubbed_copy_emits_exact_posix_drift(tmp_path, name, doc, marker):
    '''SC-04: scrubbing one marker from a temporary copy of a live subproject yields the exact POSIX
    PATH:1:1: [PROTOCOL_DRIFT] diagnostic naming the marker, and the live project is not mutated.'''
    before = live_docs()
    copy = copy_governance(name, tmp_path / name)
    assert rc.reconcile_workspace(str(copy), auto_heal=False)['state'] == 'HEALTHY'
    scrub(copy / doc, marker)
    outcome = rc.reconcile_workspace(str(copy), auto_heal=False)
    assert outcome['state'] == 'UPGRADE_REQUIRED'
    assert outcome['posix'] == ['%s:1:1: [PROTOCOL_DRIFT] %s%s' % (copy / doc, DRIFT, marker)]
    assert live_docs() == before


def test_sc04_backlog_records_exp003_and_parked_wave_p3():
    '''SC-04: QUALITY_BACKLOG.md carries queued EXP-003 before the Parked Gaps heading and Wave P3 / Gap A under
    it, pure ASCII LF; EXPERIMENTS.md holds only hive_eval.py ledger entries and no hand-written EXP-003.'''
    raw = (KNOWLEDGE / 'QUALITY_BACKLOG.md').read_bytes()
    assert b'\r' not in raw and raw.decode('ascii') and len(raw.splitlines()) < 500
    text = raw.decode('ascii')
    parked = text.index('## Parked Gaps')
    exp = text.index('EXP-003 (queued)')
    assert exp < parked and 'hive_eval.py experiment open' in text and 'PEER_DEBATE_MISSED' in text
    assert all(name in text[exp:parked] for name in ('HAOS', 'Omada', 'Baseline', 'Sonnet 5.5', 'Opus 5.5'))
    wave = text.index('Wave P3 / Gap A')
    assert wave > parked and 'choice 3B' in text[wave:] and 'CODE_EXTENSIONS' in text[wave:]
    for extension in ('.yaml', '.yml', '.json', '.toml', '.cfg', '.sh'):
        assert '`%s`' % extension in text[wave:]
    ledger = (KNOWLEDGE / 'EXPERIMENTS.md').read_text(encoding='ascii').splitlines()
    entries = [line for line in ledger if line.startswith('- [')]
    assert entries and all(hive_eval_experiment.ENTRY_RE.match(line) for line in entries)
    assert not any('EXP-003' in line for line in ledger if not hive_eval_experiment.ENTRY_RE.match(line))


def test_sc04_targets_are_ascii_lf_and_under_budget():
    '''SC-04: the Python targets and the onboarder skill stay pure ASCII, LF only, and under 500 lines.'''
    skill = Path.home() / '.gemini' / 'config' / 'skills' / 'project-onboarder' / 'SKILL.md'
    assert stop_sentinel.__file__ is not None
    for path in (Path(stop_sentinel.__file__), SCRIPTS_DIR / 'knowledge_linter.py', Path(__file__), skill):
        raw = path.read_bytes()
        assert b'\r' not in raw and raw.decode('ascii') and len(raw.splitlines()) < 500, path
    text = skill.read_text(encoding='ascii')
    assert all(marker in text for marker in ('hive_team.py', 'team/*', 'l1_orders.txt', 'l1_response.md'))
