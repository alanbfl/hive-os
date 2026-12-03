'''Debate Engine V2 post-reply and gating brick of The Hive Peer Team (stdlib only).

Lives in hooks/ so both hive_team.py and hooks/stop_sentinel.py import one shared canonical module.
'''
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple


def record_peer_reply(
    root: Path, reply_rel: Path, stdout: str, state: dict, branch: Optional[str], allow_edits: bool, kind: str,
    model: str, allow_test_deletion: bool, order_field: Dict[str, Any], pre_head: Optional[str],
    enforce_citations: bool, summary_chars: int, debate_log_limit: int, exit_fail: int,
    parse_reply_fn: Callable[[str], Tuple[str, Optional[str]]], extract_verdict_fn: Callable[[str], str],
    now_iso_fn: Callable[[], str], working_tree_hash_fn: Callable[[Path], Optional[str]],
    review_citations_fn: Callable[[Path, str], Optional[bool]], save_session_fn: Callable[[str, dict], dict],
) -> Tuple[Path, str, dict, Optional[Tuple[int, dict]]]:
    '''Writes peer_reply.md, updates session state and debate_log, and checks hunk citations.'''
    text, session_id = parse_reply_fn(stdout)
    reply = root / reply_rel
    reply.parent.mkdir(parents=True, exist_ok=True)
    reply.write_text(text, encoding='utf-8', newline='\n')
    verdict = extract_verdict_fn(text)
    state.update(current_round=int(state.get('current_round') or 0) + 1, branch=branch,
                 claude_session_id=session_id or state.get('claude_session_id'))
    entry: Dict[str, Any] = {
        'round': state['current_round'], 'verdict': verdict, 'allow_edits': allow_edits, 'kind': kind,
        'model': model, 'at': now_iso_fn(), 'summary': ' '.join(text.split())[:summary_chars],
    }
    entry.update(({'allow_test_deletion': True} if allow_test_deletion else {}), **order_field)
    if allow_edits:
        entry.update(pre_edit_head=pre_head, post_edit_tree=working_tree_hash_fn(root), live_integrity_ok=True)
    cited = None if allow_edits or not enforce_citations else review_citations_fn(root, text)
    if cited is not None:
        entry['hunk_citations_verified'] = cited
    state['debate_log'] = (list(state.get('debate_log') or []) + [entry])[-debate_log_limit:]
    if cited is False:
        save_session_fn(str(root), state)
        hollow = (exit_fail, {
            'verdict': 'HOLLOW_REVIEW', 'exit_code': exit_fail, 'status': state['status'],
            'detail': 'read-only review lacks a path:line citation inside each changed diff hunk',
        })
        return reply, 'HOLLOW_REVIEW', entry, hollow
    return reply, verdict, entry, None
