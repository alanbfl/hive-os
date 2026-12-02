'''Tests for scripts/index_builder.py (Sprint 25 Wave 1B: SC-01 ONBOARDED parity, SC-04 partial onboarding).'''
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import hive_team_worktree
import index_builder as ib
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
HIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
STRAY = Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts' / 'index_builder.py'
IPV4 = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
INFRA = '\n'.join((
    '# Infrastructure registry',
    'proxmox_cluster:',
    '  host_ip: 10.20.30.40',
    '  nombre: Proxmox PVE',
    '  ssh_key_path: C:/keys/secret_cluster_key',
    'lxcs:',
    '  - id: 100',
    '    nombre: Pi-Hole (DNS/DHCP)',
    '    ip: 10.20.30.41',
    '    proposito: Local DNS | Adblock',
    '    ssh_key_path: C:/keys/secret_node_key',
    '    servicios:',
    '      - API (Puerto 11434)',
    '    estado: Activo',
    '  - id: 108',
    '    nombre: Oracle',
    '    proposito: Reached at 10.20.30.42 # inline comment',
    '    estado: Inactivo',
    'vms:',
    '  - id: 101',
    '    nombre: HAOS',
    '    proposito: Home automation',
    '    estado: Activo',
    'meta_architecture_v5:',
    '  version: 5',
)) + '\n'
LESSONS = '\n'.join((
    '# Ledger',
    '    - [SPEC:EXAMPLE] 2026-01-01 | indented format sample',
    '- [ZETA:LAST] 2026-01-01 | z',
    '- [ALPHA:FIRST] 2026-01-01 | a',
    '- [ALPHA:FIRST] 2026-01-02 | a again',
)) + '\n'


def touch(path: Path, text: str = '') -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii')


@pytest.fixture()
def hive(tmp_path: Path) -> Path:
    root = tmp_path / 'hive'
    for name in ('CLAUDE.md', 'AGENTS.md', 'IDEA.md', 'TASKS.md', 'AUDIT.md'):
        touch(root / 'Alpha' / name)
    touch(root / 'Alpha' / '.claude' / 'rules' / 'core.md', '# Core\n')
    touch(root / 'Alpha' / 'package.json', json.dumps({'dependencies': {'next': '15.0.0'}}))
    touch(root / 'Beta' / 'CLAUDE.md')
    touch(root / 'Beta' / 'pyproject.toml')
    touch(root / 'Beta' / 'Dockerfile')
    for name in ('.hidden', 'BACKUPS', 'scratch', '_archived_debug_scripts'):
        (root / name).mkdir(parents=True)
    touch(root / 'scripts' / 'telemetry_db.py')
    touch(root / 'loose_file.md')
    touch(root / 'INFRASTRUCTURE.yml', INFRA)
    touch(root / '.agents' / 'knowledge' / 'LESSONS.md', LESSONS)
    return root


@pytest.mark.parametrize('files,expected', [
    ({'next.config.mjs': ''}, 'Next.js'),
    ({'package.json': json.dumps({'devDependencies': {'next': '1'}})}, 'Next.js'),
    ({'package.json': json.dumps({'dependencies': {'react': '1'}})}, 'Node.js'),
    ({'package.json': 'not json'}, 'Node.js'),
    ({'pyproject.toml': ''}, 'Python'),
    ({'requirements.txt': ''}, 'Python'),
    ({'Dockerfile': ''}, 'Docker'),
    ({'docker-compose.yml': ''}, 'Compose'),
    ({'docker-compose.yaml': ''}, 'Compose'),
    ({'requirements.txt': '', 'Dockerfile': '', 'docker-compose.yml': ''}, 'Python + Docker + Compose'),
    ({}, 'none detected'),
])
def test_detect_stack_variants(tmp_path: Path, files: dict, expected: str) -> None:
    for name, text in files.items():
        touch(tmp_path / name, text)
    assert ib.detect_stack(str(tmp_path)) == expected


def test_subprojects_governance_and_exclusions(hive: Path) -> None:
    assert ib.subproject_rows(str(hive)) == [
        ('Alpha', 'ONBOARDED', 'Next.js'),
        ('Beta', 'UNONBOARDED', 'Python + Docker'),
    ]


@pytest.mark.parametrize('dropped', ['AGENTS.md', 'CLAUDE.md', '.claude/rules/core.md'])
def test_sc04_partial_onboarding_is_unonboarded(hive: Path, dropped: str) -> None:
    '''SC-04: missing AGENTS.md, CLAUDE.md or every .claude/rules/*.md rule keeps a project UNONBOARDED.'''
    (hive / 'Alpha' / dropped).unlink()
    touch(hive / 'Alpha' / '.claude' / 'rules' / 'notes.txt', 'not a rule\n')
    assert ib.subproject_rows(str(hive))[0] == ('Alpha', 'UNONBOARDED', 'Next.js')


def test_sc01_onboarding_requires_all_five_files_and_a_rule(hive: Path) -> None:
    '''SC-01: ONBOARDED needs CLAUDE.md, AGENTS.md, IDEA.md, TASKS.md, AUDIT.md and one .claude/rules/*.md rule.'''
    assert ib.GOVERNANCE_FILES == ('CLAUDE.md', 'AGENTS.md', 'IDEA.md', 'TASKS.md', 'AUDIT.md')
    assert ib.has_rules(str(hive / 'Alpha')) and not ib.has_rules(str(hive / 'Beta'))


def test_infrastructure_nodes_omit_ips_and_keys(hive: Path) -> None:
    nodes = ib.parse_infrastructure(str(hive / 'INFRASTRUCTURE.yml'))
    assert [node[0] for node in nodes] == ['LXC 100', 'LXC 108', 'VM 101']
    assert nodes[1][3] == 'Inactivo'
    text = ib.build_index(str(hive), str(hive / 'no_skills'))
    assert not IPV4.search(text)
    assert 'secret_' not in text and 'ssh_key' not in text and 'Puerto' not in text
    assert '| LXC 100 | Pi-Hole (DNS/DHCP) | Local DNS / Adblock | Activo |' in text
    assert '| LXC 108 | Oracle | Reached at [redacted] | Inactivo |' in text


def test_lesson_scopes_sorted_unique_and_unindented(hive: Path) -> None:
    scopes = ib.lesson_scopes(str(hive / '.agents' / 'knowledge' / 'LESSONS.md'))
    assert scopes == ['ALPHA:FIRST', 'ZETA:LAST']


def test_tool_table_lists_only_existing_paths(hive: Path, tmp_path: Path) -> None:
    skills = tmp_path / 'skills'
    touch(skills / 'ast-quality-auditor' / 'scripts' / 'ast_checker.py')
    rows = ib.tool_rows(str(hive), str(skills))
    names = [Path(path).name for path, _ in rows]
    assert names == ['ast_checker.py', 'telemetry_db.py']


def test_render_sections_order_and_empty_sections(tmp_path: Path) -> None:
    text = ib.build_index(str(tmp_path), str(tmp_path / 'none'))
    headings = [line for line in text.splitlines() if line.startswith('#')]
    assert headings == [ib.TITLE, '## Global Meta-Architecture Tooling', '## Subprojects',
                        '## Infrastructure Nodes', '## Active Lesson Scopes']
    assert text.endswith('- none\n') and '\r' not in text


def drive_variants(path: Path) -> tuple:
    return str(path)[:1].lower() + str(path)[1:], str(path)[:1].upper() + str(path)[1:]


@pytest.mark.parametrize('raw,expected', [
    ('c:/hive', 'C:/hive'), ('C:/hive', 'C:/hive'), ('/srv/hive', '/srv/hive'), ('1:/hive', '1:/hive'),
    ('c', 'c'), ('', '')])
def test_normalize_drive_variants(raw: str, expected: str) -> None:
    assert ib.normalize_drive(raw) == expected


@pytest.mark.skipif(sys.platform != 'win32', reason='drive letters exist only on Windows')
def test_drive_letter_case_yields_identical_index(hive: Path, tmp_path: Path) -> None:
    touch(tmp_path / 'skills' / 'ast-quality-auditor' / 'scripts' / 'ast_checker.py')
    lower, upper = drive_variants(hive)
    skills_lower, skills_upper = drive_variants(tmp_path / 'skills')
    assert ib.build_index(lower, skills_lower) == ib.build_index(upper, skills_upper)
    assert ib.run(lower, False, skills_lower)['status'] == 'WRITTEN'
    for root, skills in ((lower, skills_lower), (upper, skills_upper), (lower, skills_upper)):
        report = ib.run(root, True, skills)
        assert (report['status'], report['findings']) == ('IN_SYNC', [])
    assert ib.main(['--root', lower]) == ib.main(['--root', upper, '--check']) == 0


def test_cli_write_then_check_in_sync(hive: Path, capsys: pytest.CaptureFixture) -> None:
    assert ib.main(['--root', str(hive)]) == 0
    index = hive / '.agents' / 'knowledge' / 'INDEX.md'
    raw = index.read_bytes()
    assert b'\r' not in raw and max(raw) < 128
    assert not list(index.parent.glob('.INDEX.*.tmp'))
    assert ib.main(['--root', str(hive), '--check']) == 0
    assert capsys.readouterr().out == ''


def test_cli_check_reports_drift_and_missing(hive: Path, capsys: pytest.CaptureFixture) -> None:
    index = hive / '.agents' / 'knowledge' / 'INDEX.md'
    expected = '%s:1:1: [INDEX_DRIFT] %s\n' % (index, ib.DRIFT_MESSAGE)
    assert ib.main(['--root', str(hive), '--check']) == 1
    assert capsys.readouterr().out == expected
    assert ib.main(['--root', str(hive)]) == 0
    index.write_text(index.read_text(encoding='ascii') + 'stale\n', encoding='ascii')
    assert ib.main(['--root', str(hive), '--check']) == 1
    assert capsys.readouterr().out == expected


def test_cli_invalid_root_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    missing = tmp_path / 'absent'
    assert ib.main(['--root', str(missing), '--json']) == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'INVALID_ROOT'


def test_cli_json_report(hive: Path, capsys: pytest.CaptureFixture) -> None:
    assert ib.main(['--root', str(hive), '--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'WRITTEN'
    assert report['sections']['subprojects'] == 2 and report['sections']['nodes'] == 3
    assert ib.main(['--root', str(hive), '--check', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'IN_SYNC'


def test_line_budget_is_enforced(hive: Path, capsys: pytest.CaptureFixture) -> None:
    for number in range(ib.LINE_BUDGET):
        (hive / ('project_%03d' % number)).mkdir()
    assert ib.main(['--root', str(hive)]) == 1
    assert '[INDEX_BUDGET]' in capsys.readouterr().out
    assert not (hive / '.agents' / 'knowledge' / 'INDEX.md').exists()


def test_real_hive_index_is_in_sync_and_clean(capsys: pytest.CaptureFixture) -> None:
    assert ib.main(['--root', str(HIVE_ROOT), '--check']) == 0
    raw = (HIVE_ROOT / '.agents' / 'knowledge' / 'INDEX.md').read_bytes()
    assert max(raw) < 128 and b'\r' not in raw
    text = raw.decode('ascii')
    assert len(text.splitlines()) < ib.LINE_BUDGET
    assert not IPV4.search(text)
    assert '</constraints>' not in text and 'EXECUTE:' not in text


def test_skill_holds_no_index_builder_duplicate() -> None:
    '''SC-01: index_builder.py lives only in the Hive scripts folder.'''
    assert (SCRIPTS_DIR / 'index_builder.py').is_file() and not STRAY.exists()
