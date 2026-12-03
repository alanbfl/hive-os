'''Infrastructure ground-truth parser and two-layer stale-fact detector for Debate Engine V2 (stdlib only).

Reads active (lxcs/vms) and retired nodes from INFRASTRUCTURE.yml without exposing IPs or SSH keys,
and checks peer replies for retired dependencies (Layer 1 hard fail) and non-negated aliases (Layer 2).
'''
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

DEPENDS_ON_RE = re.compile(
    r'^\s*(?:[-*]\s*)?(?:\*\*)?DEPENDS\s+ON(?:\*\*)?\s*:(?:\*\*)?\s*(.+)$',
    re.IGNORECASE | re.MULTILINE,
)
DEPENDS_SPLIT_RE = re.compile(r'[,;]+|\s+(?:and|y|&)\s+', re.IGNORECASE)
DEPENDS_TOKEN_ID_RE = re.compile(r'^(?:(?:lxc|vm|ct|node|contenedor)\s*)?(\d{2,5})$')
IPV4_RE = re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}\b')
PARENS_RE = re.compile(r'\([^)]*\)')
NONE_TOKENS = frozenset(('none', 'ninguno', 'ninguna', 'n/a', 'na', 'nothing', '-'))
NEGATION_RE = re.compile(
    r'\b(?:removed|retired|deleted|decommissioned|shut\s*down|offline|zero\s+live\s+money|cero\s+dinero|'
    r'eliminad[oa]s?|removid[oa]s?|apagad[oa]s?|retirad[oa]s?|ya\s+no\s+(?:existe|opera|corre|esta|hay)|'
    r'no\s+(?:live|active|longer|existe|opera|corre|esta|hay))\b',
    re.IGNORECASE,
)
SENTENCE_SPLIT_RE = re.compile(r'[\n.!?]+')
TOP_KEY_RE = re.compile(r'^([A-Za-z0-9_]+):\s*$')
ITEM_START_RE = re.compile(r'^(\s+)-\s+([A-Za-z0-9_]+):\s*(.*)$')
ITEM_FIELD_RE = re.compile(r'^(\s+)([A-Za-z0-9_]+):\s*(.*)$')
SUB_LIST_RE = re.compile(r'^(\s+)-\s+(.+)$')


def fold_ascii(text: str) -> str:
    decomposed = unicodedata.normalize('NFKD', text or '')
    return ''.join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1].strip()
    return val


def parse_infrastructure(hive_root: Optional[Path]) -> Dict[str, Any]:
    '''Stdlib parser for INFRASTRUCTURE.yml: extracts active id/name/status and retired id/name/aliases only.'''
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
                key, val = fld.group(2), fld.group(3).strip()
                if key == 'aliases':
                    parsed = [x for x in (_scalar(p) for p in val[1:-1].split(',')) if x]
                    cur['aliases'] = parsed if (val.startswith('[') and val.endswith(']')) else []
                    in_aliases = not val
                elif key in ('id', 'name', 'status'):
                    cur[key] = _scalar(val)
    active = [
        {'kind': kind, 'id': str(i['id']), 'name': str(i.get('name') or ''), 'status': str(i.get('status') or 'active')}
        for kind, key in (('lxc', 'lxcs'), ('vm', 'vms')) for i in sec[key] if i.get('id')
    ]
    retired = [
        {
            'id': str(i['id']), 'name': str(i.get('name') or ''), 'status': str(i.get('status') or 'retired'),
            'aliases': [a for a in (i.get('aliases') or []) if a] or ['LXC ' + str(i['id']), 'VM ' + str(i['id'])],
        }
        for i in sec['retired'] if i.get('id')
    ]
    return {'available': True, 'active': active, 'retired': retired}


def format_ground_truth(infra: Dict[str, Any]) -> str:
    '''Compact non-secret infrastructure ground truth for peer prompts (zero IPs or keys).'''
    if not infra.get('available') or (not infra.get('active') and not infra.get('retired')):
        return ''
    act = ', '.join('%s %s (%s, %s)' % (a['kind'].upper(), a['id'], a['name'] or 'unnamed', a['status'])
                    for a in infra['active'])
    ret = ', '.join('%s (%s, %s)' % (r['id'], r['name'] or 'unnamed', r['status'])
                    for r in infra['retired'])
    return (
        '[INFRASTRUCTURE GROUND TRUTH (INFRASTRUCTURE.yml)]\n'
        'Active nodes: %s\n'
        'Retired/removed nodes (DO NOT cite as active or depend on): %s\n'
        'Rule: Before VERDICT, include exactly one line: DEPENDS ON: <comma-separated active node ids, or none>.'
        % (act or 'none', ret or 'none')
    )


def _match_unparsed_retired(ftok: str, r_ids: set, r_names: Dict[str, str]) -> List[str]:
    if NEGATION_RE.search(ftok):
        return []
    cleaned = IPV4_RE.sub(' ', ftok)
    found = set()
    for rid in r_ids:
        if re.search(r'(?<!\w)(?:(?:lxc|vm|ct|node|contenedor)\s*)?' + re.escape(rid) + r'(?!\w)', cleaned):
            found.add(rid)
    for alias, rid in r_names.items():
        if len(alias) >= 4 and re.search(r'(?<!\w)' + re.escape(alias) + r'(?!\w)', cleaned):
            found.add(rid)
    return sorted(found)


def check_stale_facts(text: str, infra: Dict[str, Any]) -> Dict[str, Any]:
    '''Layer 1: hard-fails if DEPENDS ON cites a retired id/name/alias (active wins on reuse). Layer 2: alias warning.'''
    avail = bool(infra.get('available'))
    active_ids = {str(a['id']) for a in (infra.get('active') or []) if a.get('id')} if avail else set()
    retired = [r for r in (infra.get('retired') or []) if r.get('id') and str(r['id']) not in active_ids] if avail else []
    matches = list(DEPENDS_ON_RE.finditer(text or ''))
    missing = avail and not matches
    if not retired:
        return {'stale_ids': [], 'stale_mentions': [], 'depends_on': [], 'depends_on_missing': missing,
                'depends_on_unparsed': []}
    r_ids = {str(r['id']) for r in retired}
    r_names = {
        fold_ascii(tok): str(r['id'])
        for r in retired for tok in ([r.get('name') or ''] + list(r.get('aliases') or []))
        if tok and fold_ascii(tok)
    }
    depends_on, stale_set, unparsed = [], set(), []
    if matches:
        raw_line = PARENS_RE.sub('', matches[-1].group(1))
        for raw_tok in DEPENDS_SPLIT_RE.split(raw_line):
            cleaned = raw_tok.strip(" \t`'\"*.")
            ftok = ' '.join(fold_ascii(cleaned).split())
            if not ftok or ftok in NONE_TOKENS:
                continue
            if (m := DEPENDS_TOKEN_ID_RE.match(ftok)):
                depends_on.append(m.group(1))
                if m.group(1) in r_ids:
                    stale_set.add(m.group(1))
            elif ftok in r_names:
                depends_on.append(r_names[ftok])
                stale_set.add(r_names[ftok])
            else:
                hits = _match_unparsed_retired(ftok, r_ids, r_names)
                if hits:
                    depends_on.extend(hits)
                    stale_set.update(hits)
                else:
                    unparsed.append(cleaned)
    aliases = [a for r in retired for a in (r.get('aliases') or []) if len(a.strip()) >= 4 and not a.strip().isdigit()]
    mentions = {
        alias for sent in SENTENCE_SPLIT_RE.split(DEPENDS_ON_RE.sub('', text or ''))
        if (folded := fold_ascii(sent)) and not NEGATION_RE.search(folded)
        for alias in aliases if (fa := fold_ascii(alias)) and re.search(r'(?<!\w)' + re.escape(fa) + r'(?!\w)', folded)
    }
    return {
        'stale_ids': sorted(stale_set), 'stale_mentions': sorted(mentions),
        'depends_on': depends_on, 'depends_on_missing': missing, 'depends_on_unparsed': unparsed,
    }
