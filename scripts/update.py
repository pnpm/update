#!/usr/bin/env python3
"""The "Update dependencies" step of the pnpm/update action.

For every directory selected by the `directories` input: self-update pnpm, bump
the pinned runtime, optionally refresh the lockfile, run the update (or a plain
install), and generate a changeset. With update-deps=audit the pass instead only
fixes the vulnerabilities `pnpm audit` reports.

Inputs arrive as environment variables (set by action.yml). Only the standard
library is used, and the code has to run on every Python 3 a GitHub-hosted
runner ships (3.10 and later), so there is nothing to install or build.

The helpers are unit-tested in test/test_helpers.py; the whole step is driven in
test/test_update.py against a stubbed `pnpm` (test/stubs/pnpm).
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys

GLOB_CHARS = re.compile(r"[*?\[]")

# The files that make a directory a project pnpm can update. pnpm manages npm,
# Cargo, and Python dependencies, so a project need not have a package.json.
PROJECT_FILES = ("package.json", "pnpm-workspace.yaml", "Cargo.toml", "pyproject.toml")


class ActionError(Exception):
    """A failure reported to the user as a GitHub error annotation."""


def say(message: str) -> None:
    # Flushed, so the line stays in order with the output of the pnpm
    # processes that write to the same log.
    print(message, flush=True)


# --- Pure helpers ------------------------------------------------------------


def validate_choice(name: str, value: str, choices: list[str]) -> None:
    """Fail on a value that is not one of the choices of an input."""
    if value not in choices:
        expected = ", ".join(choices[:-1]) + ", or " + choices[-1]
        raise ActionError(f"Invalid value for the {name} input: {value}. Expected {expected}.")


def pnpm_update_args(update_deps: str, include_github_actions: bool, exclude: str, changeset_arg: str = "") -> list[str]:
    """The arguments for `pnpm update`.

    `update_deps` is "latest" or "ranges" (the caller handles the other modes),
    `exclude` holds whitespace-separated name patterns, and `changeset_arg` is
    --changeset, --no-changeset, or empty. The patterns reach pnpm verbatim, as
    negation selectors: nothing here expands them against the working tree.
    """
    args = ["--recursive"]
    if update_deps == "latest":
        args.append("--latest")
    if include_github_actions:
        args.append("--include-github-actions")
    if changeset_arg:
        args.append(changeset_arg)
    args.extend("!" + pattern for pattern in exclude.split())
    return args


def node_major_from_manifest(file: str = "package.json") -> str | None:
    """The Node.js major pinned in a package.json's `devEngines.runtime`.

    Handles both the single-object and the array form. Returns None when no
    Node.js runtime is pinned or the file is unreadable.
    """
    try:
        with open(file, encoding="utf-8") as stream:
            runtime = json.load(stream)["devEngines"]["runtime"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    for entry in runtime if isinstance(runtime, list) else [runtime]:
        if isinstance(entry, dict) and entry.get("name") == "node" and entry.get("version"):
            match = re.search(r"[0-9]+", str(entry["version"]))
            return match.group(0) if match else None
    return None


POSIX_CLASSES = {
    "alnum": "a-zA-Z0-9",
    "alpha": "a-zA-Z",
    "blank": " \\t",
    "cntrl": "\\x00-\\x1f\\x7f",
    "digit": "0-9",
    "graph": "\\x21-\\x7e",
    "lower": "a-z",
    "print": "\\x20-\\x7e",
    "punct": "!-/:-@\\[-`{-~",
    "space": " \\t\\n\\r\\f\\v",
    "upper": "A-Z",
    "word": "a-zA-Z0-9_",
    "xdigit": "0-9A-Fa-f",
}


STAR = object()


@functools.lru_cache(maxsize=None)
def glob_segment_tokens(pattern: str) -> tuple:
    """Parse one path segment of a glob, with the rules of bash.

    `*` matches any characters and `?` any one, `[...]` is a set that `!` or
    `^` negates and that may hold ranges and POSIX classes such as
    `[:digit:]`, and a backslash makes the next character literal. An unclosed
    `[` is literal. (Python's fnmatch reads `[^a]` as "^ or a" and knows no
    POSIX classes.)

    The result holds STAR for every run of `*`, and for everything else a
    function telling whether one character matches.
    """
    tokens = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        i += 1
        if char == "*":
            if not tokens or tokens[-1] is not STAR:
                tokens.append(STAR)
        elif char == "?":
            tokens.append(lambda c: True)
        elif char == "\\" and i < len(pattern):
            tokens.append(pattern[i].__eq__)
            i += 1
        elif char == "[":
            j = i
            negate = j < len(pattern) and pattern[j] in "!^"
            if negate:
                j += 1
            items = ""
            first = True
            closed = False
            while j < len(pattern):
                if pattern[j] == "]" and not first:
                    closed = True
                    break
                first = False
                posix = re.match(r"\[:([a-z]+):\]", pattern[j:])
                if posix and posix.group(1) in POSIX_CLASSES:
                    items += POSIX_CLASSES[posix.group(1)]
                    j += len(posix.group(0))
                elif pattern[j] == "-" and items and j + 1 < len(pattern) and pattern[j + 1] != "]":
                    items += "-"
                    j += 1
                else:
                    if pattern[j] == "\\" and j + 1 < len(pattern):
                        j += 1
                    items += re.escape(pattern[j])
                    j += 1
            if closed:
                # A regular expression for a single character: no backtracking.
                tokens.append(re.compile("[" + ("^" if negate else "") + items + "]", re.DOTALL).fullmatch)
                i = j + 1
            else:
                tokens.append("[".__eq__)
        else:
            tokens.append(char.__eq__)
    return tuple(tokens)


def glob_match(pattern: str, name: str) -> bool:
    """Whether a name matches one path segment of a glob.

    On a mismatch only the most recent `*` is retried, so the time is bounded
    by the product of the two lengths however many `*` the pattern holds. (A
    regular expression with as many `.*` can take exponentially long.)
    """
    tokens = glob_segment_tokens(pattern)
    t = n = 0
    star = retry = -1
    while n < len(name):
        if t < len(tokens) and tokens[t] is STAR:
            star, retry = t, n
            t += 1
        elif t < len(tokens) and tokens[t](name[n]):
            t += 1
            n += 1
        elif star != -1:
            retry += 1
            t, n = star + 1, retry
        else:
            return False
    return all(token is STAR for token in tokens[t:])


def _join(base: str, name: str) -> str:
    return base + name if base == "" or base.endswith("/") else base + "/" + name


def _subdirectories(base: str, pattern: str | None = None) -> list[str]:
    """The names of the directories in `base`, sorted.

    With a pattern, the names matching it, where (as in a shell) a name
    starting with a dot only matches a pattern that starts with one too.
    Without a pattern, the directories a `**` descends into: hidden ones,
    node_modules, and symlinks are left out. Following symlinks would loop
    through the links pnpm creates between workspace packages.
    """
    try:
        names = sorted(os.listdir(base or "."))
    except OSError:
        return []
    result = []
    for name in names:
        path = _join(base, name)
        if pattern is None:
            if name.startswith(".") or name == "node_modules" or os.path.islink(path):
                continue
        else:
            if name.startswith(".") and not pattern.startswith("."):
                continue
            if not glob_match(pattern, name):
                continue
        if os.path.isdir(path):
            result.append(name)
    return result


def _descend(base: str):
    yield base
    for name in _subdirectories(base):
        yield from _descend(_join(base, name))


def _expand(base: str, segments: list[str]):
    if not segments:
        yield base
        return
    head, rest = segments[0], segments[1:]
    if head == "":
        # A doubled or trailing slash.
        yield from _expand(base, rest)
    elif head == "**":
        for directory in _descend(base):
            yield from _expand(directory, rest)
    elif GLOB_CHARS.search(head):
        for name in _subdirectories(base, head):
            yield from _expand(_join(base, name), rest)
    else:
        path = _join(base, head)
        if os.path.isdir(path):
            yield from _expand(path, rest)


def expand_glob(pattern: str) -> list[str]:
    """The directories matching a glob (`*`, `?`, `[...]`, and `**` for any depth)."""
    base = ""
    if pattern.startswith("/"):
        base = "/"
        pattern = pattern.lstrip("/")
    # Sorted like a shell sorts its expansion, and without the duplicates
    # that several `**` in one pattern produce.
    return sorted(set(_expand(base, pattern.split("/"))))


def resolve_directories(value: str) -> list[str]:
    """Resolve the `directories` input into the list of directories to update.

    The result keeps the input order and has no duplicates: two spellings of
    the same physical directory (through a symlink, say) count as one, since a
    second pass would delete and rebuild what the first produced. The input
    holds one entry per line:
      - a plain path must be an existing directory;
      - a glob expands to the matching directories that hold a project (one
        of PROJECT_FILES), skipping anything inside node_modules. A glob
        matching nothing is an error, so a typo cannot silently drop a
        directory from the update.
    Paths are relative to the current directory.
    """
    seen = set()
    result = []

    def emit(directory: str) -> None:
        while directory.startswith("./"):
            directory = directory[2:]
        while directory.endswith("/") and directory != "/":
            directory = directory[:-1]
        directory = directory or "."
        physical = os.path.realpath(directory)
        # The directory ends up in log commands, which are line-oriented, so
        # neither spelling may contain a newline.
        if "\n" in directory or "\n" in physical:
            raise ActionError("The directories input selects a directory whose path contains a newline.")
        if physical not in seen:
            seen.add(physical)
            result.append(directory)

    for line in value.split("\n"):
        # Trim surrounding whitespace (YAML block scalars and CRLF checkouts).
        entry = line.strip()
        if not entry:
            continue
        if GLOB_CHARS.search(entry):
            matched = False
            for match in expand_glob(entry):
                if "node_modules" in match.split("/"):
                    continue
                if not any(os.path.isfile(os.path.join(match or ".", file)) for file in PROJECT_FILES):
                    continue
                matched = True
                emit(match)
            if not matched:
                raise ActionError(f'The directories pattern "{entry}" matches no project: no directory with a {", ".join(PROJECT_FILES[:-1])}, or {PROJECT_FILES[-1]}.')
        else:
            if not os.path.isdir(entry):
                raise ActionError(f'The directories entry "{entry}" is not a directory.')
            emit(entry)

    if not result:
        raise ActionError("The directories input is empty.")
    return result


def enclosing_workspace_dir(directory: str, root: str) -> str | None:
    """The nearest ancestor of `directory` that holds a pnpm-workspace.yaml.

    Looks no higher than `root` (the repository root). Returns None when the
    directory has its own pnpm-workspace.yaml or no such ancestor exists. Both
    arguments are physical absolute paths.

    pnpm looks for the workspace in parent directories, so in a directory
    without its own pnpm-workspace.yaml a recursive update acts on the
    enclosing workspace instead of on that directory.
    """
    if os.path.isfile(os.path.join(directory, "pnpm-workspace.yaml")):
        return None
    while directory != root:
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
        if os.path.isfile(os.path.join(directory, "pnpm-workspace.yaml")):
            return directory
    return None


# --- The update ---------------------------------------------------------------


def pnpm(*args: str, env: dict[str, str] | None = None) -> None:
    """Run pnpm, failing the step when it fails."""
    subprocess.run([shutil.which("pnpm") or "pnpm", *args], check=True, env=env)


def pnpm_output(*args: str) -> str:
    """The standard output of a pnpm query, or nothing when it fails."""
    try:
        return subprocess.run(
            [shutil.which("pnpm") or "pnpm", *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return ""


def refresh_lockfile() -> None:
    """Delete the lockfile and the installation state of the current directory.

    Besides pnpm-lock.yaml and node_modules, that is the current installation
    lockfile, which lives in the virtual store or, for the loaded linker and
    explicitly configured installation directories, in the modules directory.
    Other files in those directories are preserved.
    """
    config = json.loads(subprocess.run(
        [shutil.which("pnpm") or "pnpm", "config", "list", "--json"],
        check=True,
        stdout=subprocess.PIPE,
        encoding="utf-8",
    ).stdout)

    def setting(camel: str, kebab: str):
        value = config.get(camel)
        return config.get(kebab) if value is None else value

    def resolve(value) -> str:
        if not isinstance(value, str) or not value:
            raise ActionError("The installation directory must be a nonempty path")
        if value.startswith("~/"):
            value = os.path.join(os.path.expanduser("~"), value[2:])
        return os.path.abspath(value)

    linker = setting("nodeLinker", "node-linker")
    loaded = (linker.get("type") if isinstance(linker, dict) else linker) == "loaded"
    modules_dir = setting("modulesDir", "modules-dir")
    modules = resolve((".pnpm" if loaded else "node_modules") if modules_dir is None else modules_dir)
    virtual_store = setting("virtualStoreDir", "virtual-store-dir")
    global_store = loaded or setting("enableGlobalVirtualStore", "enable-global-virtual-store") is True
    state = resolve(virtual_store) if virtual_store and not global_store else os.path.join(modules, ".pnpm")

    for file in (os.path.join(state, "lock.yaml"), "pnpm-lock.yaml"):
        try:
            os.remove(file)
        except FileNotFoundError:
            pass
    # Only a missing node_modules is fine: any other failure would leave the
    # installation half cleared, so it stops the refresh.
    if os.path.islink("node_modules") or os.path.isfile("node_modules"):
        os.remove("node_modules")
    elif os.path.lexists("node_modules"):
        shutil.rmtree("node_modules")


def audit_fix(method: str, changesets: bool) -> None:
    """Fix the vulnerabilities `pnpm audit` reports in the current directory."""
    if method != "override":
        # Older pnpm versions only know a boolean `--fix`, which adds
        # overrides. Fail rather than let them silently apply the other method.
        if not re.search(r"\bupdate\b", pnpm_output("audit", "--help")):
            raise ActionError('This pnpm version does not support `pnpm audit --fix=update`. Upgrade pnpm, or set audit-fix to "override".')
        # `--fix=update` exits non-zero when it could not fix every
        # vulnerability. That must not discard the fixes it did make, so it
        # only warns here.
        try:
            pnpm("audit", "--fix=update")
        except subprocess.CalledProcessError as error:
            if method == "both":
                say("Not every vulnerability could be fixed by updating; adding overrides for the rest.")
            else:
                say(f'::warning::`pnpm audit --fix=update` exited with code {error.returncode}: it failed, or some vulnerabilities cannot be fixed by updating (see its output above). Setting audit-fix to "both" also adds overrides for those.')
    if method != "update":
        # A bare `--fix` means "override" in every pnpm version that has the flag.
        pnpm("audit", "--fix")
    # `pnpm audit --fix` has no counterpart of `pnpm update --changeset`, so a
    # fix to a production dependency is not released unless someone adds one.
    if changesets and os.path.isfile(".changeset/config.json"):
        say('::notice::No changeset is generated when update-deps is "audit": pnpm audit cannot create one. Add a changeset to the pull request if the fixes should be released.')
    # Apply the added overrides to the lockfile. Not frozen (the CI default):
    # the lockfile is meant to change here.
    pnpm("install", "--no-frozen-lockfile")


def update_directory(inputs: dict[str, str], is_root: bool) -> None:
    """Run the whole update pass in the current directory."""
    update_deps = inputs["UPDATE_DEPS"]
    changesets = inputs["CHANGESETS"] == "true"
    # Workflow files belong to the repository, not to a nested project, so the
    # GitHub Actions update only rides along with the repository root.
    include_github_actions = is_root and inputs["INCLUDE_GITHUB_ACTIONS"] == "true"

    # A security-only pass keeps everything else as it is: pnpm and the runtime
    # are only bumped on explicit request, and the lockfile is never refreshed.
    update_pnpm = inputs["UPDATE_PNPM"]
    node = inputs["NODE"]
    refresh = inputs["REFRESH_LOCKFILE"] == "true"
    if update_deps == "audit":
        update_pnpm = update_pnpm or "false"
        node = node or "false"
        refresh = False

    # First, so the pin bump is in place before anything else runs: every later
    # pnpm invocation delegates to the freshly pinned version, so the runtime
    # bump, the dependency update, and the lockfile are all produced by the pnpm
    # version the pull request moves the repository onto.
    if update_pnpm != "false":
        # A major bump of pnpm can rewrite the whole lockfile; keep that out of
        # routine update PRs by staying on the pinned major.
        spec = update_pnpm or pnpm_output("--version").strip().split(".")[0]
        # The release-age override is scoped to this one invocation, so the
        # dependency update below keeps the repository's own release-age settings.
        release_age = inputs["UPDATE_PNPM_MINIMUM_RELEASE_AGE"]
        if release_age:
            pnpm("self-update", spec, env={**os.environ, "PNPM_CONFIG_MINIMUM_RELEASE_AGE": release_age})
        else:
            pnpm("self-update", spec)

    # Update the runtime pin before the installs below, so they run with it in
    # place and sync anything derived from it.
    if node != "false":
        # By default, stay on the pinned major and only refresh within it:
        # crossing toolchain majors usually needs coordinated changes
        # (Dockerfiles, CI matrices, @types/node) that this job cannot make.
        spec = node or node_major_from_manifest("package.json")
        if spec:
            pnpm("runtime", "set", "node", spec)
        else:
            say("No Node.js version pinned in devEngines.runtime; skipping the runtime update.")

    if refresh:
        refresh_lockfile()

    if update_deps in ("false", "audit"):
        if update_deps == "audit":
            audit_fix(inputs["AUDIT_FIX"], changesets)
        else:
            pnpm("install")
        if include_github_actions:
            # `--include-github-actions` is a `pnpm update` flag; the paths
            # above never reach it, so there's nothing to update here.
            say(f'::notice::github-actions updates are skipped because update-deps is "{update_deps}" (they need a dependency update pass).')
        return

    # Let `pnpm update` generate the changeset natively (it also covers catalog
    # consumers and peer-dep majors, which a git diff can't). `--no-changeset`
    # overrides a repo-level `update.changeset: true`.
    changeset_arg = ""
    if "--changeset" in pnpm_output("update", "--help"):
        changeset_arg = "--changeset" if changesets else "--no-changeset"
    elif changesets:
        say("::notice::Skipping changeset generation: this pnpm version has no --changeset flag. Upgrade pnpm to enable it.")
    pnpm("update", *pnpm_update_args(update_deps, include_github_actions, inputs["EXCLUDE"], changeset_arg))


INPUTS = [
    "UPDATE_DEPS",
    "AUDIT_FIX",
    "REFRESH_LOCKFILE",
    "EXCLUDE",
    "INCLUDE_GITHUB_ACTIONS",
    "CHANGESETS",
    "UPDATE_PNPM",
    "UPDATE_PNPM_MINIMUM_RELEASE_AGE",
    "NODE",
]


def main() -> None:
    missing = [name for name in INPUTS if name not in os.environ]
    if missing:
        raise ActionError(f"Missing environment variables: {', '.join(missing)}.")
    inputs = {name: os.environ[name] for name in INPUTS}
    validate_choice("update-deps", inputs["UPDATE_DEPS"], ["latest", "ranges", "audit", "false"])
    validate_choice("audit-fix", inputs["AUDIT_FIX"], ["update", "override", "both"])

    root = os.path.realpath(os.getcwd())
    # Resolved and checked up front, before anything is modified. Only an unset
    # variable falls back to the root: an explicitly empty input is an error.
    directories = resolve_directories(os.environ.get("DIRECTORIES", "."))
    root_listed = False
    for directory in directories:
        physical = os.path.realpath(directory)
        if physical == root:
            root_listed = True
        workspace = enclosing_workspace_dir(physical, root)
        if workspace is not None:
            workspace = "." if workspace == root else os.path.relpath(workspace, root)
            raise ActionError(f'The directory "{directory}" belongs to the pnpm workspace at "{workspace}", so updating it would update that workspace instead. List "{workspace}" in the directories input, or add a pnpm-workspace.yaml to "{directory}" to make it an independent project.')

    if inputs["INCLUDE_GITHUB_ACTIONS"] == "true" and not root_listed:
        say('::notice::github-actions updates are skipped because the directories input does not include the repository root (".").')

    for directory in directories:
        if len(directories) > 1:
            say(f"::group::Update {directory}")
        os.chdir(os.path.join(root, directory))
        update_directory(inputs, os.path.realpath(os.getcwd()) == root)
        os.chdir(root)
        if len(directories) > 1:
            say("::endgroup::")


if __name__ == "__main__":
    try:
        main()
    except ActionError as error:
        say(f"::error::{error}")
        sys.exit(1)
    except subprocess.CalledProcessError as error:
        # pnpm already printed what went wrong.
        sys.exit(error.returncode or 1)
    except OSError as error:
        say(f"::error::{error}")
        sys.exit(1)
