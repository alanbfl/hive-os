#!/usr/bin/env python3
'''The Hive Peer Team orchestrator (Alan, Gemini, Claude): team/* relay branches, collaborative/autonomous
sessions, multi-turn Claude debate via --resume, rate-limit cooldown, and 3-error dead-loop breaker.

Subcommands (--json): branch | session start|status|stop | discuss | finish | worktree | audit.
Exit codes: 0 ok, 1 fail, 2 usage/safety, 3 not active, 4 PAUSED_LIMIT, 5 PAUSED_DEAD_LOOP,
6 PAUSED_RATE_LIMIT, 7 PAUSED_WEEKLY_CAP.
'''
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, NoReturn, Optional, Sequence, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
for _path_dir in (SCRIPTS_DIR, SCRIPTS_DIR / 'hooks'):
    if str(_path_dir) not in sys.path:
        sys.path.insert(0, str(_path_dir))
from hive_team_git import (CHANGE_KINDS, EXIT_USAGE, TEAM_PREFIX, TeamError, apply_test_ratchet, changed_code_files,
                          checkpoint_round, current_branch, git, require_team_branch, require_workspace,
                          tcr_revert_round, untracked_files, working_tree_hash)
import hive_debate_gate
import hive_order_hash
import hive_peer_telemetry
import hive_rate_limit
import hive_team_audit
from hive_team_audit import (KIND_NOTES, PEER_DIRECTIVE, READ_ONLY_NOTE, RELAY_NOTE, extract_verdict, parse_mode_instruction,
                            parse_reply, parse_reply_meta)
import hive_team_finish
import hive_team_prune
import hive_team_worktree
PROTECTED_BRANCHES = ('main', 'master', 'head')
SESSION_RELATIVE = Path('.scratchpad') / 'team_session.json'
REPLY_RELATIVE = Path('.scratchpad') / 'peer_reply.md'
MODES = ('collaborative', 'autonomous')
MODELS = ('opus', 'sonnet', 'fable')
READ_ONLY_MODEL, EDIT_MODEL = 'sonnet', 'opus'
DEFAULT_MODEL = READ_ONLY_MODEL
DEFAULT_MAX_ROUNDS, DEAD_LOOP_LIMIT, DEBATE_LOG_LIMIT = 6, 3, 50
STATUS_ACTIVE, STATUS_STOPPED, STATUS_EDITING = 'ACTIVE', 'STOPPED', 'EDITING'
STATUS_LIMIT, STATUS_DEAD_LOOP, STATUS_MERGED = 'PAUSED_LIMIT', 'PAUSED_DEAD_LOOP', 'MERGED'
STATUS_RATE_LIMIT, STATUS_WEEKLY_CAP = hive_rate_limit.STATUS_RATE_LIMIT, hive_rate_limit.STATUS_WEEKLY_CAP
LESSON_SOURCES = ('ALAN', 'ARBITER', 'TEAM_DEBATE')
EXIT_OK, EXIT_FAIL, EXIT_NOT_ACTIVE, EXIT_LIMIT, EXIT_DEAD_LOOP = 0, 1, 3, 4, 5
EXIT_RATE_LIMIT, EXIT_WEEKLY_CAP = hive_rate_limit.EXIT_RATE_LIMIT, hive_rate_limit.EXIT_WEEKLY_CAP
PEER_TIMEOUT, DIFF_STAT_LINES, SUMMARY_CHARS = 1800, 40, 160
READ_ONLY_TOOLS = hive_order_hash.READ_ONLY_TOOLS
SLUG_INVALID_RE = re.compile(r'[^a-z0-9_-]+')
POSITION_RE = re.compile(r':\d+:\d+:')
ENV_NAME_RE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=')
SECRET_ENV_NAMES = ('ANTHROPIC_API_KEY',)
SECRET_ENV_MARKERS = ('_API_KEY', '_SECRET', '_PASSWORD', '_PRIVATE_KEY', '_ACCESS_TOKEN', 'SERVICE_ROLE_KEY',
                      'AUTH_TOKEN')
PRESERVED_ENV_PREFIXES = ('CLAUDE_CODE_', 'HIVE_')

Runner = Callable[[List[str], str, Dict[str, str], str], Tuple[int, str, str]]
Arbiter = Callable[[str, List[str]], dict]
record_lesson, merge_into_base = hive_team_finish.record_lesson, hive_team_finish.merge_into_base
finish_team_branch = hive_team_finish.finish_team_branch

def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')

def sanitize_slug(slug: str) -> str:
    value = (slug or '').strip().lower()
    if value.startswith(TEAM_PREFIX):
        value = value[len(TEAM_PREFIX):]
    value = re.sub(r'-{2,}', '-', SLUG_INVALID_RE.sub('-', value)).strip('-_')
    if not value or value in PROTECTED_BRANCHES:
        raise TeamError('invalid team slug %r: use [a-z0-9_-] and never main or master' % slug)
    return value

def create_team_branch(workspace: str, slug: str) -> dict:
    '''Switches to team/<slug>, creating it from HEAD only when it does not exist yet.'''
    root = require_workspace(workspace)
    branch = TEAM_PREFIX + sanitize_slug(slug)
    if git(root, 'rev-parse', '--git-dir')[0] != 0:
        raise TeamError('not a git repository: %s' % root)
    if current_branch(root) == branch:
        return {'branch': branch, 'action': 'UNCHANGED'}
    exists = git(root, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + branch)[0] == 0
    code, out = git(root, 'checkout', branch) if exists else git(root, 'checkout', '-B', branch)
    if code != 0:
        raise TeamError('git checkout %s failed: %s' % (branch, ' '.join(out.split())[:200]), EXIT_FAIL)
    return {'branch': branch, 'action': 'SWITCHED' if exists else 'CREATED'}

def load_session(workspace: str) -> Optional[dict]:
    try:
        state = json.loads((Path(workspace) / SESSION_RELATIVE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None

def save_session(workspace: str, state: dict) -> dict:
    '''Writes team_session.json through a temp file and os.replace.'''
    state['updated_at'] = now_iso()
    hive_rate_limit.write_json_atomic(Path(workspace) / SESSION_RELATIVE, state, prefix='.team-')
    return state

def new_state(mode: str, branch: Optional[str], max_rounds: int, no_freeze: bool = False) -> dict:
    stamp = now_iso()
    state = {'mode': mode, 'status': STATUS_ACTIVE, 'branch': branch, 'max_rounds': max_rounds, 'current_round': 0,
             'consecutive_same_errors': 0, 'last_error_sig': '', 'claude_session_id': None, 'started_at': stamp,
             'updated_at': stamp, 'debate_log': []}
    if no_freeze:
        state['no_freeze'] = True
    return state

def start_session(workspace: str, mode: str, max_rounds: Optional[int] = None,
                  instruction: Optional[str] = None, no_freeze: bool = False) -> dict:
    '''Starts an ACTIVE session; an explicit max_rounds wins over the round cap parsed from instruction.'''
    root = require_workspace(workspace)
    if mode not in MODES:
        raise TeamError('invalid mode %r: choose one of %s' % (mode, ', '.join(MODES)))
    parsed = parse_mode_instruction(instruction) if instruction else None
    rounds = max_rounds if max_rounds is not None else parsed if parsed is not None else DEFAULT_MAX_ROUNDS
    if rounds <= 0:
        raise TeamError('max_rounds must be a positive integer, got %d' % rounds)
    branch = require_team_branch(root, 'autonomous mode') if mode == 'autonomous' else current_branch(root)
    hive_rate_limit.clear_manual_or_expired_quota(hive_rate_limit.resolve_quota_path())
    return save_session(str(root), new_state(mode, branch, rounds, no_freeze=no_freeze))

def stop_session(workspace: str, reason: Optional[str] = None) -> Optional[dict]:
    '''Sets status STOPPED; returns None (no-op) when no session exists.'''
    root = require_workspace(workspace)
    state = load_session(str(root))
    if state is None:
        return None
    state['status'] = STATUS_STOPPED
    state['stop_reason'] = ' '.join((reason or 'stopped by operator').split())[:200]
    return save_session(str(root), state)

def failure_signature(findings: Sequence[str]) -> str:
    lines = sorted({' '.join(POSITION_RE.sub(':', str(item)).split()) for item in findings}) or ['FAIL']
    return hashlib.sha1('\n'.join(lines).encode('utf-8')).hexdigest()[:16]

def update_error_breaker(state: dict, report: dict) -> dict:
    '''PASS resets the counter; a repeated failure signature counts up and trips PAUSED_DEAD_LOOP at 3.'''
    if report.get('verdict') == 'PASS':
        state['consecutive_same_errors'], state['last_error_sig'] = 0, ''
        return state
    signature = failure_signature(report.get('findings') or [])
    if signature == state.get('last_error_sig'):
        state['consecutive_same_errors'] = int(state.get('consecutive_same_errors') or 0) + 1
    else:
        state['consecutive_same_errors'], state['last_error_sig'] = 1, signature
    if state['consecutive_same_errors'] >= DEAD_LOOP_LIMIT:
        state['status'] = STATUS_DEAD_LOOP
    return state

def build_peer_prompt(workspace: str, brief: str, branch: Optional[str], diff_stat: str, live_memory: str,
                      allow_edits: bool, kind: str = 'behavioral', extra_blocks: Sequence[str] = ()) -> str:
    notes = [RELAY_NOTE.format(branch=branch), KIND_NOTES[kind]] if allow_edits else [READ_ONLY_NOTE]
    parts = [PEER_DIRECTIVE] + notes + ([live_memory] if live_memory else []) + [b for b in extra_blocks if b]
    git_lines = ['[GIT STATE]', 'Workspace: %s' % workspace, 'Branch: %s' % (branch or 'not a git repository')]
    if diff_stat.strip():
        git_lines += ['Diff stat:'] + diff_stat.strip().splitlines()[:DIFF_STAT_LINES]
    parts += ['\n'.join(git_lines), '[BRIEF]\n' + brief.strip()]
    return '\n\n'.join(parts) + '\n'

def build_claude_argv(model: str, workspace: str, session_id: Optional[str], allow_edits: bool,
                      new_session: bool, disallowed: str = READ_ONLY_TOOLS) -> List[str]:
    argv = ['claude', '-p', '--output-format', 'json', '--model', model, '--add-dir', workspace]
    if session_id and not new_session:
        argv += ['--resume', session_id]
    if allow_edits:
        return argv + ['--dangerously-skip-permissions']
    return argv + ['--permission-mode', 'plan', '--disallowedTools', disallowed]

def env_file_names(workspace: str) -> set:
    try:
        text = (Path(workspace) / '.env').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return set()
    return {match.group(1).upper() for match in map(ENV_NAME_RE.match, text.splitlines()) if match}

def peer_env(workspace: str, allow_edits: bool, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    '''Copies the environment without ANTHROPIC_API_KEY, secret-named keys and keys declared in <workspace>/.env.'''
    source = dict(os.environ if base is None else base)
    blocked = set(SECRET_ENV_NAMES) | env_file_names(workspace)
    clean = {key: value for key, value in source.items() if key.upper() not in blocked and (
        key.upper().startswith(PRESERVED_ENV_PREFIXES) or not any(mark in key.upper() for mark in SECRET_ENV_MARKERS))}
    return {**clean, 'HIVE_PEER_MODE': '1'} if allow_edits else clean

def resolve_claude_bin(binary: str = 'claude') -> Optional[str]:
    override = os.environ.get('HIVE_CLAUDE_BIN', '')
    if override:
        return override if os.path.isfile(override) else None
    if os.path.isfile(binary):
        return binary
    names = (binary + '.exe', binary + '.cmd', binary) if os.name == 'nt' else (binary,)
    resolved = next((found for found in map(shutil.which, names) if found), None)
    if resolved and resolved.lower().endswith('.cmd'):
        native = Path(resolved).parent / 'node_modules' / '@anthropic-ai' / 'claude-code' / 'bin' / 'claude.exe'
        if native.is_file():
            return str(native)
    return resolved

def default_runner(argv: List[str], prompt: str, env: Dict[str, str], cwd: str) -> Tuple[int, str, str]:
    resolved = resolve_claude_bin(argv[0]) if argv else None
    if resolved is None:
        return 127, '', 'claude binary not found on PATH or HIVE_CLAUDE_BIN'
    try:
        result = subprocess.run([resolved] + argv[1:], input=prompt, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', env=env, cwd=cwd, timeout=PEER_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, '', str(exc)
    return result.returncode, result.stdout or '', result.stderr or ''

def default_arbiter(workspace: str, files: List[str]) -> dict:
    import hive_arbiter
    return hive_arbiter.run_arbiter(workspace, files, check_ratchet=False)

def pause(workspace: Path, state: dict, status: str, code: int) -> Tuple[int, dict]:
    state['status'] = status
    save_session(str(workspace), state)
    return code, {'verdict': status, 'exit_code': code, 'status': status, 'round': state.get('current_round'),
                  'max_rounds': state.get('max_rounds')}

@hive_peer_telemetry.trace_discuss
def discuss_peer(workspace: str, brief_path: str, model: Optional[str] = None, allow_edits: bool = False,
                 new_session: bool = False, arbiter_files: Optional[Sequence[str]] = None,
                 runner: Optional[Runner] = None, arbiter: Optional[Arbiter] = None,
                 live_root: Optional[Path] = None, kind: str = 'behavioral', checkpoint: bool = False,
                 tcr: bool = False, allow_test_deletion: bool = False, order_path: Optional[str] = None,
                 enforce_hunk_citations: Optional[bool] = None, live_guard: Optional[tuple] = None,
                 projects_dir: Optional[Path] = None, now_epoch: Optional[float] = None,
                 debate_mode: Optional[str] = None, topic: Optional[str] = None,
                 conversation_id: Optional[str] = None, transcript_path: Optional[str] = None,
                 hive_root: Optional[Path] = None) -> Tuple[int, dict]:
    '''Runs one peer debate round; returns (exit code, result summary). An edit round enforces the Test-Count
    Ratchet against HEAD, commits a green round with checkpoint and reverts a failed round only with tcr. With
    order_path the round reviews that order read-only (Bash blocked) and records its canonical order_sha256.'''
    root = require_workspace(workspace)
    attempt_ok, attempt_verdict = False, None
    try:
        hive_order_hash.reject_order_with_edits(order_path, allow_edits)
        model = (EDIT_MODEL if allow_edits else READ_ONLY_MODEL) if model is None else model
        if model not in MODELS or kind not in CHANGE_KINDS:
            raise TeamError('invalid model %r or kind %r: choose %s and %s' % (model, kind, '|'.join(MODELS),
                                                                              '|'.join(CHANGE_KINDS)))
        state = load_session(str(root)) or new_state('collaborative', current_branch(root), DEFAULT_MAX_ROUNDS)
        blocked = hive_rate_limit.apply_pre_cooldown(root, state, save_session, now_epoch)
        if blocked is not None:
            attempt_verdict = str(blocked[1].get('verdict'))
            return blocked
        if state.get('status') != STATUS_ACTIVE:
            attempt_verdict = 'SESSION_NOT_ACTIVE'
            return EXIT_NOT_ACTIVE, {'verdict': 'SESSION_NOT_ACTIVE', 'exit_code': EXIT_NOT_ACTIVE, 'status': state.get('status')}
        if int(state.get('current_round') or 0) >= int(state.get('max_rounds') or 0):
            attempt_verdict = STATUS_LIMIT
            return pause(root, state, STATUS_LIMIT, EXIT_LIMIT)
        if int(state.get('consecutive_same_errors') or 0) >= DEAD_LOOP_LIMIT:
            attempt_verdict = STATUS_DEAD_LOOP
            return pause(root, state, STATUS_DEAD_LOOP, EXIT_DEAD_LOOP)
        branch = require_team_branch(root, '--allow-edits') if allow_edits else current_branch(root)
        try:
            brief = Path(brief_path).read_text(encoding='utf-8', errors='replace')
        except OSError as exc:
            raise TeamError('brief not readable: %s (%s)' % (brief_path, exc)) from exc
        brief, order_review, order_sha = hive_order_hash.prepare_order_review(brief, order_path)
        order_field = {'order_sha256': order_sha} if order_sha else {}
        hroot = hive_root if hive_root is not None else (live_root if live_root is not None else hive_team_worktree.resolve_hive_root(SCRIPTS_DIR))
        g_err, new_session, norm_topic, infra, extra_blocks, pack_chars = hive_debate_gate.prepare_debate_context(
            brief, debate_mode, topic, new_session, state, hroot, now_iso, allow_edits, brief_path,
            conversation_id, transcript_path, runner is None)
        if g_err:
            attempt_verdict = g_err.split(':', 1)[0].strip()[:40] or 'BRIEF_INVALID'
            raise TeamError(g_err)
        diff_stat = git(root, 'diff', '--stat')[1] if branch else ''
        import lessons_manager
        live = lessons_manager.format_live_memory(lessons_manager.normalize_project(root.name), root=live_root)
        live = live if allow_edits else hive_team_audit.filter_cost_lessons(live)
        prompt = build_peer_prompt(str(root), brief, branch, diff_stat, live, allow_edits, kind, extra_blocks)
        argv = build_claude_argv(model, str(root), state.get('claude_session_id'), allow_edits, new_session,
                                 hive_order_hash.disallowed_tools(order_review))
        pre_untracked = untracked_files(root) if allow_edits else []
        pre_head = hive_team_audit.head_sha(root) if allow_edits else None
        snapshot = hive_team_audit.live_snapshot(root, live_guard) if allow_edits else None
        run_started = float(now_epoch) if now_epoch is not None else hive_rate_limit.now_ts()
        if allow_edits:
            state['status'] = STATUS_EDITING
            save_session(str(root), state)
        try:
            code, stdout, stderr = (runner or default_runner)(argv, prompt, peer_env(str(root), allow_edits), str(root))
        finally:
            if allow_edits:
                state['status'] = STATUS_ACTIVE
                save_session(str(root), state)
        if allow_edits and hive_team_audit.live_snapshot(root, live_guard) != snapshot:
            attempt_verdict = 'TAMPER_DETECTED'
            return EXIT_FAIL, {'verdict': 'TAMPER_DETECTED', 'exit_code': EXIT_FAIL, 'status': state['status'],
                               'detail': 'live scripts checkout or hooks changed during the edit round'}
        outcome = hive_rate_limit.handle_runner_outcome(code, stdout, stderr, root, state, save_session, run_started,
                                                        projects_dir=projects_dir, now_epoch=now_epoch)
        if outcome is not None:
            attempt_verdict = str(outcome[1].get('verdict'))
            return outcome
        enforce = runner is None if enforce_hunk_citations is None else enforce_hunk_citations
        reply, verdict, entry, early = hive_debate_gate.record_peer_reply(
            root, REPLY_RELATIVE, stdout, state, branch, allow_edits, kind, model, allow_test_deletion,
            order_field, pre_head, enforce, SUMMARY_CHARS, DEBATE_LOG_LIMIT, EXIT_FAIL, parse_reply,
            extract_verdict, now_iso, working_tree_hash, hive_team_audit.review_citations, save_session,
            infra=infra, debate_mode=debate_mode, topic=norm_topic, context_pack_chars=pack_chars)
        attempt_ok, attempt_verdict = True, verdict
        if early is not None:
            return early
        arbiter_verdict, arbiter_findings = None, []
        files = list(arbiter_files or []) or (changed_code_files(root) if allow_edits else [])
        if allow_edits and files:
            report = (arbiter or default_arbiter)(str(root), files)
            if not allow_test_deletion:
                report = apply_test_ratchet(root, files + changed_code_files(root), report, 'HEAD')
            arbiter_verdict = report.get('verdict', 'FAIL')
            arbiter_findings = [str(item) for item in report.get('findings') or []]
            update_error_breaker(state, report)
            entry['arbiter'] = arbiter_verdict
        save_session(str(root), state)
        green = arbiter_verdict in (None, 'PASS')
        commit_sha = (checkpoint_round(root, state['current_round'], kind, verdict)
                      if allow_edits and checkpoint and green else None)
        review = dict(parse_reply_meta(stdout), reviewed_tree=working_tree_hash(root))
        entry.update(review)
        save_session(str(root), state)
        failed_diff = str(tcr_revert_round(root, pre_untracked)) if allow_edits and tcr and not green else None
        exit_code = EXIT_DEAD_LOOP if state['status'] == STATUS_DEAD_LOOP else EXIT_OK if green else EXIT_FAIL
        return exit_code, {'verdict': verdict, 'exit_code': exit_code, 'status': state['status'],
                           'round': state['current_round'], 'max_rounds': state['max_rounds'],
                           'session_id': state['claude_session_id'], 'reply_path': str(reply), 'arbiter': arbiter_verdict,
                           'consecutive_same_errors': state['consecutive_same_errors'],
                           'arbiter_findings': arbiter_findings, 'kind': kind, 'model': model, 'checkpoint_commit': commit_sha,
                           'tcr_reverted': failed_diff is not None, 'failed_diff_path': failed_diff,
                           **review, **order_field, **hive_debate_gate.extra_result_fields(entry)}
    finally:
        hive_rate_limit.record_attempt(root, attempt_ok, root / REPLY_RELATIVE if attempt_ok else None, attempt_verdict)

class TeamParser(argparse.ArgumentParser):
    '''Reports CLI errors as one POSIX line with exit 2 and disables abbreviated long flags (allow_abbrev=False).'''

    def __init__(self, *args, **kwargs) -> None:
        kwargs['allow_abbrev'] = False
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        sys.stderr.write('%s:1:1: [FAIL] [HIVE_TEAM:cli] %s\n' % (os.path.abspath(__file__), ' '.join(message.split())))
        sys.exit(EXIT_USAGE)

def add_command(sub, name: str) -> argparse.ArgumentParser:
    command = sub.add_parser(name, allow_abbrev=False)
    command.add_argument('workspace')
    command.add_argument('--json', action='store_true')
    return command

def build_parser() -> argparse.ArgumentParser:
    parser = TeamParser(prog='hive_team', description='The Hive Peer Team orchestrator.')
    sub = parser.add_subparsers(dest='command', required=True, parser_class=TeamParser)
    add_command(sub, 'branch').add_argument('slug')
    actions = sub.add_parser('session').add_subparsers(dest='action', required=True, parser_class=TeamParser)
    start = add_command(actions, 'start')
    start.add_argument('--mode', required=True, choices=MODES)
    start.add_argument('--max-rounds', type=int, default=None)
    start.add_argument('--parse-instruction', default=None)
    start.add_argument('--no-freeze', action='store_true')
    add_command(actions, 'status')
    add_command(actions, 'stop').add_argument('--reason', default=None)
    discuss = add_command(sub, 'discuss')
    discuss.add_argument('--brief', required=True)
    discuss.add_argument('--order', default=None)
    discuss.add_argument('--model', choices=MODELS, default=None)
    discuss.add_argument('--arbiter-files', nargs='+', default=None)
    discuss.add_argument('--kind', choices=CHANGE_KINDS, default='behavioral')
    for flag in ('--allow-edits', '--new-session', '--checkpoint', '--tcr', '--allow-test-deletion'):
        discuss.add_argument(flag, action='store_true')
    for flag in ('--mode', '--topic', '--conversation', '--transcript'):
        discuss.add_argument(flag, default=None)
    finish = add_command(sub, 'finish')
    for flag in ('--allow-test-deletion', '--allow-red-line-change', '--merge'):
        finish.add_argument(flag, action='store_true')
    for flag in ('--base', '--lesson-topic', '--lesson-text', '--override-disagreement'):
        finish.add_argument(flag, default=None)
    finish.add_argument('--lesson-source', choices=LESSON_SOURCES, default='TEAM_DEBATE')
    hive_team_prune.register_prune_parser(add_command, sub)
    audit = add_command(sub, 'audit')
    audit.add_argument('--verdict', required=True, choices=hive_team_audit.AUDIT_VERDICTS)
    audit.add_argument('--checked-files', nargs='+', required=True)
    audit.add_argument('--note', required=True)
    audit.add_argument('--base', default=None)
    return parser

def summary_line(result: dict) -> str:
    keys = ('verdict', 'branch', 'base_branch', 'action', 'mode', 'status', 'current_round', 'round', 'max_rounds',
            'model', 'arbiter', 'suite', 'peer_review', 'merged', 'order_sha256', 'worktree', 'rate_limit_type',
            'resets_at_iso')
    return 'HIVE TEAM ' + ' '.join('%s=%s' % (key, result[key]) for key in keys if result.get(key) is not None)

def run(args: argparse.Namespace) -> Tuple[int, dict]:
    if args.command == 'branch':
        return EXIT_OK, create_team_branch(args.workspace, args.slug)
    if args.command == 'worktree':
        return EXIT_OK, hive_team_worktree.create_worktree(args.workspace, args.slug, args.worktrees_root)
    if args.command == 'prune-worktrees':
        return EXIT_OK, hive_team_prune.prune_merged_worktrees(args.workspace, args.worktrees_root, args.base, args.dry_run)
    if args.command == 'audit':
        return hive_team_audit.record_audit(args.workspace, args.verdict, args.checked_files, args.note, args.base)
    if args.command == 'discuss':
        extra = {k: v for k, v in (('order_path', args.order), ('debate_mode', args.mode), ('topic', args.topic),
                                   ('conversation_id', args.conversation), ('transcript_path', args.transcript)) if v is not None}
        return discuss_peer(args.workspace, args.brief, args.model, args.allow_edits, args.new_session,
                            args.arbiter_files, kind=args.kind, checkpoint=args.checkpoint, tcr=args.tcr,
                            allow_test_deletion=args.allow_test_deletion, **extra)
    if args.command == 'finish':
        extra = {} if args.override_disagreement is None else {'override_disagreement': args.override_disagreement}
        if args.allow_red_line_change:
            extra['allow_red_line_change'] = True
        return finish_team_branch(args.workspace, args.merge, args.base, args.lesson_topic, args.lesson_text,
                                  args.lesson_source, allow_test_deletion=args.allow_test_deletion, **extra)
    if args.action == 'start':
        start_extra = {'no_freeze': True} if args.no_freeze else {}
        return EXIT_OK, start_session(args.workspace, args.mode, args.max_rounds, args.parse_instruction, **start_extra)
    if args.action == 'stop':
        return EXIT_OK, stop_session(args.workspace, args.reason) or {'status': 'NO_SESSION'}
    return EXIT_OK, load_session(str(require_workspace(args.workspace))) or {'status': 'NO_SESSION'}

def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        code, result = run(args)
    except TeamError as exc:
        label = args.command if args.command != 'session' else 'session:' + args.action
        sys.stderr.write('%s:1:1: [FAIL] [HIVE_TEAM:%s] %s\n' % (os.path.abspath(__file__), label, exc))
        return exc.code
    sys.stdout.write((json.dumps(result, indent=2) if args.json else summary_line(result)) + '\n')
    return code

if __name__ == '__main__':
    sys.exit(main())
