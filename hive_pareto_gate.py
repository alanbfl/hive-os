'''Programmatic Pareto auto-merge gate for The Hive Peer Team finish workflow.

Verifies a paired (spec, results) experiment proof against the live EXPERIMENTS.md ledger (never the branch under
review): requires exact 1 OPEN + 1 PROMOTE closed entry matching the live spec/artifact SHA-256, re-evaluates
range_separation_v1 live, checks primary range consistency with the ledger close line, and verifies at least one
hashed spec artifact is an actual changed file on the branch (prevents attaching unrelated past experiments).
Stdlib + hive_experiment_core + hive_paths + hive_team_git only.
'''
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import hive_experiment_core as core
import hive_paths
from hive_team_git import all_changed_files

RANGE_PAIR_RE = re.compile(
    r'\bbase=\[\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*\]'
    r'\s+cand=\[\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*\]'
)


def _fail(code: str, detail: str, exp_id: Optional[str] = None, sha256: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {'verdict': 'FAIL', 'code': code, 'detail': detail}
    if exp_id is not None:
        out['experiment_id'] = exp_id
    if sha256 is not None:
        out['sha256'] = sha256
    return out


def _ranges_match(recorded_text: str, primary: Dict[str, Any]) -> Tuple[bool, str]:
    match = RANGE_PAIR_RE.search(recorded_text or '')
    if not match:
        return False, 'ledger PROMOTE line lacks base=[lo, hi] cand=[lo, hi] range record'
    rec_base = [float(match.group(1)), float(match.group(2))]
    rec_cand = [float(match.group(3)), float(match.group(4))]
    ev_base = [float(v) for v in primary['baseline']]
    ev_cand = [float(v) for v in primary['candidate']]
    ok = (all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12) for a, b in zip(rec_base, ev_base, strict=True))
          and all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12) for a, b in zip(rec_cand, ev_cand, strict=True)))
    if not ok:
        return False, 'ledger ranges base=%s cand=%s disagree with evaluated base=%s cand=%s' % (
            rec_base, rec_cand, ev_base, ev_cand)
    return True, ''


def _bound_artifacts(spec: Dict[str, Any], spec_path: str, workspace: Path, base_branch: str) -> List[str]:
    root = workspace.resolve()
    changed = {p.replace('\\', '/') for p in all_changed_files(root, base_branch)}
    bound: List[str] = []
    for label in spec.get('artifacts', []):
        resolved = Path(core.resolve(spec_path, label)).resolve()
        try:
            rel = resolved.relative_to(root).as_posix()
        except ValueError:
            continue
        if rel in changed and rel not in bound:
            bound.append(rel)
    return bound


def verify_pareto_proof(workspace: str, base_branch: str, spec_path: str, results_path: str,
                        live_root: Optional[Path] = None) -> Dict[str, Any]:
    '''Verifies a closed PROMOTE experiment proof bound to the branch under review. Fail-closed on every error.'''
    root = Path(workspace).resolve()
    ledger_root = Path(live_root).resolve() if live_root is not None else hive_paths.resolve_hive_root(root)
    try:
        spec = core.load_spec(spec_path)
        digest = core.compute_spec_hash(spec, spec_path)
        entries = [item for item in core.read_ledger(str(ledger_root)) if item['id'] == spec['id']]
    except core.ExperimentError as exc:
        msg = str(exc)
        code = msg.split(':', 1)[0].strip() if ':' in msg else 'SPEC_INVALID'
        return _fail(code, msg)

    exp_id, prefix = spec['id'], digest[:12]
    opened = [item for item in entries if item['status'] == 'OPEN']
    closed = [item for item in entries if item['status'] in core.CLOSED]
    if not opened:
        return _fail('NOT_REGISTERED', '%s has no OPEN entry in EXPERIMENTS.md' % exp_id, exp_id, digest)
    if len(opened) > 1 or len(closed) > 1:
        return _fail('AMBIGUOUS_LEDGER', '%s has %d OPEN and %d closed ledger entries (expected 1 each)' % (
            exp_id, len(opened), len(closed)), exp_id, digest)
    if not closed:
        return _fail('NOT_CLOSED', '%s is still OPEN; close the experiment as PROMOTE before merging' % exp_id,
                     exp_id, digest)
    close_entry = closed[0]
    if close_entry['status'] != 'PROMOTE':
        return _fail('LEDGER_NOT_PROMOTE', '%s closed as %s, not PROMOTE' % (exp_id, close_entry['status']),
                     exp_id, digest)
    if opened[0]['sha'] != prefix or close_entry['sha'] != prefix:
        return _fail('SPEC_TAMPERED', '%s spec/artifacts changed since ledger hash (open=%s close=%s live=%s)' % (
            exp_id, opened[0]['sha'], close_entry['sha'], prefix), exp_id, digest)

    try:
        results = core.load_json(results_path, 'RESULTS_INVALID')
    except core.ExperimentError as exc:
        return _fail('RESULTS_INVALID', str(exc), exp_id, digest)
    samples = results.get('samples') if isinstance(results, dict) else None
    if not isinstance(results, dict) or results.get('id') != exp_id or not isinstance(samples, dict):
        return _fail('RESULTS_INVALID', 'results must hold samples dict for experiment %s' % exp_id, exp_id, digest)
    if results.get('sha256') != digest:
        return _fail('SPEC_TAMPERED', 'results sha256 does not match live spec hash %s' % prefix, exp_id, digest)

    try:
        evaluation = core.evaluate_range_separation(spec, samples.get('baseline'), samples.get('candidate'))
    except core.ExperimentError as exc:
        msg = str(exc)
        code = msg.split(':', 1)[0].strip() if ':' in msg else 'RESULTS_INVALID'
        return _fail(code, msg, exp_id, digest)
    if evaluation['verdict'] != 'PROMOTE' or any(not g.get('passed') for g in evaluation.get('guards', [])):
        return _fail('PARETO_NOT_PROMOTE', 'live evaluation verdict is %s: %s' % (
            evaluation['verdict'], evaluation.get('reason', '')), exp_id, digest)

    ranges_ok, ranges_err = _ranges_match(close_entry.get('text', ''), evaluation['primary'])
    if not ranges_ok:
        return _fail('LEDGER_RANGE_MISMATCH', ranges_err, exp_id, digest)

    bound = _bound_artifacts(spec, spec_path, root, base_branch)
    if not bound:
        return _fail('PARETO_UNBOUND', '%s has no hashed spec artifact in branch diff against %s' % (
            exp_id, base_branch), exp_id, digest)

    return {
        'verdict': 'PASS',
        'code': 'PROMOTE',
        'experiment_id': exp_id,
        'sha256': digest,
        'evaluation': evaluation,
        'bound_artifacts': bound,
        'detail': evaluation['reason'],
    }
