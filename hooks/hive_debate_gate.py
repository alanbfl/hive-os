'''Debate Engine V2 gating brick of The Hive Peer Team (stdlib only, shared by hive_team and stop_sentinel).'''
from __future__ import annotations

import json, os, re, unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
import hive_context_pack

format_ground_truth = hive_context_pack.format_ground_truth
try:
    from hive_plain_report import plain_spanish_findings
except Exception:
    plain_spanish_findings = None

VALID_DISCUSS_MODES, DESIGN_BLOCK_MIN_CHARS = ('design', 'review'), 10
DESIGN_REQUIRED_BLOCKS = ('alan_constraints', 'gemini_position', 'alternatives', 'decision_criteria')
TOPIC_RE, PARENS_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,63}$'), re.compile(r'\([^)]*\)')
CLOSURE_STATES = ('CONVERGED', 'ADOPTED', 'TIE_BREAKER', 'ALAN_ASKED_RAW')
CLOSURE_RE = re.compile(r'(?:<!--\s*HIVE_CLOSURE\s*:\s*|^\s*CLOSURE\s*:\s*)(CONVERGED|ADOPTED|TIE_BREAKER|ALAN_ASKED_RAW)\b', re.I | re.M)
OPTION_RE = re.compile(r'(?:^|\n)\s*(?:[-*+]\s*)?(?:\*\*)?(?:opcion|option|alternativa|alternative)\s+[a-z1-9]\b', re.I | re.M)
DEPENDS_ON_RE = re.compile(r'^\s*(?:[-*]\s*)?(?:\*\*)?DEPENDS\s+ON(?:\*\*)?\s*:\s*(.+)$', re.I | re.M)
DEPENDS_TOKEN_ID_RE = re.compile(r'^(?:(?:lxc|vm|ct|node|contenedor)\s+)?(\d{2,5})$')
NONE_TOKENS = frozenset(('none', 'ninguno', 'ninguna', 'n/a', 'na', 'nothing', '-'))
NEGATION_RE = re.compile(
    r'\b(?:removed|retired|deleted|decommissioned|shut\s*down|offline|zero\s+live\s+money|cero\s+dinero|'
    r'eliminad[oa]s?|removid[oa]s?|apagad[oa]s?|retirad[oa]s?|ya\s+no\s+(?:existe|opera|corre|esta|hay)|'
    r'no\s+(?:live|active|longer|existe|opera|corre|esta|hay))\b', re.I)
SENTENCE_SPLIT_RE, SECTION_END_RE = re.compile(r'[\n.!?]+'), re.compile(r'^\s{0,3}(?:#{1,6}\s+\S|VERDICT:)', re.I)
RESUMEN_HEADING_RE = re.compile(r'^\s{0,3}(?:#{1,6}\s*)?[*_]*\s*resumen para alan\b[*_:\s]*(.*)$', re.I)
TOP_KEY_RE, ITEM_START_RE = re.compile(r'^([A-Za-z0-9_]+):\s*$'), re.compile(r'^(\s+)-\s+([A-Za-z0-9_]+):\s*(.*)$')
ITEM_FIELD_RE, SUB_LIST_RE = re.compile(r'^(\s+)([A-Za-z0-9_]+):\s*(.*)$'), re.compile(r'^(\s+)-\s+(.+)$')
SESSION_REL = os.path.join('.scratchpad', 'team_session.json')
EXTRA_KEYS = ('debate_mode', 'topic', 'topic_round', 'stale_mentions', 'depends_on', 'depends_on_missing',
              'context_pack_chars', 'user_msgs_injected', 'jargon_findings')

def fold_ascii(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', text or '') if not unicodedata.combining(c)).lower()

def validate_design_brief(brief_text: str, debate_mode: Optional[str]) -> Optional[str]:
    if debate_mode is None or debate_mode == 'review':
        return None
    if debate_mode not in VALID_DISCUSS_MODES:
        return 'invalid debate mode %r: choose %s' % (debate_mode, '|'.join(VALID_DISCUSS_MODES))
    missing = ['<' + t + '>' for t in DESIGN_REQUIRED_BLOCKS
               if not (m := re.search(r'<' + t + r'\b[^>]*>(.*?)</' + t + r'>', brief_text or '', re.I | re.S))
               or len(''.join(m.group(1).split())) < DESIGN_BLOCK_MIN_CHARS]
    return ('BRIEF_INVALID: --mode design requires non-empty blocks: ' + ', '.join(missing)) if missing else None

def apply_topic_state(state: dict, topic: Optional[str], new_session: bool,
                      now_iso_fn: Callable[[], str]) -> Tuple[bool, Optional[str], Optional[str]]:
    prev = state.get('topic')
    if topic is None:
        if prev:
            state.update(topic=None, topic_round=0, topic_started_at=None, claude_session_id=None, user_msgs_injected=False)
            return True, None, None
        return new_session, None, None
    slug = topic.strip().lower()
    if not TOPIC_RE.match(slug):
        return new_session, None, 'invalid --topic %r: use [a-z0-9_-] (1..64 chars)' % topic
    if new_session or slug != prev:
        state.update(topic=slug, topic_round=0, topic_started_at=now_iso_fn(), claude_session_id=None, user_msgs_injected=False)
        return True, slug, None
    return False, slug, None
def _scalar(raw: str) -> str:
    v = raw.strip()
    return v[1:-1].strip() if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"') else v

def parse_infrastructure(hive_root: Optional[Path]) -> Dict[str, Any]:
    path = (Path(hive_root) / 'INFRASTRUCTURE.yml') if hive_root is not None else None
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines() if path and path.is_file() else None
    except OSError:
        lines = None
    if lines is None:
        return {'available': False, 'active': [], 'retired': []}
    sec: Dict[str, List[Dict[str, Any]]] = {'lxcs': [], 'vms': [], 'retired': []}
    sname, cur, indent, in_aliases = None, None, 0, False
    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith('#'):
            continue
        if (top := TOP_KEY_RE.match(raw)):
            sname, cur, in_aliases = (top.group(1) if top.group(1) in sec else None), None, False
        elif sname and (st := ITEM_START_RE.match(raw)) and (cur is None or len(st.group(1)) <= indent):
            item: Dict[str, Any] = {st.group(2): _scalar(st.group(3))}
            indent, cur, in_aliases = len(st.group(1)), item, False
            sec[sname].append(item)
        elif cur is not None and in_aliases and (sub := SUB_LIST_RE.match(raw)) and len(sub.group(1)) > indent:
            cur['aliases'] = list(cur.get('aliases') or []) + [_scalar(sub.group(2))]
        elif cur is not None:
            in_aliases = False
            if (fld := ITEM_FIELD_RE.match(raw)) and len(fld.group(1)) > indent:
                k, v = fld.group(2), fld.group(3).strip()
                if k == 'aliases':
                    cur['aliases'], in_aliases = ([x for x in (_scalar(p) for p in v[1:-1].split(',')) if x] if v.startswith('[') and v.endswith(']') else []), (not v)
                elif k in ('id', 'name', 'status'):
                    cur[k] = _scalar(v)
    return {
        'available': True,
        'active': [{'kind': k, 'id': str(i['id']), 'name': str(i.get('name') or ''), 'status': str(i.get('status') or 'active')}
                   for k, key in (('lxc', 'lxcs'), ('vm', 'vms')) for i in sec[key] if i.get('id')],
        'retired': [{'id': str(i['id']), 'name': str(i.get('name') or ''), 'status': str(i.get('status') or 'retired'),
                     'aliases': [a for a in (i.get('aliases') or []) if a] or ['LXC ' + str(i['id']), 'VM ' + str(i['id'])]}
                    for i in sec['retired'] if i.get('id')],
    }

def check_stale_facts(text: str, infra: Dict[str, Any]) -> Dict[str, Any]:
    avail = bool(infra.get('available'))
    active_ids = {str(a['id']) for a in (infra.get('active') or []) if a.get('id')} if avail else set()
    retired = [r for r in (infra.get('retired') or []) if r.get('id') and str(r['id']) not in active_ids] if avail else []
    matches = list(DEPENDS_ON_RE.finditer(text or ''))
    missing = avail and not matches
    if not retired:
        return {'stale_ids': [], 'stale_mentions': [], 'depends_on': [], 'depends_on_missing': missing}
    r_ids = {str(r['id']) for r in retired}
    r_names = {fold_ascii(t): str(r['id']) for r in retired for t in ([r.get('name') or ''] + list(r.get('aliases') or [])) if t and fold_ascii(t)}
    depends_on, stale_set = [], set()
    for tok in (re.split(r'[,;]+', PARENS_RE.sub('', matches[-1].group(1))) if matches else ()):
        ftok = ' '.join(fold_ascii(tok).split())
        if not ftok or ftok in NONE_TOKENS:
            continue
        if (m := DEPENDS_TOKEN_ID_RE.match(ftok)):
            depends_on.append(m.group(1))
            if m.group(1) in r_ids:
                stale_set.add(m.group(1))
        elif ftok in r_names:
            depends_on.append(r_names[ftok])
            stale_set.add(r_names[ftok])
    aliases = [a for r in retired for a in (r.get('aliases') or []) if len(a.strip()) >= 4 and not a.strip().isdigit()]
    mentions = {a for s in SENTENCE_SPLIT_RE.split(DEPENDS_ON_RE.sub('', text or '')) if (f := fold_ascii(s)) and not NEGATION_RE.search(f)
                for a in aliases if (fa := fold_ascii(a)) and re.search(r'(?<!\w)' + re.escape(fa) + r'(?!\w)', f)}
    return {'stale_ids': sorted(stale_set), 'stale_mentions': sorted(mentions), 'depends_on': depends_on, 'depends_on_missing': missing}

def _resumen_bounds(text: str) -> Tuple[Optional[int], int, Optional[str]]:
    lines = (text or '').splitlines()
    for idx, line in enumerate(lines):
        if (m := RESUMEN_HEADING_RE.match(line)):
            body, end = ([m.group(1)] if m.group(1).strip() else []), idx + 1
            while end < len(lines) and not SECTION_END_RE.match(lines[end]):
                body.append(lines[end])
                end += 1
            return idx, end, '\n'.join(body).strip()
    return None, 0, None

def extract_resumen(text: str) -> Optional[str]:
    return _resumen_bounds(text)[2]

def prepare_debate_context(brief_text: str, debate_mode: Optional[str], topic: Optional[str], new_session: bool,
                           state: dict, hive_root: Optional[Path], now_iso_fn: Callable[[], str],
                           allow_edits: bool = False, brief_path: Optional[str] = None,
                           conversation_id: Optional[str] = None, transcript_path: Optional[str] = None,
                           require_transcript: bool = False,
                           ) -> Tuple[Optional[str], bool, Optional[str], Dict[str, Any], List[str], int]:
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
    perr, pack, pchars = hive_context_pack.build_context_pack(
        hive_root, format_ground_truth(infra), allow_edits, brief_path, conversation_id, transcript_path,
        state.get('topic_started_at') if norm_topic else None, debate_mode == 'design' and require_transcript and not allow_edits,
        verify_explicit=require_transcript)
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
    entry: Dict[str, Any] = {'round': state['current_round'], 'verdict': verdict, 'allow_edits': allow_edits,
                             'kind': kind, 'model': model, 'at': now_iso_fn(), 'summary': ' '.join(text.split())[:summary_chars]}
    entry.update(({'allow_test_deletion': True} if allow_test_deletion else {}), **order_field)
    entry.update({k: v for k, v in (('debate_mode', debate_mode), ('topic', topic), ('topic_round', state.get('topic_round') if topic else None),
                  ('context_pack_chars', context_pack_chars or None), ('user_msgs_injected', True if (not allow_edits and state.get('user_msgs_injected')) else None),
                  ('depends_on', stale['depends_on'] or None), ('depends_on_missing', True if stale['depends_on_missing'] else None),
                  ('stale_mentions', stale['stale_mentions'] or None), ('jargon_findings', jargon or None)) if v is not None})
    if allow_edits:
        entry.update(pre_edit_head=pre_head, post_edit_tree=working_tree_hash_fn(root), live_integrity_ok=True)
    def _fail(code_name: str, payload: dict) -> Tuple[Path, str, dict, Tuple[int, dict]]:
        state['debate_log'] = (list(state.get('debate_log') or []) + [entry])[-debate_log_limit:]
        save_session_fn(str(root), state)
        return reply, code_name, entry, (exit_fail, {'verdict': code_name, 'exit_code': exit_fail, 'status': state['status'], **payload})
    if stale['stale_ids']:
        entry.update(raw_verdict=verdict, verdict='STALE_FACT_DETECTED', stale_ids=stale['stale_ids'])
        return _fail('STALE_FACT_DETECTED', {'raw_verdict': verdict, 'stale_ids': stale['stale_ids'], 'stale_mentions': stale['stale_mentions'],
                     'reply_path': str(reply), 'detail': 'peer reply depends on retired node(s): ' + ', '.join(stale['stale_ids'])})
    cited = None if allow_edits or not enforce_citations else review_citations_fn(root, text)
    if cited is not None:
        entry['hunk_citations_verified'] = cited
    if cited is False:
        return _fail('HOLLOW_REVIEW', {'detail': 'read-only review lacks a path:line citation inside each changed diff hunk'})
    state['debate_log'] = (list(state.get('debate_log') or []) + [entry])[-debate_log_limit:]
    return reply, verdict, entry, None
def stop_debate_check(folder: str, response_text: str) -> Tuple[Optional[str], bool]:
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
        return 'STOP SENTINEL [STALE_FACT_DETECTED]: latest peer reply depended on retired infrastructure (%s). Re-run discuss with current ground truth.' % ids, True
    if last.get('debate_mode') != 'design':
        return None, False
    found = CLOSURE_RE.findall(response_text or '')
    closure = found[-1].upper() if found else ''
    if not closure:
        return 'STOP SENTINEL [DEBATE CLOSURE]: design debate requires <!-- HIVE_CLOSURE: CONVERGED|ADOPTED|TIE_BREAKER|ALAN_ASKED_RAW --> for ' + verdict + '.', False
    if (closure == 'CONVERGED' and verdict != 'AGREE') or (closure == 'ADOPTED' and verdict not in ('REVISE', 'AGREE')):
        return 'STOP SENTINEL [DEBATE CLOSURE]: %s invalid for peer verdict %s.' % (closure, verdict), False
    if closure == 'TIE_BREAKER':
        s, e, _ = _resumen_bounds(response_text or '')
        lines = (response_text or '').splitlines()
        if len(OPTION_RE.findall(fold_ascii('\n'.join(lines[:s] + lines[e:]) if s is not None else (response_text or '')))) < 2:
            return 'STOP SENTINEL [DEBATE CLOSURE]: TIE_BREAKER requires at least 2 concrete options (Opcion A/B) outside Resumen.', False
    return None, False
