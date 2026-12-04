"""Hive OS Layer 0 reconciler: silent auto-healing and workspace health classification.

reconcile <workspace> [--no-heal] [--json] classifies the workspace as ROOT,
UNONBOARDED, UPGRADE_REQUIRED or HEALTHY. An UNONBOARDED workspace is never healed;
an onboarded one first heals loop document bloat, IDEA status bloat and a stale
polyrepo INDEX.md.
"""
import argparse
import importlib
import json
import os
import sys
from types import ModuleType
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT_MARKERS = ('INFRASTRUCTURE.yml', '.env.global')
LOOP_DOCS = ('AUDIT.md', 'TASKS.md')
LOOP_LIMIT = 450
COMPANIONS = ('loop_compactor', 'knowledge_linter', 'index_builder')
EXIT_CODES = {'ROOT': 0, 'HEALTHY': 0, 'UPGRADE_REQUIRED': 1, 'UNONBOARDED': 1}
Result = Dict[str, Any]


def load_module(name: str, folders: List[str]) -> ModuleType:
    """Import name with the existing folders placed first on sys.path in priority order."""
    for folder in reversed(folders):
        if os.path.isdir(folder) and folder not in sys.path:
            sys.path.insert(0, folder)
    return importlib.import_module(name)


hive_common = load_module('hive_common', [HERE])
DEFAULT_HIVE_ROOT = hive_common.default_hive_root()
DEFAULT_SCRIPTS = os.path.join(os.environ.get('HIVE_ROOT') or DEFAULT_HIVE_ROOT, 'scripts')
hive_project = load_module('hive_project', [HERE])
hive_governance = load_module('hive_governance', [HERE])


def scripts_dirs(hive_root: Optional[str]) -> List[str]:
    """Hive script folders: HIVE_SCRIPTS_DIR or the default, then hive_root/scripts."""
    folders = [os.environ.get('HIVE_SCRIPTS_DIR') or DEFAULT_SCRIPTS]
    if hive_root:
        folders.append(os.path.join(hive_root, 'scripts'))
    return folders


def companions(hive_root: Optional[str]) -> Dict[str, ModuleType]:
    """Load loop_compactor, knowledge_linter and index_builder from the script folders."""
    folders = scripts_dirs(hive_root)
    return {name: load_module(name, folders) for name in COMPANIONS}


def normalize_drive(path: str) -> str:
    """Uppercase a Windows drive letter so c:\\ and C:\\ paths compare and index identically."""
    if len(path) >= 2 and path[1] == ':' and path[0].isalpha():
        return path[0].upper() + path[1:]
    return path


def find_hive_root(workspace: str) -> Optional[str]:
    """Nearest ancestor of workspace holding INFRASTRUCTURE.yml or .env.global, else None."""
    current = normalize_drive(os.path.abspath(workspace))
    while True:
        if any(os.path.isfile(os.path.join(current, marker)) for marker in ROOT_MARKERS):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def count_lines(path: str) -> int:
    """Number of LF-terminated lines in a file; 0 when it is absent."""
    if not os.path.isfile(path):
        return 0
    with open(path, 'rb') as handle:
        return handle.read().count(b'\n')


def refresh_index(hive_root: str, builder: ModuleType) -> bool:
    """Rewrite hive_root INDEX.md when it is missing or stale; True when written."""
    skills_dir = os.path.join(os.path.expanduser('~'), *builder.SKILLS_REL)
    content = builder.build_index(hive_root, skills_dir)
    index_path = os.path.join(hive_root, *builder.INDEX_REL)
    if builder.read_text(index_path) == content:
        return False
    builder.write_atomic(index_path, content)
    return True


def heal(workspace: str, hive_root: Optional[str], mods: Dict[str, ModuleType]) -> List[str]:
    """Layer 0 silent auto-healing; returns the healed artifact tags."""
    healed: List[str] = []
    if max(count_lines(os.path.join(workspace, name)) for name in LOOP_DOCS) >= LOOP_LIMIT:
        reports = mods['loop_compactor'].compact_workspace(workspace)
        if any(report['status'] == 'compacted' for report in reports.values()):
            healed.append('loop_compacted')
    linter = mods['knowledge_linter']
    bloat = linter.check_idea_health(os.path.join(workspace, 'IDEA.md'))
    if any(item.code == 'STATUS_BLOAT' for item in bloat):
        if linter.compact_idea(workspace)['status'] == 'compacted':
            healed.append('idea_compacted')
    if hive_root and refresh_index(hive_root, mods['index_builder']):
        healed.append('index_refreshed')
    return healed


def result(workspace: str, state: str, missing: Optional[List[str]] = None,
           healed: Optional[List[str]] = None, findings: Optional[List[Any]] = None) -> Result:
    """Assemble the reconcile contract dictionary."""
    found = findings or []
    return {'workspace': workspace, 'state': state, 'missing': missing or [],
            'healed': healed or [], 'findings': found, 'posix': [item.posix() for item in found]}


def reconcile_workspace(workspace: str, auto_heal: bool = True,
                        hive_root: Optional[str] = None) -> Result:
    """Classify a workspace; an onboarded one is healed (Layer 0) before its health check (Layer 1).
    An UNONBOARDED workspace returns before heal(), so nothing on disk changes."""
    workspace = normalize_drive(os.path.abspath(workspace))
    if not os.path.isdir(workspace) or hive_project.is_monorepo_root(workspace):
        return result(workspace, 'ROOT')
    missing = list(hive_governance.missing_governance(workspace))
    if missing:
        return result(workspace, 'UNONBOARDED', missing)
    root = normalize_drive(os.path.abspath(hive_root)) if hive_root else find_hive_root(workspace)
    mods = companions(root)
    healed = heal(workspace, root, mods) if auto_heal else []
    linter = mods['knowledge_linter']
    report = linter.lint_workspace(workspace)
    findings = [linter.Finding(**item) for item in report['findings']]
    return result(workspace, 'UPGRADE_REQUIRED' if findings else 'HEALTHY', [], healed, findings)


def build_parser() -> argparse.ArgumentParser:
    """Command line interface definition."""
    parser = argparse.ArgumentParser(description='Hive OS Layer 0 reconciler.')
    commands = parser.add_subparsers(dest='command', required=True)
    reconcile = commands.add_parser('reconcile', help='heal and classify a workspace')
    reconcile.add_argument('workspace')
    reconcile.add_argument('--no-heal', action='store_true')
    reconcile.add_argument('--json', action='store_true')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point; 0 for HEALTHY or ROOT, 1 for UPGRADE_REQUIRED or UNONBOARDED."""
    args = build_parser().parse_args(argv)
    outcome = reconcile_workspace(args.workspace, auto_heal=not args.no_heal)
    if args.json:
        print(json.dumps({key: value for key, value in outcome.items() if key != 'findings'}, indent=2))
    else:
        for line in outcome['posix']:
            print(line)
        print('%s:1:1: [%s] missing=%d healed=%d findings=%d' % (
            outcome['workspace'], outcome['state'], len(outcome['missing']),
            len(outcome['healed']), len(outcome['findings'])))
    return EXIT_CODES[str(outcome['state'])]


if __name__ == '__main__':
    sys.exit(main())
