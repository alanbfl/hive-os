"""Deterministic rubric scoring brick for hive_eval_experiment.py: anchor plus proximity or phrase matching."""
import re

PROXIMITY = 5
LINE_REF_RE = re.compile(r'(?:\b[Ll]ines?\s*|\bL|:)(\d{1,6})(?:\s*(?:-|to)\s*(\d{1,6}))?')
BUG_RE = re.compile(r'\b(?:bug|defect|vulnerab\w*|incorrect|wrong|broken|flaw\w*|race|leak\w*|crash\w*)\b', re.I)

def normalize(text):
    return ' '.join(str(text).replace('\\', '/').lower().split())

def mentions(norm, raw, item):
    path, symbol = normalize(item['file']), item.get('symbol')
    base = re.escape(path.rsplit('/', 1)[-1])
    return bool(path in norm or re.search(r'(?<![a-z0-9_.-])%s(?![a-z0-9_])' % base, norm) or (
        symbol and re.search(r'(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])' % re.escape(symbol), raw)))

def near(text, line_range):
    low, high = line_range[0] - PROXIMITY, line_range[1] + PROXIMITY
    spans = [(int(match.group(1)), int(match.group(2) or match.group(1))) for match in LINE_REF_RE.finditer(text)]
    return any(min(span) <= high and max(span) >= low for span in spans)

def has_phrase(norm, phrases):
    return any(normalize(phrase) in norm for phrase in phrases if len(phrase.split()) >= 2)

def score_reply_against_rubric(reply_text, rubric):
    """Deterministic scoring: a defect needs a file/symbol anchor plus line proximity or a multi-word phrase."""
    raw = str(reply_text or '')
    norm, matched, missed, decoys = normalize(raw), [], [], []
    for defect in rubric.get('defects', []):
        hit = mentions(norm, raw, defect) and (near(raw, defect['line_range'])
                                               or has_phrase(norm, defect.get('phrases', [])))
        (matched if hit else missed).append(defect['id'])
    for decoy in rubric.get('decoys', []):
        claimed = any(near(line, decoy['line_range']) and BUG_RE.search(line) for line in raw.splitlines())
        if mentions(norm, raw, decoy) and (claimed or has_phrase(norm, decoy.get('phrases', []))):
            decoys.append(decoy['id'])
    return {'matched_defects': matched, 'missed_defects': missed, 'false_positive_decoys': decoys,
            'recall': len(matched), 'false_positives': len(decoys)}
