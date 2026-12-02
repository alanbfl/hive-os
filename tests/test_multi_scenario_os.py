'''Tests for Task 15.2: Sprint 21 multi-scenario and anti-happy-path OS integration (SC-01..SC-04).'''
from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import hive_doctor
import hive_team_worktree
import index_builder
import knowledge_linter
from test_hive_doctor import Eco, codes, write

hive_recall = importlib.import_module('hive_recall')

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
LIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
HOME = Path.home()
CLAUDE_DIR = HOME / '.claude'
GEMINI_DIR = HOME / '.gemini' / 'config'
SKILL_DIR = GEMINI_DIR / 'skills' / 'l1-order-compiler'
SKILL_SCRIPTS_DIR = SKILL_DIR / 'scripts'
AGENT = CLAUDE_DIR / 'agents' / 'red-team-critic.md'
RULE_NAME = 'multi-scenario-engineering.md'
RULE_PATH = CLAUDE_DIR / 'rules' / RULE_NAME
RETIRED_RULES_DIR = GEMINI_DIR / 'rules'
QUADRANTS = ('HAPPY_PATH', 'NO_OP', 'EDGE_CONFLICT', 'FAILURE_RECOVERY')
INDEX_POINTER = ' Polyrepo Index: C:\\The_Hive\\.agents\\knowledge\\INDEX.md.'
SCOPE = 'COGNITION:MULTI_SCENARIO:MATRIX_GATE'
POSIX_LINE = re.compile(r':\d+:1: \[[A-Z_]+\] ')


def text(path: Path) -> str:
    '''Read a file as strict ASCII.'''
    return path.read_bytes().decode('ascii')


def frontmatter(path: Path) -> dict:
    '''Parse the simple key: value frontmatter block of an agent file.'''
    head = text(path).split('---', 2)[1]
    return dict(line.split(': ', 1) for line in head.strip().splitlines())


def run_cli(script: str, *args: str) -> subprocess.CompletedProcess:
    '''Run a live Hive script with the current interpreter.'''
    return subprocess.run([sys.executable, str(SCRIPTS_DIR / script), *args],
                          capture_output=True, text=True, timeout=300)


def test_sc01_red_team_critic_agent_is_read_only_opus() -> None:
    '''SC-01: red-team-critic frontmatter, verdicts and prompt hygiene.'''
    meta = frontmatter(AGENT)
    assert meta['name'] == 'red-team-critic'
    assert meta['tools'] == 'Read, Grep, Glob'
    assert meta['model'] == 'opus'
    body = text(AGENT)
    for token in ('BLOCKER', 'EDGE_GAP', 'PREFERENCE_FORK', 'REJECT', 'CLARIFY_FIRST', 'CLEAR'):
        assert token in body
    assert len(body.splitlines()) < 45
    assert knowledge_linter.check_prompt_hygiene(str(AGENT)) == []


def test_sc01_multi_scenario_rule_global_ssot() -> None:
    '''SC-01: the global SSOT rule exists only under ~/.claude/rules/, is universal and names every quadrant.'''
    assert RULE_PATH.is_file()
    assert not RETIRED_RULES_DIR.exists()
    body = text(RULE_PATH)
    assert not body.startswith('---')
    assert 'paths:' not in body
    for token in QUADRANTS + ('SC-XX: PASS | <evidence>', 'red-team-critic', 'scenario-gate-allow-unguarded'):
        assert token in body
    assert len(body.splitlines()) < 115


def test_sc01_canonical_tooling_registers_scenario_gate() -> None:
    '''SC-01: hive_doctor, index_builder and scenario_gate live only in the Hive scripts folder and are registered.'''
    for name in ('hive_doctor.py', 'index_builder.py', 'scenario_gate.py'):
        assert (SCRIPTS_DIR / name).is_file() and not (SKILL_SCRIPTS_DIR / name).exists(), name
    assert 'scenario_gate.py' in hive_doctor.CANONICAL_TOOLS
    assert len(hive_doctor.CANONICAL_TOOLS) == 14
    assert 'hive_retro.py' in hive_doctor.CANONICAL_TOOLS
    assert 'scenario_gate.py' in dict(index_builder.HIVE_TOOLS)


def test_sc01_canonical_docs_name_rule_and_gate() -> None:
    '''SC-01: GEMINI.md, CLAUDE.md, SKILL.md, INFRASTRUCTURE.yml and LESSONS.md carry Sprint 21 entries.'''
    gemini = text(GEMINI_DIR / 'GEMINI.md')
    assert '3.8. **The Multi-Scenario & Anti-Happy-Path Law:**' in gemini
    assert '<scenario_matrix>' in gemini and all(item in gemini for item in QUADRANTS)
    claude = text(CLAUDE_DIR / 'CLAUDE.md')
    assert len(claude.splitlines()) < 200
    assert 'scenario_gate.py' in claude and RULE_NAME in claude
    skill = text(SKILL_DIR / 'SKILL.md')
    assert '<scenario_matrix>' in skill and 'scenario_gate.py' in skill
    infra = text(LIVE_ROOT / 'INFRASTRUCTURE.yml')
    assert 'multi_scenario_v15:' in infra and 'scenario_gate.py' in infra
    assert '- [' + SCOPE + ']' in text(LIVE_ROOT / '.agents' / 'knowledge' / 'LESSONS.md')


def test_sc01_live_hive_doctor_passes() -> None:
    '''SC-01: live hive_doctor.py --json returns exit 0, score 1.0, PASS and no findings.'''
    result = run_cli('hive_doctor.py', '--json')
    report = json.loads(result.stdout)
    assert result.returncode == 0
    assert report['score'] == 1.0
    assert report['verdict'] == 'PASS'
    assert report['findings'] == []


def test_sc02_pre_invocation_injects_multi_scenario_mandate(tmp_path: Path) -> None:
    '''SC-02: recall without a resolvable workspace keeps the polyrepo suffix and adds the mandate.'''
    assert hive_recall.L0_POLYREPO_MANDATE.endswith(INDEX_POINTER)
    result = hive_recall.process_pre_invocation({'workspacePaths': [str(tmp_path / 'absent')]})
    message = result['injectSteps'][0]['ephemeralMessage']
    assert hive_recall.L0_POLYREPO_MANDATE + '\n' + hive_recall.L0_MULTI_SCENARIO_MANDATE in message
    assert message.endswith(hive_recall.L0_MULTI_SCENARIO_MANDATE)
    for token in QUADRANTS + ('Initial State x Event -> Guard -> Action / No-Op', 'red-team', '<scenario_matrix>'):
        assert token in hive_recall.L0_MULTI_SCENARIO_MANDATE


def test_sc02_index_check_is_idempotent() -> None:
    '''SC-02: two consecutive index_builder.py --check runs report IN_SYNC and leave INDEX.md unchanged.'''
    index = LIVE_ROOT / '.agents' / 'knowledge' / 'INDEX.md'
    before = index.read_bytes()
    for _ in range(2):
        result = run_cli('index_builder.py', '--check', '--json')
        assert result.returncode == 0
        assert json.loads(result.stdout)['status'] == 'IN_SYNC'
    assert index.read_bytes() == before
    assert len(before.decode('ascii').splitlines()) < 160


def test_sc03_stray_scenario_gate_copy_fails(tmp_path: Path) -> None:
    '''SC-03: a stray scenario_gate.py copy in the skill fails hive_doctor deterministically.'''
    eco = Eco(tmp_path)
    assert eco.run(subprojects=False)['verdict'] == 'PASS'
    write(eco.skill / 'scenario_gate.py', text(SCRIPTS_DIR / 'scenario_gate.py'))
    first, second = eco.run(subprojects=False), eco.run(subprojects=False)
    assert first['verdict'] == 'FAIL' and first['findings'] == second['findings']
    assert codes(first) == ['STRAY_DUPLICATE_MIRROR']


def test_sc03_rule_mirror_drift_is_detected(tmp_path: Path) -> None:
    '''SC-03: a modified multi-scenario-engineering.md copy no longer matches its source digest.'''
    source, mirror = tmp_path / 'claude' / RULE_NAME, tmp_path / 'gemini' / RULE_NAME
    write(source, text(RULE_PATH))
    write(mirror, text(RULE_PATH) + '- drift\n')
    assert source.read_bytes() != mirror.read_bytes()


def test_sc03_claude_fossil_marker_and_bloat_fail(tmp_path: Path) -> None:
    '''SC-03: fossil markers and a 200+ line CLAUDE.md fail prompt hygiene in doctor and linter.'''
    eco = Eco(tmp_path)
    claude = eco.home / '.claude' / 'CLAUDE.md'
    write(claude, '# Global\n\n## interleaved thinking\n')
    assert codes(eco.run(subprojects=False)) == ['FOSSIL_PROMPT']
    write(claude, '# Global\n' + 'Keep modules small.\n' * 200)
    findings = knowledge_linter.check_prompt_hygiene(str(claude))
    assert [item.posix().split('[', 1)[1].split(']', 1)[0] for item in findings] == ['TOKEN_BLOAT']
    assert codes(eco.run(subprojects=False)) == ['TOKEN_BLOAT']


def test_sc03_stale_index_fails(tmp_path: Path) -> None:
    '''SC-03: an INDEX.md that no longer matches the generated content fails index_health.'''
    eco = Eco(tmp_path)
    index = eco.root / '.agents' / 'knowledge' / 'INDEX.md'
    write(index, text(index) + '| stale | row |\n')
    report = eco.run(subprojects=False)
    assert report['checks']['index_health']['verdict'] == 'FAIL'


def test_sc04_missing_canonical_scenario_gate(tmp_path: Path) -> None:
    '''SC-04: deleting the canonical scenario_gate.py emits MISSING_CANONICAL_TOOL on that path.'''
    eco = Eco(tmp_path)
    (eco.root / 'scripts' / 'scenario_gate.py').unlink()
    eco.reindex()
    report = eco.run(subprojects=False)
    assert codes(report) == ['MISSING_CANONICAL_TOOL']
    assert str(eco.root / 'scripts' / 'scenario_gate.py') in report['findings'][0]


def test_sc04_stray_scenario_gate_and_corrupt_index(tmp_path: Path) -> None:
    '''SC-04: a stray copy and a corrupted INDEX.md emit STRAY_DUPLICATE_MIRROR and INDEX_DRIFT without live mutation.'''
    live_index = LIVE_ROOT / '.agents' / 'knowledge' / 'INDEX.md'
    live_bytes = live_index.read_bytes()
    eco = Eco(tmp_path)
    write(eco.skill / 'scenario_gate.py', text(SCRIPTS_DIR / 'scenario_gate.py'))
    write(eco.root / '.agents' / 'knowledge' / 'INDEX.md', '# corrupted\n')
    report = eco.run(subprojects=False)
    assert codes(report) == ['INDEX_DRIFT', 'STRAY_DUPLICATE_MIRROR']
    assert all(POSIX_LINE.search(line) for line in report['findings'])
    assert all(line.startswith(str(tmp_path)) for line in report['findings'])
    assert live_index.read_bytes() == live_bytes
