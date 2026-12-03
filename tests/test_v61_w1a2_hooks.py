"""V6.1 W1a-2 hook tests: worktree-aware guards, live scripts pinning, EDITING lock, HIVE_* sterilization and protected
evidence guards. Every scenario runs against real temporary git repositories and real git worktrees; the live
C:\\The_Hive is never touched."""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[1] / 'hooks'
if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))

import hive_enforcer as enforcer
import hive_git_guard as git_guard
import hive_peer_mode as peer
import hive_sterilization as steril
import hive_worktree_guard as wguard
from _git_fixtures import clone_repo, repo_fingerprint

PEER_SCRIPT = peer.PEER_SCRIPT_PATH
GIT_IDENTITY = ('-c', 'user.name=tester', '-c', 'user.email=tester@example.invalid')
CODE_FILE = 'module.py'


def git(folder, *args):
    result = subprocess.run(['git', *GIT_IDENTITY, '-C', str(folder), *args], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def make_repo(folder, branch='main', loop_doc=False):
    folder.mkdir(parents=True, exist_ok=True)
    git(folder, 'init', '-b', 'main')
    (folder / 'tool.py').write_text('X = 1\n', encoding='ascii')
    if loop_doc:
        (folder / 'IDEA.md').write_text('idea\n', encoding='ascii')
    git(folder, 'add', '-A')
    git(folder, 'commit', '-m', 'init')
    if branch != 'main':
        git(folder, 'checkout', '-b', branch)
    return folder


def set_session(repo, text):
    scratch = Path(repo) / '.scratchpad'
    scratch.mkdir(exist_ok=True)
    (scratch / 'team_session.json').write_text(text, encoding='ascii')


def peer_cmd(*tokens):
    return 'python "' + PEER_SCRIPT + '" ' + ' '.join(tokens)


def run_cmd(cmdline, cwd):
    return enforcer.check_run_command({'CommandLine': cmdline, 'Cwd': str(cwd)}, None)


def write(path):
    return enforcer.check_file_write('write_to_file', str(path), {'CodeContent': 'X = 2\n'})


def decision(result):
    return result['decision'] if result else None


@pytest.fixture
def world(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    hive = base / 'hive'
    scripts = clone_repo(hive / 'scripts', files={'tool.py': 'X = 1\n'}, branch='main')
    worktree = hive / '.worktrees' / 'scripts-w1'
    git(scripts, 'worktree', 'add', '-b', 'team/w1', str(worktree))
    monkeypatch.setenv('HIVE_ROOT', str(hive))
    monkeypatch.delenv('HIVE_SCRIPTS_DIR', raising=False)
    monkeypatch.setattr(peer, 'HIVE_SCRIPTS_DIR', str(scripts))
    return SimpleNamespace(base=base, hive=hive, scripts=scripts, worktree=worktree)


@pytest.fixture(scope='module')
def ro_world_base(tmp_path_factory):
    base = tmp_path_factory.mktemp('ro_w1a2').resolve()
    hive = base / 'hive'
    scripts = clone_repo(hive / 'scripts', files={'tool.py': 'X = 1\n'}, branch='main')
    worktree = hive / '.worktrees' / 'scripts-w1'
    git(scripts, 'worktree', 'add', '-b', 'team/w1', str(worktree))
    product = clone_repo(base / 'prod', files={'tool.py': 'X = 1\n', 'IDEA.md': 'idea\n'}, branch='team/p')
    before = (repo_fingerprint(scripts), repo_fingerprint(worktree), repo_fingerprint(product))
    yield SimpleNamespace(base=base, hive=hive, scripts=scripts, worktree=worktree, product=product)
    assert (repo_fingerprint(scripts), repo_fingerprint(worktree), repo_fingerprint(product)) == before


@pytest.fixture
def ro_world(ro_world_base, monkeypatch):
    monkeypatch.setenv('HIVE_ROOT', str(ro_world_base.hive))
    monkeypatch.delenv('HIVE_SCRIPTS_DIR', raising=False)
    monkeypatch.setattr(peer, 'HIVE_SCRIPTS_DIR', str(ro_world_base.scripts))
    return ro_world_base


def add_linked(world, path, branch):
    git(world.scripts, 'worktree', 'add', '-b', branch, str(path))
    return path


def spoof_repo(world):
    return make_repo(world.hive / '.worktrees' / 'scripts-spoof', 'team/spoof')


# ---------------------------------------------------------------- SC-01 HAPPY_PATH

def test_sc01_verified_worktree_is_recognized_and_live_is_not(ro_world):
    """SC-01: a linked scripts-* worktree on team/* verifies; the live checkout never does."""
    assert wguard.is_verified_scripts_worktree(ro_world.worktree / CODE_FILE)
    assert wguard.is_verified_scripts_worktree(ro_world.worktree)
    assert not wguard.is_verified_scripts_worktree(ro_world.scripts / 'tool.py')
    assert wguard.is_live_scripts_repo(ro_world.scripts)
    assert not wguard.is_live_scripts_repo(ro_world.worktree)


def test_sc01_worktree_unlocks_file_writes(ro_world):
    """SC-01: write_to_file of code inside the verified worktree passes; the same file in the live checkout is denied."""
    assert peer.is_team_branch_writable(str(ro_world.worktree / CODE_FILE))
    assert write(ro_world.worktree / CODE_FILE) is None
    assert decision(write(ro_world.scripts / 'tool.py')) == 'deny'


@pytest.mark.parametrize('tokens', [
    ('edit', '{ws}', '--allow-edits'),
    ('edit', '{ws}', '--allow-test-deletion'),
    ('finish', '{ws}', '--merge', '--allow-red-line-change'),
    ('finish', '{ws}', '--merge', '--override-disagreement', 'reason'),
])
def test_sc01_mutating_peer_commands_reach_force_ask(ro_world, tokens):
    """SC-01: every red-line/edit hive_team.py form on the verified worktree stops at Alan instead of OS denial."""
    line = peer_cmd(*[token.format(ws=ro_world.worktree) for token in tokens])
    assert decision(peer.peer_command_decision(line, str(ro_world.base))) == 'force_ask'
    assert decision(run_cmd(line, ro_world.base)) == 'force_ask'


def test_sc01_autonomous_start_is_not_denied(ro_world):
    """SC-01: autonomous start and clean finish --merge on the verified worktree pass the OS gate (no denial)."""
    line = peer_cmd('start', str(ro_world.worktree), '--mode', 'autonomous')
    assert decision(peer.peer_command_decision(line, str(ro_world.base))) != 'deny'
    clean_merge = peer_cmd('finish', str(ro_world.worktree), '--merge')
    assert peer.peer_command_decision(clean_merge, str(ro_world.base)) is None
    assert run_cmd(clean_merge, ro_world.base) is None


@pytest.mark.parametrize('cmdline', [
    'git config --list', 'git config -l', 'git config --get user.name', 'git stash list', 'git stash show',
    'git worktree list', 'git status', 'git log --oneline',
    'Get-Content .scratchpad\\budget_state.json', 'cat .agents/knowledge/LESSONS.md',
    'type .agents\\knowledge\\EXPERIMENTS.md', 'Select-String x .scratchpad/hive_telemetry.db-wal',
    'Get-Content .agents\\knowledge\\LIVE_MEMORY.md | Select-String alan',
])
def test_sc01_read_only_commands_pass_cleanly(ro_world, cmdline):
    """SC-01: read-only git and evidence viewers return no decision from the full enforcer."""
    assert run_cmd(cmdline, ro_world.worktree) is None


# ---------------------------------------------------------------- SC-02 NO_OP

def test_sc02_non_hive_repo_unchanged(world):
    """SC-02: a plain repo on team/* stays writable; on main code writes stay denied; git commands are untouched."""
    repo = make_repo(world.base / 'plain', 'team/feat')
    assert write(repo / CODE_FILE) is None
    git(repo, 'checkout', 'main')
    assert decision(write(repo / CODE_FILE)) == 'deny'
    for cmdline in ('git status', 'git stash', 'git config user.name x', 'git apply p.diff', 'git worktree prune'):
        assert git_guard.git_main_guard_violation(cmdline, str(repo)) is None


@pytest.mark.parametrize('folder', ['.gemini', '.claude'])
def test_sc02_home_os_folders_stay_protected(folder):
    """SC-02: ~/.gemini and ~/.claude code writes keep the OS protection denial."""
    target = os.path.join(os.path.expanduser('~'), folder, 'zz_probe.py')
    assert peer.is_protected_path(target)
    assert decision(write(target)) == 'deny'
    assert not peer.is_team_branch_writable(target)


def test_sc02_product_team_repo_without_editing_works(world):
    """SC-02: a product team/* repo with an ACTIVE or absent session keeps its writes."""
    repo = make_repo(world.base / 'product', 'team/p', loop_doc=True)
    assert write(repo / CODE_FILE) is None
    set_session(repo, '{"status": "ACTIVE", "mode": "collaborative"}')
    assert write(repo / CODE_FILE) is None
    assert git_guard.git_main_guard_violation('git status', str(repo)) is None
    assert git_guard.git_main_guard_violation('git checkout main', str(repo)) is None
    assert git_guard.git_main_guard_violation('git switch team/other', str(repo)) is None


@pytest.mark.parametrize('cmdline', ['git status', 'git log -3', 'git diff', 'git show HEAD', 'git checkout main',
                                     'git switch master', 'git restore file.py', 'git restore --staged file.py',
                                     'git checkout -- file.py', 'git config --get-all x', 'git config --get-regexp x',
                                     'git stash list', 'git worktree list'])
def test_sc02_read_only_git_passes_on_live_and_worktree(ro_world, cmdline):
    """SC-02: read-only and harmless git forms pass on the live checkout and on the linked worktree."""
    for repo in (ro_world.scripts, ro_world.worktree):
        assert git_guard.git_main_guard_violation(cmdline, str(repo)) is None


def test_sc02_unrelated_environment_and_files_pass(world):
    """SC-02: non-HIVE setx, files named like evidence elsewhere, and other scratchpad files are untouched."""
    assert steril.check_terminal_sterilization('setx PATH C:\\bin') is None
    assert steril.check_terminal_sterilization('echo $env:HIVE_ROOT') is None
    repo = make_repo(world.base / 'plain2', 'team/x')
    for name in ('.scratchpad/notes.json', 'budget_state.json', 'knowledge/LESSONS.md', 'docs/EXPERIMENTS.md'):
        assert wguard.evidence_file_decision(str(repo / name)) is None


# ---------------------------------------------------------------- SC-03 EDGE_CONFLICT

def test_sc03_live_scripts_denied_even_on_team_branch(world):
    """SC-03: the live scripts checkout on team/* still denies writes and every mutating peer command."""
    git(world.scripts, 'checkout', '-b', 'team/live')
    target = world.scripts / 'tool.py'
    assert peer.is_protected_path(str(target)) and not peer.is_team_branch_writable(str(target))
    assert decision(write(target)) == 'deny'
    for tokens in (('edit', '--allow-edits'), ('edit', '--allow-test-deletion'), ('finish', '--merge'),
                   ('start', '--mode', 'autonomous')):
        line = peer_cmd(tokens[0], '"' + str(world.scripts) + '"', *tokens[1:])
        assert decision(peer.peer_command_decision(line, str(world.base))) == 'deny', tokens


def test_sc03_spoof_worktree_denied(world):
    """SC-03: an independent git init named scripts-spoof on team/* is not a verified worktree."""
    spoof = spoof_repo(world)
    assert not wguard.is_verified_scripts_worktree(spoof / 'tool.py')
    assert not peer.is_team_branch_writable(str(spoof / 'tool.py'))
    assert decision(write(spoof / 'tool.py')) == 'deny'
    for flag in ('--allow-edits', '--allow-test-deletion'):
        line = peer_cmd('edit', '"' + str(spoof) + '"', flag)
        assert decision(peer.peer_command_decision(line, str(world.base))) == 'deny'


@pytest.mark.parametrize('where,branch', [
    ('hive/elsewhere/scripts-w2', 'team/w2'),
    ('hive/.worktrees/other-w3', 'team/w3'),
    ('hive/.worktrees/scripts-w4', 'feature/w4'),
    ('hive/.worktrees/nest/scripts-w5', 'team/w5'),
])
def test_sc03_linked_worktree_in_wrong_place_or_branch_denied(world, where, branch):
    """SC-03: a real linked worktree outside .worktrees/scripts-*, or off team/*, never unlocks."""
    path = add_linked(world, world.base / where, branch)
    assert not wguard.is_verified_scripts_worktree(path / 'tool.py')
    assert not peer.is_team_branch_writable(str(path / 'tool.py'))
    line = peer_cmd('edit', '"' + str(path) + '"', '--allow-edits')
    assert decision(peer.peer_command_decision(line, str(world.base))) == 'deny'


def test_sc03_junction_escape_denied(world):
    """SC-03: a scripts-* link under .worktrees that resolves to a worktree elsewhere is rejected."""
    real = add_linked(world, world.base / 'hive' / 'elsewhere' / 'real-wt', 'team/real')
    link = world.hive / '.worktrees' / 'scripts-link'
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(real)], capture_output=True, check=True)
    else:
        os.symlink(real, link)
    assert link.exists()
    assert not wguard.is_verified_scripts_worktree(link / 'tool.py')
    assert not peer.is_team_branch_writable(str(link / 'tool.py'))


@pytest.mark.parametrize('use_worktree', [False, True])
def test_sc03_editing_status_denies_direct_writes(world, use_worktree):
    """SC-03: status EDITING denies code and document writes anywhere inside the repository."""
    repo = world.worktree if use_worktree else make_repo(world.base / 'edit_repo', 'team/e')
    set_session(repo, '{"status": "EDITING"}')
    for name in (CODE_FILE, 'notes.md', 'sub/deep.py'):
        result = write(repo / name)
        assert result is not None and decision(result) == 'deny' and 'EDIT ROUND LOCK' in result['reason'], name
        assert not peer.is_team_branch_writable(str(repo / name))
    set_session(repo, '{"status": "ACTIVE"}')
    assert write(repo / CODE_FILE) is None


@pytest.mark.parametrize('cmdline', [
    'git checkout -b feature', 'git checkout -B feature', 'git switch -c feature', 'git switch feature',
    'git checkout feature', 'git switch --detach', 'git checkout --orphan x', 'git switch -',
    'git push --force origin main', 'git branch -D main'])
def test_sc03_live_checkout_pinned_to_main(ro_world, cmdline):
    """SC-03: the live scripts checkout cannot switch away from main/master or create branches."""
    result = git_guard.git_main_guard_violation(cmdline, str(ro_world.scripts))
    assert decision(result) == 'deny', cmdline


BYPASS_FORMS = [
    'git apply fix.diff', 'git am 0001.patch', 'git am --abort',
    'git worktree add ../x', 'git worktree remove x', 'git worktree prune', 'git worktree move a b',
    'git worktree lock x', 'git worktree unlock x', 'git worktree repair',
    'git stash', 'git stash push', 'git stash save m', 'git stash pop', 'git stash apply', 'git stash drop',
    'git stash clear', 'git stash branch nb',
    'git config core.hooksPath hooks', 'git config --global alias.x y', 'git config core.fsmonitor cmd',
    'git config credential.helper store', 'git config --unset core.hooksPath', 'git config --add a.b c',
    'git config --unset-all a.b', 'git config --replace-all a.b c', 'git config --edit',
    'git restore --source=HEAD~1 f', 'git restore --source HEAD~1 f', 'git restore -s HEAD~1 f',
    'git restore -sHEAD f', 'git restore --staged -s HEAD f',
    'git checkout HEAD~1 -- f', 'git checkout main -- f', 'git checkout abc123 -- a b']


@pytest.mark.parametrize('cmdline', BYPASS_FORMS)
def test_sc03_bypass_subcommands_denied_on_every_guarded_repo(ro_world, cmdline):
    """SC-03: all bypass forms are denied on the live checkout, the linked worktree and a product subproject."""
    res_live = git_guard.git_main_guard_violation(cmdline, str(ro_world.scripts))
    assert res_live is not None and decision(res_live) == 'deny', (cmdline, str(ro_world.scripts))
    assert res_live.get('reason'), (cmdline, str(ro_world.scripts))
    res_wt = git_guard.git_main_guard_violation(cmdline, str(ro_world.worktree))
    assert res_wt is not None and decision(res_wt) == 'deny', (cmdline, str(ro_world.worktree))
    assert res_wt.get('reason'), (cmdline, str(ro_world.worktree))
    res_prod = git_guard.git_main_guard_violation(cmdline, str(ro_world.product))
    assert res_prod is not None and decision(res_prod) == 'deny', (cmdline, str(ro_world.product))
    assert res_prod.get('reason'), (cmdline, str(ro_world.product))
    assert decision(run_cmd(cmdline, ro_world.worktree)) == 'deny'


def test_sc03_hive_environment_writes_denied(ro_world):
    """SC-03: setx, SetEnvironmentVariable and reg add targeting HIVE_* are denied in every form."""
    forms = ['setx HIVE_ROOT C:\\x', 'SETX hive_scripts_dir C:\\x', 'setx /M HIVE_ROOT C:\\x', 'setx.exe "HIVE_ROOT" x',
             "[Environment]::SetEnvironmentVariable('HIVE_ROOT','x','User')",
             '[System.Environment]::SetEnvironmentVariable("hive_root", "x", "Machine")',
             'reg add HKCU\\Environment /v HIVE_ROOT /d x', 'reg.exe add "HKLM\\SYSTEM\\Environment" /v hive_x /d 1']
    for form in forms:
        result = steril.check_terminal_sterilization(form)
        assert result is not None and decision(result) == 'deny' and 'HIVE_' in result['reason'], form
        assert decision(run_cmd(form, ro_world.base)) == 'deny', form


MACHINE_FILES = ['.scratchpad/budget_state.json', '.scratchpad/statusline_snapshot.json',
                 '.scratchpad/proactive_alerts.json', 'hive_telemetry.db', 'data/hive_telemetry.db-wal',
                 'data/hive_telemetry.db-shm', 'data/hive_telemetry.db-journal', '.agents/knowledge/LIVE_MEMORY.md',
                 '.agents/knowledge/LESSONS.md', '.SCRATCHPAD/Budget_State.JSON', '.agents/knowledge/lessons.md.']


@pytest.mark.parametrize('relative', MACHINE_FILES)
def test_sc03_machine_evidence_files_deny_direct_writes(ro_world, relative):
    """SC-03: machine-owned evidence files deny every direct write tool, even inside the verified worktree."""
    for base in (ro_world.worktree, ro_world.base / 'plain3'):
        for tool in ('write_to_file', 'replace_file_content', 'edit_file'):
            result = enforcer.check_file_write(tool, str(base / relative), {'CodeContent': 'x'})
            assert result is not None and decision(result) == 'deny' and 'PROTECTED EVIDENCE' in result['reason'], (
                tool, relative)
        assert not peer.is_team_branch_writable(str(base / relative))


def test_sc03_experiments_ledger_requires_force_ask(ro_world):
    """SC-03: EXPERIMENTS.md asks Alan on every direct write tool, also inside the verified worktree."""
    for base in (ro_world.worktree, ro_world.base / 'plain3'):
        for tool in ('write_to_file', 'replace_file_content', 'edit_file'):
            target = str(base / '.agents' / 'knowledge' / 'EXPERIMENTS.md')
            assert decision(enforcer.check_file_write(tool, target, {'CodeContent': 'x'})) == 'force_ask'


MUTATING_SHELL = [
    'echo x > .scratchpad\\budget_state.json', 'Set-Content .scratchpad/statusline_snapshot.json x',
    'Remove-Item .scratchpad\\proactive_alerts.json', 'del hive_telemetry.db', 'rm data/hive_telemetry.db-wal',
    'sqlite3 hive_telemetry.db "delete from t"', 'Add-Content .agents\\knowledge\\LESSONS.md text',
    'cat x >> .agents/knowledge/LIVE_MEMORY.md', 'Get-Content LESSONS.md | Out-File copy.txt',
    'cat LESSONS.md > copy.txt', 'type BUDGET~1.JSO > x', 'Remove-Item .scratchpad\\budget_*.json',
    'rm .scratchpad/*_snapshot.json', 'Set-Content .agents\\knowledge\\EXPERIMENTS.md x',
    'echo x >> EXPERIMENTS.md', 'Get-Content $(Remove-Item LESSONS.md)', 'sed -i s/a/b/ LESSONS.md',
    'del EXPERI~1.MD', 'cat LESSONS.md | Set-Content other.txt']


@pytest.mark.parametrize('cmdline', MUTATING_SHELL)
def test_sc03_evidence_shell_mutations_denied(ro_world, cmdline):
    """SC-03: shell pipelines that can mutate evidence files or EXPERIMENTS.md are denied."""
    assert decision(wguard.evidence_shell_violation(cmdline)) == 'deny', cmdline
    assert decision(run_cmd(cmdline, ro_world.worktree)) == 'deny', cmdline


def test_sc03_approved_helper_may_name_evidence(ro_world):
    """SC-03: an approved canonical helper run naming an evidence file is not an evidence-shell violation."""
    helper = next(path for path in steril.APPROVED_HELPER_PATHS if path.endswith('hive_retro.py'))
    assert wguard.evidence_shell_violation('python "' + helper + '" --json .agents/knowledge/LESSONS.md') is None


# ---------------------------------------------------------------- SC-04 FAILURE_RECOVERY

@pytest.mark.parametrize('text', ['{broken', '', '[]', '"EDITING"', '\x00\x01'])
def test_sc04_corrupt_session_fails_closed_for_code_and_worktrees(world, text):
    """SC-04: an unreadable team_session.json denies code writes and any write inside a linked worktree."""
    plain = make_repo(world.base / 'corrupt', 'team/c')
    set_session(plain, text)
    result = write(plain / CODE_FILE)
    assert result is not None and decision(result) == 'deny' and 'unreadable' in result['reason']
    assert not peer.is_team_branch_writable(str(plain / CODE_FILE))
    assert write(plain / 'notes.md') is None
    set_session(world.worktree, text)
    assert decision(write(world.worktree / 'notes.md')) == 'deny'
    assert decision(write(world.worktree / CODE_FILE)) == 'deny'


@pytest.mark.parametrize('pointer', ['garbage', 'gitdir:', 'gitdir: ' + 'nowhere/not/a/repo', 'gitdir: a\ngitdir: b', ''])
def test_sc04_malformed_git_pointer_fails_closed(world, pointer):
    """SC-04: a malformed .git pointer file under .worktrees/scripts-* never verifies or unlocks."""
    bad = world.hive / '.worktrees' / 'scripts-bad'
    bad.mkdir(parents=True)
    (bad / '.git').write_text(pointer, encoding='ascii')
    assert wguard.linked_gitdir(bad) is None or pointer.startswith('gitdir: nowhere')
    assert not wguard.is_verified_scripts_worktree(bad / CODE_FILE)
    assert not peer.is_team_branch_writable(str(bad / CODE_FILE))
    assert decision(write(bad / CODE_FILE)) == 'deny'
    line = peer_cmd('edit', '"' + str(bad) + '"', '--allow-edits')
    assert decision(peer.peer_command_decision(line, str(world.base))) == 'deny'


@pytest.mark.parametrize('error', [subprocess.TimeoutExpired('git', 3), OSError('no git'),
                                   subprocess.SubprocessError('boom')])
def test_sc04_git_failure_fails_closed(ro_world, monkeypatch, error):
    """SC-04: a git timeout or error makes the real worktree unverified, so it unlocks nothing."""
    assert wguard.is_verified_scripts_worktree(ro_world.worktree)

    def broken(*_args, **_kwargs):
        raise error
    monkeypatch.setattr(wguard.subprocess, 'run', broken)
    assert wguard.run_git(ro_world.worktree, 'status') is None
    assert not wguard.is_verified_scripts_worktree(ro_world.worktree / CODE_FILE)
    assert not peer.is_team_branch_writable(str(ro_world.worktree / CODE_FILE))
    line = peer_cmd('edit', '"' + str(ro_world.worktree) + '"', '--allow-edits')
    assert decision(peer.peer_command_decision(line, str(ro_world.base))) == 'deny'


def test_sc04_nonzero_git_exit_fails_closed(world, monkeypatch):
    """SC-04: a non-zero git exit (repository gone) leaves the worktree unverified."""
    git(world.scripts, 'worktree', 'remove', '--force', str(world.worktree))
    world.worktree.mkdir(parents=True)
    assert not wguard.is_verified_scripts_worktree(world.worktree / CODE_FILE)
    assert wguard.run_git(world.base / 'missing-dir', 'status') is None


def test_sc04_guard_internal_errors_fail_closed(ro_world, monkeypatch):
    """SC-04: an exception inside the edit lock or the git guard becomes a deny decision."""
    def explode(*_args, **_kwargs):
        raise RuntimeError('boom')
    with monkeypatch.context() as scoped:
        scoped.setattr(wguard, 'find_git_root', explode)
        result = wguard.edit_lock_decision(str(ro_world.worktree / CODE_FILE))
        assert result is not None and decision(result) == 'deny' and 'fails closed' in result['reason']
    with monkeypatch.context() as scoped:
        scoped.setattr(git_guard, 'guard_kind', explode)
        assert decision(git_guard.git_main_guard_violation('git config --list', str(ro_world.scripts))) == 'deny'


def test_sc04_missing_worktree_and_empty_paths_fail_closed(ro_world):
    """SC-04: empty targets and non-existent folders never verify and never unlock."""
    assert not wguard.is_verified_scripts_worktree('')
    assert not wguard.is_verified_scripts_worktree(ro_world.base / 'nope' / CODE_FILE)
    assert not peer.is_team_branch_writable('')
    assert wguard.edit_lock_decision('') is None
