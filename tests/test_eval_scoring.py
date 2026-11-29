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
