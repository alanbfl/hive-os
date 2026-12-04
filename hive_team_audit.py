'''Audit brick of The Hive Peer Team (Lane B): mechanical hunk-citation checks, pre/post live integrity hashing,
Gemini audit recording, the four-guard Lane B eligibility test and cost-lesson filtering. Stdlib only.'''
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import hive_paths
import hive_peer_telemetry
import hive_team_worktree as worktree
from hive_team_git import CODE_EXTS, TeamError, current_branch, git, head_tree, require_workspace, resolve_base

ARBITER_PATH = os.path.join(os.environ.get('HIVE_SCRIPTS_DIR') or os.path.join(
    str(hive_paths.default_hive_root()), 'scripts'), 'hive_arbiter.py')

COST_RE = re.compile(r'\b(?:costs?|usd|pricing|prices?)\b|\$\s?\d', re.IGNORECASE)
CITE_RE = re.compile(r'([\w./\\-]+\.(?:py|ts|tsx|js|jsx|mjs)):(\d+)(?:-(\d+))?')
NOISE = ('__pycache__', '.scratchpad/')
AUDIT_VERDICTS = ('AGREE', 'REVISE', 'CHALLENGE')
ROUNDS_RE = re.compile(r'\b(?:modo\s+autonomo|autonomous\s+mode|autonomo|autonomous)\s*[:=]?\s*(-?\d+)\s*'
                       r'(?:rondas?|rounds?)\b')
VERDICT_RE = re.compile(r'^\s*(?:[-*]\s*)?VERDICT\s*:\s*(CHALLENGE|REVISE|AGREE)\b', re.IGNORECASE | re.MULTILINE)

PEER_DIRECTIVE = r'''[HIVE PEER TEAM DIRECTIVE]
You are Claude, an equal engineering peer of Alan (Human Architect) and Gemini (L0) in The Hive Peer Team.
You have the full right to disagree. Alan runs a private homelab optimizing for maximum safe autonomy with minimal red
lines: examples or 'etc.' denote classes, never hardcoded allowlists; any proposed restriction must prove concrete harm
that automatic rollback cannot undo. List every constraint of Alan's that the brief omits or changes, then choose your
verdict strictly on the merits; standing CHALLENGE after 3 rounds is valid and escalates cleanly to Alan.
Before VERDICT, include exactly one line: DEPENDS ON: <comma-separated active node ids, or none>.
End your technical section with exactly one line:
VERDICT: CHALLENGE (the plan is wrong; state the concrete defect and the better path),
VERDICT: REVISE (the plan is sound but needs the listed changes), or
VERDICT: AGREE (the plan is correct as written).
Run the Hive Arbiter yourself: python ''' + ARBITER_PATH + r''' <workspace> --files <paths> --json
(Level 1-4 checks: AST, ruff, pyright, tsc, pytest).
Close with a brief everyday-Spanish summary for Alan under the heading "Resumen para Alan"
(max ~90 words, strictly 3 plain points: Antes -> Ahora with numbers, what failed if anything,
and what Alan needs to decide; zero file paths, backticks, snake_case identifiers, file extensions, or code jargon).'''
READ_ONLY_NOTE = 'MODE: read-only debate. Do not edit files; argue, review and propose.'
RELAY_NOTE = 'MODE: relay edit on branch {branch}. Edit only inside the workspace; the Hive Arbiter judges the result.'
KIND_NOTES = {'structural': 'ROUND KIND: structural. Tidy First: structural cleanup only, zero behavior change; '
                            'keep every existing test green.',
              'behavioral': 'ROUND KIND: behavioral. Feature or bug fix; prove each bug fix red-to-green with a '
                            'failing test first.'}


def host():
    return importlib.import_module('hive_team')


def norm(path: str) -> str:
    return re.sub(r'^\./', '', str(path).replace('\\', '/'))


def filter_cost_lessons(text: str) -> str:
    '''Drops cost, USD and pricing lines from live memory before it enters a read-only review prompt.'''
    return '\n'.join(line for line in (text or '').splitlines() if not COST_RE.search(line))


def code_files(diff: dict) -> List[str]:
    return [name for name in diff['files'] if name.endswith(CODE_EXTS) and diff['hunks'].get(name)]


def verify_citations(text: str, hunks: Dict[str, list], files: Sequence[str]) -> Tuple[bool, List[str]]:
    '''True when every file has a path:line (or path:a-b) citation overlapping one of its changed hunks.'''
    cites = [(norm(m.group(1)), int(m.group(2)), int(m.group(3) or m.group(2))) for m in CITE_RE.finditer(text or '')]

    def covered(rel: str) -> bool:
        return any((path == rel or path.endswith('/' + rel)) and any(lo <= end and hi >= start
                                                                      for start, end in hunks.get(rel, []))
                   for path, lo, hi in cites)
    missing = [name for name in files if not covered(name)]
    return not missing, missing


def review_citations(root: Path, text: str) -> Optional[bool]:
    '''Hunk citation verdict of a read-only review of the working-tree diff vs base; None when no code diff exists.'''
    try:
        base = resolve_base(root, None)
    except TeamError:
        return None
    if current_branch(root) == base:
        return None
    diff = worktree.inspect_working_diff(root, base)
    files = code_files(diff)
    return verify_citations(text, diff['hunks'], files)[0] if files else None


def default_hooks_dir() -> Path:
    override = os.environ.get('HIVE_HOOKS_DIR')
    if override:
        return Path(override)
    bundled = Path(__file__).resolve().parent / 'hooks'
    return bundled if bundled.is_dir() else Path.home() / '.gemini' / 'antigravity'


def default_hooks_dirs() -> List[Path]:
    '''All live hook directories to fingerprint: explicit override, else both scripts/hooks and ~/.gemini/antigravity.'''
    override = os.environ.get('HIVE_HOOKS_DIR')
    if override:
        return [Path(override)]
    candidates = [Path(__file__).resolve().parent / 'hooks', Path.home() / '.gemini' / 'antigravity']
    return [folder for folder in candidates if folder.is_dir()] or [candidates[-1]]


def head_sha(root: Path) -> Optional[str]:
    code, out = git(root, 'rev-parse', 'HEAD')
    return out.strip() if code == 0 and out.strip() else None


def live_snapshot(root: Path, live_guard: Optional[Tuple[Path, Path]] = None) -> str:
    '''Digest of the live scripts repo state (HEAD, status, diff) and of all live hook .py files. The scripts repo is
    skipped when the round edits that very checkout.'''
    scripts = live_guard[0] if live_guard else Path(__file__).resolve().parent
    hook_dirs = [live_guard[1]] if live_guard else default_hooks_dirs()
    digest = hashlib.sha256()
    if Path(scripts).resolve() != Path(root).resolve():
        for args in (('rev-parse', 'HEAD'), ('status', '--porcelain', '--untracked-files=all'), ('diff', 'HEAD')):
            lines = [line for line in git(Path(scripts), *args)[1].splitlines() if not any(n in line for n in NOISE)]
            digest.update('\n'.join(lines).encode('utf-8', 'replace'))
    for hooks in hook_dirs:
        for hook in sorted(Path(hooks).glob('*.py')) if Path(hooks).is_dir() else []:
            digest.update((str(Path(hooks).name) + '/' + hook.name).encode('utf-8', 'replace') + hook.read_bytes())
    return digest.hexdigest()


def session_log(root: Path) -> List[dict]:
    state = host().load_session(str(root)) or {}
    return [entry for entry in state.get('debate_log') or [] if isinstance(entry, dict)]


@hive_peer_telemetry.trace_audit
def record_audit(workspace: str, verdict: str, checked_files: Sequence[str], note: str,
                 base: Optional[str] = None) -> Tuple[int, dict]:
    '''Records a Gemini Lane B audit in team_session.json after proving 100 percent changed-file coverage and a hunk
    citation in every changed code file; otherwise HOLLOW_AUDIT and nothing is recorded.'''
    root, mod = require_workspace(workspace), host()
    state = mod.load_session(str(root))
    if state is None or verdict not in AUDIT_VERDICTS:
        raise TeamError('audit needs an existing team session and a verdict of %s' % '|'.join(AUDIT_VERDICTS))
    diff = worktree.inspect_diff(root, resolve_base(root, base))
    checked = []
    for item in checked_files:
        path = Path(item)
        try:
            checked.append(path.resolve().relative_to(root).as_posix() if path.is_absolute() else norm(item))
        except ValueError:
            checked.append(norm(item))
    uncovered = [name for name in diff['files'] if not any(c == name or c.endswith('/' + name) for c in checked)]
    cited, missing = verify_citations(note, diff['hunks'], code_files(diff))
    if not diff['files'] or uncovered or not cited:
        return mod.EXIT_FAIL, {'verdict': 'HOLLOW_AUDIT', 'exit_code': mod.EXIT_FAIL, 'uncovered_files': uncovered,
                               'missing_citations': missing, 'changed_files': diff['files']}
    entry = {'round': state.get('current_round'), 'verdict': verdict, 'allow_edits': False, 'reviewer': 'gemini',
             'model': 'gemini', 'at': mod.now_iso(), 'reviewed_tree': head_tree(root), 'hunk_citations_verified': True,
             'checked_files': diff['files'], 'summary': ' '.join(note.split())[:mod.SUMMARY_CHARS]}
    state['debate_log'] = (list(state.get('debate_log') or []) + [entry])[-mod.DEBATE_LOG_LIMIT:]
    mod.save_session(str(root), state)
    return mod.EXIT_OK, {'verdict': 'AUDIT_RECORDED', 'audit_verdict': verdict, 'reviewer': 'gemini',
                         'reviewed_tree': entry['reviewed_tree'], 'changed_files': diff['files']}


def is_prior_read_only_agree(entry: dict) -> bool:
    return entry.get('allow_edits') is False and entry.get('verdict') == 'AGREE' and not entry.get('reviewer')


def latest_opus_approved(log: Sequence[dict], tree: Optional[str]) -> bool:
    '''True only when the LATEST read-only Opus review on tree returned AGREE with non-False hunk citations.'''
    if not tree:
        return False
    opus = [e for e in log if e.get('allow_edits') is False and not e.get('reviewer')
            and e.get('model') == 'opus' and e.get('reviewed_tree') == tree]
    return bool(opus) and opus[-1].get('verdict') == 'AGREE' and opus[-1].get('hunk_citations_verified') is not False


def lane_b_eligible(root: Path, base: str) -> Tuple[bool, str, str]:
    '''Four Lane B guards plus the SECURITY_ARCH Opus requirement. Returns (ok, code, detail); code is
    LANE_B_NOT_APPLICABLE when the session has no allow-edits round with a pre_edit_head.'''
    log = session_log(root)
    positions = [i for i, entry in enumerate(log) if entry.get('allow_edits') is True and entry.get('pre_edit_head')]
    if not positions:
        return False, 'LANE_B_NOT_APPLICABLE', 'no allow-edits round with pre_edit_head'
    edit, tree = log[positions[-1]], head_tree(root)
    pre = str(edit['pre_edit_head'])
    pre_tree = git(root, 'rev-parse', pre + '^{tree}')[1].strip()
    prior = [e for e in log[:positions[-1]] if is_prior_read_only_agree(e) and pre_tree and e.get('reviewed_tree') == pre_tree]
    if pre != git(root, 'merge-base', base, 'HEAD')[1].strip() and not prior:
        return False, 'PRE_EDIT_UNREVIEWED', 'pre_edit_head %s is neither the merge-base nor a reviewed tree' % pre[:12]
    if not tree or tree != edit.get('post_edit_tree'):
        return False, 'POST_EDIT_DRIFT', 'HEAD tree differs from the tree recorded after the edit round'
    if edit.get('live_integrity_ok') is not True:
        return False, 'TAMPER_DETECTED', 'live integrity was not confirmed for the edit round'
    audits = [e for e in log if e.get('reviewer') == 'gemini' and e.get('verdict') == 'AGREE'
              and e.get('reviewed_tree') == tree and e.get('hunk_citations_verified') is True]
    if not audits:
        return False, 'LANE_B_NO_AUDIT', 'no FRESH Gemini AGREE with verified hunk citations for the HEAD tree'
    diff = worktree.inspect_diff(root, base)
    if diff['security_arch'] and not latest_opus_approved(log, tree):
        return False, 'SECURITY_ARCH', 'verifier or security files touched need a latest Opus read-only AGREE: %s' % (
            ', '.join(diff['security_files'][:10]))
    return True, 'LANE_B_APPROVED', ''


def parse_mode_instruction(text: Optional[str]) -> Optional[int]:
    '''Returns the round cap of phrases like "modo autonomo 12 rondas" or "autonomous mode 10 rounds", else None.
    Accents are folded first, so "modo autonomo" and its accented Spanish spelling both match.'''
    decomposed = unicodedata.normalize('NFKD', text or '')
    match = ROUNDS_RE.search(''.join(char for char in decomposed if not unicodedata.combining(char)).lower())
    return int(match.group(1)) if match else None


def reply_payload(stdout: str) -> dict:
    '''Returns the claude JSON output object, else an empty dict.'''
    try:
        payload = json.loads(stdout)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}

def parse_reply(stdout: str) -> Tuple[str, Optional[str]]:
    '''Returns (reply text, session id) from claude JSON output, or the raw text when it is not JSON.'''
    payload = reply_payload(stdout)
    text, session = payload.get('result'), payload.get('session_id')
    return (text if isinstance(text, str) else stdout), (session if isinstance(session, str) and session else None)

def parse_reply_meta(stdout: str) -> Dict[str, object]:
    '''Returns the optional total_cost_usd, num_turns and usage fields of claude JSON output (absent keys omitted).'''
    payload, kinds = reply_payload(stdout), (('total_cost_usd', (int, float)), ('num_turns', int), ('usage', dict))
    return {key: payload[key] for key, kind in kinds
            if isinstance(payload.get(key), kind) and not isinstance(payload[key], bool)}

def extract_verdict(text: str) -> str:
    found = VERDICT_RE.findall(text or '')
    return found[-1].upper() if found else 'PEER_REPLY'
