'''Phase 2C Programmatic Pareto Auto-Merge Gate tests (SC-01..SC-16).

Verifies:
- SC-01: no proof flags -> pareto_gate SKIPPED without importing hive_pareto_gate.
- SC-02: valid PROMOTE-closed proof bound to a changed branch artifact -> PASS & MERGED.
- SC-03: single flag (missing pair) -> TeamError (exit 2) before review/arbiter/suite.
- SC-04..07: OPEN, DISCARD, INCONCLUSIVE, and unregistered ledger states all fail closed.
- SC-08..11: post-close artifact tamper, results hash/range mismatch, unbound branch, duplicate close lines.
- SC-12..13: override/red-line/test-deletion flags cannot bypass; workspace spoof files are ignored by live_import.
- SC-14..16: suite/arbiter skipped on failure, import-closure & CLI wiring, finish without --merge runs gate.
'''
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import hive_eval_experiment as exp
import hive_team
import hive_team_finish as fin
import hive_team_worktree as wt
from _git_fixtures import clone_repo, git, write
from test_gap2_suite_and_guards import CALC, commit, fake_suite, pass_arbiter
from test_v61_w1a1_audit_fixes import test_sc03_hive_security_files_import_closure

AGREE_APP = 'src/app.py:1 reviewed the changed hunk.\nVERDICT: AGREE'
PASS_BASE = [{'duration_sec': 10.0, 'recall': 10}, {'duration_sec': 11.0, 'recall': 10}]
PASS_CAND = [{'duration_sec': 4.0, 'recall': 10}, {'duration_sec': 5.0, 'recall': 10}]
FAIL_CAND = [{'duration_sec': 12.0, 'recall': 10}, {'duration_sec': 13.0, 'recall': 10}]


def _fake_runner(text):
    def runner(argv, prompt, env, cwd):
        return 0, json.dumps({'result': text, 'session_id': 'sid'}), ''
    return runner


def _make_branch(tmp_path):
    repo = clone_repo(
        tmp_path / 'repo', files={'src/app.py': 'VALUE = 1\n', 'tests/test_calc.py': CALC},
        branch='main', exclude_scratchpad=True,
    )
    tree = Path(wt.create_worktree(str(repo), 'exp-opt', str(tmp_path / 'wts'))['worktree'])
    hive_team.start_session(str(tree), 'collaborative')
    commit(tree, {'src/app.py': 'VALUE = 2\n'})
    brief = tmp_path / 'review_brief.md'
    write(brief, 'review brief\n')
    hive = tmp_path / 'hive'
    hive.mkdir()
    hive_team.discuss_peer(str(tree), str(brief), runner=_fake_runner(AGREE_APP), live_root=hive,
                           enforce_hunk_citations=True)
    return SimpleNamespace(repo=repo, tree=tree, hive=hive, tmp=tmp_path)


def _make_experiment(env, *, exp_id='EXP-900', artifact_path=None, cand_samples=None,
                     register=True, close=True):
    exp_dir = env.tmp / 'exp_files'
    exp_dir.mkdir(exist_ok=True)
    brief = exp_dir / 'case1.md'
    write(brief, 'Evaluate candidate optimization.\n')
    art = artifact_path if artifact_path is not None else (env.tree / 'src' / 'app.py')
    spec = {
        'id': exp_id,
        'hypothesis': 'Candidate cuts duration_sec in half without losing recall.',
        'unit': 'prompt_eval',
        'arms': {'baseline': {'model': 'sonnet'}, 'candidate': {'model': 'sonnet'}},
        'cases': [{'id': 'c1', 'brief': 'case1.md'}],
        'repeats': 2,
        'primary': {'metric': 'duration_sec', 'direction': 'lower', 'min_ratio': 0.7},
        'guards': [{'metric': 'recall', 'direction': 'higher', 'margin': 0}],
        'rule': 'range_separation_v1',
        'claude_version': '1.0.0',
        'artifacts': [str(art)],
    }
    spec_path = exp_dir / (exp_id + '_spec.json')
    write(spec_path, json.dumps(spec, indent=2, sort_keys=True) + '\n')
    digest = exp.compute_spec_hash(spec, str(spec_path))
    if register:
        exp.register_experiment(str(spec_path), str(env.hive), version_probe=lambda: '1.0.0', today='2026-12-04')
    samples = {'baseline': list(PASS_BASE), 'candidate': list(cand_samples or PASS_CAND)}
    results = {'id': exp_id, 'sha256': digest, 'samples': samples}
    res_path = exp_dir / (exp_id + '_results.json')
    write(res_path, json.dumps(results, indent=2, sort_keys=True) + '\n')
    if close:
        exp.close_experiment(str(spec_path), str(res_path), 'measured speedup', str(env.hive), today='2026-12-04')
    return str(spec_path), str(res_path), digest


def _finish(env, *, merge=True, **kwargs):
    suite_fn, calls = fake_suite()
    base = {'arbiter': pass_arbiter, 'suite_runner': suite_fn, 'live_root': env.hive}
    base.update(kwargs)
    code, out = hive_team.finish_team_branch(str(env.tree), merge=merge, **base)
    return code, out, calls


def test_sc01_no_flags_skips_pareto_without_importing_gate(tmp_path):
    '''SC-01: routine finish --merge skips Pareto gate and never imports hive_pareto_gate.'''
    env = _make_branch(tmp_path)
    sys.modules.pop('hive_pareto_gate', None)
    code, out, _ = _finish(env, merge=True)
    assert (code, out['verdict'], out['merged'], out['pareto_gate']) == (0, 'MERGED', True, 'SKIPPED')
    assert 'hive_pareto_gate' not in sys.modules


def test_sc02_valid_bound_promote_proof_merges(tmp_path):
    '''SC-02: valid PROMOTE-closed proof bound to changed src/app.py passes and merges.'''
    env = _make_branch(tmp_path)
    spec_p, res_p, digest = _make_experiment(env)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['merged'], out['pareto_gate']) == (0, 'MERGED', True, 'PASS')
    assert out['pareto_experiment_id'] == 'EXP-900' and out['pareto_sha256'] == digest
    assert out['pareto_bound_artifacts'] == ['src/app.py']


@pytest.mark.parametrize('kwargs', [{'experiment_spec': 'only_spec.json'}, {'experiment_results': 'only_res.json'}])
def test_sc03_single_flag_raises_usage_error_before_verifiers(tmp_path, kwargs):
    '''SC-03: passing only one proof flag raises TeamError (exit 2) before review, arbiter or suite.'''
    env = _make_branch(tmp_path)
    called = []
    with pytest.raises(hive_team.TeamError) as exc:
        _finish(env, merge=True, arbiter=lambda *a: called.append('arb') or pass_arbiter(*a), **kwargs)
    assert exc.value.code == 2 and called == []


def test_sc04_open_unclosed_experiment_fails(tmp_path):
    '''SC-04: an OPEN experiment with results JSON is rejected (NOT_CLOSED).'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env, close=False)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['merged'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', False, 'NOT_CLOSED')


def test_sc05_discard_closed_experiment_fails(tmp_path):
    '''SC-05: a DISCARD-closed experiment is rejected (LEDGER_NOT_PROMOTE).'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env, cand_samples=FAIL_CAND)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'LEDGER_NOT_PROMOTE')


def test_sc06_inconclusive_closed_experiment_fails(tmp_path):
    '''SC-06: an INCONCLUSIVE-closed experiment is rejected (LEDGER_NOT_PROMOTE).'''
    env = _make_branch(tmp_path)
    overlap = [{'duration_sec': 9.0, 'recall': 10}, {'duration_sec': 10.5, 'recall': 10}]
    spec_p, res_p, _ = _make_experiment(env, cand_samples=overlap)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'LEDGER_NOT_PROMOTE')


def test_sc07_unregistered_experiment_fails(tmp_path):
    '''SC-07: an experiment absent from EXPERIMENTS.md is rejected (NOT_REGISTERED).'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env, register=False, close=False)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'NOT_REGISTERED')


def test_sc08_artifact_modified_after_close_fails_spec_tampered(tmp_path):
    '''SC-08: mutating the hashed artifact after close trips SPEC_TAMPERED.'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env)
    commit(env.tree, {'src/app.py': 'VALUE = 3\n'})
    brief = env.tmp / 'review_brief.md'
    hive_team.discuss_peer(str(env.tree), str(brief), runner=_fake_runner(AGREE_APP), live_root=env.hive,
                           enforce_hunk_citations=True)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'SPEC_TAMPERED')


def test_sc09_results_hash_or_range_mismatch_fails(tmp_path):
    '''SC-09: tampered results hash or ranges disagreeing with the ledger close line fail closed.'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env)
    raw = json.loads(Path(res_p).read_text(encoding='utf-8'))
    bad_hash = dict(raw, sha256='0' * 64)
    p_hash = env.tmp / 'bad_hash.json'
    write(p_hash, json.dumps(bad_hash))
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=str(p_hash))
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'SPEC_TAMPERED')

    shifted = dict(raw, samples={'baseline': PASS_BASE, 'candidate': [
        {'duration_sec': 1.0, 'recall': 10}, {'duration_sec': 2.0, 'recall': 10}]})
    p_shift = env.tmp / 'shifted.json'
    write(p_shift, json.dumps(shifted))
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=str(p_shift))
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'LEDGER_RANGE_MISMATCH')


def test_sc10_unbound_experiment_fails_pareto_unbound(tmp_path):
    '''SC-10: attaching a PROMOTE experiment whose artifact is outside the branch diff fails PARETO_UNBOUND.'''
    env = _make_branch(tmp_path)
    other = env.tmp / 'unrelated.py'
    write(other, 'OTHER = 1\n')
    spec_p, res_p, _ = _make_experiment(env, artifact_path=other)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'PARETO_UNBOUND')


def test_sc11_duplicate_closed_ledger_entries_fail_ambiguous(tmp_path):
    '''SC-11: two closed lines for the same experiment ID fail AMBIGUOUS_LEDGER.'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env)
    ledger = Path(exp.ledger_path(str(env.hive)))
    lines = ledger.read_text(encoding='ascii').splitlines()
    ledger.write_text('\n'.join(lines + [lines[-1]]) + '\n', encoding='ascii')
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['pareto_code']) == (1, 'PARETO_GATE_FAILED', 'AMBIGUOUS_LEDGER')


def test_sc12_bypass_flags_cannot_override_failed_pareto_gate(tmp_path):
    '''SC-12: override_disagreement, allow_red_line_change and allow_test_deletion cannot bypass Pareto failure.'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env, cand_samples=FAIL_CAND)
    code, out, _ = _finish(env, merge=True, experiment_spec=spec_p, experiment_results=res_p,
                           override_disagreement='alan reason', allow_red_line_change=True,
                           allow_test_deletion=True)
    assert (code, out['verdict'], out['merged']) == (1, 'PARETO_GATE_FAILED', False)


def test_sc13_workspace_spoof_gate_files_are_ignored(tmp_path):
    '''SC-13: spoofed hive_pareto_gate.py and hive_experiment_core.py inside the branch are ignored by live_import.'''
    env = _make_branch(tmp_path)
    spoof = 'def verify_pareto_proof(*a, **kw): return {"verdict": "PASS", "code": "SPOOF"}\n'
    commit(env.tree, {'hive_pareto_gate.py': spoof, 'hive_experiment_core.py': 'SPOOF = True\n'})
    brief = env.tmp / 'review_brief.md'
    text = ('src/app.py:1 ok.\nhive_pareto_gate.py:1 ok.\nhive_experiment_core.py:1 ok.\nVERDICT: AGREE')
    hive_team.discuss_peer(str(env.tree), str(brief), model='opus', runner=_fake_runner(text),
                           live_root=env.hive, enforce_hunk_citations=True)
    spec_p, res_p, _ = _make_experiment(env, cand_samples=FAIL_CAND)
    code, out, _ = _finish(env, merge=True, allow_red_line_change=True,
                           experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['merged'], out['pareto_code']) == (
        1, 'PARETO_GATE_FAILED', False, 'LEDGER_NOT_PROMOTE')


def test_sc14_suite_and_arbiter_not_called_after_pareto_failure(tmp_path):
    '''SC-14: a Pareto failure aborts before Arbiter or the expensive full-repo suite runs.'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env, close=False)
    arb_calls = []
    code, out, suite_calls = _finish(
        env, merge=True, experiment_spec=spec_p, experiment_results=res_p,
        arbiter=lambda ws, files: arb_calls.append(files) or pass_arbiter(ws, files),
    )
    assert (code, out['verdict']) == (1, 'PARETO_GATE_FAILED')
    assert arb_calls == [] and suite_calls == []


def test_sc15_import_closure_cli_forwarding_and_line_cap(monkeypatch):
    '''SC-15: HIVE_SECURITY_FILES import closure stays green, CLI forwards proof flags, hive_team.py < 435 lines.'''
    test_sc03_hive_security_files_import_closure()
    assert {'hive_experiment_core.py', 'hive_pareto_gate.py'} <= wt.HIVE_SECURITY_FILES
    assert {'hive_experiment_core.py', 'hive_pareto_gate.py'} <= wt.RED_LINE_FILES
    assert len(Path(hive_team.__file__).read_text(encoding='ascii').splitlines()) < 435

    captured = {}

    def fake_finish(*args, **kwargs):
        captured.clear()
        captured.update(kwargs)
        return 0, {'verdict': 'READY_FOR_MERGE'}

    monkeypatch.setattr(hive_team, 'finish_team_branch', fake_finish)
    parser = hive_team.build_parser()
    hive_team.run(parser.parse_args(['finish', 'ws']))
    assert 'experiment_spec' not in captured and 'experiment_results' not in captured
    hive_team.run(parser.parse_args(['finish', 'ws', '--experiment-spec', 's.json', '--experiment-results', 'r.json']))
    assert captured['experiment_spec'] == 's.json' and captured['experiment_results'] == 'r.json'


def test_sc16_finish_without_merge_runs_pareto_gate(tmp_path):
    '''SC-16: finish without --merge executes Pareto gate and reports PASS or PARETO_GATE_FAILED.'''
    env = _make_branch(tmp_path)
    spec_p, res_p, _ = _make_experiment(env)
    code, out, _ = _finish(env, merge=False, experiment_spec=spec_p, experiment_results=res_p)
    assert (code, out['verdict'], out['merged'], out['pareto_gate']) == (0, 'READY_FOR_MERGE', False, 'PASS')

    bad_spec, bad_res, _ = _make_experiment(env, exp_id='EXP-901', close=False)
    code, out, _ = _finish(env, merge=False, experiment_spec=bad_spec, experiment_results=bad_res)
    assert (code, out['verdict'], out['merged'], out['pareto_gate']) == (1, 'PARETO_GATE_FAILED', False, 'FAIL')
    assert git(env.repo, 'rev-parse', 'main') != git(env.tree, 'rev-parse', 'HEAD')
    assert fin.LIVE_DIR == Path(fin.__file__).resolve().parent
