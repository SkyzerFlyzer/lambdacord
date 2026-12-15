#!/usr/bin/env python3
"""Write the remote CI archive and print the remote ci-local.sh arguments NUL-separated: `ci_archive.py <root> <archive> [arguments]`."""
import argparse
import fnmatch
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

# Remote CI never reads these root folders, and they may hold private working notes.
ROOT_ONLY_EXCLUDES = {'prompts', 'reports'}
BASE_REF = 'refs/lambdacord-ci/base'
HEAD_REF = 'refs/lambdacord-ci/head'
# A fixed branch name keeps the local one, which may name a person or a private task, off the remote host.
BRANCH = 'refs/heads/lambdacord-ci'
# A fixed archive clock and owner keep local account names and edit times off the remote host.
ARCHIVE_MTIME = 946684800
# Variables that would point git at another repository than the one named with -C.
LOCATING = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
            'GIT_COMMON_DIR', 'GIT_NAMESPACE')
SOURCE_ENV = {key: value for key, value in os.environ.items() if key not in LOCATING}
# A neutral identity and clock keep the user's name, email and timestamps out of the shipped commits.
BUILD_ENV = SOURCE_ENV | {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
                          'GIT_AUTHOR_NAME': 'lambdacord-ci', 'GIT_AUTHOR_EMAIL': 'ci@lambdacord.invalid',
                          'GIT_COMMITTER_NAME': 'lambdacord-ci', 'GIT_COMMITTER_EMAIL': 'ci@lambdacord.invalid',
                          'GIT_AUTHOR_DATE': '2000-01-01T00:00:00Z', 'GIT_COMMITTER_DATE': '2000-01-01T00:00:00Z'}
SECRET_NAMES = ('*.tfstate*', '*.tfvars.json', '*.env', '*.pem', '*.key', 'id_rsa*', 'id_ed25519*', 'credentials')
VALUED = ('--base', '--module-base', '--stage', '--module-path')
STAGES = ('plan', 'lint', 'build', 'scenarios', 'static', 'fuzz')


class ArchiveError(RuntimeError):
    pass


def ci_parser(add_help=True):
    """Return the ci-local.sh option parser, which the archive also applies so a bad argument stops before upload."""
    parser = argparse.ArgumentParser(allow_abbrev=False, add_help=add_help)
    parser.add_argument('--nightly', action='store_true')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--root-only', action='store_true')
    selection.add_argument('--module-path', action='append')
    parser.add_argument('--stage', choices=STAGES)
    parser.add_argument('--base', default='HEAD')
    parser.add_argument('--module-base', action='append', default=[])
    return parser


def check_arguments(argv):
    # Help text on stdout would be read back as remote arguments, so the archive's copy has no help option.
    parser = ci_parser(add_help=False)

    def fail(message):
        raise ArchiveError(message)
    parser.error = fail
    parser.parse_args(argv)


def allowed(path):
    for part in path.parts:
        part = part.lower()
        if part == '.terraform' or (part.startswith('.env') and part != '.env.example'):
            return False
        if any(fnmatch.fnmatchcase(part, pattern) for pattern in SECRET_NAMES):
            return False
        if fnmatch.fnmatchcase(part, '*.tfvars') and not part.endswith('.tfvars.example'):
            return False
    return True


def shipped(path, is_root):
    """Return whether remote CI receives this repository-relative path; affected.py ignores the rest too."""
    return allowed(path) and not (is_root and path.parts[0].lower() in ROOT_ONLY_EXCLUDES)


def anonymous(info):
    info.uid = info.gid = 0
    info.uname = info.gname = ''
    info.mtime = ARCHIVE_MTIME
    return info


def git(repo, *args, env=None, data=None, check=True):
    # Neutral hooks and reflog settings stop the copy from running user hooks or recording local paths.
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.logAllRefUpdates=false',
                             '-C', str(repo), *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env or SOURCE_ENV)
    if check and result.returncode:
        lines = result.stderr.decode(errors='replace').strip().splitlines()
        raise ArchiveError(f'git {args[0]} failed in {repo}: {lines[-1] if lines else "no message"}')
    return result


def resolve(repo, name):
    result = git(repo, 'rev-parse', '--verify', '--quiet', f'{name}^{{commit}}', check=False)
    return result.stdout.decode().strip() if result.returncode == 0 else ''


def module_base(repo, base):
    """Mirror affected.py: the root base if it names a commit here, else the merge base with main."""
    sha = resolve(repo, base)
    if sha:
        return sha
    for branch in ('main', 'origin/main'):
        result = git(repo, 'merge-base', 'HEAD', branch, check=False)
        if result.returncode == 0:
            return result.stdout.decode().strip()
    return ''


def placeholders(repo, paths, env):
    """Write one blob per path whose content names the path, so it differs from every real and other placeholder blob."""
    if not paths:
        return []
    with tempfile.TemporaryDirectory() as folder:
        files = []
        for index, path in enumerate(paths):
            files.append(Path(folder) / str(index))
            files[-1].write_bytes(b'lambdacord-ci placeholder ' + path + b'\n')
        listed = ''.join(f'{file}\n' for file in files).encode()
        return git(repo, 'hash-object', '-w', '--no-filters', '--stdin-paths', env=env, data=listed).stdout.decode().split()


def raw_entries(output):
    """Parse NUL-separated raw diff output into (old mode, old id, new mode, new id, status, path) tuples."""
    raw = output.split(b'\0')
    entries = []
    for header, path in zip(raw[0::2], raw[1::2]):
        if not header:
            break
        old_mode, new_mode, old_id, new_id, status = header.decode().lstrip(':').split(' ')
        entries.append((old_mode, old_id, new_mode, new_id, status[0], path))
    return entries


def update_index(repo, entries, env):
    """Stage index entries given as (mode, object id, path); mode 0 removes the path."""
    if entries:
        git(repo, 'update-index', '-z', '--index-info', env=env,
            data=b''.join(f'{mode} {sha}\t'.encode() + path + b'\0' for mode, sha, path in entries))


def stand_in(repo, wanted, env):
    """Index entries for (mode, object id, path) triples that ship a placeholder in place of each blob's content."""
    entries, pending = [], []
    for mode, sha, path in wanted:
        if mode == '000000':
            entries.append(('0', '0' * len(sha), path))
        elif mode == '160000':
            # A submodule entry names a commit that never ships, so it can stay as it is.
            entries.append((mode, sha, path))
        else:
            pending.append((mode, path))
    for (mode, path), sha in zip(pending, placeholders(repo, [path for _, path in pending], env)):
        entries.append((mode, sha, path))
    return entries


class Builder:
    """Rebuilds commits from filtered trees in a scratch repository that borrows the local objects."""

    def __init__(self, repo, scratch, is_root):
        self.repo, self.is_root, self.scratch = repo, is_root, scratch
        self.work = scratch / 'work'
        self.env = BUILD_ENV | {'GIT_INDEX_FILE': str(scratch / 'index')}
        git(scratch, 'init', '-q', '--template=', self.work.name, env=BUILD_ENV)
        objects = Path(git(repo, 'rev-parse', '--git-path', 'objects').stdout.decode().strip())
        (self.work / '.git' / 'objects' / 'info').mkdir(parents=True, exist_ok=True)
        (self.work / '.git' / 'objects' / 'info' / 'alternates').write_text(f'{(repo / objects).resolve()}\n')

    def tree(self, commit):
        git(self.work, 'read-tree', commit, env=self.env)
        listed = git(self.work, 'ls-files', '-z', env=self.env).stdout.split(b'\0')
        denied = [entry for entry in listed if entry and not shipped(Path(os.fsdecode(entry)), self.is_root)]
        if denied:
            git(self.work, 'update-index', '--force-remove', '-z', '--stdin', env=self.env,
                data=b'\0'.join(denied) + b'\0')
        return git(self.work, 'write-tree', env=self.env).stdout.decode().strip()

    def stand_in_tree(self, old, new):
        """Rebuild the filtered old tree from the new one, so only placeholders stand for content the new tree lacks."""
        output = git(self.work, 'diff-tree', '-r', '-z', '--no-renames', old, new, env=self.env).stdout
        changes = [(old_mode, old_id, path) for old_mode, old_id, _, _, _, path in raw_entries(output)]
        git(self.work, 'read-tree', new, env=self.env)
        update_index(self.work, stand_in(self.work, changes, self.env), self.env)
        return git(self.work, 'write-tree', env=self.env).stdout.decode().strip()

    def commit(self, tree, role, parent=None):
        args = ['commit-tree', '--no-gpg-sign', tree, *(['-p', parent] if parent else []), '-m', role]
        return git(self.work, *args, env=BUILD_ENV).stdout.decode().strip()


def mirror_index(repo, target, is_root):
    """Give the shipped index the local staged paths and flags so remote `git status` reports the local path set."""
    output = git(repo, 'diff-index', '--cached', '--no-renames', '-z', 'HEAD').stdout
    staged = [(mode, sha, path) for _, _, mode, sha, _, path in raw_entries(output)
              if shipped(Path(os.fsdecode(path)), is_root)]
    update_index(target, stand_in(target, staged, BUILD_ENV), BUILD_ENV)
    flags = {'skip': [], 'assume': []}
    for entry in git(repo, 'ls-files', '-v', '-z').stdout.split(b'\0'):
        if entry and shipped(Path(os.fsdecode(entry[2:])), is_root):
            if entry[:1] in (b'S', b's'):
                flags['skip'].append(entry[2:])
            if entry[:1].islower():
                flags['assume'].append(entry[2:])
    for name, option in (('skip', '--skip-worktree'), ('assume', '--assume-unchanged')):
        if flags[name]:
            git(target, 'update-index', '-z', option, '--stdin', env=BUILD_ENV, data=b'\0'.join(flags[name]) + b'\0')


def minimal_git(repo, base, scratch, is_root):
    """Ship the filtered HEAD tree, plus a merge base whose changed paths hold placeholders, so no other content leaves."""
    head = resolve(repo, 'HEAD')
    if not head:
        raise ArchiveError(f'{repo} has no HEAD commit')
    builder = Builder(repo, scratch, is_root)
    head_tree = builder.tree(head)
    if base:
        result = git(repo, 'merge-base', base, head, check=False)
        merge = result.stdout.decode().strip()
        if result.returncode or not merge:
            raise ArchiveError(f'HEAD and {base} have no merge base in {repo}; fetch more history')
        root = builder.commit(builder.stand_in_tree(builder.tree(merge), head_tree), 'merge-base')
        # The role message keeps HEAD apart from a merge base whose stand-in tree equals the HEAD tree.
        head_commit = root if head == merge else builder.commit(head_tree, 'head', root)
        refs = {HEAD_REF: head_commit, BASE_REF: root}
    else:
        refs = {HEAD_REF: builder.commit(head_tree, 'head')}
    for name, sha in refs.items():
        git(builder.work, 'update-ref', name, sha, env=BUILD_ENV)
    target = scratch / 'target'
    git(scratch, 'init', '-q', '--template=', target.name, env=BUILD_ENV)
    filemode = git(repo, 'config', '--type=bool', '--get', 'core.filemode', check=False).stdout.decode().strip()
    (target / '.git' / 'config').write_text(
        '[core]\n\trepositoryformatversion = 0\n'
        f'\tfilemode = {"false" if filemode == "false" else "true"}\n\tbare = false\n')
    git(target, 'fetch', '-q', '--no-tags', '--no-write-fetch-head', '--update-head-ok', str(builder.work),
        'refs/lambdacord-ci/*:refs/lambdacord-ci/*', env=BUILD_ENV)
    git(target, 'update-ref', BRANCH, refs[HEAD_REF], env=BUILD_ENV)
    git(target, 'symbolic-ref', 'HEAD', BRANCH, env=BUILD_ENV)
    git(target, 'update-ref', '-d', HEAD_REF, env=BUILD_ENV)
    git(target, 'read-tree', 'HEAD', env=BUILD_ENV)
    mirror_index(repo, target, is_root)
    if (target / '.git' / 'objects' / 'info' / 'alternates').exists():
        raise ArchiveError(f'shipped Git state for {repo} borrows local objects')
    return target / '.git'


def split_arguments(argv):
    """Read the ci-local.sh options remote CI depends on as argparse would, and keep the rest to pass through."""
    options = {'base': 'HEAD', 'module_bases': [], 'module_paths': [], 'root_only': False, 'stage': None}
    rest, index = [], 0
    while index < len(argv):
        argument = argv[index]
        index += 1
        name, equals, value = argument.partition('=')
        if name not in VALUED or not equals:
            if argument in VALUED:
                if index == len(argv) or argv[index].startswith('-'):
                    raise ArchiveError(f'{argument} needs a value')
                name, value = argument, argv[index]
                index += 1
            else:
                options['root_only'] |= argument == '--root-only'
                rest.append(argument)
                continue
        if name == '--base':
            options['base'] = value
        elif name == '--module-base':
            if '=' not in value:
                raise ArchiveError(f'--module-base {value} must have the form <module>=<ref>')
            options['module_bases'].append(value)
        elif name == '--module-path':
            options['module_paths'].append(value)
        else:
            options['stage'] = value
            rest += [name, value]
    if options['root_only'] and options['module_paths']:
        raise ArchiveError('--root-only and --module-path cannot be combined')
    return options, rest


def remote_module_paths(root, paths):
    """Check module paths as discover_modules does and name each from the root, so no local path ships."""
    if not paths:
        return []
    from discord_modules import ModuleError, discover_modules
    try:
        discover_modules(root, paths)
    except ModuleError as exc:
        raise ArchiveError(str(exc)) from exc
    return [true_case(root, (root / path).resolve().relative_to(root)) for path in paths]


def true_case(root, relative):
    """Spell a path as the directory listing does, since a case-insensitive local disk accepts names the remote one rejects."""
    current, parts = root, []
    for part in relative.parts:
        names = os.listdir(current)
        name = part if part in names else next((item for item in names if item.lower() == part.lower()), part)
        parts.append(name)
        current = current / name
    return '/'.join(parts)


def check_tracked(repos):
    """Refuse a tracked denied file, which remote CI and affected.py would otherwise ignore without a word."""
    for repo in repos:
        for entry in git(repo, 'ls-files', '-z', '--cached').stdout.split(b'\0'):
            if entry and not allowed(Path(os.fsdecode(entry))):
                path = repo / os.fsdecode(entry)
                raise ArchiveError(f'{path} is tracked but matches the remote CI secrets denylist; untrack or rename it')


def selected_modules(root, repos, options):
    """Mirror affected.py's module selection, which decides whose bases the remote run reads."""
    if options['root_only']:
        return set()
    if not options['module_paths']:
        return set(repos)
    from discord_modules import ModuleError, discover_modules
    try:
        chosen = {item['dir'] for item in discover_modules(root, options['module_paths'])}
    except ModuleError as exc:
        raise ArchiveError(str(exc)) from exc
    return {repo for repo in repos if repo.resolve() in chosen}


def resolve_bases(root, repos, options):
    base = options['base']
    if base == 'all':
        return {}
    bases = {root: resolve(root, base)}
    if not bases[root]:
        raise ArchiveError(f'--base {base} does not name a commit in {root}')
    overrides = dict(item.split('=', 1) for item in options['module_bases'])
    # Only the plan stage, which a lone remote build stage also runs, reads module bases.
    planned = options['stage'] in (None, 'plan', 'build')
    # Modules affected.py never compares ship no base, and an empty override falls back as it does there.
    for repo in sorted(selected_modules(root, repos, options)):
        override = overrides.get(repo.name)
        bases[repo] = resolve(repo, override) if override else module_base(repo, base)
        if bases[repo] or not planned:
            continue
        if override:
            raise ArchiveError(f'--module-base {repo.name}={override} does not name a commit in {repo}')
        raise ArchiveError(f'{repo} has no {base} commit and no main or origin/main branch to compare against; '
                           f'pass --module-base {repo.name}=<ref>')
    return bases


def main(argv):
    if len(argv) < 2:
        raise ArchiveError('usage: ci_archive.py <root> <archive> [ci-local.sh arguments]')
    root = Path(argv[0]).resolve()
    options, rest = split_arguments(argv[2:])
    check_arguments(argv[2:])
    options['module_paths'] = remote_module_paths(root, options['module_paths'])
    repos = [p for p in sorted((root / 'modules').glob('*')) if (p / '.git').exists()]
    check_tracked([root, *repos])
    bases = resolve_bases(root, repos, options)
    with tarfile.open(argv[1], 'w') as archive, tempfile.TemporaryDirectory() as scratch:
        for index, repo in enumerate([root, *repos]):
            prefix = Path(root.name) / repo.relative_to(root)
            files = git(repo, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').stdout.split(b'\0')
            for entry in files:
                if not entry:
                    continue
                path = Path(os.fsdecode(entry))
                # A dangling tracked symlink still ships, so remote status does not report it deleted.
                if shipped(path, repo == root) and os.path.lexists(repo / path):
                    archive.add(repo / path, arcname=str(prefix / path), recursive=False, filter=anonymous)
            work = Path(scratch) / str(index)
            work.mkdir()
            git_dir = minimal_git(repo, bases.get(repo, ''), work, repo == root)
            archive.add(git_dir, arcname=str(prefix / '.git'), filter=anonymous)
    # Every repository ships its own base under one ref name, which affected.py also tries inside each module.
    selection = [item for path in options['module_paths'] for item in ('--module-path', path)]
    remote = [*rest, *selection, '--base', 'all' if options['base'] == 'all' else BASE_REF]
    sys.stdout.buffer.write(b''.join(os.fsencode(item) + b'\0' for item in remote))


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (ArchiveError, OSError, tarfile.TarError) as exc:
        print(f'ci_archive: {exc}', file=sys.stderr)
        sys.exit(1)
