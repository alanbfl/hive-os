"""Polyrepo capability and topology index builder for <hive_root>/.agents/knowledge/INDEX.md.

IP addresses and key paths from INFRASTRUCTURE.yml are never copied into the index.
"""
import argparse
import json
import os
import re
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

Row = Tuple[str, ...]
Report = Dict[str, Any]

TITLE = '# The Hive Polyrepo Capability and Topology Index'
INDEX_REL = ('.agents', 'knowledge', 'INDEX.md')
LESSONS_REL = ('.agents', 'knowledge', 'LESSONS.md')
INFRA_NAME = 'INFRASTRUCTURE.yml'
SKILLS_REL = ('.gemini', 'config', 'skills')
LINE_BUDGET = 160
EXCLUDED_DIRS = frozenset(('BACKUPS', 'scratch', 'scripts', '_archived_debug_scripts'))
GOVERNANCE_FILES = ('CLAUDE.md', 'AGENTS.md', 'IDEA.md', 'TASKS.md', 'AUDIT.md')
RULES_REL = ('.claude', 'rules')
NEXT_CONFIGS = ('next.config.js', 'next.config.mjs', 'next.config.cjs', 'next.config.ts')
SKILL_TOOLS = (
    (('ast-quality-auditor', 'scripts', 'ast_checker.py'), 'Global AST quality auditor'),
    (('l1-order-compiler', 'scripts', 'l1_launcher.py'), 'L1 launcher with rollback and TARGETS verification'),
    (('l1-order-compiler', 'scripts', 'l1_order_enricher.py'), 'L1 order enricher'),
    (('l1-order-compiler', 'scripts', 'l1_post_verify.py'), 'L1 post-run verification gate'),
    (('l1-order-compiler', 'scripts', 'snapshot_manager.py'), 'Workspace snapshot manager'),
    (('l1-order-compiler', 'scripts', 'l1_pre_tool_hook.py'), 'L1 PreToolUse exit-2 gate hook'),
    (('l1-order-compiler', 'scripts', 'l1_stop_hook.py'), 'L1 Stop exit-2 TARGETS and disclaimer hook'),
)
HIVE_TOOLS = (
    ('telemetry_db.py', 'Telemetry database'),
    ('ast_slicer.py', 'AST signature slicer'),
    ('error_sanitizer.py', 'Pytest log sanitizer with POSIX output'),
    ('lessons_manager.py', 'LESSONS.md ledger manager'),
    ('ui_quality_gate.py', 'UI quality gate for tsx, jsx and css'),
    ('ui_snapshot_auditor.py', 'UI snapshot auditor'),
    ('loop_compactor.py', 'AUDIT.md and TASKS.md loop compactor'),
    ('knowledge_linter.py', 'Governance knowledge linter'),
    ('index_builder.py', 'Polyrepo capability index builder'),
    ('hive_doctor.py', 'Dual-agent OS diagnostic CLI (/doctor equivalent)'),
    ('scenario_gate.py', 'Universal scenario matrix, traceability and automation guard gate'),
    ('hive_retro.py', 'Read-only L1 telemetry retrospective and failure-recurrence analyzer'),
    ('hive_eval.py', 'Anti-Obsolescence Engine: weekly audit, Golden Eval benchmark, A/B compare, ablation'),
    ('hive_eval_cases.py', 'Golden Eval cases EV-01..EV-06, tier SSOT drift and prompt budget probes'),
    ('hive_arbiter.py', 'Impartial Real Arbiter: Levels 1-4 AST, ruff, pyright, tsc, build and test verification'),
    ('hive_team.py', 'Peer Team orchestrator: team/* relay, multi-turn debate, editable autonomous rounds'),
)
SECTIONS = (
    ('Global Meta-Architecture Tooling', 'tools', ('Path', 'Purpose')),
    ('Subprojects', 'subprojects', ('Subproject', 'Governance', 'Stack')),
    ('Infrastructure Nodes', 'nodes', ('ID', 'Name', 'Purpose', 'Status')),
)
NODE_KEYS = dict(id='id', nombre='name', name='name', proposito='purpose', purpose='purpose',
                 estado='status', status='status')
SECTION_RE = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*):')
ITEM_RE = re.compile(r'^  - ([A-Za-z_]+):\s*(.*)$')
CHILD_RE = re.compile(r'^    ([A-Za-z_]+):\s*(.*)$')
SCOPE_RE = re.compile(r'^- \[([A-Z0-9_:]+)\]')
IPV4_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
DIAG = '%s:1:1: [%s] %s'
DRIFT_MESSAGE = 'INDEX.md is missing or out of sync; run index_builder.py'


def read_text(path: str) -> Optional[str]:
    """Return the decoded text of a file, or None when it is absent or unreadable."""
    try:
        with open(path, 'rb') as handle:
            return handle.read().decode('utf-8', 'replace')
    except OSError:
        return None


def normalize_drive(path: str) -> str:
    """Uppercase a Windows drive letter so c:\\ and C:\\ roots render identical paths."""
    if len(path) >= 2 and path[1] == ':' and path[0].isalpha():
        return path[0].upper() + path[1:]
    return path


def cell(text: str) -> str:
    """Make a value safe for a Markdown table cell: no IPs, no pipes, ASCII only."""
    clean = IPV4_RE.sub('[redacted]', text).replace('|', '/')
    return clean.encode('ascii', 'ignore').decode('ascii').strip() or '-'


def scalar(raw: str) -> str:
    """Strip an inline comment and surrounding quotes from a YAML scalar."""
    return raw.split(' #', 1)[0].strip().strip('\'"')


def has_any(folder: str, names: Sequence[str]) -> bool:
    """Return True when any of the named files exists directly inside folder."""
    return any(os.path.isfile(os.path.join(folder, name)) for name in names)


def package_uses_next(path: str) -> bool:
    """Return True when package.json declares next as a dependency."""
    try:
        data = json.loads(read_text(path) or '')
        groups = (data.get('dependencies'), data.get('devDependencies'))
    except (ValueError, AttributeError):
        return False
    return any(isinstance(group, dict) and 'next' in group for group in groups)


def detect_stack(folder: str) -> str:
    """Describe the stack of a subproject from its top-level manifest files."""
    stack = []
    package = os.path.join(folder, 'package.json')
    if has_any(folder, NEXT_CONFIGS) or (os.path.isfile(package) and package_uses_next(package)):
        stack.append('Next.js')
    elif os.path.isfile(package):
        stack.append('Node.js')
    if has_any(folder, ('pyproject.toml', 'requirements.txt')):
        stack.append('Python')
    if has_any(folder, ('Dockerfile',)):
        stack.append('Docker')
    if has_any(folder, ('docker-compose.yml', 'docker-compose.yaml')):
        stack.append('Compose')
    return ' + '.join(stack) or 'none detected'


def tool_rows(root: str, skills_dir: str) -> List[Row]:
    """List the canonical global tools that exist on disk."""
    root, skills_dir = normalize_drive(root), normalize_drive(skills_dir)
    candidates = [(os.path.join(skills_dir, *rel), purpose) for rel, purpose in SKILL_TOOLS]
    candidates += [(os.path.join(root, 'scripts', name), purpose) for name, purpose in HIVE_TOOLS]
    return [(path, purpose) for path, purpose in candidates if os.path.isfile(path)]


def has_rules(folder: str) -> bool:
    """True when folder/.claude/rules holds at least one Markdown rule file."""
    rules = os.path.join(folder, *RULES_REL)
    return os.path.isdir(rules) and any(
        name.endswith('.md') and os.path.isfile(os.path.join(rules, name)) for name in os.listdir(rules))


def subproject_rows(root: str) -> List[Row]:
    """Describe every sorted top-level project directory under the hive root."""
    rows = []
    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        if name.startswith('.') or name in EXCLUDED_DIRS or not os.path.isdir(folder):
            continue
        onboarded = all(os.path.isfile(os.path.join(folder, item)) for item in GOVERNANCE_FILES) and has_rules(folder)
        rows.append((name, 'ONBOARDED' if onboarded else 'UNONBOARDED', detect_stack(folder)))
    return rows


def parse_infrastructure(path: str) -> List[Row]:
    """Parse list nodes from INFRASTRUCTURE.yml with plain line matching (ID, name, purpose, status)."""
    nodes: List[Dict[str, str]] = []
    section = ''
    current: Optional[Dict[str, str]] = None
    for line in (read_text(path) or '').splitlines():
        head, item, child = SECTION_RE.match(line), ITEM_RE.match(line), CHILD_RE.match(line)
        if head:
            section, current = head.group(1), None
            continue
        if item:
            current = {'kind': section.rstrip('s').upper()}
            nodes.append(current)
        match = item or child
        if current is not None and match and match.group(1) in NODE_KEYS:
            current[NODE_KEYS[match.group(1)]] = scalar(match.group(2))
    return [('%s %s' % (node['kind'], node['id']), node.get('name', ''), node.get('purpose', ''),
             node.get('status', '')) for node in nodes if node.get('id')]


def lesson_scopes(path: str) -> List[str]:
    """Return the sorted unique [SCOPE] tags of LESSONS.md ledger entries."""
    lines = (read_text(path) or '').splitlines()
    return sorted({match.group(1) for match in map(SCOPE_RE.match, lines) if match})


def collect(root: str, skills_dir: str) -> Dict[str, List]:
    """Gather every index section from disk."""
    return {
        'tools': tool_rows(root, skills_dir),
        'subprojects': subproject_rows(root),
        'nodes': parse_infrastructure(os.path.join(root, INFRA_NAME)),
        'scopes': lesson_scopes(os.path.join(root, *LESSONS_REL)),
    }


def table(headers: Row, rows: List[Row]) -> List[str]:
    """Render a Markdown table; an empty section renders a single none row."""
    body = rows or [('none',) + ('-',) * (len(headers) - 1)]
    lines = ['| ' + ' | '.join(headers) + ' |', '|' + '---|' * len(headers)]
    lines.extend('| ' + ' | '.join(cell(value) for value in row) + ' |' for row in body)
    return lines


def render(data: Dict[str, List]) -> str:
    """Render the collected sections as INDEX.md text with LF endings."""
    lines = [TITLE, '', 'Generated by index_builder.py; regenerate instead of editing by hand.', '']
    for title, key, headers in SECTIONS:
        lines += ['## ' + title, ''] + table(headers, data[key]) + ['']
    lines += ['## Active Lesson Scopes', '']
    lines += ['- [%s]' % scope for scope in data['scopes']] or ['- none']
    return '\n'.join(lines) + '\n'


def build_index(root: str, skills_dir: str) -> str:
    """Return the INDEX.md text for a hive root."""
    return render(collect(normalize_drive(os.path.abspath(root)), skills_dir))


def write_atomic(path: str, content: str) -> None:
    """Write ASCII LF content through a temp file and os.replace."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle_fd, temp_path = tempfile.mkstemp(prefix='.INDEX.', suffix='.tmp', dir=folder)
    try:
        with os.fdopen(handle_fd, 'wb') as handle:
            handle.write(content.encode('ascii'))
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def run(root: str, check: bool, skills_dir: str) -> Report:
    """Build, verify or write the index and describe the outcome."""
    root = normalize_drive(os.path.abspath(root))
    index_path = os.path.join(root, *INDEX_REL)
    report: Report = {'root': root, 'index': index_path, 'findings': []}
    if not os.path.isdir(root):
        report.update(status='INVALID_ROOT', exit_code=2,
                      findings=[DIAG % (root, 'INVALID_ROOT', 'hive root is not a directory')])
        return report
    data = collect(root, skills_dir)
    content = render(data)
    line_count = content.count('\n')
    report.update(lines=line_count, sections={key: len(value) for key, value in data.items()})
    if line_count >= LINE_BUDGET:
        message = 'INDEX.md would have %d lines; budget is under %d' % (line_count, LINE_BUDGET)
        report.update(status='INDEX_BUDGET', exit_code=1, findings=[DIAG % (index_path, 'INDEX_BUDGET', message)])
    elif check and read_text(index_path) != content:
        report.update(status='INDEX_DRIFT', exit_code=1, findings=[DIAG % (index_path, 'INDEX_DRIFT', DRIFT_MESSAGE)])
    elif check:
        report.update(status='IN_SYNC', exit_code=0)
    else:
        write_atomic(index_path, content)
        report.update(status='WRITTEN', exit_code=0)
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point: index_builder.py [--root <hive_root>] [--check] [--json]."""
    import hive_paths
    default_root = str(hive_paths.default_hive_root())
    parser = argparse.ArgumentParser(description='Build or verify the polyrepo capability index.')
    parser.add_argument('--root', default=os.environ.get('HIVE_ROOT') or default_root, help='hive root directory')
    parser.add_argument('--check', action='store_true', help='verify INDEX.md is in sync')
    parser.add_argument('--json', action='store_true', help='emit a JSON report')
    args = parser.parse_args(argv)
    skills_dir = os.path.join(os.path.expanduser('~'), *SKILLS_REL)
    report = run(normalize_drive(os.path.abspath(args.root)), args.check, skills_dir)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for finding in report['findings']:
            print(finding)
    return int(report['exit_code'])


if __name__ == '__main__':
    sys.exit(main())
