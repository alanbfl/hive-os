'''Tests for Task 14.3: hive_doctor.py read-only dual-agent OS diagnostics.'''
from __future__ import annotations

import importlib
import json
import shutil
import sys
from pathlib import Path

import pytest

import hive_doctor
import hive_team_worktree
import index_builder
import knowledge_linter

hive_os_reconciler = importlib.import_module('hive_os_reconciler')

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
LIVE_ROOT = hive_team_worktree.primary_root(SCRIPTS_DIR).parent
SESSION_NOTE = ('Orders arrive in .scratchpad/l1_orders.txt; results go to .scratchpad/l1_response.md.\n'
                'Peer work runs via hive_team.py on team/* branches.\n')
RULE_TEXT = '# Core\n\nKeep modules small.\n'
SKILL_NATIVE = ('l1_launcher.py', 'l1_order_enricher.py', 'l1_post_verify.py', 'l1_pre_tool_hook.py',
                'l1_recovery_diff.py', 'l1_stop_hook.py', 'snapshot_manager.py')


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('ascii'))


def onboard(folder: Path, claude_text: str) -> None:
    write(folder / 'CLAUDE.md', claude_text)
    for name in ('IDEA.md', 'TASKS.md', 'AUDIT.md'):
        write(folder / name, '# ' + name + '\n')
    write(folder / 'AGENTS.md', '# Map\n\n| Path | Scope |\n| --- | --- |\n| .claude/rules/core.md | src/** |\n' + SESSION_NOTE)
    write(folder / '.claude' / 'rules' / 'core.md', RULE_TEXT)


def settings_doc(hooks_dir: Path) -> dict:
    def entry(script):
        return [{'hooks': [{'type': 'command', 'command': 'python ' + (hooks_dir / script).as_posix()}]}]
    return {'effortLevel': 'high', 'modelSettings': {'claude-opus-5-5': {'effortLevel': 'high'}},
            'permissions': {'deny': list(hive_doctor.CRITICAL_DENY_RULES)},
            'hooks': {'PreToolUse': [dict(entry('l1_pre_tool_hook.py')[0], matcher='Read|Edit|Write|Bash')],
                      'Stop': entry('l1_stop_hook.py')}}


class Eco:
    def __init__(self, base: Path):
        self.root, self.home = base / 'hive', base / 'home'
        self.skill = self.home.joinpath(*hive_doctor.SKILL_SCRIPTS_REL)
        self.settings = self.home / '.claude' / 'settings.json'
        write(self.root / 'INFRASTRUCTURE.yml', 'nodes:\n')
        (self.root / 'scripts').mkdir(parents=True)
        for name in hive_doctor.CANONICAL_TOOLS:
            shutil.copyfile(SCRIPTS_DIR / name, self.root / 'scripts' / name)
        for script in ('l1_pre_tool_hook.py', 'l1_stop_hook.py'):
            write(self.skill / script, 'HOOK = 1\n')
        write(self.home / '.claude' / 'CLAUDE.md', '# Global\n\n' + SESSION_NOTE)
        write(self.home / '.claude' / 'agents' / 'scout.md', '# Scout\n\nRead files.\n')
        write(self.home / '.claude' / 'rules' / 'craft.md', RULE_TEXT)
        self.save(settings_doc(self.skill))
        onboard(self.root / 'Alpha', '# Alpha\n\n' + SESSION_NOTE)
        write(self.root / 'Loose' / 'README.md', '# Not onboarded\n')
        self.reindex()

    def save(self, data: dict) -> None:
        write(self.settings, json.dumps(data, indent=2) + '\n')

    def data(self) -> dict:
        return json.loads(self.settings.read_text(encoding='ascii'))

    def reindex(self) -> None:
        skills = self.home.joinpath(*hive_doctor.SKILLS_REL)
        assert index_builder.run(str(self.root), False, str(skills))['exit_code'] == 0

    def run(self, subprojects: bool = True) -> dict:
        return hive_doctor.run_doctor(str(self.root), str(self.home), check_subprojects=subprojects)


def codes(report: dict) -> list:
    return sorted({line.split('[', 1)[1].split(']', 1)[0] for line in report['findings']})


@pytest.fixture
def eco(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'path', list(sys.path))
    return Eco(tmp_path)


def test_engines_are_the_shared_modules(eco):
    assert hive_doctor.load_engines(str(eco.root), str(eco.home)) == (
        knowledge_linter, index_builder, hive_os_reconciler)


def test_healthy_ecosystem_passes(eco, capsys):
    assert hive_doctor.main(['--root', str(eco.root), '--home', str(eco.home), '--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report) == {'root', 'home', 'score', 'verdict', 'exit_code', 'subprojects_checked', 'checks',
                           'findings'}
    assert (report['findings'], report['score'], report['verdict'], report['exit_code']) == ([], 1.0, 'PASS', 0)
    assert report['subprojects_checked'] == 1
    assert {item['verdict'] for item in report['checks'].values()} == {'PASS'}


def test_deprecated_write_deny_rule(eco):
    data = eco.data()
    data['permissions']['deny'].append('Write(**/.ssh/**)')
    eco.save(data)
    report = eco.run()
    assert codes(report) == ['INVALID_DENY_RULE'] and report['score'] == 0.9 and report['exit_code'] == 1


@pytest.mark.parametrize('rule', hive_doctor.CRITICAL_DENY_RULES)
def test_missing_critical_deny_rule(eco, rule):
    data = eco.data()
    data['permissions']['deny'].remove(rule)
    eco.save(data)
    report = eco.run()
    assert codes(report) == ['MISSING_DENY_RULE'] and rule in report['findings'][0]


@pytest.mark.parametrize('mutate', ('top', 'model', 'absent'))
def test_suboptimal_effort(eco, mutate):
    data = eco.data()
    if mutate == 'top':
        data['effortLevel'] = 'medium'
    elif mutate == 'model':
        data['modelSettings']['claude-opus-5-5']['effortLevel'] = 'low'
    else:
        data = {key: value for key, value in data.items() if key not in ('effortLevel', 'modelSettings')}
    eco.save(data)
    assert codes(eco.run()) == ['SUBOPTIMAL_EFFORT']


@pytest.mark.parametrize('event, script', hive_doctor.REQUIRED_HOOKS)
def test_dead_hook_path_then_missing_hook(eco, event, script):
    (eco.skill / script).unlink()
    eco.reindex()
    assert codes(eco.run()) == ['DEAD_HOOK_PATH']
    data = eco.data()
    data['hooks'].pop(event)
    eco.save(data)
    report = eco.run()
    assert codes(report) == ['MISSING_HOOK'] and event in report['findings'][0]


@pytest.mark.parametrize('content, code', (('{bad', 'INVALID_SETTINGS_JSON'), ('[]', 'INVALID_SETTINGS_JSON'),
                                           ('', 'MISSING_SETTINGS')))
def test_settings_structure(eco, content, code):
    if content:
        write(eco.settings, content + '\n')
    else:
        eco.settings.unlink()
    assert codes(eco.run()) == [code]


@pytest.mark.parametrize('relative', ('CLAUDE.md', 'agents/scout.md', 'rules/craft.md'))
def test_fossil_prompt(eco, relative):
    marker = knowledge_linter.FOSSIL_MARKERS[0]
    target = eco.home / '.claude' / relative
    write(target, target.read_text(encoding='ascii') + marker.title() + '\n')
    report = eco.run()
    assert codes(report) == ['FOSSIL_PROMPT'] and str(target) in report['findings'][0]


def test_token_bloat(eco):
    write(eco.home / '.claude' / 'CLAUDE.md', SESSION_NOTE * 201)
    assert codes(eco.run()) == ['TOKEN_BLOAT']


def tree(eco) -> dict:
    return {str(path): path.read_bytes() for base in (eco.root, eco.home) for path in base.rglob('*')
            if path.is_file() and '__pycache__' not in path.parts}


def test_sc01_live_skill_holds_only_native_scripts():
    '''SC-01: the live l1-order-compiler skill holds the 7 native scripts; the 14 canonical tools live in scripts.'''
    live = Path(hive_doctor.HOME).joinpath(*hive_doctor.SKILL_SCRIPTS_REL)
    assert sorted(path.name for path in live.glob('*.py')) == sorted(SKILL_NATIVE)
    assert len(hive_doctor.CANONICAL_TOOLS) == 14 and not set(SKILL_NATIVE) & set(hive_doctor.CANONICAL_TOOLS)
    assert all((SCRIPTS_DIR / name).is_file() for name in hive_doctor.CANONICAL_TOOLS)


def test_sc02_healthy_single_source_is_read_only(eco):
    '''SC-02: a healthy single-source ecosystem yields zero findings and mutates no file on disk.'''
    before = tree(eco)
    report = eco.run()
    assert report['findings'] == [] and report['exit_code'] == 0 and report['score'] == 1.0
    assert report['checks']['canonical_tools'] == {'verdict': 'PASS', 'findings': 0}
    assert 'mirror_parity' not in report['checks'] and tree(eco) == before


@pytest.mark.parametrize('name', hive_doctor.CANONICAL_TOOLS)
def test_sc03_stray_duplicate_mirror(eco, name):
    '''SC-03: a stray copy of any canonical tool in the l1-order-compiler skill emits STRAY_DUPLICATE_MIRROR.'''
    shutil.copyfile(SCRIPTS_DIR / name, eco.skill / name)
    report = eco.run()
    assert codes(report) == ['STRAY_DUPLICATE_MIRROR'] and report['findings'][0].startswith(str(eco.skill / name))
    assert report['exit_code'] == 1 and report['checks']['canonical_tools'] == {'verdict': 'FAIL', 'findings': 1}


@pytest.mark.parametrize('name', hive_doctor.CANONICAL_TOOLS)
def test_sc04_missing_canonical_tool(eco, name):
    '''SC-04: removing any canonical tool from hive_root/scripts emits MISSING_CANONICAL_TOOL with exit 1.'''
    source = eco.root / 'scripts' / name
    source.unlink()
    eco.reindex()
    report = eco.run()
    assert codes(report) == ['MISSING_CANONICAL_TOOL'] and report['findings'][0].startswith(str(source))
    assert report['exit_code'] == 1


def test_sc04_moved_tool_reports_missing_and_stray(eco):
    '''SC-04: a tool moved from scripts into the skill reports MISSING_CANONICAL_TOOL and STRAY_DUPLICATE_MIRROR.'''
    shutil.move(str(eco.root / 'scripts' / 'hive_eval.py'), str(eco.skill / 'hive_eval.py'))
    eco.reindex()
    assert codes(eco.run()) == ['MISSING_CANONICAL_TOOL', 'STRAY_DUPLICATE_MIRROR']


def test_stale_index(eco):
    index = eco.root.joinpath(*index_builder.INDEX_REL)
    write(index, index.read_text(encoding='ascii') + 'stale\n')
    report = eco.run()
    assert codes(report) == ['INDEX_DRIFT'] and str(index) in report['findings'][0]


def test_index_over_budget(eco, monkeypatch):
    monkeypatch.setattr(index_builder, 'LINE_BUDGET', 5)
    assert codes(eco.run()) == ['INDEX_BUDGET']


def test_unhealthy_onboarded_fails_and_unonboarded_is_skipped(eco):
    onboard(eco.root / 'Beta', '# Beta without session artifacts\n')
    eco.reindex()
    before = {path: path.read_bytes() for path in (eco.root / 'Beta').rglob('*') if path.is_file()}
    report = eco.run()
    assert codes(report) == ['PROTOCOL_DRIFT'] and report['subprojects_checked'] == 2
    assert all(str(eco.root / 'Beta') in line for line in report['findings'])
    assert not any('Loose' in line for line in report['findings'])
    assert before == {path: path.read_bytes() for path in (eco.root / 'Beta').rglob('*') if path.is_file()}


def test_subproject_drift_fallback(eco, monkeypatch):
    def unhealthy(workspace, auto_heal=True, hive_root=None):
        assert auto_heal is False
        return {'state': 'UPGRADE_REQUIRED', 'posix': []}
    monkeypatch.setattr(hive_os_reconciler, 'reconcile_workspace', unhealthy)
    assert codes(eco.run()) == ['SUBPROJECT_DRIFT']


def test_no_subprojects_flag_skips_audit(eco, capsys):
    onboard(eco.root / 'Beta', '# Beta without session artifacts\n')
    eco.reindex()
    assert hive_doctor.main(['--root', str(eco.root), '--home', str(eco.home), '--no-subprojects', '--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['subprojects_checked'] == 0 and report['checks']['onboarded_subprojects']['verdict'] == 'SKIPPED'


def test_text_output_lists_findings_then_summary(eco, capsys):
    (eco.skill / 'l1_stop_hook.py').unlink()
    eco.reindex()
    assert hive_doctor.main(['--root', str(eco.root), '--home', str(eco.home)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert '[DEAD_HOOK_PATH]' in lines[0]
    assert lines[-1] == str(eco.root) + ':1:1: [FAIL] score=0.9 findings=1'


def test_score_floors_at_zero(eco):
    eco.save(dict(eco.data(), permissions={'deny': ['Write(**/x%d)' % index for index in range(12)]}))
    report = eco.run()
    assert report['score'] == 0.0 and len(report['findings']) > 10


def test_invalid_root_exits_two(tmp_path, capsys):
    missing = tmp_path / 'absent'
    assert hive_doctor.main(['--root', str(missing), '--home', str(tmp_path), '--json']) == 2
    report = json.loads(capsys.readouterr().out)
    assert report['exit_code'] == 2 and '[INVALID_ROOT]' in report['findings'][0]


def test_live_hive_root_passes(capsys):
    assert hive_doctor.main(['--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert Path(report['root']) == LIVE_ROOT
    assert (report['exit_code'], report['score'], report['verdict'], report['findings']) == (0, 1.0, 'PASS', [])
