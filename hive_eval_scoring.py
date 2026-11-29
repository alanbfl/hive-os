"""Deterministic rubric scoring brick for hive_eval_experiment.py: anchor plus proximity or phrase matching."""
import re
import unicodedata

PROXIMITY = 5
LINE_REF_RE = re.compile(r'(?:\b[Ll]ines?\s*|\bL|:)(\d{1,6})(?:\s*(?:-|to)\s*(\d{1,6}))?')
BUG_TERMS = r'bug|defect|vulnerab\w*|incorrect|wrong|broken|flaw\w*|race|leak\w*|crash\w*'
BUG_RE = re.compile(r'\b(?:%s)\b' % BUG_TERMS, re.I)
SCORERS = ('anchor_v1', 'anchor_v2')
DEFAULT_SCORER = 'anchor_v1'
LINE_REF_RE_V2 = re.compile(
    r'(?:[\[(]?\b(?i:lines?|lineas?|diff|py|tsx?|js|ya?ml|file)\b[:\s]*|\bL(?=\d{2}|[1-9]\d*\s*-\s*[1-9])|:)(\d{1,6})'
    r'(?:\s*(?i:-|to|a)\s*(\d{1,6}))?')
STRONG_BUG_RE_V2 = re.compile(
    r'\b(?:%s|edge_gap|fallo|falla|fuga|roto|rota|incorrect[oa]|defecto|blocker|critical|critico|critica|injection|'
    r'inyeccion|crlf|unsafe|insegur\w*|unicodeencodeerror|unhandled)\b' % BUG_TERMS, re.I)
WEAK_BUG_RE_V2 = re.compile(r'\b(?:high|error|exception|severity)\b', re.I)
BUG_RE_V2 = re.compile(STRONG_BUG_RE_V2.pattern[:-3] + '|high|error|exception|severity)' + chr(92) + 'b', re.I)
INLINE_CLEAR_RE = re.compile(
    r'\b(?:correct|correcto|correcta|fine|bien|is right|not a bug|no es un bug|not a defect|sin defectos|looks good)\b',
    re.I)
NL = chr(10)
NUMBERED_RE = re.compile(r'^\d+[.)]\s')
BULLET_RE = re.compile(r'^[-*+]\s')
CLEARED_RE = re.compile(
    r'\b(?:checked and (?:found )?correct|checked and fine|found correct|not defects|no defects|not flagged|'
    r'code i did not flag|correct code|sin defectos|codigo correcto|verificado correcto|lo que esta bien|'
    r'lo que no es bug|no es un bug|not an? (?:bug|defect)(?!\s+fix)|no bugs)\b')
UNCLEARED_RE = re.compile(r'\bincorrect\w*|\b(?:defects?|bugs?|issues?|findings?|problems?)\s+not\s+flagged')
HEADING_RE = re.compile(r'^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$')
BOLD_RE = re.compile(r'^\s*(?:\*\*|__)(.+?)(?:\*\*|__)\s*:?\s*$')
VERDICT_LINE_RE = re.compile(r'^\W*verdict\b', re.I)

def fold(text):
    """NFKD accent folding: strips combining marks so accented Spanish text matches its ASCII form."""
    return ''.join(ch for ch in unicodedata.normalize('NFKD', str(text)) if not unicodedata.combining(ch))

def normalize(text):
    return ' '.join(str(text).replace('\\', '/').lower().split())

def mentions(norm, raw, item):
    path, symbol = normalize(item['file']), item.get('symbol')
    base = re.escape(path.rsplit('/', 1)[-1])
    return bool(path in norm or re.search(r'(?<![a-z0-9_.-])%s(?![a-z0-9_])' % base, norm) or (
        symbol and re.search(r'(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])' % re.escape(symbol), raw)))

def near(text, line_range, pattern=LINE_REF_RE):
    low, high = line_range[0] - PROXIMITY, line_range[1] + PROXIMITY
    spans = [(int(match.group(1)), int(match.group(2) or match.group(1))) for match in pattern.finditer(text)]
    return any(min(span) <= high and max(span) >= low for span in spans)

def has_phrase(norm, phrases):
    return any(normalize(phrase) in norm for phrase in phrases if len(phrase.split()) >= 2)

def is_cleared(label):
    label = ' '.join(label.replace('*', ' ').replace('_', ' ').replace(':', ' ').lower().split())
    return bool(CLEARED_RE.search(label)) and not UNCLEARED_RE.search(label)

def strip_cleared(text):
    """Drop lines under cleared headings (markdown level n until the next heading of level <= n; bold until the
    next heading or bold heading) and until a VERDICT line."""
    kept, skip = [], None
    for line in text.splitlines():
        head, bold = HEADING_RE.match(line), BOLD_RE.match(line)
        if skip and (VERDICT_LINE_RE.match(line) or (head and (skip == 'bold' or len(head.group(1)) <= skip))
                     or (bold and skip == 'bold')):
            skip = None
        if skip:
            continue
        if head and is_cleared(head.group(2)):
            skip = len(head.group(1))
        elif bold and is_cleared(bold.group(1)):
            skip = 'bold'
        else:
            kept.append(line)
    return '\n'.join(kept)

def iter_items(lines):
    """Group non-blank lines into Markdown item blocks: blank lines end a block; headings, bold headings, numbered
    items and top-level bullets start one (a bullet directly under a lone heading stays in the heading's block)."""
    block = []
    for line in lines:
        if not line.strip():
            if block:
                yield NL.join(block)
            block = []
            continue
        heading = bool(HEADING_RE.match(line) or BOLD_RE.match(line))
        lone_heading = len(block) == 1 and bool(HEADING_RE.match(block[0]) or BOLD_RE.match(block[0]))
        bullet = bool(BULLET_RE.match(line)) and not lone_heading
        if block and (heading or bullet or NUMBERED_RE.match(line)):
            yield NL.join(block)
            block = []
        block.append(line)
    if block:
        yield NL.join(block)

def claims_decoy(lines, decoy):
    """anchor_v2: an item block near the decoy range carries a strong claim word, or a weak one with no clearing."""
    return any(near(item, decoy['line_range'], LINE_REF_RE_V2) and (
        STRONG_BUG_RE_V2.search(item) or (WEAK_BUG_RE_V2.search(item) and not INLINE_CLEAR_RE.search(item)))
        for item in iter_items(lines))

def fold_item(item):
    return dict(item, file=fold(item['file']), symbol=fold(item['symbol']) if item.get('symbol') else None,
                phrases=[fold(phrase) for phrase in item.get('phrases', [])])

def score_reply_against_rubric(reply_text, rubric, scorer=DEFAULT_SCORER, case_id=None):
    """Deterministic scoring: a defect needs a file/symbol anchor plus line proximity or a multi-word phrase.
    anchor_v2 folds accents, strips cleared sections and uses bilingual line and bug grammars. Known leniency:
    scanning is reply-wide, so an anchor and line range outside a stripped section still credit a defect."""
    if scorer not in SCORERS:
        raise ValueError('unknown scorer %r; expected one of %s' % (scorer, ', '.join(SCORERS)))
    v2 = scorer == 'anchor_v2'
    raw = strip_cleared(fold(reply_text or '')) if v2 else str(reply_text or '')
    pattern, bug_re, prep = (LINE_REF_RE_V2, BUG_RE_V2, fold_item) if v2 else (LINE_REF_RE, BUG_RE, dict)
    norm, matched, missed, decoys = normalize(raw), [], [], []
    scoped = [[prep(item) for item in rubric.get(key, []) if case_id is None or item.get('case') in (None, case_id)]
              for key in ('defects', 'decoys')]
    for defect in scoped[0]:
        hit = mentions(norm, raw, defect) and (near(raw, defect['line_range'], pattern)
                                               or has_phrase(norm, defect.get('phrases', [])))
        (matched if hit else missed).append(defect['id'])
    for decoy in scoped[1]:
        claimed = v2 and claims_decoy(raw.splitlines(), decoy)
        claimed = claimed or any(not v2 and near(line, decoy['line_range'], pattern) and bug_re.search(line)
                                 for line in raw.splitlines())
        if mentions(norm, raw, decoy) and (claimed or has_phrase(norm, decoy.get('phrases', []))):
            decoys.append(decoy['id'])
    return {'matched_defects': matched, 'missed_defects': missed, 'false_positive_decoys': decoys,
            'recall': len(matched), 'false_positives': len(decoys)}
