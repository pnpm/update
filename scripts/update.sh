#!/usr/bin/env bash
# The "Update dependencies" step. For every directory selected by the
# `directories` input: self-update pnpm, bump the pinned runtime, optionally
# refresh the lockfile, run the update (or a plain install), and generate a
# changeset. With update-deps=audit the pass instead only fixes the
# vulnerabilities `pnpm audit` reports. Inputs arrive as environment variables (set by action.yml).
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
validate_audit_fix "$AUDIT_FIX" || exit 1

ROOT="$(pwd -P)"

# Fix the vulnerabilities `pnpm audit` reports in the current directory, with
# the method(s) selected by the audit-fix input.
audit_fix() {
  if [ "$AUDIT_FIX" != "override" ]; then
    # Older pnpm versions only know a boolean `--fix`, which adds overrides.
    # Fail rather than let them silently apply the other method.
    # Captured rather than piped: under pipefail, `grep -q` closing the pipe
    # early could make a supported pnpm look unsupported.
    local help
    help="$(pnpm audit --help 2>/dev/null || true)"
    if ! grep -qw -- update <<< "$help"; then
      echo "::error::This pnpm version does not support \`pnpm audit --fix=update\`. Upgrade pnpm, or set audit-fix to \"override\"."
      exit 1
    fi
    # `--fix=update` exits non-zero when it could not fix every vulnerability.
    # That must not discard the fixes it did make, so it only warns here.
    local status=0
    pnpm audit --fix=update || status=$?
    if [ "$status" -ne 0 ]; then
      if [ "$AUDIT_FIX" = "both" ]; then
        echo "Not every vulnerability could be fixed by updating; adding overrides for the rest."
      else
        echo "::warning::\`pnpm audit --fix=update\` exited with code ${status}: it failed, or some vulnerabilities cannot be fixed by updating (see its output above). Setting audit-fix to \"both\" also adds overrides for those."
      fi
    fi
  fi
  if [ "$AUDIT_FIX" != "update" ]; then
    # A bare `--fix` means "override" in every pnpm version that has the flag.
    pnpm audit --fix
  fi
  # `pnpm audit --fix` has no counterpart of `pnpm update --changeset`, so a
  # fix to a production dependency is not released unless someone adds one.
  if [ "$CHANGESETS" = "true" ] && [ -f .changeset/config.json ]; then
    echo "::notice::No changeset is generated when update-deps is \"audit\": pnpm audit cannot create one. Add a changeset to the pull request if the fixes should be released."
  fi
  # Apply the added overrides to the lockfile. Not frozen (the CI default):
  # the lockfile is meant to change here.
  pnpm install --no-frozen-lockfile
}

update_directory() {
  # Workflow files belong to the repository, not to a nested project, so the
  # GitHub Actions update only rides along with the repository root.
  local include_github_actions=false
  if [ "$(pwd -P)" = "$ROOT" ]; then
    include_github_actions="$INCLUDE_GITHUB_ACTIONS"
  fi

  # A security-only pass keeps everything else as it is: pnpm and the runtime
  # are only bumped on explicit request, and the lockfile is never refreshed.
  local update_pnpm="$UPDATE_PNPM" node_spec="$NODE" refresh_lockfile="$REFRESH_LOCKFILE"
  if [ "$UPDATE_DEPS" = "audit" ]; then
    [ -n "$update_pnpm" ] || update_pnpm=false
    [ -n "$node_spec" ] || node_spec=false
    refresh_lockfile=false
  fi

  # First, so the pin bump is in place before anything else runs: every later
  # pnpm invocation delegates to the freshly pinned version, so the runtime
  # bump, the dependency update, and the lockfile are all produced by the pnpm
  # version the pull request moves the repository onto.
  if [ "$update_pnpm" != "false" ]; then
    local pnpm_spec
    if [ -n "$update_pnpm" ]; then
      pnpm_spec="$update_pnpm"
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
  if [ "$node_spec" != "false" ]; then
    if [ -n "$node_spec" ]; then
      pnpm runtime set node "$node_spec"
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

  if [ "$refresh_lockfile" = "true" ]; then
    node "$SCRIPT_DIR/refresh-lockfile.mjs"
  fi

  if [ "$UPDATE_DEPS" = "false" ] || [ "$UPDATE_DEPS" = "audit" ]; then
    if [ "$UPDATE_DEPS" = "audit" ]; then
      audit_fix
    else
      pnpm install
    fi
    if [ "$include_github_actions" = "true" ]; then
      # `--include-github-actions` is a `pnpm update` flag; the paths above
      # never reach it, so there's nothing to update here.
      echo "::notice::github-actions updates are skipped because update-deps is \"${UPDATE_DEPS}\" (they need a dependency update pass)."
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
