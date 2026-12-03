'''Debate Engine V2 post-reply and deterministic gating brick of The Hive Peer Team (stdlib only).

Shared by hive_team.py and hooks/stop_sentinel.py: design brief validation, topic and session
isolation, stale-fact and hunk-citation recording, and non-coercive 4-state design closure.
'''
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import hive_context_pack
from hive_infra_truth import check_stale_facts, fold_ascii, format_ground_truth, parse_infrastructure

try:
    from hive_plain_report import plain_spanish_findings
except Exception:
    plain_spanish_findings = None

__all__ = (
    'VALID_DISCUSS_MODES', 'DESIGN_REQUIRED_BLOCKS', 'CLOSURE_STATES', 'fold_ascii',
    'parse_infrastructure', 'format_ground_truth', 'check_stale_facts',
    'validate_design_brief', 'apply_topic_state', 'prepare_debate_context',
    'extra_result_fields', 'record_peer_reply', 'stop_debate_check',
)

VALID_DISCUSS_MODES = ('design', 'review')
DESIGN_REQUIRED_BLOCKS = ('alan_constraints', 'gemini_position', 'alternatives', 'decision_criteria')
DESIGN_BLOCK_MIN_CHARS = 10
TOPIC_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,63}$')
CLOSURE_STATES = ('CONVERGED', 'ADOPTED', 'TIE_BREAKER', 'ALAN_ASKED_RAW')
CLOSURE_RE = re.compile(
    r'(?:<!--\s*HIVE_CLOSURE\s*:\s*|^\s*CLOSURE\s*:\s*)(CONVERGED|ADOPTED|TIE_BREAKER|ALAN_ASKED_RAW)\b',
    re.IGNORECASE | re.MULTILINE,
)
OPTION_RE = re.compile(
    r'(?:^|\n)\s*(?:[-*+]\s*)?(?:\*\*)?(?:opcion|option|alternativa|alternative)\s+[a-z1-9]\b',
    re.IGNORECASE | re.MULTILINE,
)
RESUMEN_HEADING_RE = re.compile(r'^\s{0,3}(?:#{1,6}\s*)?[*_]*\s*resumen para alan\b[*_:\s]*(.*)$', re.IGNORECASE)
SECTION_END_RE = re.compile(r'^\s{0,3}(?:#{1,6}\s+\S|VERDICT:)', re.IGNORECASE)
SESSION_REL = os.path.join('.scratchpad', 'team_session.json')
EXTRA_KEYS = (
    'debate_mode', 'topic', 'topic_round', 'stale_mentions', 'depends_on', 'depends_on_missing',
    'depends_on_unparsed', 'context_pack_chars', 'user_msgs_injected', 'jargon_findings',
)


def validate_design_brief(brief_text: str, debate_mode: Optional[str]) -> Optional[str]:
    '''Returns an error string if debate_mode is invalid or a design brief lacks any required block.'''
    if debate_mode is None or debate_mode == 'review':
        return None
    if debate_mode not in VALID_DISCUSS_MODES:
        return 'invalid debate mode %r: choose %s' % (debate_mode, '|'.join(VALID_DISCUSS_MODES))
    missing = [
        '<' + tag + '>' for tag in DESIGN_REQUIRED_BLOCKS
        if not (m := re.search(r'<' + tag + r'\b[^>]*>(.*?)</' + tag + r'>', brief_text or '', re.I | re.S))
        or len(''.join(m.group(1).split())) < DESIGN_BLOCK_MIN_CHARS
    ]
    return ('BRIEF_INVALID: --mode design requires non-empty blocks: ' + ', '.join(missing)) if missing else None


def apply_topic_state(state: dict, topic: Optional[str], new_session: bool,
                      now_iso_fn: Callable[[], str]) -> Tuple[bool, Optional[str], Optional[str]]:
    '''Applies topic isolation to session state. Returns (effective_new_session, normalized_topic, error).'''
    prev = state.get('topic')
    if topic is None:
        if prev:
            state.update(topic=None, topic_round=0, topic_started_at=None,
                         claude_session_id=None, user_msgs_injected=False)
            return True, None, None
        return new_session, None, None
    slug = topic.strip().lower()
    if not TOPIC_RE.match(slug):
        return new_session, None, 'invalid --topic %r: use [a-z0-9_-] (1..64 chars)' % topic
    if new_session or slug != prev:
        state.update(topic=slug, topic_round=0, topic_started_at=now_iso_fn(),
                     claude_session_id=None, user_msgs_injected=False)
        return True, slug, None
    return False, slug, None


def _resumen_bounds(text: str) -> Tuple[Optional[int], int, Optional[str]]:
    lines = (text or '').splitlines()
    for idx, line in enumerate(lines):
        if (match := RESUMEN_HEADING_RE.match(line)):
            body, end = ([match.group(1)] if match.group(1).strip() else []), idx + 1
            while end < len(lines) and not SECTION_END_RE.match(lines[end]):
                body.append(lines[end])
                end += 1
            return idx, end, '\n'.join(body).strip()
    return None, 0, None


def extract_resumen(text: str) -> Optional[str]:
    return _resumen_bounds(text)[2]


def prepare_debate_context(
    brief_text: str, debate_mode: Optional[str], topic: Optional[str], new_session: bool,
    state: dict, hive_root: Optional[Path], now_iso_fn: Callable[[], str],
    allow_edits: bool = False, brief_path: Optional[str] = None,
    conversation_id: Optional[str] = None, transcript_path: Optional[str] = None,
    require_transcript: bool = False,
) -> Tuple[Optional[str], bool, Optional[str], Dict[str, Any], List[str], int]:
    '''Validates design brief, isolates topic/untrusted sessions before edits, and builds context pack.'''
    if (err := validate_design_brief(brief_text, debate_mode)):
        return err, new_session, topic, {}, [], 0
    eff_new, norm_topic, terr = apply_topic_state(state, topic, new_session, now_iso_fn)
    if terr:
        return terr, new_session, None, {}, [], 0
    if allow_edits and state.get('user_msgs_injected'):
        eff_new = True
        state.update(claude_session_id=None, user_msgs_injected=False)
    elif eff_new:
        state['user_msgs_injected'] = False
    infra = parse_infrastructure(hive_root)
    req_tr = debate_mode == 'design' and require_transcript and not allow_edits
    perr, pack, pchars = hive_context_pack.build_context_pack(
        hive_root, format_ground_truth(infra), allow_edits, brief_path, conversation_id, transcript_path,
        state.get('topic_started_at') if norm_topic else None, req_tr, verify_explicit=require_transcript,
    )
    if perr:
        return perr, eff_new, norm_topic, infra, [], 0
    if hive_context_pack.has_user_messages(pack):
        state['user_msgs_injected'] = True
    return None, eff_new, norm_topic, infra, ([pack] if pack else []), pchars


def extra_result_fields(entry: dict) -> Dict[str, Any]:
    return {k: entry[k] for k in EXTRA_KEYS if k in entry}


def record_peer_reply(
    root: Path, reply_rel: Path, stdout: str, state: dict, branch: Optional[str], allow_edits: bool, kind: str,
    model: str, allow_test_deletion: bool, order_field: Dict[str, Any], pre_head: Optional[str],
    enforce_citations: bool, summary_chars: int, debate_log_limit: int, exit_fail: int,
    parse_reply_fn: Callable[[str], Tuple[str, Optional[str]]], extract_verdict_fn: Callable[[str], str],
    now_iso_fn: Callable[[], str], working_tree_hash_fn: Callable[[Path], Optional[str]],
    review_citations_fn: Callable[[Path, str], Optional[bool]], save_session_fn: Callable[[str, dict], dict],
    infra: Optional[Dict[str, Any]] = None, debate_mode: Optional[str] = None, topic: Optional[str] = None,
    context_pack_chars: int = 0,
) -> Tuple[Path, str, dict, Optional[Tuple[int, dict]]]:
    '''Writes peer_reply.md, enforces stale-fact and hunk-citation gates, and records debate_log.'''
    text, session_id = parse_reply_fn(stdout)
    reply = root / reply_rel
    reply.parent.mkdir(parents=True, exist_ok=True)
    reply.write_text(text, encoding='utf-8', newline='\n')
    verdict = extract_verdict_fn(text)
    state.update(current_round=int(state.get('current_round') or 0) + 1, branch=branch,
                 claude_session_id=session_id or state.get('claude_session_id'))
    if topic:
        state['topic_round'] = int(state.get('topic_round') or 0) + 1
    stale, resumen = check_stale_facts(text, infra or {}), extract_resumen(text)
    jargon = plain_spanish_findings(resumen)[:6] if resumen and plain_spanish_findings is not None else []
    entry: Dict[str, Any] = {
        'round': state['current_round'], 'verdict': verdict, 'allow_edits': allow_edits,
        'kind': kind, 'model': model, 'at': now_iso_fn(), 'summary': ' '.join(text.split())[:summary_chars],
    }
    entry.update(({'allow_test_deletion': True} if allow_test_deletion else {}), **order_field)
    optional_fields = (
        ('debate_mode', debate_mode), ('topic', topic),
        ('topic_round', state.get('topic_round') if topic else None),
        ('context_pack_chars', context_pack_chars or None),
        ('user_msgs_injected', True if (not allow_edits and state.get('user_msgs_injected')) else None),
        ('depends_on', stale['depends_on'] or None),
        ('depends_on_missing', True if stale['depends_on_missing'] else None),
        ('depends_on_unparsed', stale['depends_on_unparsed'] or None),
        ('stale_mentions', stale['stale_mentions'] or None),
        ('jargon_findings', jargon or None),
    )
    entry.update({k: v for k, v in optional_fields if v is not None})
    if allow_edits:
        entry.update(pre_edit_head=pre_head, post_edit_tree=working_tree_hash_fn(root), live_integrity_ok=True)

    def _fail(code_name: str, payload: dict) -> Tuple[Path, str, dict, Tuple[int, dict]]:
        state['debate_log'] = (list(state.get('debate_log') or []) + [entry])[-debate_log_limit:]
        save_session_fn(str(root), state)
        out = {'verdict': code_name, 'exit_code': exit_fail, 'status': state['status'], **payload}
        return reply, code_name, entry, (exit_fail, out)

    if stale['stale_ids']:
        entry.update(raw_verdict=verdict, verdict='STALE_FACT_DETECTED', stale_ids=stale['stale_ids'])
        return _fail('STALE_FACT_DETECTED', {
            'raw_verdict': verdict, 'stale_ids': stale['stale_ids'], 'stale_mentions': stale['stale_mentions'],
            'reply_path': str(reply), 'detail': 'peer reply depends on retired node(s): ' + ', '.join(stale['stale_ids']),
        })
    cited = None if allow_edits or not enforce_citations else review_citations_fn(root, text)
    if cited is not None:
        entry['hunk_citations_verified'] = cited
    if cited is False:
        return _fail('HOLLOW_REVIEW', {
            'detail': 'read-only review lacks a path:line citation inside each changed diff hunk',
        })
    state['debate_log'] = (list(state.get('debate_log') or []) + [entry])[-debate_log_limit:]
    return reply, verdict, entry, None


def stop_debate_check(folder: str, response_text: str) -> Tuple[Optional[str], bool]:
    '''One-shot Stop sentinel check for STALE_FACT_DETECTED and non-coercive 4-state design closure.'''
    path = os.path.join(folder, SESSION_REL)
    try:
        state = json.loads(Path(path).read_text(encoding='utf-8', errors='replace')) if os.path.isfile(path) else {}
    except (OSError, ValueError):
        return None, False
    log = state.get('debate_log') if isinstance(state, dict) else None
    if not isinstance(log, list) or not log or not isinstance(log[-1], dict):
        return None, False
    last, verdict = log[-1], str(log[-1].get('verdict') or '').upper()
    if verdict == 'STALE_FACT_DETECTED':
        ids = ', '.join(str(x) for x in (last.get('stale_ids') or [])) or 'retired node'
        msg = ('STOP SENTINEL [STALE_FACT_DETECTED]: latest peer reply depended on retired infrastructure '
               '(%s). Re-run discuss with current ground truth.' % ids)
        return msg, True
    if last.get('debate_mode') != 'design':
        return None, False
    found = CLOSURE_RE.findall(response_text or '')
    closure = found[-1].upper() if found else ''
    if not closure:
        return ('STOP SENTINEL [DEBATE CLOSURE]: design debate requires '
                '<!-- HIVE_CLOSURE: CONVERGED|ADOPTED|TIE_BREAKER|ALAN_ASKED_RAW --> for ' + verdict + '.'), False
    if (closure == 'CONVERGED' and verdict != 'AGREE') or (closure == 'ADOPTED' and verdict not in ('REVISE', 'AGREE')):
        return 'STOP SENTINEL [DEBATE CLOSURE]: %s invalid for peer verdict %s.' % (closure, verdict), False
    if closure == 'TIE_BREAKER':
        start, end, _ = _resumen_bounds(response_text or '')
        lines = (response_text or '').splitlines()
        body = '\n'.join(lines[:start] + lines[end:]) if start is not None else (response_text or '')
        if len(OPTION_RE.findall(fold_ascii(body))) < 2:
            return ('STOP SENTINEL [DEBATE CLOSURE]: TIE_BREAKER requires at least 2 concrete options '
                    '(Opcion A/B) outside Resumen.'), False
    return None, False
