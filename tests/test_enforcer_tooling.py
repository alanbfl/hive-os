'''Canonical global tooling gate in hive_enforcer.check_file_write.

Orders outside a crypto workspace must name the global AST auditor by its
canonical absolute path, never a bare or crypto-local ast_checker.py.
'''
import importlib
import os
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
DEFAULT_HOOKS = SCRIPTS_DIR / 'hooks'
ENFORCER_DIR = Path(os.environ.get(
    'HIVE_ENFORCER_DIR', str(DEFAULT_HOOKS if DEFAULT_HOOKS.is_dir() else Path.home() / '.gemini' / 'antigravity')))
sys.path.insert(0, str(ENFORCER_DIR))

import hive_team_worktree

hive_enforcer = importlib.import_module('hive_enforcer')

HIVE_ROOT = hive_team_worktree.primary_root(Path(__file__).resolve().parent.parent).parent
LESSONS_PATH = HIVE_ROOT / '.agents' / 'knowledge' / 'LESSONS.md'
CANONICAL = ('C:\\Users\\alanb\\.gemini\\config\\skills\\ast-quality-auditor'
             '\\scripts\\ast_checker.py')
DESPIECE_ORDERS = ('C:\\The_Hive'
                   '\\DespiecePRO\\.scratchpad\\l1_orders.txt')
CRYPTO_ORDERS = ('C:\\The_Hive'
                 '\\crypto\\.scratchpad\\l1_orders.txt')
LESSON_SCOPE = '[TOOLCHAIN:GLOBAL:AST_CHECKER]'


def build_order(verification):
    '''Return a Variant D order that passes every other l1_orders.txt gate.'''
    return ('A standing instruction from the user: finish the task.\n'
            '<context>\nTask: tooling gate fixture\n</context>\n'
            '<invariants>\n- files stay ASCII\n</invariants>\n'
            '<blast_radius>\n- C:\\The_Hive\\DespiecePRO\\module.py (audited module)\n</blast_radius>\n'
            '<negative_constraints>\n- Do NOT modify business application code\n</negative_constraints>\n'
            '<runtime_verification>\n- Run: python -m pytest tests -q\n</runtime_verification>\n'
            '<task>\nAudit the module.\nTARGETS:\n- C:\\The_Hive\\DespiecePRO\\module.py\n</task>\n'
            '<requirements>\n- Execute: python ' + verification + ' module.py\n'
            '</requirements>\n'
            '<scenario_matrix>\n- SC-01 [HAPPY_PATH]: valid order passes every gate\n'
            '- SC-02 [NO_OP]: unrelated files stay outside the gate\n'
            '- SC-03 [EDGE_CONFLICT]: noncanonical tooling paths are denied\n'
            '- SC-04 [FAILURE_RECOVERY]: denied writes leave the order unchanged\n</scenario_matrix>\n'
            '<invariants_post>\n- re-check invariants\n</invariants_post>\n'
            '<constraints>\n- NO_CHATTER\n</constraints>\n')


def write_order(target, verification):
    '''Run check_file_write for a full l1_orders.txt write.'''
    content = build_order(verification)
    return hive_enforcer.check_file_write(
        'write_to_file', target, {'CodeContent': content})


def assert_tooling_denied(result):
    '''Assert the result is a deny from the canonical tooling gate.'''
    assert result is not None
    assert result['decision'] == 'deny'
    assert 'CANONICAL GLOBAL TOOLING VIOLATION' in result['reason']
    assert 'ast-quality-auditor' in result['reason']


@pytest.mark.parametrize('verification', [
    'ast_checker.py',
    'AST_CHECKER.PY',
    '`ast_checker.py`',
])
def test_denies_bare_ast_checker(verification):
    assert_tooling_denied(write_order(DESPIECE_ORDERS, verification))


@pytest.mark.parametrize('verification', [
    'crypto/scripts/ast_checker.py',
    'crypto\\scripts\\ast_checker.py',
    'C:\\The_Hive\\Crypto\\Scripts'
    '\\ast_checker.py',
])
def test_denies_crypto_checker_outside_crypto(verification):
    assert_tooling_denied(write_order(DESPIECE_ORDERS, verification))


@pytest.mark.parametrize('target', [DESPIECE_ORDERS, CRYPTO_ORDERS])
def test_allows_canonical_global_auditor(target):
    assert write_order(target, CANONICAL) is None


@pytest.mark.parametrize('verification', [
    'crypto/scripts/ast_checker.py',
    'crypto\\scripts\\ast_checker.py',
])
def test_allows_crypto_checker_inside_crypto(verification):
    assert write_order(CRYPTO_ORDERS, verification) is None


def test_helper_exempts_crypto_workspace():
    assert hive_enforcer.global_tooling_violation(
        'c:/users/alanb/the_hive/crypto/.scratchpad/l1_orders.txt',
        'ast_checker.py') is None


def test_other_order_gates_still_fire_first():
    result = hive_enforcer.check_file_write(
        'write_to_file', DESPIECE_ORDERS, {'CodeContent': 'ast_checker.py'})
    assert result['decision'] == 'deny'
    assert 'VARIANT D' in result['reason']


def test_lessons_ledger_has_toolchain_entry():
    text = LESSONS_PATH.read_text(encoding='utf-8')
    entries = [line for line in text.splitlines() if LESSON_SCOPE in line]
    assert len(entries) == 1
    assert CANONICAL in entries[0]
    assert 'crypto/scripts/ast_checker.py' in entries[0]
