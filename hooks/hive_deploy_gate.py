'''Exact-line remote deploy gate for The Hive Peer Team (W2b-3).

Threat model: stops hasty, unreviewed, or mistaken remote deploys from L0 (and later L1 when wired into
l1_pre_tool_hook.py). It is NOT a host security boundary against a deliberate local adversary; the real
server-side backstop is an authorized_keys command= wrapper on target hosts (separate Phase 2 infra).

Added alongside l1_launcher.py without changing the Constitution. Every mutating remote deploy command
must match an exact line inside a single <deploy_commands> block of <workspace>/.scratchpad/deploy_plan.md,
carrying a complete R2 <remote_rollback> contract, EXEC_CWD + SOURCE_COMMIT + clean git tree for
directory-dependent deploys, and a fresh (<24h) read-only Opus VERDICT: AGREE on order_sha256 in the
same workspace's team_session.json, and still stops at Alan (force_ask).
'''
from __future__ import annotations

import datetime as dt
import importlib.util
import os
import re
import subprocess
from typing import Any, Dict, List, Optional, Sequence, Tuple

from hive_common import deny
from hive_deploy_safety import (
    SnapshotProbe, irreversible_remote_reason, is_safety_line, park_or_ask, verify_live_snapshot)
from hive_order_gates import (
    DESTRUCTIVE_REMEDIATION_REGEX, REMOTE_ROLLBACK_FIELDS, REMOTE_STRATEGIES, SCENARIO_PLACEHOLDERS,
    block_texts, remote_rollback_fields)
from hive_peer_mode import ORDER_HASH_FILE, SESSION_RELATIVE, git_root, load_active_session, load_order_hash as _peer_load_order_hash, read_order
from hive_shell_lex import classify_commands
from hive_ssh_probe import resolve_hive_root, ssh_probe_decision

DEPLOY_PLAN_RELATIVE = os.path.join('.scratchpad', 'deploy_plan.md')
DEPLOY_GATE_HEAD = 'PEER TEAM REMOTE DEPLOY GATE: '
DYNAMIC_ASK_HEAD = 'REMOTE DEPLOY UNVERIFIABLE DYNAMIC COMMAND: '
DEPLOY_REQUIRED_MODELS = ('opus',)
GIT_TIMEOUT = 5
HEX_SHA_RE = re.compile(r'^[0-9a-fA-F]{7,40}$')
PLAN_META_RE = re.compile(r'^\s*[-*]?\s*(EXEC_CWD|SOURCE_COMMIT)\s*:\s*(.*?)\s*$')
SECRET_ASSIGN_RE = re.compile(r'\b[A-Z0-9_]*(?:TOKEN|KEY|SECRET|PASSWORD)\s*=\s*\S', re.IGNORECASE)
CODE_FENCE_RE = re.compile(r'^\s*(?:```|~~~)')
BULLET_RE = re.compile(r'^\s*[-*]\s+')


def load_order_hash():
    '''Loads sibling ../hive_order_hash.py relative to this hook, falling back to hive_peer_mode.load_order_hash.'''
    sibling = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ORDER_HASH_FILE)
    if os.path.isfile(sibling):
        spec = importlib.util.spec_from_file_location('hive_order_hash', sibling)
        if spec is None or spec.loader is None:
            raise ImportError('cannot load ' + sibling)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    return _peer_load_order_hash()


def _git_out(cwd: str, *args: str) -> Tuple[int, str]:
    try:
        proc = subprocess.run(['git', '-C', cwd] + list(args), capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return proc.returncode, proc.stdout or ''


def find_deploy_plan_workspace(explicit_cwd: str) -> Optional[Tuple[str, str]]:
    '''Walks up from explicit_cwd to its git root looking for .scratchpad/deploy_plan.md; returns (ws, plan_path).'''
    start = os.path.abspath(explicit_cwd)
    stop = git_root(start)
    stop_norm = os.path.normcase(os.path.abspath(stop)) if stop else None
    folder = start
    while True:
        candidate = os.path.join(folder, DEPLOY_PLAN_RELATIVE)
        if os.path.isfile(candidate):
            return folder, candidate
        if stop_norm is not None and os.path.normcase(folder) == stop_norm:
            return None
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


def extract_plan_meta(canonical: str) -> Dict[str, str]:
    meta = {'EXEC_CWD': '', 'SOURCE_COMMIT': ''}
    for line in canonical.splitlines():
        match = PLAN_META_RE.match(line)
        if match and not meta[match.group(1)]:
            meta[match.group(1)] = match.group(2).strip().strip('`"\'')
    return meta


def validate_rollback_contract(canonical: str) -> Tuple[Optional[str], Dict[str, str]]:
    blocks = [b for b in block_texts(canonical, 'remote_rollback') if b.strip()]
    if not blocks:
        return 'deploy_plan.md lacks a non-empty <remote_rollback> block.', {}
    fields = remote_rollback_fields(canonical)
    empty = [name for name in REMOTE_ROLLBACK_FIELDS if fields[name].strip().lower() in SCENARIO_PLACEHOLDERS]
    if empty:
        return 'deploy_plan.md <remote_rollback> has empty fields: %s.' % ', '.join(empty), fields
    strategy = fields['STRATEGY'].strip("`' ").upper()
    if strategy not in REMOTE_STRATEGIES:
        return 'deploy_plan.md STRATEGY must be AUTO_SNAPSHOT or FORWARD_STAGED, got %r.' % strategy, fields
    if strategy == 'FORWARD_STAGED' and re.search(DESTRUCTIVE_REMEDIATION_REGEX, fields['ROLLBACK_CMD'], re.IGNORECASE):
        return 'deploy_plan.md FORWARD_STAGED forbids destructive ROLLBACK_CMD.', fields
    return None, fields


def extract_deploy_commands(canonical: str) -> Tuple[Optional[str], List[str]]:
    '''Requires exactly one <deploy_commands> block of literal commands (no fences, bullets, # comments, or secrets).'''
    blocks = block_texts(canonical, 'deploy_commands')
    if len(blocks) != 1:
        return ('deploy_plan.md must contain exactly one <deploy_commands> block, found %d.' % len(blocks)), []
    lines = [line.strip() for line in blocks[0].splitlines() if line.strip()]
    if not lines:
        return 'deploy_plan.md <deploy_commands> block is empty.', []
    for line in lines:
        if CODE_FENCE_RE.match(line) or BULLET_RE.match(line) or line.startswith('#'):
            return 'deploy_plan.md <deploy_commands> must hold literal commands only (no fences, bullets or # comments).', []
        if SECRET_ASSIGN_RE.search(line):
            return 'deploy_plan.md <deploy_commands> must not contain inline secret/token/key/password assignments.', []
    return None, lines


def verify_dir_binding(explicit_cwd: str, meta: Dict[str, str], dir_dependent: bool,
                       plan_ws: Optional[str] = None) -> Optional[str]:
    '''Verifies EXEC_CWD, SOURCE_COMMIT == HEAD, and clean tree outside plan_ws/.scratchpad for dir-dependent deploys.'''
    actual_cwd = os.path.normcase(os.path.abspath(explicit_cwd))
    declared_cwd = meta.get('EXEC_CWD', '').strip()
    if declared_cwd and os.path.normcase(os.path.abspath(declared_cwd)) != actual_cwd:
        return 'Cwd (%s) does not match deploy_plan.md EXEC_CWD (%s).' % (explicit_cwd, declared_cwd)
    if not dir_dependent:
        return None
    if not declared_cwd:
        return 'directory-dependent deploy requires EXEC_CWD: in deploy_plan.md.'
    commit = meta.get('SOURCE_COMMIT', '').strip()
    if not commit or not HEX_SHA_RE.match(commit):
        return 'directory-dependent deploy requires a valid hex SOURCE_COMMIT: in deploy_plan.md.'
    code_head, head_out = _git_out(explicit_cwd, 'rev-parse', 'HEAD')
    code_target, target_out = _git_out(explicit_cwd, 'rev-parse', '--verify', commit + '^{commit}')
    if code_head != 0 or code_target != 0 or head_out.strip() != target_out.strip():
        return 'git HEAD (%s) does not match deploy_plan.md SOURCE_COMMIT (%s).' % (
            head_out.strip()[:12] or 'unavailable', commit[:12])
    code_st, status_out = _git_out(explicit_cwd, 'status', '--porcelain')
    if code_st != 0:
        return 'git status failed in %s; cannot verify clean deploy tree.' % explicit_cwd
    code_top, top_out = _git_out(explicit_cwd, 'rev-parse', '--show-toplevel')
    repo_top = os.path.realpath(top_out.strip() if (code_top == 0 and top_out.strip()) else explicit_cwd)
    ws_scratch = os.path.realpath(os.path.join(plan_ws or explicit_cwd, '.scratchpad'))
    rel_scratch = os.path.relpath(ws_scratch, repo_top).replace('\\', '/').strip('/').lower()
    dirty: List[str] = []
    for line in status_out.splitlines():
        if not line.strip():
            continue
        raw_entry = line[3:].strip()
        for part in raw_entry.split(' -> '):
            rel_p = part.strip().strip('"').replace('\\', '/').lstrip('/').lower()
            if rel_p != rel_scratch and not rel_p.startswith(rel_scratch + '/'):
                dirty.append(raw_entry)
                break
    if dirty:
        return 'working tree in %s is dirty (%s); commit or clean before deploying.' % (explicit_cwd, ', '.join(dirty[:5]))
    return None


def _resolve_plan_cwd(explicit_cwd: Optional[str], fallback_cwd: Optional[str], dir_dep: bool,
                      verbs: str) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
    if explicit_cwd and os.path.isdir(explicit_cwd):
        return explicit_cwd, None
    if dir_dep:
        return None, deny(DEPLOY_GATE_HEAD + 'pass explicit Cwd pointing to the workspace holding '
                          + DEPLOY_PLAN_RELATIVE + ' before running remote deploy command (%s).' % verbs)
    if fallback_cwd and os.path.isdir(fallback_cwd):
        return fallback_cwd, None
    if not explicit_cwd and not fallback_cwd:
        hive_root = str(resolve_hive_root())
        if os.path.isfile(os.path.join(hive_root, DEPLOY_PLAN_RELATIVE)):
            return hive_root, None
    return None, deny(DEPLOY_GATE_HEAD + 'pass explicit Cwd pointing to the workspace holding '
                      + DEPLOY_PLAN_RELATIVE + ' before running remote deploy command (%s).' % verbs)


def _approval_epoch(debate_log: Any, expected_sha: str) -> Optional[int]:
    if not isinstance(debate_log, list):
        return None
    for entry in reversed(debate_log):
        if (isinstance(entry, dict) and entry.get('order_sha256') == expected_sha
                and str(entry.get('verdict') or '').upper() == 'AGREE' and entry.get('allow_edits') is False):
            raw_at = str(entry.get('at') or '').strip()
            if raw_at:
                try:
                    return int(dt.datetime.fromisoformat(raw_at.replace('Z', '+00:00')).timestamp())
                except ValueError:
                    return None
    return None


def deploy_command_decision(raw_cmdline: str, explicit_cwd: Optional[str] = None, *,
                            fallback_cwd: Optional[str] = None,
                            allow_autonomous: bool = True,
                            snapshot_probe: Optional[SnapshotProbe] = None) -> Optional[Dict[str, str]]:
    '''Gates mutating remote deploy commands on Opus-approved exact-line deploy_plan.md, R2 rollback, live snapshot
    verification and Class A-E irreversible stop list; reversible L0 deploys and SSH probes pass autonomously.'''
    raw = str(raw_cmdline or '')
    info: Dict[str, Any] = classify_commands(raw)
    kind = str(info.get('kind') or 'NONE')
    if kind == 'NONE':
        return None
    if kind == 'AMBIGUOUS':
        return deny(DEPLOY_GATE_HEAD + 'ambiguous quoting, rephrase (%s).' % info['detail'])
    if kind in ('DENY_ENCODED', 'DENY_ENV'):
        return deny(DEPLOY_GATE_HEAD + str(info['detail']) + '.')
    if kind == 'DYNAMIC_FORCE_ASK':
        ask = {'decision': 'force_ask', 'reason': DYNAMIC_ASK_HEAD + str(info['detail'])
               + '. Verify carefully before allowing.'}
        return park_or_ask(ask, explicit_cwd or fallback_cwd) if allow_autonomous else ask
    single_ssh: Optional[Sequence[str]] = info.get('single_ssh_tokens')
    if single_ssh:
        probe = ssh_probe_decision(single_ssh, allow_autonomous=allow_autonomous)
        if probe is not None:
            return None if (allow_autonomous and probe.get('decision') == 'allow') else probe
    verbs = str(info.get('detail') or 'remote deploy')
    commands = info.get('commands') or []
    dir_dep = any(bool(item.get('dir_dependent')) for item in commands if isinstance(item, dict))
    search_cwd, cwd_err = _resolve_plan_cwd(explicit_cwd, fallback_cwd, dir_dep, verbs)
    if cwd_err or not search_cwd:
        return cwd_err
    found = find_deploy_plan_workspace(search_cwd)
    if found is None:
        return deny(DEPLOY_GATE_HEAD + 'no ' + DEPLOY_PLAN_RELATIVE + ' found from Cwd ' + search_cwd
                    + ' for command (%s). Draft .scratchpad/deploy_plan.md and run hive_team.py discuss --order with --model opus.'
                    % verbs)
    plan_ws, plan_path = found
    try:
        order_hash = load_order_hash()
    except Exception as exc:
        return deny(DEPLOY_GATE_HEAD + 'hive_order_hash unavailable (%s: %s).' % (type(exc).__name__, str(exc)[:160]))
    strict_text, _ = read_order(plan_path)
    if strict_text is None:
        return deny(DEPLOY_GATE_HEAD + plan_path + ' is unreadable or not valid UTF-8.')
    canonical = order_hash.canonical_order_text(strict_text)
    expected_sha = order_hash.order_sha256(strict_text)
    err, approved_lines = extract_deploy_commands(canonical)
    if err:
        return deny(DEPLOY_GATE_HEAD + err)
    rb_err, rb_fields = validate_rollback_contract(canonical)
    if rb_err:
        return deny(DEPLOY_GATE_HEAD + rb_err)
    normalized_cmd = raw.replace('\r\n', '\n').replace('\r', '\n').strip()
    if '\n' in normalized_cmd or normalized_cmd not in approved_lines:
        return deny(DEPLOY_GATE_HEAD + 'command does not match any exact stripped line in <deploy_commands> of '
                    + plan_path + '.')
    bind_err = verify_dir_binding(search_cwd, extract_plan_meta(canonical), dir_dep, plan_ws=plan_ws)
    if bind_err:
        return deny(DEPLOY_GATE_HEAD + bind_err)
    session = load_active_session(plan_ws)
    if session is None:
        return deny(DEPLOY_GATE_HEAD + os.path.join(plan_ws, SESSION_RELATIVE) + ' is missing or unreadable.')
    try:
        approved, reason = order_hash.approval_status(session.get('debate_log'), expected_sha,
                                                      required_models=DEPLOY_REQUIRED_MODELS)
    except Exception as exc:
        return deny(DEPLOY_GATE_HEAD + 'approval check failed (%s).' % type(exc).__name__)
    if not approved:
        return deny(DEPLOY_GATE_HEAD + str(reason) + ' (plan ' + plan_path + ', order_sha256 ' + expected_sha + ').')
    irrev = irreversible_remote_reason(normalized_cmd, rb_fields)
    if irrev:
        ask = {'decision': 'force_ask', 'reason': (
            'IRREVERSIBLE REMOTE ACTION (%s): %s. Confirm exact command: %s' % (irrev, plan_path, normalized_cmd))}
        return park_or_ask(ask, plan_ws) if allow_autonomous else ask
    strategy = rb_fields.get('STRATEGY', '').strip("`' ").upper()
    if strategy == 'AUTO_SNAPSHOT' and not is_safety_line(normalized_cmd, rb_fields):
        pre_snap = rb_fields.get('PRE_SNAPSHOT', '').strip()
        min_epoch = _approval_epoch(session.get('debate_log'), expected_sha)
        snap_ok, snap_detail = verify_live_snapshot(pre_snap, min_epoch=min_epoch, snapshot_probe=snapshot_probe)
        if not snap_ok:
            ask = {'decision': 'force_ask', 'reason': (
                'AUTO_SNAPSHOT PRE-CHECK: %s (%s): %s' % (snap_detail, plan_path, pre_snap))}
            return park_or_ask(ask, plan_ws) if allow_autonomous else ask
    if allow_autonomous:
        return None
    return {
        'decision': 'force_ask',
        'reason': (
            'PEER TEAM REMOTE DEPLOY APPROVAL: Opus approved %s (sha256 %s, STRATEGY=%s, ROLLBACK_CMD=%s). '
            'Confirm exact command: %s' % (
                plan_path, expected_sha[:12], strategy,
                rb_fields.get('ROLLBACK_CMD', '').strip()[:120], normalized_cmd)
        ),
    }


def l1_bash_deploy_decision(raw_cmdline: str, cwd: Optional[str] = None) -> str:
    '''Adapter for Claude Code PreToolUse (Bash / PowerShell): blocks every deny and force_ask (exit 2).'''
    decision = deploy_command_decision(raw_cmdline, cwd, allow_autonomous=False)
    if decision is None:
        return ''
    reason = str(decision.get('reason') or 'remote deploy or unverifiable dynamic command blocked in Claude')
    if decision.get('decision') == 'force_ask':
        return 'CLAUDE PRE-TOOL DEPLOY GATE (headless block; hand back to Alan/L0): ' + reason
    return reason
