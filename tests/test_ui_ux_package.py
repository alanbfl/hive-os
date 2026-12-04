"""Tests for the Hive Global UI/UX package: quality gate, snapshot auditor, single-source tooling."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import hive_paths

HIVE_DIR = hive_paths.resolve_hive_root(SCRIPTS_DIR)
LAUNCHER_SCRIPTS_DIR = Path.home() / '.gemini' / 'config' / 'skills' / 'l1-order-compiler' / 'scripts'
GATE_PATH = SCRIPTS_DIR / 'ui_quality_gate.py'
AUDITOR_PATH = SCRIPTS_DIR / 'ui_snapshot_auditor.py'
CLAUDE_RULE = Path.home() / '.claude' / 'rules' / 'ui-ux-craft.md'
GEMINI_RULE = Path.home() / '.gemini' / 'config' / 'rules' / 'ui-ux-craft.md'
LESSONS_PATH = HIVE_DIR / '.agents' / 'knowledge' / 'LESSONS.md'
CANONICAL_UI_TOOLS = (GATE_PATH, AUDITOR_PATH)


def load_module(name: str, path: Path) -> ModuleType:
    """Loads a script as a module from its absolute path."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = load_module('ui_quality_gate', GATE_PATH)
auditor = load_module('ui_snapshot_auditor', AUDITOR_PATH)


def rules(violations: list) -> list:
    """Returns the rule ids of a violation list."""
    return [item['rule'] for item in violations]


def run_script(path: Path, *args: str) -> subprocess.CompletedProcess:
    """Runs a script with the current interpreter and captures its output."""
    return subprocess.run([sys.executable, str(path), *args], capture_output=True,
                          text=True, encoding='utf-8', timeout=60)


def write(folder: Path, name: str, text: str) -> Path:
    """Writes a UTF-8 LF fixture file and returns its path."""
    path = folder / name
    with open(path, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    return path


GOOD_CSS = (".btn { transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1); }\n"
            ".btn:hover { opacity: 0.9; }\n.btn:active { transform: scale(0.98); }\n"
            ".btn:focus-visible { outline: 2px solid var(--accent); }\n"
            ".price { font-variant-numeric: tabular-nums; }\n")


@pytest.mark.parametrize('call', ['alert', 'confirm', 'prompt'])
def test_gate_flags_every_native_dialog(call: str) -> None:
    found = gate.scan_text('a.tsx', 'const f = () => window.%s("x");\n' % call)
    assert rules(found) == ['no_native_dialogs']
    assert found[0]['line'] == 1 and found[0]['col'] == 17


@pytest.mark.parametrize('suffix,text', [
    ('a.css', '.card { transition: all 200ms ease; }\n'),
    ('a.css', '.card{transition:all .2s}\n'),
    ('a.tsx', "const s = { transition: 'all 0.2s ease' };\n"),
    ('a.jsx', 'const s = { transition: "all 0.2s" };\n'),
])
def test_gate_flags_transition_all(suffix: str, text: str) -> None:
    assert 'no_slop_transitions' in rules(gate.scan_text(suffix, text))


def test_gate_accepts_explicit_transition() -> None:
    text = "const s = { transition: 'opacity 180ms cubic-bezier(0.16, 1, 0.3, 1)' };\n"
    assert gate.scan_text('a.tsx', text) == []


def test_gate_flags_raw_hex_in_tsx() -> None:
    text = 'const a = <div style={{ color: "#ff0000", background: "#abc", fill: "#11223344" }} />;\n'
    assert rules(gate.scan_text('a.jsx', text)) == ['no_inline_hex_in_tsx'] * 3


def test_gate_hex_allow_marker_and_tokens_are_exempt() -> None:
    text = ('const brand = "#123456"; // ui-gate-allow-hex vendor logo\n'
            'const css = `--accent: #00ff88;`;\n')
    assert gate.scan_text('a.tsx', text) == []


def test_gate_hex_inside_svg_context_is_exempt() -> None:
    text = ('const Icon = () => (\n  <svg viewBox="0 0 10 10">\n'
            '    <path fill="#334455" d="M0 0h10v10z" />\n  </svg>\n);\n'
            'const after = "#ffffff";\n')
    found = gate.scan_text('a.tsx', text)
    assert rules(found) == ['no_inline_hex_in_tsx'] and found[0]['line'] == 6


def test_gate_hex_rule_does_not_apply_to_css() -> None:
    assert gate.scan_text('a.css', '.x { color: #fff; }\n') == []


def test_gate_interactive_states_missing() -> None:
    text = 'button { color: var(--fg); }\n.btn:hover { opacity: 0.9; }\n'
    found = gate.scan_text('a.css', text)
    assert rules(found) == ['interactive_states', 'interactive_states']
    messages = ' '.join(item['message'] for item in found)
    assert ':active' in messages and ':focus-visible' in messages


def test_gate_interactive_states_present() -> None:
    assert 'interactive_states' not in rules(gate.scan_text('a.css', GOOD_CSS))


def test_gate_tabular_nums_missing_and_present() -> None:
    found = gate.scan_text('a.css', '/* kpi */\n.kpi { font-weight: 600; }\n')
    assert rules(found) == ['tabular_nums'] and found[0]['line'] == 2
    assert gate.scan_text('a.css', '.coord { font-variant-numeric: tabular-nums; }\n') == []


def test_gate_scan_paths_walks_directories(tmp_path: Path) -> None:
    write(tmp_path, 'ok.css', GOOD_CSS)
    nested = tmp_path / 'ui'
    nested.mkdir()
    write(nested, 'bad.tsx', 'window.alert("x");\n')
    write(nested, 'notes.txt', 'window.alert("x");\n')
    report = gate.scan_paths([str(tmp_path)])
    assert report['verdict'] == 'FAIL' and report['score'] == 0.5
    assert len(report['results']) == 2


def test_gate_cli_posix_output_and_exit_one(tmp_path: Path) -> None:
    bad = write(tmp_path, 'bad.tsx', 'const x = 1;\nwindow.confirm("go");\n')
    result = run_script(GATE_PATH, str(bad))
    assert result.returncode == 1
    assert '%s:2:1: [UI_GATE] no_native_dialogs:' % bad in result.stdout


def test_gate_cli_json_and_exit_zero(tmp_path: Path) -> None:
    good = write(tmp_path, 'good.css', GOOD_CSS)
    result = run_script(GATE_PATH, str(good), '--json')
    report = json.loads(result.stdout)
    assert result.returncode == 0
    assert report['verdict'] == 'PASS' and report['score'] == 1.0
    assert report['results'] == [{'path': str(good), 'violations': []}]


def test_gate_cli_json_failure_report(tmp_path: Path) -> None:
    bad = write(tmp_path, 'bad.css', '.card { transition: all 1s; }\n')
    report = json.loads(run_script(GATE_PATH, str(bad), '--json').stdout)
    assert report['verdict'] == 'FAIL' and report['score'] == 0.0
    assert report['results'][0]['violations'][0]['rule'] == 'no_slop_transitions'


def test_gate_cli_usage_errors(tmp_path: Path) -> None:
    assert run_script(GATE_PATH).returncode == 2
    missing = run_script(GATE_PATH, str(tmp_path / 'missing.tsx'))
    assert missing.returncode == 2 and '[ERROR]' in missing.stderr


def test_auditor_black_on_white_is_21() -> None:
    assert auditor.contrast_ratio([0, 0, 0], [255, 255, 255]) == pytest.approx(21.0)
    assert auditor.relative_luminance(255, 255, 255) == pytest.approx(1.0)


def test_auditor_low_contrast_fails() -> None:
    pairs = [{'id': 'muted', 'fg': [170, 170, 170], 'bg': [255, 255, 255]},
             {'id': 'body', 'fg': [17, 17, 17], 'bg': [255, 255, 255]}]
    failures = auditor.audit_contrast_pairs(pairs)
    assert [item['id'] for item in failures] == ['muted']
    assert failures[0]['ratio'] < 4.5


def test_auditor_collision_vs_separate_boxes() -> None:
    boxes = [{'id': 'a', 'x': 0, 'y': 0, 'width': 50, 'height': 50},
             {'id': 'b', 'x': 40, 'y': 40, 'width': 50, 'height': 50},
             {'id': 'c', 'x': 90, 'y': 0, 'width': 10, 'height': 10},
             {'id': 'd', 'x': 200, 'y': 200, 'width': 5, 'height': 5}]
    assert auditor.check_bounding_box_collisions(boxes) == [('a', 'b')]


def test_auditor_horizontal_overflow() -> None:
    assert auditor.check_horizontal_overflow(420, 390) is True
    assert auditor.check_horizontal_overflow(390, 390) is False


@pytest.mark.parametrize('device,verdict', [('mobile', 'FAIL'), ('tablet', 'FAIL'), ('desktop', 'PASS')])
def test_auditor_touch_targets_by_device(device: str, verdict: str) -> None:
    report = {'device': device, 'touch_targets': [{'id': 'tiny', 'x': 0, 'y': 0, 'width': 30, 'height': 44}]}
    result = auditor.audit_layout_report(report)
    assert result['verdict'] == verdict
    if verdict == 'FAIL':
        assert result['diagnostics'] == [
            'layout:1:1: [FAIL] touch_target: tiny is 30x44 on %s, minimum 44x44' % device]


def test_auditor_layout_report_scores_checks() -> None:
    report = {'target': 'page', 'viewport': {'name': 'mobile'}, 'scroll_width': 400, 'client_width': 390,
              'boxes': [{'id': 'a', 'x': 0, 'y': 0, 'width': 10, 'height': 10}],
              'touch_targets': [{'id': 'ok', 'x': 0, 'y': 0, 'width': 48, 'height': 48}],
              'contrast_pairs': [{'id': 't', 'fg': [0, 0, 0], 'bg': [255, 255, 255]}]}
    result = auditor.audit_layout_report(report)
    assert result['verdict'] == 'FAIL' and result['score'] == 0.75
    assert result['diagnostics'][0].startswith('page:1:1: [FAIL] horizontal_overflow')


def test_auditor_viewport_matrix_has_six_combos() -> None:
    combos = {(item['name'], item['width'], item['height'], item['color_scheme'])
              for item in auditor.VIEWPORT_MATRIX}
    assert combos == {(name, w, h, scheme) for name, w, h in
                      (('desktop', 1440, 900), ('tablet', 768, 1024), ('mobile', 390, 844))
                      for scheme in ('light', 'dark')}
    assert len(auditor.VIEWPORT_MATRIX) == 6


def test_auditor_audit_json_cli(tmp_path: Path) -> None:
    good = write(tmp_path, 'good.json', json.dumps({'device': 'mobile', 'scroll_width': 390,
                                                    'client_width': 390}))
    bad = write(tmp_path, 'bad.json', json.dumps({'contrast_pairs': [
        {'id': 'ghost', 'fg': [200, 200, 200], 'bg': [255, 255, 255]}]}))
    passed = run_script(AUDITOR_PATH, 'audit-json', str(good), '--json')
    assert passed.returncode == 0 and json.loads(passed.stdout)['verdict'] == 'PASS'
    failed = run_script(AUDITOR_PATH, 'audit-json', str(bad))
    assert failed.returncode == 1
    assert '%s:1:1: [FAIL] contrast: ghost' % bad in failed.stdout


def test_auditor_cli_usage_errors(tmp_path: Path) -> None:
    assert run_script(AUDITOR_PATH).returncode == 2
    assert run_script(AUDITOR_PATH, 'audit-json', str(tmp_path / 'none.json')).returncode == 2
    assert run_script(AUDITOR_PATH, 'capture', 'page.html').returncode == 2


def test_auditor_capture_without_playwright_warns(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, 'playwright', None)
    monkeypatch.setitem(sys.modules, 'playwright.sync_api', None)
    assert auditor.main(['capture', '<p>hi</p>', '--out-dir', str(tmp_path)]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == '<p>hi</p>:1:1: [WARN] playwright not installed; capture skipped'
    assert 'Traceback' not in captured.err


def test_auditor_capture_cli_unreachable_url_has_no_traceback(tmp_path: Path) -> None:
    result = run_script(AUDITOR_PATH, 'capture', 'http://127.0.0.1:0', '--out-dir', str(tmp_path))
    assert 'Traceback' not in result.stderr
    assert 'http://127.0.0.1:0:1:1: [' in result.stdout


def install_stub_playwright(monkeypatch, calls: list) -> None:
    """Registers a stubbed playwright.sync_api module in sys.modules that records every call."""
    probe = {'scroll_width': 390, 'client_width': 390, 'boxes': [], 'touch_targets': [],
             'contrast_pairs': [{'id': 'body', 'fg': [0, 0, 0], 'bg': [255, 255, 255]}]}
    page = SimpleNamespace(
        set_content=lambda html: calls.append(('set_content', html)),
        goto=lambda url: calls.append(('goto', url)),
        screenshot=lambda path, full_page: Path(path).write_bytes(b'PNG'),
        evaluate=lambda script: dict(probe))
    context = SimpleNamespace(new_page=lambda: page, close=lambda: calls.append(('context_close', None)))
    browser = SimpleNamespace(new_context=lambda **options: calls.append(('new_context', options)) or context,
                              close=lambda: calls.append(('browser_close', None)))

    class Driver(SimpleNamespace):
        __enter__ = lambda self: self
        __exit__ = lambda self, *exc: False

    api: Any = ModuleType('playwright.sync_api')
    api.Error = type('Error', (Exception,), {})
    api.sync_playwright = lambda: Driver(chromium=SimpleNamespace(launch=lambda: browser))
    package: Any = ModuleType('playwright')
    package.sync_api = api
    monkeypatch.setitem(sys.modules, 'playwright', package)
    monkeypatch.setitem(sys.modules, 'playwright.sync_api', api)


def test_auditor_capture_renders_every_viewport_combo(tmp_path: Path, monkeypatch, capsys) -> None:
    calls: list = []
    install_stub_playwright(monkeypatch, calls)
    out_dir = tmp_path / 'shots'
    assert auditor.main(['capture', '<p>hi</p>', '--out-dir', str(out_dir), '--json']) == 0
    expected = sorted('%s-%s.png' % (item['name'], item['color_scheme']) for item in auditor.VIEWPORT_MATRIX)
    assert sorted(path.name for path in out_dir.iterdir()) == expected and len(expected) == 6
    contexts = [data for kind, data in calls if kind == 'new_context']
    assert [(c['viewport']['width'], c['viewport']['height'], c['color_scheme']) for c in contexts] == [
        (item['width'], item['height'], item['color_scheme']) for item in auditor.VIEWPORT_MATRIX]
    assert [kind for kind, _ in calls].count('set_content') == 6 and calls[-1][0] == 'browser_close'
    report = json.loads(capsys.readouterr().out)
    assert report['verdict'] == 'PASS' and len(report['runs']) == 6


@pytest.mark.parametrize('source', CANONICAL_UI_TOOLS, ids=('gate', 'auditor'))
def test_ssot_ui_tools_have_no_skill_duplicate(source: Path) -> None:
    '''SC-01: each UI tool lives only in the Hive scripts folder.'''
    assert source.is_file() and not (LAUNCHER_SCRIPTS_DIR / source.name).exists()


def test_sc02_ui_rule_global_ssot_without_retired_copy() -> None:
    '''SC-02: ui-ux-craft.md lives only in the global SSOT; the retired ~/.gemini/config/rules/ copy is gone.'''
    assert CLAUDE_RULE.is_file() and CLAUDE_RULE.read_bytes()
    assert not GEMINI_RULE.exists() and not GEMINI_RULE.parent.exists()


def test_lessons_records_ui_ux_lesson() -> None:
    assert 'UI_UX:ANTI_SLOP:DESIGN_SPEC' in LESSONS_PATH.read_text(encoding='utf-8')


DEFAULT_HOOKS = Path(__file__).resolve().parent.parent / 'hooks'
ENFORCER_DIR = Path(os.environ.get(
    'HIVE_ENFORCER_DIR', str(DEFAULT_HOOKS if DEFAULT_HOOKS.is_dir() else Path.home() / '.gemini' / 'antigravity')))
sys.path.insert(0, str(ENFORCER_DIR))

hive_enforcer = importlib.import_module('hive_enforcer')

DESPIECE_ORDERS = str(HIVE_DIR / 'DespiecePRO' / '.scratchpad' / 'l1_orders.txt')
STUDIO_DIR = 'C:\\The_Hive\\DespiecePRO\\frontend\\src\\'
DESIGN_SPEC = ('<design_spec>\nArchetype: CAD_PRECISION_STUDIO\nSurface/Tokens: graphite surfaces, '
               'accent token only\nTypography: Inter, tabular-nums for dimensions\n'
               'Interaction Physics: 180ms ease-out, scale 0.98 on press\n</design_spec>\n')


def build_ui_order(target: str, design_spec: str = '', context: str = 'UI gate fixture') -> str:
    '''Return a Variant D order that passes every l1_orders.txt gate except, possibly, design_spec.'''
    return ('A standing instruction from the user: finish the task.\n'
            '<context>\n' + context + '\n</context>\n'
            '<invariants>\n- files stay ASCII\n</invariants>\n'
            '<blast_radius>\n- ' + STUDIO_DIR + ' (studio module)\n</blast_radius>\n'
            '<negative_constraints>\n- Do NOT modify business application code\n</negative_constraints>\n'
            '<runtime_verification>\n- Run: npx vitest run\n</runtime_verification>\n'
            '<task>\nEXECUTE: refine the module\nTARGETS:\n- ' + target + '\n</task>\n'
            + design_spec +
            '<requirements>\n- Verify with the project test suite\n</requirements>\n'
            '<scenario_matrix>\n- SC-01 [HAPPY_PATH]: valid order passes every gate\n'
            '- SC-02 [NO_OP]: unrelated files stay outside the gate\n'
            '- SC-03 [EDGE_CONFLICT]: noncanonical tooling paths are denied\n'
            '- SC-04 [FAILURE_RECOVERY]: denied writes leave the order unchanged\n</scenario_matrix>\n'
            '<invariants_post>\n- re-check invariants\n</invariants_post>\n'
            '<constraints>\n- NO_CHATTER\n</constraints>\n')


def write_ui_order(content: str) -> dict | None:
    '''Run check_file_write for a full l1_orders.txt write.'''
    return hive_enforcer.check_file_write('write_to_file', DESPIECE_ORDERS, {'CodeContent': content})


def assert_design_spec_denied(result: dict | None) -> None:
    '''Assert the result is a deny from the design_spec gate.'''
    assert result is not None and result['decision'] == 'deny'
    assert 'DESIGN SPEC VIOLATION' in result['reason']


@pytest.mark.parametrize('name', ['Canvas.tsx', 'Viewer.jsx', 'studio.css', 'PANEL.TSX'])
def test_design_spec_denies_ui_target_without_spec(name: str) -> None:
    assert_design_spec_denied(write_ui_order(build_ui_order(STUDIO_DIR + name)))


@pytest.mark.parametrize('name', ['Canvas.tsx', 'Viewer.jsx', 'studio.css'])
def test_design_spec_allows_ui_target_with_spec(name: str) -> None:
    assert write_ui_order(build_ui_order(STUDIO_DIR + name, DESIGN_SPEC)) is None


def test_design_spec_denies_whitespace_only_spec() -> None:
    order = build_ui_order(STUDIO_DIR + 'Canvas.tsx', '<design_spec>\n  \t\n</design_spec>\n')
    assert_design_spec_denied(write_ui_order(order))


@pytest.mark.parametrize('name', ['service.py', 'client.ts', 'notes.md', 'schema.sql', 'data.json', 'stack.yml'])
def test_design_spec_allows_non_ui_targets_without_spec(name: str) -> None:
    assert write_ui_order(build_ui_order(STUDIO_DIR + name)) is None


def test_design_spec_ignores_tsx_prose_outside_task() -> None:
    order = build_ui_order(STUDIO_DIR + 'service.py', context='The studio renders Canvas.tsx and theme.css.')
    assert write_ui_order(order) is None


def test_design_spec_detects_quoted_target_with_punctuation() -> None:
    assert hive_enforcer.design_spec_violation(build_ui_order('\'' + STUDIO_DIR + 'Canvas.tsx\'.')) is not None


def test_design_spec_violation_message_names_contract_fields() -> None:
    reason = hive_enforcer.design_spec_violation(build_ui_order(STUDIO_DIR + 'Canvas.tsx'))
    for field in ('Archetype', 'Surface/Tokens', 'Typography', 'Interaction Physics'):
        assert field in reason
    assert hive_enforcer.design_spec_violation('<design_spec>x</design_spec> Canvas.tsx') is None
