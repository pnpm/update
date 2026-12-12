# pnpm/update

Keeps everything pnpm manages in your repository up to date, and opens a
single pull request with the result:

- **Dependencies** from npm and JSR, including catalog entries and config
  dependencies. By default the lockfile is regenerated from scratch, so
  transitive dependencies of unchanged packages are refreshed too.
- **Cargo crates and PyPI packages**, in repositories where pnpm manages them
  (`cargo.enabled` / `python.enabled`), together with the Rust release a
  toolchain file pins.
- **Runtimes and package managers**: the pinned Node.js, Deno, or Bun, and the
  pinned pnpm itself. pnpm and Node.js stay within their current major
  versions by default.
- **Command-line tools** that pnpm installs from the aqua registry, from
  GitHub release assets, or builds from crates.
- **GitHub Actions** pinned in your workflow files (opt-in).

It can also make a security-only pass that fixes nothing but the
vulnerabilities `pnpm audit` reports.

The default setup needs no secrets: the built-in `GITHUB_TOKEN` is enough to
update all of the above except GitHub Actions, validate the result with your
own `verify` commands, and open a pull request.

Unlike external dependency bots, this action runs pnpm itself, so it supports
every feature of your workspace: catalogs, patched dependencies, config
dependencies, overrides, and anything pnpm learns in the future.

The action expects pnpm (and a runtime, if your project needs one for
verification) to already be set up — pair it with [`pnpm/setup`]. The action
itself runs on the Python 3 that GitHub-hosted runners ship (3.10 or later).

## Usage

```yaml
name: Update Dependencies

on:
  schedule:
    - cron: '0 0 * * 1' # Every Monday at midnight UTC
  workflow_dispatch: {}

permissions:
  contents: write
  pull-requests: write

concurrency:
  group: update-dependencies
  cancel-in-progress: false

jobs:
  update-dependencies:
    if: github.repository == 'your-org/your-repo' # Don't run on forks
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v6
      # Installs the pnpm version from `packageManager` and the runtime
      # from `devEngines.runtime`.
      - uses: pnpm/setup@v1
      - uses: pnpm/update@v0
        with:
          verify: |
            pnpm build
            pnpm test
```

[`pnpm/setup`]: https://github.com/pnpm/setup

## Updating GitHub Actions

The action can also bump the GitHub Actions pinned in `.github/workflows/*.yml`
and `action.yml` (via `pnpm update --include-github-actions`). This is **opt-in**
(`github-actions: true`) because GitHub does not let the default `GITHUB_TOKEN`
push changes to workflow files — you must pass a `token` that carries the
`workflow` scope (a PAT) or `workflows: write` (a GitHub App). Without such a
token the push fails as soon as an action needs updating.

```yaml
      - uses: pnpm/update@v0
        with:
          github-actions: true
          token: ${{ secrets.UPDATE_TOKEN }} # PAT with `repo` + `workflow`
```

GitHub Actions updates ride along with the dependency update, so they only
happen when `update-deps` is `latest` or `ranges` (not `false`).

## Updating several projects

By default the action updates the pnpm project in the repository root — for a
workspace, that covers every package in it. If the repository holds other,
independent pnpm projects (directories with their own lockfile, such as a
tools directory, examples, or a Cargo or Python project), list them in
`directories`, one per line:

```yaml
      - uses: pnpm/update@v0
        with:
          directories: |
            .
            .config/tools
            examples/*
```

Every directory gets the whole update pass — the pnpm self-update, the Node.js
bump, the lockfile refresh, and the dependency update — and all changes land
in a single pull request.

Entries may be globs (`*`, `?`, `[...]`, and `**` for any depth). A glob
expands to the matching directories that hold a project (a `package.json`,
`pnpm-workspace.yaml`, `Cargo.toml`, or `pyproject.toml`); anything inside
`node_modules` is skipped. As in a shell, `*` does not match names
starting with a dot, so spell hidden directories out (`.config/*`), and `**`
does not descend into symlinked directories. A
directory that does not exist, or a glob that matches nothing, fails the run
before anything is updated.

A listed directory must be an independent project. pnpm looks for the
workspace in parent directories, so a directory without its own
`pnpm-workspace.yaml` that sits inside a workspace is part of that workspace,
and updating it would update the workspace instead. The action fails for such
a directory: list the workspace root, or give the directory its own
`pnpm-workspace.yaml` (an empty one is enough).

That file only stops the nested project from finding the parent workspace. If
the parent workspace's `packages` patterns also match the nested directory
(for example `packages: ['**']`), the parent still treats it as one of its
packages and updates it as well, so exclude it there (`'!tools'`).

The other inputs apply to every directory, with two exceptions:
`github-actions` only takes effect for the repository root (`.`), and
`post-update` and `verify` run once, from the repository root, after all
directories are updated.

## Refreshing the lockfile only

To refresh the lockfile to the latest versions matching your `package.json`
ranges without touching any manifests (and, in this example, follow pnpm's
prereleases while propagating updated versions into other files):

```yaml
      - uses: pnpm/update@v0
        with:
          update-deps: false
          update-pnpm: next-12
          # Follow prereleases as soon as they are published: pnpm 12's
          # default 24-hour minimumReleaseAge would otherwise hold a
          # same-day release back from self-update.
          update-pnpm-minimum-release-age: 0
          post-update: pnpm update-manifests
          token: ${{ secrets.UPDATE_TOKEN }}
```

The refresh also discards the current installation lockfile for the loaded
linker and explicitly configured installation directories. Other files in
those directories are preserved.

## Fixing vulnerabilities only

Set `update-deps: audit` for a security-only pass: instead of updating
everything, the action only fixes the vulnerabilities that `pnpm audit`
reports. Such pull requests are small, so the job can run more often than the
regular update and be merged with less review:

```yaml
      - uses: pnpm/update@v0
        with:
          update-deps: audit
          verify: pnpm test
```

`audit-fix` selects how the vulnerabilities are fixed:

- `update` (the default) re-resolves the vulnerable packages to patched
  versions with `pnpm audit --fix=update`. A vulnerability that cannot be
  fixed this way (for example because a dependency pins the vulnerable
  version exactly) is left alone and reported as a warning in the job log.
  Requires a pnpm version that supports `--fix=update`.
- `override` adds overrides to `pnpm-workspace.yaml` that force patched
  versions, with `pnpm audit --fix`. Overrides stay in place until you remove
  them, also after the dependency that needed them is fixed upstream.
- `both` updates first and adds overrides only for what is left.

To keep the pull request limited to the fixes, this mode never refreshes the
lockfile (`refresh-lockfile` is ignored) and only bumps pnpm and Node.js when
`update-pnpm` / `node` are set explicitly. `exclude`, `changesets`, and
`github-actions` do not apply.

Unlike a regular update, this mode does not generate a changeset: `pnpm audit`
has no counterpart of `pnpm update --changeset`. In a repository that releases
with changesets, add one to the pull request when a fixed dependency is a
production dependency of a published package.

The `branch`, `commit-message`, `pr-title`, and `pr-body` defaults are
different in this mode (the branch is `chore/fix-vulnerabilities`), so the
same repository can run a security-only job next to a regular update job
without one overwriting the other's pull request. Give the two jobs different
`concurrency` groups as well.

## Development

The action's logic lives in `scripts/update.py`, so it can be tested outside
of a live workflow. It is plain Python 3 (3.10 or later) using only the
standard library: nothing to install or build.

- `scripts/update.py` — the whole "Update dependencies" step, plus its helpers
  (update-argument construction, input validation, `directories` resolution,
  Node.js-major extraction, the lockfile refresh).
- `test/test_helpers.py` — unit tests of the helpers.
- `test/test_update.py` — drives the whole step end-to-end against a stubbed
  `pnpm` (`test/stubs/pnpm`) that records the commands it would run.
- `test/test_refresh_lockfile.py` — runs the lockfile refresh against a real
  pnpm and a local registry. Skipped unless `PNPM_TEST_BINARY` is set; it
  requires a pnpm build that supports the loaded linker.

Run the tests with:

```sh
python3 -m unittest discover -s test
PNPM_TEST_BINARY=/path/to/pnpm python3 -m unittest discover -s test
```

CI runs the first command on every push and pull request, with the Python
preinstalled on the oldest and the newest Ubuntu runner image.

## Inputs

| Input | Default | Description |
|---|---|---|
| `token` | `github.token` | Token used to push the branch and create the PR. PRs created with the default `GITHUB_TOKEN` don't trigger other workflows; pass a GitHub App token or PAT if you want CI to run on the PR. With `github-actions` enabled, the token must also carry the `workflow` scope (PAT) or `workflows: write` (App) to push workflow-file changes. |
| `branch` | `chore/update-dependencies` | Branch the updates are pushed to (force-pushed on every run, so at most one update PR stays open). Defaults to `chore/fix-vulnerabilities` when `update-deps` is `audit`. |
| `base` | repository default branch | Branch the updates are based on and the pull request targets. |
| `directories` | `.` | Directories to update, one per line, relative to the repository root: every independent pnpm project (with its own `pnpm-lock.yaml`) in the repository. Globs (`*`, `?`, `[...]`, `**`) expand to the matching directories that contain a `package.json`, `pnpm-workspace.yaml`, `Cargo.toml`, or `pyproject.toml`. See [Updating several projects](#updating-several-projects). |
| `update-deps` | `latest` | How to update dependencies: `latest` ignores `package.json` ranges, `ranges` stays within them, `false` skips manifest updates entirely, `audit` only fixes the vulnerabilities reported by `pnpm audit` (see [Fixing vulnerabilities only](#fixing-vulnerabilities-only)). |
| `audit-fix` | `update` | How vulnerabilities are fixed when `update-deps` is `audit`: `update` re-resolves vulnerable packages to patched versions, `override` adds overrides to `pnpm-workspace.yaml`, `both` updates first and adds overrides for what is left. |
| `refresh-lockfile` | `true` | Delete `pnpm-lock.yaml` and `node_modules` before updating, so the whole graph — including transitive dependencies — is freshly resolved. Set to `false` to keep existing resolutions where possible. Ignored when `update-deps` is `audit`. |
| `exclude` | — | Whitespace-separated package name patterns whose ranges should not be updated, e.g. `typescript @types/*`. With `refresh-lockfile`, excluded packages are still re-resolved within their kept ranges. |
| `github-actions` | `false` | Set to `true` to also update the GitHub Actions pinned in `.github/workflows/*.yml` and `action.yml`. Only applies when `update-deps` is `latest` or `ranges`. Requires a `token` with the `workflow` scope (see above). |
| `post-update` | — | Shell commands run after the updates, before verification; their changes are included in the PR. |
| `changesets` | `true` | In repositories that use changesets: generate a changeset for the updated dependencies via `pnpm update --changeset` (patch for production deps, major for peer deps, and the same for packages consuming a changed `catalog:` entry). Private, ignored, and dev-only changes are skipped. Only applies in `latest`/`ranges` mode and when the installed pnpm supports `--changeset`. Set to `false` to disable. |
| `update-pnpm` | pinned major | Bump pnpm itself via `pnpm self-update`. Defaults to the latest release of the currently pinned major; set a version, range, or dist-tag (`latest`, `12`, `next-12`) to move onto it, or `false` to skip. The pnpm bump runs before everything else, so the dependency update and the lockfile are produced by the new pnpm version. |
| `update-pnpm-minimum-release-age` | — | Override pnpm's `minimumReleaseAge` (in minutes) for the `pnpm self-update` step. pnpm 12 defaults the cutoff to 24 hours and self-update deliberately ignores the repository's `minimumReleaseAgeExclude`, so a freshly published pnpm release is held back until it matures. Set `0` to always move to the newest release the `update-pnpm` spec resolves to. Only affects the pnpm self-update; the dependency update keeps the repository's own release-age settings. |
| `node` | pinned major | Bump the Node.js version pinned in `devEngines.runtime`. Defaults to the latest release of the currently pinned major (skipped when nothing is pinned); set `24`, `lts`, or `latest` to move onto it, or `false` to skip. |
| `verify` | — | Shell commands run after updating (build, tests). If they fail, no PR is created. |
| `commit-message` | `chore: update dependencies` | Message of the update commit. Defaults to `fix: update vulnerable dependencies` when `update-deps` is `audit`. |
| `pr-title` | `chore: update dependencies` | Title of the pull request. Defaults to `fix: update vulnerable dependencies` when `update-deps` is `audit`. |
| `pr-body` | Automated dependency updates… | Body of the pull request. |
