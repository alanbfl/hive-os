'''Wave P1 Order 1C: the tokenized ref-target guard keeps L0 from moving main/master of a Hive product subproject.'''
import subprocess
import types

import pytest

import hive_enforcer
import hive_git_guard as hgg
import hive_peer_mode as hpm
from _git_fixtures import clone_repo, repo_fingerprint

LOOP_DOCS = ('IDEA.md', 'TASKS.md', 'AUDIT.md')


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='ascii', newline='\n')


def make_repo(root, loop_docs=True, branch=None, extra=None):
    '''Commits a base tree on main (loop documents optional) and optionally checks out another branch.'''
    files = dict({'src/app.py': 'VALUE = 1\n'}, **(extra or {}))
    files.update({name: '# doc\n' for name in LOOP_DOCS} if loop_docs else {})
    return clone_repo(root, files=files, branch=branch or 'main', extra_branches=('team/x',))


@pytest.fixture(scope='module')
def ro_main_repo(tmp_path_factory):
    repo = make_repo(tmp_path_factory.mktemp('ro_main') / 'product')
    before = repo_fingerprint(repo)
    yield repo
    assert repo_fingerprint(repo) == before


@pytest.fixture(scope='module')
def ro_main_head(ro_main_repo):
    return git(ro_main_repo, 'rev-parse', 'HEAD')


@pytest.fixture(scope='module')
def ro_team_repo(tmp_path_factory):
    repo = make_repo(tmp_path_factory.mktemp('ro_team') / 'product', branch='team/x')
    before = repo_fingerprint(repo)
    yield repo
    assert repo_fingerprint(repo) == before


@pytest.fixture(scope='module')
def ro_governance_staged(tmp_path_factory):
    repo = make_repo(tmp_path_factory.mktemp('ro_gov') / 'product')
    write(repo / 'IDEA.md', '# doc\nContext update\n')
    git(repo, 'add', 'IDEA.md')
    before = repo_fingerprint(repo)
    yield repo
    assert repo_fingerprint(repo) == before


@pytest.fixture
def main_repo(tmp_path):
    return make_repo(tmp_path / 'product')


@pytest.fixture
def team_repo(tmp_path):
    return make_repo(tmp_path / 'product', branch='team/x')


@pytest.fixture
def governance_staged(main_repo):
    write(main_repo / 'IDEA.md', '# doc\nContext update\n')
    git(main_repo, 'add', 'IDEA.md')
    return main_repo


def verdict(cmd, cwd):
    return hgg.git_main_guard_violation(cmd, str(cwd))


def assert_denied(cmd, cwd, fragment=''):
    decision = verdict(cmd, cwd)
    assert decision and decision['decision'] == 'deny', cmd
    assert decision['reason'].startswith(hgg.GUARD_HEAD) and fragment in decision['reason'], decision['reason']


MAIN_DENIED = {
    'merge': 'git merge team/x',
    'cherry_pick': 'git cherry-pick team/x',
    'rebase': 'git rebase team/x',
    'am': 'git am patch.mbox',
    'revert': 'git revert HEAD',
    'reset_team_branch': 'git reset --hard team/x',
    'reset_commit_sha': 'git reset --hard {sha}',
    'branch_force_main': 'git branch -f main team/x',
    'update_ref_main': 'git update-ref refs/heads/main team/x',
    'checkout_force_create_main': 'git checkout -B main team/x',
    'switch_force_create_main': 'git switch -C main team/x',
    'push_team_to_main': 'git push origin team/x:main',
    'push_local_dot_to_main': 'git push . team/x:main',
    'fetch_local_dot_to_main': 'git fetch . team/x:main',
    'push_force_flag': 'git push --force origin main',
    'push_force_short': 'git push -f origin main',
    'push_force_with_lease': 'git push --force-with-lease origin main',
    'push_force_implicit': 'git push --force',
    'push_plus_refspec': 'git push origin +main',
    'push_delete_colon': 'git push origin :main',
    'push_delete_flag': 'git push origin --delete main',
    'push_mirror': 'git push --mirror origin',
    'pull_without_ff_only': 'git pull',
    'pull_merge_main_without_ff_only': 'git pull origin main',
    'pull_rebase': 'git pull --ff-only --rebase',
    'pull_ff_only_dot_team': 'git pull --ff-only . team/x',
    'pull_ff_only_origin_team': 'git pull --ff-only origin team/x',
    'redirected_merge': 'git merge team/x > merge.log 2>&1',
}


@pytest.mark.parametrize('cmd', MAIN_DENIED.values(), ids=MAIN_DENIED.keys())
def test_sc03_ref_moving_command_on_main_is_denied(ro_main_repo, ro_main_head, cmd):
    '''SC-03: every ref-moving command form on main is denied.'''
    assert_denied(cmd.format(sha=ro_main_head), ro_main_repo)


TEAM_DENIED = {
    'branch_force_main': 'git branch -f main HEAD',
    'branch_force_long_master': 'git branch --force master HEAD',
    'branch_move_main': 'git branch -M team/x main',
    'branch_rename_onto_main': 'git branch -m main',
    'branch_copy_main': 'git branch -C team/x main',
    'branch_delete_main': 'git branch -D main',
    'update_ref_main': 'git update-ref refs/heads/main HEAD',
    'update_ref_master': 'git update-ref refs/heads/master HEAD',
    'update_ref_stdin': 'git update-ref --stdin',
    'checkout_force_create_main': 'git checkout -B main',
    'checkout_force_create_master': 'git checkout -B master HEAD',
    'switch_force_create_main': 'git switch -C main',
    'switch_force_create_equals': 'git switch --force-create=main',
    'push_team_to_main': 'git push origin team/x:main',
    'push_head_to_main': 'git push origin HEAD:main',
    'push_head_to_refs_main': 'git push origin HEAD:refs/heads/main',
    'push_local_dot_to_main': 'git push . team/x:main',
    'fetch_local_dot_to_main': 'git fetch . team/x:main',
    'fetch_force_to_master': 'git fetch origin +team/x:refs/heads/master',
    'fetch_glob_into_heads': 'git fetch origin +refs/heads/*:refs/heads/*',
    'push_force_main': 'git push -f origin main',
    'push_delete_main': 'git push --delete origin main',
    'push_delete_colon_master': 'git push origin :master',
    'push_mirror': 'git push --mirror origin',
    'pull_refspec_into_main': 'git pull origin team/x:main',
    'rebase_checks_out_main': 'git rebase team/x main',
    'chained_checkout_then_merge': 'git checkout main && git merge team/x',
    'chained_switch_then_commit': 'git switch main; git commit -m sneak',
}


@pytest.mark.parametrize('cmd', TEAM_DENIED.values(), ids=TEAM_DENIED.keys())
def test_sc03_ref_target_command_from_team_branch_is_denied(ro_team_repo, cmd):
    '''SC-03: commands targeting main/master are denied from any branch, team/* included.'''
    assert_denied(cmd, ro_team_repo)


COMMIT_WIDENING = {
    'chained_add': 'git add src/app.py && git commit -m x',
    'chained_rm': 'git rm --cached IDEA.md; git commit -m x',
    'chained_mv': 'git mv TASKS.md TASKS2.md && git commit -m x',
    'chained_stage': 'git stage IDEA.md && git commit -m x',
    'all_short': 'git commit -a -m x',
    'all_cluster': 'git commit -am x',
    'all_long': 'git commit --all -m x',
    'amend': 'git commit --amend -m x',
    'only_short': 'git commit -o IDEA.md -m x',
    'only_long': 'git commit --only -m x IDEA.md',
    'include_short': 'git commit -i -m x IDEA.md',
    'include_long': 'git commit --include -m x',
    'pathspec_positional': 'git commit -m x src/app.py',
    'pathspec_double_dash': 'git commit -m x -- IDEA.md',
}


@pytest.mark.parametrize('cmd', COMMIT_WIDENING.values(), ids=COMMIT_WIDENING.keys())
def test_sc03_commit_widening_on_main_is_denied(ro_governance_staged, cmd):
    '''SC-03: chained staging, -a/--all/--amend/-o/--only/-i/--include and pathspecs deny a governance commit.'''
    assert_denied(cmd, ro_governance_staged)


def test_sc03_commit_of_non_governance_file_is_denied(main_repo):
    '''SC-03: a staged product file denies a commit on main.'''
    write(main_repo / 'src' / 'app.py', 'VALUE = 2\n')
    git(main_repo, 'add', 'src/app.py')
    assert_denied('git commit -m code', main_repo, 'src/app.py')


def test_sc03_commit_mixing_governance_and_code_is_denied(governance_staged):
    '''SC-03: one non-governance file among governance documents denies the commit.'''
    write(governance_staged / 'src' / 'app.py', 'VALUE = 3\n')
    git(governance_staged, 'add', 'src/app.py')
    assert_denied('git commit -m mixed', governance_staged, 'src/app.py')


def test_sc03_commit_renaming_code_into_governance_is_denied(main_repo):
    '''SC-03: rename detection is off, so moving code onto a governance name still lists the deleted code file.'''
    git(main_repo, 'rm', '-q', 'AUDIT.md')
    git(main_repo, 'mv', 'src/app.py', 'AUDIT.md')
    assert_denied('git commit -m rename', main_repo, 'src/app.py')


def test_sc03_commit_with_nothing_staged_is_denied(ro_main_repo):
    '''SC-03: an empty staged set is not a governance-only commit.'''
    assert_denied('git commit --allow-empty -m empty', ro_main_repo, 'is empty')


MAIN_ALLOWED = {
    'push_origin_main': 'git push origin main',
    'push_plain': 'git push',
    'push_upstream_main': 'git push -u origin main',
    'push_head_to_main': 'git push origin HEAD:main',
    'push_redirected': 'git push origin main 2>&1',
    'pull_ff_only': 'git pull --ff-only',
    'pull_ff_only_origin_main': 'git pull --ff-only origin main',
    'pull_ff_only_origin_master': 'git pull --ff-only origin master',
    'fetch_plain': 'git fetch',
    'fetch_origin_main': 'git fetch origin main',
    'fetch_remote_tracking': 'git fetch origin main:refs/remotes/origin/main',
    'reset_plain': 'git reset',
    'reset_head': 'git reset HEAD',
    'reset_head_parent': 'git reset --hard HEAD~1',
    'reset_origin_main': 'git reset --hard origin/main',
    'reset_pathspec_only': 'git reset -- IDEA.md',
    'log_grep_commit': 'git log --grep commit',
    'log_grep_merge': 'git log --grep=merge --oneline',
    'branch_list': 'git branch -a',
    'branch_delete_team': 'git branch -D team/x',
    'checkout_new_team_branch': 'git checkout -b team/y',
}


@pytest.mark.parametrize('cmd', MAIN_ALLOWED.values(), ids=MAIN_ALLOWED.keys())
def test_sc01_allowed_command_on_main_passes(ro_main_repo, cmd):
    '''SC-01: clean push/pull --ff-only/fetch/reset HEAD forms and log --grep commit pass on main.'''
    assert verdict(cmd, ro_main_repo) is None


def test_sc01_governance_only_commit_on_main_passes(governance_staged):
    '''SC-01: a commit whose staged set is only governance documents passes on main.'''
    write(governance_staged / 'CLAUDE.md', '# claude\n')
    write(governance_staged / '.claude' / 'rules' / 'local.md', '# rule\n')
    git(governance_staged, 'add', 'CLAUDE.md', '.claude/rules/local.md')
    assert verdict('git commit -m "governance: refresh loop docs"', governance_staged) is None


TEAM_ALLOWED = {
    'commit_all': 'git commit -am work',
    'add_then_commit': 'git add -A && git commit -m work',
    'merge_main': 'git merge main',
    'rebase_main': 'git rebase main',
    'cherry_pick': 'git cherry-pick main',
    'reset_hard_main': 'git reset --hard main',
    'push_team': 'git push -u origin team/x',
    'push_force_team': 'git push --force origin team/x',
    'push_force_implicit_team': 'git push --force',
    'pull_merge': 'git pull origin main',
    'checkout_force_create_team': 'git checkout -B team/y',
    'chained_switch_to_team_then_log': 'git switch team/x && git log --grep commit',
}


@pytest.mark.parametrize('cmd', TEAM_ALLOWED.values(), ids=TEAM_ALLOWED.keys())
def test_sc01_team_branch_work_passes(ro_team_repo, cmd):
    '''SC-01: commits, merges and pushes that stay on a team/* branch pass.'''
    assert verdict(cmd, ro_team_repo) is None


@pytest.mark.parametrize('cmd', [
    'cd "{repo}" && git merge team/x', 'chdir "{repo}"; git merge team/x', 'pushd "{repo}"; git merge team/x',
    'Set-Location -Path "{repo}"; git merge team/x', 'sl "{repo}"; git merge team/x',
    'Push-Location "{repo}"; git merge team/x', 'cd product && git merge team/x', 'git -C product merge team/x',
    'git -C "{parent}" -C product merge team/x', 'git --no-pager -c core.pager=cat -C product merge team/x',
    'git --git-dir="{repo}/.git" --work-tree="{repo}" merge team/x', 'GIT_TRACE=0 git -C product merge team/x',
    '"C:/Program Files/Git/cmd/git.exe" -C product merge team/x', 'echo start; git -C product merge team/x',
    'git status || git -C product merge team/x'])
def test_sc03_working_directory_tracking_resolves_the_repo(ro_main_repo, cmd):
    '''SC-03: cd-style moves, relative paths and repeated -C flags resolve the repository the guard inspects.'''
    assert_denied(cmd.format(repo=ro_main_repo, parent=ro_main_repo.parent), ro_main_repo.parent)


@pytest.mark.parametrize('cmd', ['git status', 'git diff', 'git log --grep commit', 'git rev-parse HEAD',
                                 'git show HEAD', 'git diff --cached', 'git log -n 1 -- commit'])
def test_sc02_read_only_commands_never_touch_git_state(ro_main_repo, monkeypatch, cmd):
    '''SC-02: read-only git commands are untouched: no repository or branch lookup runs at all.'''
    def forbidden(_path):
        raise AssertionError('read-only command inspected the repository')
    monkeypatch.setattr(hgg, 'git_root', forbidden)
    monkeypatch.setattr(hgg, 'git_branch_for_path', forbidden)
    assert verdict(cmd, ro_main_repo) is None


@pytest.mark.parametrize('cmd', ['git merge team/x', 'git push --force origin main', 'git commit -am x'])
def test_sc02_non_hive_repository_is_exempt(tmp_path, cmd):
    '''SC-02: a repository lacking Hive loop documents is never guarded.'''
    assert verdict(cmd, make_repo(tmp_path / 'external', loop_docs=False)) is None


def test_sc02_non_git_directory_is_exempt(tmp_path):
    '''SC-02: a loop-document folder that is no git repository is never guarded.'''
    for name in LOOP_DOCS:
        write(tmp_path / 'plain' / name, '# doc\n')
    assert verdict('git merge team/x', tmp_path / 'plain') is None


def test_sc02_hive_scripts_os_repository_is_guarded_after_w1a2(tmp_path, monkeypatch):
    '''SC-02 / V6.1 W1a-2: the live Hive scripts repository is pinned on main and guarded against ref moves.'''
    repo = make_repo(tmp_path / 'scripts_os')
    monkeypatch.setattr(hpm, 'HIVE_SCRIPTS_DIR', str(repo))
    assert_denied('git merge team/x', repo)
    assert_denied('git commit -am os', repo)
    assert_denied('git checkout -b team/x', repo)
    assert verdict('git status', repo) is None


@pytest.mark.parametrize('home_dir', ['.gemini', '.claude'])
def test_sc02_home_os_repository_is_exempt(tmp_path, monkeypatch, home_dir):
    '''SC-02: repositories under ~/.gemini and ~/.claude are OS repositories, never guarded.'''
    home = tmp_path / 'home'
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setenv('HOME', str(home))
    repo = make_repo(home / home_dir / 'tooling')
    assert verdict('git merge team/x', repo) is None


def test_sc02_monorepo_root_repository_is_exempt(tmp_path):
    '''SC-02: a monorepo root (.env.global marker) is not a product subproject.'''
    repo = make_repo(tmp_path / 'root', extra={'.env.global': 'MODE=test\n'})
    assert verdict('git merge team/x', repo) is None


def test_sc04_staged_diff_failure_fails_closed(governance_staged):
    '''SC-04: a git diff --cached that exits non-zero (corrupt index) denies the commit.'''
    (governance_staged / '.git' / 'index').write_bytes(b'not an index')
    assert_denied('git commit -m gov', governance_staged, 'git diff --cached')


def test_sc04_staged_diff_timeout_fails_closed(ro_governance_staged, monkeypatch):
    '''SC-04: a git diff --cached that times out denies the commit.'''
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired('git', hgg.GIT_TIMEOUT)
    fake = types.SimpleNamespace(run=timeout, SubprocessError=subprocess.SubprocessError)
    monkeypatch.setattr(hgg, 'subprocess', fake)
    assert_denied('git commit -m gov', ro_governance_staged, 'TimeoutExpired')


@pytest.mark.parametrize('cmd', ['git merge team/x', 'git commit -m gov', 'git push origin HEAD:main',
                                 'git pull --ff-only . team/x', 'git reset --hard team/x'])
def test_sc04_unresolved_branch_fails_closed(ro_main_repo, monkeypatch, cmd):
    '''SC-04: when the branch cannot be resolved, ref-moving commands fail closed with a diagnostic.'''
    monkeypatch.setattr(hgg, 'git_branch_for_path', lambda _path: None)
    assert_denied(cmd, ro_main_repo, 'branch UNRESOLVED')


def test_sc04_detached_head_fails_closed(main_repo):
    '''SC-04: a detached HEAD is treated as main for history-moving commands.'''
    git(main_repo, 'checkout', '-q', '--detach')
    assert_denied('git merge team/x', main_repo, 'branch HEAD')


def test_sc04_guard_error_fails_closed_without_crashing_enforcer(ro_main_repo, monkeypatch):
    '''SC-04: an internal guard error returns a deny decision through hive_enforcer instead of crashing it.'''
    def broken(*_args):
        raise RuntimeError('parser exploded')
    monkeypatch.setattr(hgg, 'ref_violation', broken)
    decision = hive_enforcer.check_run_command({'CommandLine': 'git merge team/x', 'Cwd': str(ro_main_repo)}, '')
    assert decision['decision'] == 'deny' and 'guard error (RuntimeError' in decision['reason']


@pytest.mark.parametrize('cmd', ['git commit -m x', 'git -C repo commit -m x', 'git.exe commit', 'cd x && git commit',
                                 'git --no-pager -c a=b commit', 'echo hi; git commit -m x', 'GIT_DIR=x git commit'])
def test_sc01_commit_subcommand_detected(cmd):
    '''SC-01: a tokenized git commit statement is a commit.'''
    assert hgg.has_git_commit_subcommand(cmd) is True


@pytest.mark.parametrize('cmd', ['git log --grep commit', 'git log --grep=commit', "git log -m 'commit'",
                                 'echo git commit', 'git show HEAD # git commit', 'git status && echo "git commit"'])
def test_sc02_commit_word_in_arguments_is_not_a_commit(cmd):
    '''SC-02: commit as an argument, quoted text or comment never counts as the commit subcommand.'''
    assert hgg.has_git_commit_subcommand(cmd) is False


def test_sc02_enforcer_log_grep_commit_skips_commit_gates(ro_main_repo):
    '''SC-02: hive_enforcer no longer runs the commit gates for git log --grep commit (the substring regex did).'''
    assert hive_enforcer.check_run_command({'CommandLine': 'git log --grep commit', 'Cwd': str(ro_main_repo)}, '') is None


def test_sc03_enforcer_denies_merge_on_main(ro_main_repo):
    '''SC-03: hive_enforcer.check_run_command returns the guard denial for a merge into main.'''
    decision = hive_enforcer.check_run_command({'CommandLine': 'git merge team/x', 'Cwd': str(ro_main_repo)}, '')
    assert decision['decision'] == 'deny' and decision['reason'].startswith(hgg.GUARD_HEAD)
