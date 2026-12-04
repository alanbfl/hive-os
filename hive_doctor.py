"""Read-only dual-agent Hive OS diagnostic CLI (/doctor equivalent) for the L0 and L1 harness.

Checks harness settings, prompt hygiene, Peer Team constitution parity, Pure-SSOT canonical tooling, INDEX.md
and ONBOARDED subprojects only.
The Hive scripts directory is the sole home of the canonical tools; a copy under the l1-order-compiler skill is a
stray duplicate mirror.
"""
import argparse
import importlib
import json
import os
import sys
from types import ModuleType
from typing import Any, Dict, List, Optional, Sequence, Tuple

import hive_paths

Report = Dict[str, Any]
Engines = Tuple[ModuleType, ModuleType, ModuleType]

HOME = os.path.expanduser('~')
HERE = os.path.dirname(os.path.abspath(__file__))
CANONICAL_SCRIPTS = os.environ.get('HIVE_SCRIPTS_DIR') or os.path.join(str(hive_paths.default_hive_root()), 'scripts')
CANONICAL_ANTIGRAVITY = os.path.join(HOME, '.gemini', 'antigravity')
ANTIGRAVITY_REL = ('.gemini', 'antigravity')
SKILLS_REL = ('.gemini', 'config', 'skills')
SKILL_SCRIPTS_REL = SKILLS_REL + ('l1-order-compiler', 'scripts')
CANONICAL_TOOLS = ('ast_slicer.py', 'ui_quality_gate.py', 'ui_snapshot_auditor.py', 'loop_compactor.py',
                  'knowledge_linter.py', 'index_builder.py', 'hive_doctor.py', 'scenario_gate.py',
                  'hive_retro.py', 'telemetry_db.py', 'hive_eval.py', 'hive_eval_cases.py', 'hive_arbiter.py',
                  'hive_team.py')
REQUIRED_HOOKS = (('PreToolUse', 'l1_pre_tool_hook.py'), ('Stop', 'l1_stop_hook.py'))
CRITICAL_DENY_RULES = (
    'Read(**/.env)', 'Read(**/.env.global)', 'Read(**/.ssh/**)', 'Edit(**/.env.global)', 'Edit(**/.ssh/**)',
    'Bash(git push --force*)', 'Bash(git reset --hard*)', 'Bash(git clean -fd*)')
DEPRECATED_DENY_PREFIX = 'Write('
REQUIRED_EFFORT = 'high'
HEALTHY_STATES = ('HEALTHY', 'ROOT')
PROMPT_DIRS = ('agents', 'rules')
PARITY_MARKERS = ('team/*', 'VERDICT: CHALLENGE', 'hive_arbiter.py', 'hive_team.py', 'LIVE_MEMORY.md')
GEMINI_CONFIG_REL = ('.gemini', 'config', 'GEMINI.md')
DIAG = '%s:%d:%d: [%s] %s'


def diag(path: str, code: str, message: str, line: int = 1) -> str:
    """Render one POSIX diagnostic line."""
    return DIAG % (path, line, 1, code, message)


def line_of(text: str, needle: str) -> int:
    """Return the 1-based line holding needle, or 1 when it is absent."""
    for number, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return number
    return 1


def load_engine(name: str, preferred: str, *fallbacks: str) -> ModuleType:
    """Import an ecosystem engine from the first folder holding name.py, else the final fallback."""
    candidates = (preferred,) + fallbacks
    folder = next((path for path in candidates if os.path.isfile(os.path.join(path, name + '.py'))), candidates[-1])
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return importlib.import_module(name)


def load_engines(hive_root: str, home_dir: str) -> Engines:
    """Load knowledge_linter, index_builder and hive_os_reconciler without duplicating their logic."""
    scripts = os.path.join(hive_root, 'scripts')
    antigravity = os.path.join(home_dir, *ANTIGRAVITY_REL)
    return (load_engine('knowledge_linter', scripts, HERE),
            load_engine('index_builder', scripts, HERE),
            load_engine('hive_os_reconciler', os.path.join(scripts, 'hooks'), antigravity,
                        os.path.join(HERE, 'hooks'), CANONICAL_ANTIGRAVITY))


def read_settings(path: str) -> Tuple[Optional[dict], str, List[str]]:
    """Parse settings.json into a dict, its raw text and any structural findings."""
    if not os.path.isfile(path):
        return None, '', [diag(path, 'MISSING_SETTINGS', 'Claude settings.json not found')]
    with open(path, 'rb') as handle:
        text = handle.read().decode('utf-8', 'replace')
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, text, [diag(path, 'INVALID_SETTINGS_JSON', 'settings.json is not valid JSON: %s' % exc)]
    if not isinstance(data, dict):
        return None, text, [diag(path, 'INVALID_SETTINGS_JSON', 'settings.json root is not a JSON object')]
    return data, text, []


def check_effort(data: dict, text: str, path: str) -> List[str]:
    """Require a top-level or per-model effortLevel and every declared effortLevel to be high."""
    raw_models = data.get('modelSettings')
    models = raw_models if isinstance(raw_models, dict) else {}
    levels = [data['effortLevel']] if 'effortLevel' in data else []
    levels += [entry['effortLevel'] for entry in models.values() if isinstance(entry, dict) and 'effortLevel' in entry]
    if levels and all(level == REQUIRED_EFFORT for level in levels):
        return []
    message = 'effortLevel must be %s; found %s' % (REQUIRED_EFFORT, levels or 'none')
    return [diag(path, 'SUBOPTIMAL_EFFORT', message, line_of(text, 'effortLevel'))]


def deny_rules(data: dict) -> List[str]:
    """Return the permissions.deny list, or an empty list when it is malformed."""
    permissions = data.get('permissions')
    rules = permissions.get('deny') if isinstance(permissions, dict) else None
    return [rule for rule in rules if isinstance(rule, str)] if isinstance(rules, list) else []


def check_deny(data: dict, text: str, path: str) -> List[str]:
    """Flag deprecated Write( deny rules and missing critical Edit, Read and Bash rules."""
    rules = deny_rules(data)
    findings = [diag(path, 'INVALID_DENY_RULE', 'deprecated deny rule %s; Edit( covers file edits' % rule,
                     line_of(text, rule)) for rule in rules if rule.startswith(DEPRECATED_DENY_PREFIX)]
    findings += [diag(path, 'MISSING_DENY_RULE', 'critical deny rule missing: ' + rule)
                 for rule in CRITICAL_DENY_RULES if rule not in rules]
    return findings


def hook_commands(data: dict, event: str) -> List[str]:
    """Return every command string registered for a hook event."""
    hooks = data.get('hooks')
    entries = hooks.get(event) if isinstance(hooks, dict) else None
    commands = []
    for entry in entries if isinstance(entries, list) else []:
        inner = entry.get('hooks') if isinstance(entry, dict) else None
        commands += [hook.get('command') for hook in inner if isinstance(hook, dict)
                     and isinstance(hook.get('command'), str)] if isinstance(inner, list) else []
    return commands


def script_path(command: str) -> Optional[str]:
    """Extract the .py script path from a hook command line."""
    tokens = [token.strip('\'"') for token in command.split()]
    scripts = [token for token in tokens if token.endswith('.py')]
    return scripts[-1] if scripts else None


def check_pre_tool_matcher(data: dict, text: str, path: str) -> List[str]:
    """Require the l1_pre_tool_hook.py PreToolUse matcher to cover Bash and (on Windows) PowerShell."""
    hooks = data.get('hooks')
    entries = hooks.get('PreToolUse') if isinstance(hooks, dict) else None
    required = ('Bash', 'PowerShell') if os.name == 'nt' else ('Bash',)
    covered = set()
    found_entry = False
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        inner = entry.get('hooks')
        cmds = [cmd for h in (inner if isinstance(inner, list) else [])
                if isinstance(h, dict) and isinstance(cmd := h.get('command'), str)]
        if not any((script_path(c) or '').endswith('l1_pre_tool_hook.py') for c in cmds):
            continue
        found_entry = True
        matcher = entry.get('matcher')
        if not isinstance(matcher, str) or not matcher.strip() or matcher.strip() in ('*', '.*'):
            return []
        covered.update(part.strip() for part in matcher.split('|') if part.strip())
    if not found_entry:
        return []
    missing = [tool for tool in required if tool not in covered]
    if not missing:
        return []
    return [diag(path, 'MISSING_HOOK_MATCHER',
                 'PreToolUse matcher for l1_pre_tool_hook.py missing: ' + ', '.join(missing),
                 line_of(text, 'l1_pre_tool_hook.py'))]


def check_hooks(data: dict, text: str, path: str) -> List[str]:
    """Verify PreToolUse and Stop register the L1 hooks with script paths that exist on disk."""
    findings = []
    for event, script in REQUIRED_HOOKS:
        paths = [script_path(command) for command in hook_commands(data, event)]
        matches = [item for item in paths if item and os.path.basename(item) == script]
        if not matches:
            findings.append(diag(path, 'MISSING_HOOK', '%s does not register %s' % (event, script)))
        findings += [diag(path, 'DEAD_HOOK_PATH', '%s hook path does not exist: %s' % (event, item),
                          line_of(text, script)) for item in matches if not os.path.isfile(item)]
    return findings + check_pre_tool_matcher(data, text, path)


def check_harness(home_dir: str) -> List[str]:
    """Audit the Claude Code settings.json harness."""
    path = os.path.join(home_dir, '.claude', 'settings.json')
    data, text, findings = read_settings(path)
    if data is None:
        return findings
    return check_effort(data, text, path) + check_deny(data, text, path) + check_hooks(data, text, path)


def prompt_files(home_dir: str) -> List[str]:
    """List the global CLAUDE.md plus agent and rule prompt Markdown files that exist."""
    base = os.path.join(home_dir, '.claude')
    files = [os.path.join(base, 'CLAUDE.md')]
    for name in PROMPT_DIRS:
        folder = os.path.join(base, name)
        if os.path.isdir(folder):
            files += [os.path.join(folder, item) for item in sorted(os.listdir(folder)) if item.endswith('.md')]
    return [path for path in files if os.path.isfile(path)]


def check_hygiene(linter: ModuleType, home_dir: str) -> List[str]:
    """Run knowledge_linter.check_prompt_hygiene over the global prompt files."""
    return [item.posix() for path in prompt_files(home_dir) for item in linter.check_prompt_hygiene(path)]


def check_constitution_parity(home_dir: str) -> List[str]:
    """Require every Peer Team contract marker in GEMINI.md and CLAUDE.md when both global constitutions exist."""
    paths = (os.path.join(home_dir, *GEMINI_CONFIG_REL), os.path.join(home_dir, '.claude', 'CLAUDE.md'))
    if not all(os.path.isfile(path) for path in paths):
        return []
    findings = []
    for path in paths:
        with open(path, 'rb') as handle:
            text = handle.read().decode('utf-8', 'replace')
        findings += [diag(path, 'CONSTITUTION_PARITY_DRIFT', 'missing Peer Team contract marker: ' + marker)
                     for marker in PARITY_MARKERS if marker not in text]
    return findings


def check_canonical_tools(hive_root: str, home_dir: str) -> List[str]:
    """Require every canonical tool in hive_root/scripts and no duplicate of it in the l1-order-compiler skill."""
    findings = []
    for name in CANONICAL_TOOLS:
        source = os.path.join(hive_root, 'scripts', name)
        stray = os.path.join(home_dir, *SKILL_SCRIPTS_REL, name)
        if not os.path.isfile(source):
            findings.append(diag(source, 'MISSING_CANONICAL_TOOL', 'canonical tool missing: ' + name))
        if os.path.exists(stray):
            findings.append(diag(stray, 'STRAY_DUPLICATE_MIRROR', 'duplicate of canonical tool ' + source))
    return findings


def check_hook_mirror_drift(hive_root: str, home_dir: str) -> List[str]:
    """Flag any hook file present in both scripts/hooks and ~/.gemini/antigravity whose LF-normalized bytes differ."""
    bundled = os.path.join(hive_root, 'scripts', 'hooks')
    legacy = os.path.join(home_dir, *ANTIGRAVITY_REL)
    if not (os.path.isdir(bundled) and os.path.isdir(legacy)):
        return []
    findings: List[str] = []
    for name in sorted(os.listdir(bundled)):
        if not name.endswith('.py'):
            continue
        src, dst = os.path.join(bundled, name), os.path.join(legacy, name)
        if not (os.path.isfile(src) and os.path.isfile(dst)):
            continue
        with open(src, 'rb') as first, open(dst, 'rb') as second:
            if first.read().replace(b'\r\n', b'\n') != second.read().replace(b'\r\n', b'\n'):
                findings.append(diag(dst, 'HOOK_MIRROR_DRIFT', 'legacy hook copy differs from ' + src))
    return findings


def check_index(builder: ModuleType, hive_root: str, home_dir: str) -> List[str]:
    """Verify INDEX.md is in sync and under budget through index_builder.run."""
    report = builder.run(hive_root, check=True, skills_dir=os.path.join(home_dir, *SKILLS_REL))
    if int(report['exit_code']) == 0:
        return []
    return [str(item) for item in report['findings']] or [
        diag(str(report['index']), str(report['status']), 'INDEX.md check failed')]


def audit_subprojects(builder: ModuleType, reconciler: ModuleType, hive_root: str) -> Tuple[int, List[str]]:
    """Audit every ONBOARDED subproject read-only; UNONBOARDED folders are skipped."""
    names = [row[0] for row in builder.subproject_rows(hive_root) if row[1] == 'ONBOARDED']
    findings: List[str] = []
    for name in names:
        path = os.path.join(hive_root, name)
        outcome = reconciler.reconcile_workspace(path, auto_heal=False, hive_root=hive_root)
        if outcome['state'] not in HEALTHY_STATES:
            findings += [str(item) for item in outcome['posix']] or [
                diag(path, 'SUBPROJECT_DRIFT', 'subproject state is %s' % outcome['state'])]
    return len(names), findings


def run_doctor(hive_root: str, home_dir: str, check_subprojects: bool = True) -> Report:
    """Run every read-only diagnostic and score the Hive OS harness."""
    root, home = os.path.abspath(hive_root), os.path.abspath(home_dir)
    report: Report = {'root': root, 'home': home, 'subprojects_checked': 0, 'checks': {}}
    if not os.path.isdir(root):
        report.update(score=0.0, verdict='INVALID_ROOT', exit_code=2,
                      findings=[diag(root, 'INVALID_ROOT', 'hive root is not a directory')])
        return report
    linter, builder, reconciler = load_engines(root, home)
    checks: Dict[str, Optional[List[str]]] = {
        'claude_harness': check_harness(home),
        'prompt_hygiene': check_hygiene(linter, home),
        'constitution_parity': check_constitution_parity(home),
        'canonical_tools': check_canonical_tools(root, home),
        'hook_mirrors': check_hook_mirror_drift(root, home),
        'index_health': check_index(builder, root, home),
        'onboarded_subprojects': None,
    }
    if check_subprojects:
        report['subprojects_checked'], checks['onboarded_subprojects'] = audit_subprojects(
            builder, reconciler, root)
    findings = [item for found in checks.values() for item in found or []]
    report.update(score=round(max(0.0, 1.0 - 0.1 * len(findings)), 4), verdict='FAIL' if findings else 'PASS',
                  exit_code=1 if findings else 0, findings=findings, checks={
                      name: {'verdict': 'SKIPPED' if found is None else ('FAIL' if found else 'PASS'),
                             'findings': len(found or [])} for name, found in checks.items()})
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point: hive_doctor.py [--root] [--home] [--no-subprojects] [--json]."""
    parser = argparse.ArgumentParser(description='Read-only Hive OS diagnostics for the L0 and L1 harness.')
    parser.add_argument('--root', default=os.environ.get('HIVE_ROOT') or os.path.dirname(CANONICAL_SCRIPTS),
                        help='hive root directory')
    parser.add_argument('--home', default=HOME, help='home directory holding .claude and .gemini')
    parser.add_argument('--no-subprojects', action='store_true', help='skip the ONBOARDED subproject audit')
    parser.add_argument('--json', action='store_true', help='emit a JSON report')
    args = parser.parse_args(argv)
    report = run_doctor(args.root, args.home, check_subprojects=not args.no_subprojects)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for finding in report['findings']:
            print(finding)
        print(diag(str(report['root']), str(report['verdict']),
                   'score=%s findings=%d' % (report['score'], len(report['findings']))))
    return int(report['exit_code'])


if __name__ == '__main__':
    sys.exit(main())
