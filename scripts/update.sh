#!/usr/bin/env bash
# The "Update dependencies" step. For every directory selected by the
# `directories` input: self-update pnpm, bump the pinned runtime, optionally
# refresh the lockfile, run the update (or a plain install), and generate a
# changeset. Inputs arrive as environment variables (set by action.yml).
# Pure decision logic lives in lib.sh; this file is the orchestration, driven in
# tests against a stubbed `pnpm` (see test/update.bats).
#
# shellcheck disable=SC2153 # the UPPER_CASE vars are inputs from the environment
set -euo pipefail
# Keep patterns like "@types/*" from glob-expanding against the repo.
set -f
# With CDPATH set, `cd` prints the directory it lands in, corrupting the paths
# captured from `cd ... && pwd` below.
unset CDPATH
# Absolute, because the update changes into each directory.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib.sh
source "$SCRIPT_DIR/lib.sh"

validate_update_deps "$UPDATE_DEPS" || exit 1

ROOT="$(pwd -P)"

update_directory() {
  # Workflow files belong to the repository, not to a nested project, so the
  # GitHub Actions update only rides along with the repository root.
  local include_github_actions=false
  if [ "$(pwd -P)" = "$ROOT" ]; then
    include_github_actions="$INCLUDE_GITHUB_ACTIONS"
  fi

  # First, so the pin bump is in place before anything else runs: every later
  # pnpm invocation delegates to the freshly pinned version, so the runtime
  # bump, the dependency update, and the lockfile are all produced by the pnpm
  # version the pull request moves the repository onto.
  if [ "$UPDATE_PNPM" != "false" ]; then
    local pnpm_spec
    if [ -n "$UPDATE_PNPM" ]; then
      pnpm_spec="$UPDATE_PNPM"
    else
      # A major bump of pnpm can rewrite the whole lockfile; keep that out of
      # routine update PRs by staying on the pinned major.
      pnpm_spec="$(pnpm --version | cut -d . -f 1)"
    fi
    # The release-age override is scoped to this one invocation, so the
    # dependency update below keeps the repository's own release-age settings.
    if [ -n "$UPDATE_PNPM_MINIMUM_RELEASE_AGE" ]; then
      PNPM_CONFIG_MINIMUM_RELEASE_AGE="$UPDATE_PNPM_MINIMUM_RELEASE_AGE" pnpm self-update "$pnpm_spec"
    else
      pnpm self-update "$pnpm_spec"
    fi
  fi

  # Update the runtime pin before the installs below, so they run with it in
  # place and sync anything derived from it.
  if [ "$NODE" != "false" ]; then
    if [ -n "$NODE" ]; then
      pnpm runtime set node "$NODE"
    else
      # Stay on the pinned major and only refresh within it: crossing toolchain
      # majors usually needs coordinated changes (Dockerfiles, CI matrices,
      # @types/node) that this job cannot make.
      local node_major
      node_major="$(node_major_from_manifest package.json)"
      if [ -n "$node_major" ]; then
        pnpm runtime set node "$node_major"
      else
        echo "No Node.js version pinned in devEngines.runtime; skipping the runtime update."
      fi
    fi
  fi

  if [ "$REFRESH_LOCKFILE" = "true" ]; then
    node "$SCRIPT_DIR/refresh-lockfile.mjs"
  fi

  if [ "$UPDATE_DEPS" = "false" ]; then
    pnpm install
    if [ "$include_github_actions" = "true" ]; then
      # `--include-github-actions` is a `pnpm update` flag; the install path above
      # never reaches it, so there's nothing to update here.
      echo "::notice::github-actions updates are skipped because update-deps is \"false\" (they need a dependency update pass)."
    fi
  else
    # Let `pnpm update` generate the changeset natively (it also covers catalog
    # consumers and peer-dep majors, which a git diff can't). `--no-changeset`
    # overrides a repo-level `update.changeset: true`.
    local changeset_arg=''
    if pnpm update --help 2>/dev/null | grep -q -- '--changeset'; then
      if [ "$CHANGESETS" = "true" ]; then
        changeset_arg=--changeset
      else
        changeset_arg=--no-changeset
      fi
    elif [ "$CHANGESETS" = "true" ]; then
      echo "::notice::Skipping changeset generation: this pnpm version has no --changeset flag. Upgrade pnpm to enable it."
    fi
    # A while-read loop rather than `mapfile` so this runs on bash 3.2 too.
    local args=() arg
    while IFS= read -r arg; do
      args+=("$arg")
    done < <(pnpm_update_args "$UPDATE_DEPS" "$include_github_actions" "$EXCLUDE" "$changeset_arg")
    pnpm update "${args[@]}"
  fi
}

# Resolved and checked up front, before anything is modified. Only an unset
# variable falls back to the root: an explicitly empty input is an error.
resolved="$(resolve_directories "${DIRECTORIES-.}")" || exit 1
dirs=()
root_listed=false
while IFS= read -r dir; do
  dirs+=("$dir")
  physical="$(cd -- "$dir" && pwd -P)"
  if [ "$physical" = "$ROOT" ]; then
    root_listed=true
  fi
  workspace="$(enclosing_workspace_dir "$physical" "$ROOT")"
  if [ -n "$workspace" ]; then
    if [ "$workspace" = "$ROOT" ]; then
      workspace=.
    else
      workspace="${workspace#"$ROOT"/}"
    fi
    echo "::error::The directory \"${dir}\" belongs to the pnpm workspace at \"${workspace}\", so updating it would update that workspace instead. List \"${workspace}\" in the directories input, or add a pnpm-workspace.yaml to \"${dir}\" to make it an independent project."
    exit 1
  fi
done <<< "$resolved"

if [ "$INCLUDE_GITHUB_ACTIONS" = "true" ] && [ "$root_listed" = "false" ]; then
  echo "::notice::github-actions updates are skipped because the directories input does not include the repository root (\".\")."
fi

for dir in "${dirs[@]}"; do
  if [ "${#dirs[@]}" -gt 1 ]; then
    echo "::group::Update ${dir}"
  fi
  # A subshell, so the directory change does not outlive the pass.
  (
    cd -- "$dir"
    update_directory
  )
  if [ "${#dirs[@]}" -gt 1 ]; then
    echo "::endgroup::"
  fi
done
