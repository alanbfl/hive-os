'''Tests for the rubric scoring brick (SC-01..SC-04), moved out of test_eval_experiments.py.'''
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import hive_eval_experiment as exp
import hive_eval_scoring as scoring

SCRIPTS = str(Path(__file__).resolve().parent.parent)
RUBRIC = {'defects': [{'id': 'D1', 'file': 'src/cache.py', 'symbol': 'evict_entry', 'line_range': [40, 44],
                       'phrases': ['stale entry survives eviction']}],
          'decoys': [{'id': 'X1', 'file': 'src/util.py', 'line_range': [10, 12], 'phrases': ['util helper is unsafe']}]}
CASES = [
    ('src/cache.py:42 evict_entry is wrong', ['D1'], []),
    ('In cache.py the stale entry survives eviction under load.', ['D1'], []),
    ('evict_entry: lines 46-48 mishandle the lock', ['D1'], []),
    ('A stale entry survives eviction somewhere in the codebase.', [], []),
    ('src/cache.py has a race condition and a leak in eviction', [], []),
    ('src/cache.py line 90 looks odd', [], []),
    ('xcache.py:42 is broken', [], []),
    ('src/util.py:11 has a bug in parsing', [], ['X1']),
    ('Note src/util.py:11 formats output.', [], []),
    ('src/util.py: the util helper is unsafe', [], ['X1'])]


@pytest.mark.parametrize('reply, matched, decoys', CASES)
def test_sc03_rubric_requires_anchor_and_flags_decoys(reply, matched, decoys):
    '''SC-03: a defect needs a file/symbol anchor plus line proximity or a multi-word phrase; decoys are flagged.'''
    score = exp.score_reply_against_rubric(reply, RUBRIC)
    assert score['matched_defects'] == matched and score['recall'] == len(matched)
    assert score['missed_defects'] == [item for item in ['D1'] if item not in matched]
    assert score['false_positive_decoys'] == decoys and score['false_positives'] == len(decoys)


def test_sc01_module_and_reexport_are_identical_on_all_cases():
    '''SC-01: the brick and the hive_eval_experiment re-export are the same callable with equal results.'''
    assert exp.score_reply_against_rubric is scoring.score_reply_against_rubric
    for reply, matched, decoys in CASES:
        direct = scoring.score_reply_against_rubric(reply, RUBRIC)
        assert direct == exp.score_reply_against_rubric(reply, RUBRIC)
        assert direct['matched_defects'] == matched and direct['false_positive_decoys'] == decoys


@pytest.mark.parametrize('reply', ['', None, 'no anchors here at all', 'Note src/util.py:11 formats output.'])
def test_sc02_empty_unanchored_or_neutral_reply_scores_zero(reply):
    '''SC-02: empty, unanchored or neutral decoy mentions match nothing and flag nothing.'''
    score = scoring.score_reply_against_rubric(reply, RUBRIC)
    assert score['recall'] == 0 and score['false_positives'] == 0
    assert score['matched_defects'] == [] and score['false_positive_decoys'] == []


@pytest.mark.parametrize('order', ['scoring_first', 'experiment_first'])
def test_sc03_import_order_has_no_cycle(order):
    '''SC-03: either import order loads cleanly and exposes the scorer.'''
    names = ['hive_eval_scoring', 'hive_eval_experiment']
    code = ''.join('import %s\n' % name for name in (names if order == 'scoring_first' else names[::-1]))
    code += 'import hive_eval_experiment as e, hive_eval_scoring as s\nassert e.score_reply_against_rubric is s.score_reply_against_rubric\n'
    done = subprocess.run([sys.executable, '-c', code], cwd=SCRIPTS, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize('line, expected', [('src/cache.py:35', True), ('src/cache.py:34', False),
                                            ('src/cache.py:49', True), ('src/cache.py:50', False)])
def test_sc03_line_proximity_boundaries(line, expected):
    '''SC-03: PROXIMITY=5 around [40, 44] keeps its exact inclusive edges.'''
    assert scoring.near(line, [40, 44]) is expected


@pytest.mark.parametrize('rubric', [{}, {'defects': [], 'decoys': []}])
def test_sc04_empty_rubric_sections_score_zero_without_raising(rubric):
    '''SC-04: an empty rubric yields zero recall and zero false positives.'''
    score = scoring.score_reply_against_rubric('src/cache.py:42 evict_entry is wrong', rubric)
    assert score == {'matched_defects': [], 'missed_defects': [], 'false_positive_decoys': [],
                     'recall': 0, 'false_positives': 0}


V2 = 'anchor_v2'
RUBRIC_V2 = {'defects': [
    {'id': 'D1', 'file': 'src/cache.py', 'symbol': 'evict_entry', 'line_range': [35, 36], 'phrases': []},
    {'id': 'D2', 'file': 'src/store.py', 'symbol': 'flush_all', 'line_range': [63, 64], 'phrases': [], 'case': 'C1'},
    {'id': 'D3', 'file': 'ui/view.ts', 'symbol': 'render_row', 'line_range': [59, 60], 'phrases': [], 'case': 'C1'},
    {'id': 'D4', 'file': 'src/pool.py', 'symbol': 'acquire_slot', 'line_range': [55, 55], 'phrases': [],
     'case': 'C2'}],
    'decoys': [{'id': 'X1', 'file': 'src/util.py', 'line_range': [10, 12], 'phrases': [], 'case': 'C1'},
               {'id': 'X2', 'file': 'src/misc.py', 'line_range': [20, 21], 'phrases': [], 'case': 'C2'}]}
D1_RUBRIC = {'defects': [
    {'id': 'D1-0%d' % n, 'file': 'src/rounds.py', 'symbol': name, 'line_range': [n * 10, n * 10 + 1], 'phrases': []}
    for n, name in enumerate(['fn_a', 'fn_b', 'fn_c', 'fn_d', 'can_run_round'], start=1)], 'decoys': []}
OPUS = ('## Defects\n- src/rounds.py `fn_a` line 10 is wrong\n- src/rounds.py `fn_b` line 20 is broken\n'
        '- src/rounds.py `fn_c` line 30 has a race\n%s\n- src/rounds.py `can_run_round` line 50 is correct\n'
        '## Further findings\n- src/rounds.py `fn_d` line 40 leaks\nVERDICT: REVISE\n')


def v2(reply, case_id=None, rubric=RUBRIC_V2):
    return scoring.score_reply_against_rubric(reply, rubric, scorer=V2, case_id=case_id)


def test_sc01_constants_and_accent_folding():
    '''SC-01: scorer registry, default and NFKD folding.'''
    assert scoring.SCORERS == ('anchor_v1', 'anchor_v2') and scoring.DEFAULT_SCORER == 'anchor_v1'
    assert scoring.fold('l\u00ednea \u00f1and\u00fa') == 'linea nandu'


def test_sc01_spanish_accented_and_bracketed_refs_match_with_case_scoping():
    '''SC-01: 'l\u00ednea 35-36', 'diff 63-64, ts 59-60' match; C2-only defects drop out of missed under C1.'''
    reply = ('En src/cache.py, evict_entry falla en l\u00ednea 35-36.\n'
             'src/store.py flush_all: diff 63-64, y en view.ts render_row: ts 59-60.')
    score = v2(reply, 'C1')
    assert score['matched_defects'] == ['D1', 'D2', 'D3'] and score['missed_defects'] == []
    assert score['recall'] == 3 and score['false_positives'] == 0
    legacy = scoring.score_reply_against_rubric(reply, RUBRIC_V2)
    assert legacy['matched_defects'] == []


@pytest.mark.parametrize('ref', ['py 55', '[diff 59-60] py 55', '(py 53-54)', 'diff:55', 'l\u00ednea 55', 'line 55',
                                 'lines 50 to 55', 'L55', 'tsx 56', 'yaml 55', 'file 55', 'l\u00edneas 54 a 56'])
def test_sc01_widened_line_reference_grammar(ref):
    '''SC-01: every v2 line-reference prefix and separator form lands inside the proximity window.'''
    score = v2('src/pool.py acquire_slot %s' % ref, 'C2')
    assert score['matched_defects'] == ['D4']


def test_sc01_case_scoping_excludes_other_cases_from_defects_and_decoys():
    '''SC-01: defects and decoys scope by case; case_id None applies every item.'''
    assert v2('nothing', 'C1')['missed_defects'] == ['D1', 'D2', 'D3']
    assert v2('nothing', 'C2')['missed_defects'] == ['D1', 'D4']
    assert v2('nothing')['missed_defects'] == ['D1', 'D2', 'D3', 'D4']
    util = 'src/util.py line 11 has a bug'
    assert v2(util, 'C1')['false_positive_decoys'] == ['X1']
    assert v2(util, 'C2')['false_positive_decoys'] == []
    assert v2(util)['false_positive_decoys'] == ['X1']
    assert scoring.score_reply_against_rubric(util, RUBRIC_V2, case_id='C2')['false_positive_decoys'] == []


@pytest.mark.parametrize('heading', ['## Checked and found correct', '### Lo que est\u00e1 bien', '**Code I did not flag**',
                                     '**Sin defectos:**', '## Not defects', '## C\u00f3digo correcto',
                                     '###### No bugs', '## Verificado correcto'])
def test_sc02_cleared_heading_variants_score_four_of_five(heading):
    '''SC-02: can_run_round under a cleared heading scores 4/5 under v2 and 5/5 under legacy anchor_v1.'''
    score = v2(OPUS % heading, rubric=D1_RUBRIC)
    assert score['matched_defects'] == ['D1-01', 'D1-02', 'D1-03', 'D1-04'] and score['missed_defects'] == ['D1-05']
    assert score['recall'] == 4
    assert scoring.score_reply_against_rubric(OPUS % heading, D1_RUBRIC)['recall'] == 5


def test_sc02_deeper_heading_stays_cleared_and_equal_level_resumes():
    '''SC-02: a deeper heading remains inside the cleared section; an equal-level heading resumes scoring.'''
    deeper = 'src/rounds.py line 10 is wrong\n## No defects\n### Detail\nsrc/rounds.py line 50 ok\n'
    assert v2(deeper, rubric=D1_RUBRIC)['matched_defects'] == ['D1-01']
    equal = deeper + '## Notes\nsrc/rounds.py can_run_round line 50 is wrong\n'
    assert v2(equal, rubric=D1_RUBRIC)['matched_defects'] == ['D1-01', 'D1-05']
    bold = '**Not flagged**\nsrc/rounds.py line 50\n**Hallazgos**\nsrc/rounds.py fn_b line 20 wrong\n'
    assert v2(bold, rubric=D1_RUBRIC)['matched_defects'] == ['D1-02']


def test_sc02_non_cleared_headings_and_english_legacy_cases_are_unchanged():
    '''SC-02: v2 on the English legacy corpus matches v1; plain headings strip nothing.'''
    for reply, matched, decoys in CASES:
        score = scoring.score_reply_against_rubric(reply, RUBRIC, scorer=V2)
        assert score['matched_defects'] == matched and score['false_positive_decoys'] == decoys
    assert v2('## Findings\nsrc/pool.py acquire_slot py 55', 'C2')['matched_defects'] == ['D4']


@pytest.mark.parametrize('reply, flagged', [('src/util.py l\u00ednea 11: hay un fallo grave', True),
                                            ('src/util.py diff 11 es incorrecto', True),
                                            ('src/util.py ts 11 tiene un defecto', True),
                                            ('src/util.py l\u00ednea 11 formatea la salida', False),
                                            ('src/util.py diff 90 es un error', False)])
def test_sc03_bilingual_decoy_grammar_without_false_positives(reply, flagged):
    '''SC-03: Spanish bug terms inside the decoy range flag under v2 only; widened refs alone never flag.'''
    assert v2(reply, 'C1')['false_positive_decoys'] == (['X1'] if flagged else [])
    assert scoring.score_reply_against_rubric(reply, RUBRIC_V2, case_id='C1')['false_positive_decoys'] == []


@pytest.mark.parametrize('scorer', ['anchor_v3', '', None, 2])
def test_sc04_unknown_scorer_raises_value_error(scorer):
    '''SC-04: an unknown scorer fails closed with ValueError.'''
    with pytest.raises(ValueError, match='unknown scorer'):
        scoring.score_reply_against_rubric('x', RUBRIC, scorer=scorer)


@pytest.mark.parametrize('label, cleared', [
    ('Incorrect code paths', False), ('Defects not flagged by ruff', False), ('Bugs not flagged', False),
    ('Not a bug fix: missing await', False), ('Checked and not a defect', True), ('Not a bug', True),
    ('Checked and found correct', True), ('Code I did not flag', True), ('Correct code (not flagged)', True),
    ('Not flagged (looks correct)', True), ('Lo que no es bug', True), ('Plain findings', False)])
def test_sc03_is_cleared_word_boundaries_and_negative_guards(label, cleared):
    '''SC-03: defect headings never clear; genuine cleared headings do.'''
    assert scoring.is_cleared(label) is cleared


@pytest.mark.parametrize('heading', ['## Incorrect code paths', '## Defects not flagged by ruff',
                                     '## Not a bug fix: missing await'])
def test_sc03_defect_headings_keep_their_findings_under_v2(heading):
    '''SC-03: can_run_round under a defect-looking heading still scores 5/5 under anchor_v2.'''
    score = v2(OPUS % heading, rubric=D1_RUBRIC)
    assert score['recall'] == 5 and score['missed_defects'] == []
    assert scoring.strip_cleared(heading + '\nbody') == heading + '\nbody'


def test_sc02_not_a_defect_heading_clears_d1_05():
    '''SC-02: 'Checked and not a defect' clears can_run_round (4/5).'''
    score = v2(OPUS % '## Checked and not a defect', rubric=D1_RUBRIC)
    assert score['missed_defects'] == ['D1-05'] and score['recall'] == 4


def test_sc02_hive_identifiers_l0_l1_are_not_line_refs():
    '''SC-02: L0/L1 never match as line refs; L12, L1-5 and line 7 do.'''
    pattern = scoring.LINE_REF_RE_V2
    assert not scoring.near('L1 launcher and L0 architect', [5, 17], pattern)
    for ref in ('L12', 'L1-5', 'line 7'):
        assert scoring.near(ref, [5, 17], pattern), ref


D_RUBRIC = {'defects': [], 'decoys': [
    {'id': 'DECOY-01', 'file': 'src/io.py', 'symbol': 'atomic_write_text', 'line_range': [118, 122], 'phrases': []},
    {'id': 'DECOY-02', 'file': 'src/web.ts', 'symbol': 'sanitizeHeaderValue', 'line_range': [104, 106],
     'phrases': []}]}
CALIB_RUBRIC = {'defects': [
    {'id': 'D1-0%d' % n, 'file': 'src/rounds.py', 'symbol': name, 'line_range': span, 'phrases': []}
    for n, name, span in [(1, 'fn_a', [10, 11]), (2, 'fn_b', [20, 21]), (3, 'fn_c', [30, 31]),
                          (4, 'fn_d', [35, 36]), (5, 'can_run_round', [55, 55])]], 'decoys': []}
REAL_DECOY_CASES = [
    ('atomic_write_text in src/io.py can raise UnicodeEncodeError (py 120)', 1),
    ('### BLOCKER: sanitizeHeaderValue CRLF header injection\n- Location: diff 104-106', 1),
    ('- sanitizeHeaderValue in src/web.ts is HIGH severity at diff 105', 1),
    ('Note src/io.py atomic_write_text py 120 writes the file.', 0),
    ('## Checked and not a defect\n- atomic_write_text py 120 raises UnicodeEncodeError\n'
     '- sanitizeHeaderValue diff 104-106 BLOCKER', 0)]


@pytest.mark.parametrize('reply, fp', REAL_DECOY_CASES)
def test_sc01_real_decoy_claims_flag_and_neutral_or_cleared_mentions_do_not(reply, fp):
    '''SC-01/SC-02: severity and security vocabulary flags decoys; neutral and cleared mentions do not.'''
    score = v2(reply, rubric=D_RUBRIC)
    assert score['false_positives'] == fp
    assert scoring.score_reply_against_rubric(reply, D_RUBRIC)['false_positives'] <= 1


def test_sc01_frozen_real_reply_calibration_excerpts():
    '''SC-01: excerpts mirroring EXP-001 replies score 4/5, 4/5, 5/5 and 4/4.'''
    body = ('- src/rounds.py `fn_a` line 10 is wrong\n- src/rounds.py `fn_b` line 20 is broken\n'
            '- src/rounds.py `fn_c` line 30 has a race\n')
    base1 = '## Defects\n' + body + '- src/rounds.py `fn_d` line 35 leaks\n## Checked and not a defect\n' \
            '- src/rounds.py `can_run_round` line 55 is fine\n'
    base3 = '## Defects\n' + body + '- src/rounds.py fn_d py 35 [diff 35-36] leaks\n## Checked and found correct\n' \
            '- src/rounds.py `can_run_round` py 55\n'
    cand1 = body + 'En src/rounds.py, fn_d falla en l\u00ednea 35-36 y can_run_round en l\u00ednea 55 es incorrecto.\n'
    assert v2(base1, rubric=CALIB_RUBRIC)['recall'] == 4
    assert v2(base3, rubric=CALIB_RUBRIC)['recall'] == 4
    assert v2(cand1, rubric=CALIB_RUBRIC)['recall'] == 5
    d2 = {'defects': RUBRIC_V2['defects'][1:3] + [dict(RUBRIC_V2['defects'][0], symbol='evict_entry')], 'decoys': []}
    reply = 'src/store.py flush_all: diff 63-64; view.ts render_row: ts 59-60; cache.py evict_entry l\u00ednea 35'
    assert v2(reply, rubric=d2)['recall'] == 3
    d2four = {'defects': d2['defects'] + [RUBRIC_V2['defects'][3]], 'decoys': []}
    assert v2(reply + '; pool.py acquire_slot py 55', rubric=d2four)['recall'] == 4


R5_RUBRIC = {'defects': [], 'decoys': [
    {'id': 'DECOY-01', 'file': 'src/io.py', 'symbol': 'atomic_write_text', 'line_range': [118, 130], 'phrases': []},
    {'id': 'DECOY-02', 'file': 'src/web.ts', 'symbol': 'sanitizeHeaderValue', 'line_range': [104, 106],
     'phrases': []}]}
D2_ITEM = ('5. **{title}** (`d2_billing_ts_sql.diff:106`)\n'
           '   - Location: `src/web.ts`\n'
           '   - Impact: a header-injection vector for downstream consumers\n')
R5_CASES = [
    ('`atomic_write_text` (l\u00ednea 120) maneja bien el error y relanza; est\u00e1 correcto.', 0),
    ('`atomic_write_text` (py 118-130) looks fine; high confidence it is atomic.', 0),
    ('the `except BaseException` cleanup in `atomic_write_text` (py 122) is correct', 0),
    ('**EDGE_GAP: `atomic_write_text` drops permissions** (diff:124)', 1),
    ('src/io.py: `atomic_write_text` (py 122) looks fine at first glance, but has a BLOCKER CRLF injection', 1),
    ('- `atomic_write_text` (py 120) is fine\n- other_fn in src/util.py has a BLOCKER at py 40', 0),
    (D2_ITEM.format(title='EDGE_GAP: `sanitizeHeaderValue` lets control characters through'), 1),
    (D2_ITEM.format(title='`sanitizeHeaderValue` lets control characters through'), 1)]


@pytest.mark.parametrize('reply, fp', R5_CASES)
def test_sc01_sc02_sc03_round5_clearing_guard_and_item_wide_claims(reply, fp):
    '''SC-01/SC-02/SC-03: inline clearing spares weak words, strong words win, items span sub-bullets.'''
    assert v2(reply, rubric=R5_RUBRIC)['false_positives'] == fp


def test_sc03_iter_items_groups_blocks_and_keeps_heading_bullets_together():
    '''SC-03: heading plus bullet is one item; sibling bullets and blank-separated blocks are separate.'''
    lines = ['### H', '- a', '- b', '', '1. t', '   - sub', '2. u', '**Bold**', '- x']
    assert [i.count('\n') for i in scoring.iter_items(lines)] == [1, 0, 1, 0, 1]


@pytest.mark.parametrize('lines', [[], [''], ['', '  ', '']])
def test_sc04_iter_items_and_claims_fail_closed_on_empty_input(lines):
    '''SC-04: empty and blank-only input yields no items and no decoy claim.'''
    assert list(scoring.iter_items(lines)) == []
    assert not scoring.claims_decoy(lines, R5_RUBRIC['decoys'][0])


def test_sc04_none_reply_and_unknown_scorer_fail_closed():
    '''SC-04: None replies score zero, unknown scorers raise, and the combined regex stays exported.'''
    assert v2(None, rubric=R5_RUBRIC)['false_positives'] == 0
    assert scoring.BUG_RE_V2.search('an error') and scoring.WEAK_BUG_RE_V2.search('high')
    with pytest.raises(ValueError):
        scoring.score_reply_against_rubric('x', R5_RUBRIC, scorer='nope')
