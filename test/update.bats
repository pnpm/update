#!/usr/bin/env bats
# Integration tests for scripts/update.sh: drive the whole "Update dependencies"
# step against a fixture directory with `pnpm` stubbed, and assert on the
# commands it invokes (recorded in $PNPM_LOG).

SCRIPT="${BATS_TEST_DIRNAME}/../scripts/update.sh"

setup() {
  TMP="$(mktemp -d)"
  # Put the pnpm stub first on PATH.
  mkdir -p "$TMP/bin"
  cp "${BATS_TEST_DIRNAME}/stubs/pnpm" "$TMP/bin/pnpm"
  chmod +x "$TMP/bin/pnpm"
  PATH="$TMP/bin:$PATH"
  export PNPM_LOG="$TMP/pnpm.log"
  : > "$PNPM_LOG"
  cd "$TMP"

  # Defaults matching the action's inputs; individual tests override via `export`.
  export UPDATE_DEPS=latest
  export AUDIT_FIX=update
  export REFRESH_LOCKFILE=false
  export EXCLUDE=''
  export INCLUDE_GITHUB_ACTIONS=false
  export CHANGESETS=true
  export UPDATE_PNPM=false
  export UPDATE_PNPM_MINIMUM_RELEASE_AGE=''
  export NODE=''
  export DIRECTORIES=.
  export PNPM_CWD_LOG="$TMP/pnpm-cwd.log"
  PNPM_CWD_BASE="$(pwd -P)"
  export PNPM_CWD_BASE
  printf '%s' '{"name":"fixture","devEngines":{"runtime":{"name":"node","version":"^24.4.0"}}}' > package.json
}

teardown() {
  rm -rf "$TMP"
}

@test "latest update: pins the runtime major, updates recursively with changeset" {
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx 'runtime set node 24' "$PNPM_LOG"
  grep -Fqx 'update --recursive --latest --changeset' "$PNPM_LOG"
}

@test "invalid update-deps fails" {
  export UPDATE_DEPS=bogus
  run bash "$SCRIPT"
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
}

@test "update-deps=false runs a plain install, not update" {
  export UPDATE_DEPS=false
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx 'install' "$PNPM_LOG"
  ! grep -Fq -- '--recursive' "$PNPM_LOG"
}

@test "update-deps=false with github-actions warns that it is skipped" {
  export UPDATE_DEPS=false INCLUDE_GITHUB_ACTIONS=true
  run bash "$SCRIPT"
  [[ "$output" == *"::notice::"* ]]
  [[ "$output" == *"github-actions updates are skipped"* ]]
}

@test "changesets=false passes --no-changeset" {
  export CHANGESETS=false
  run bash "$SCRIPT"
  grep -Fq -- '--no-changeset' "$PNPM_LOG"
}

@test "unsupported pnpm skips the changeset flag with a notice" {
  export STUB_SUPPORTS_CHANGESET=0
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  ! grep -Fq -- '--changeset' "$PNPM_LOG"
  ! grep -Fq -- '--no-changeset' "$PNPM_LOG"
  [[ "$output" == *"has no --changeset flag"* ]]
}

@test "github-actions=true adds --include-github-actions" {
  export INCLUDE_GITHUB_ACTIONS=true
  run bash "$SCRIPT"
  grep -Fq -- '--include-github-actions' "$PNPM_LOG"
}

@test "exclude patterns become negation selectors" {
  export EXCLUDE='webpack @types/*'
  run bash "$SCRIPT"
  grep -Fqx 'update --recursive --latest --changeset !webpack !@types/*' "$PNPM_LOG"
}

@test "explicit node version is used verbatim" {
  export NODE=22
  run bash "$SCRIPT"
  grep -Fqx 'runtime set node 22' "$PNPM_LOG"
}

@test "node=false skips the runtime update" {
  export NODE=false
  run bash "$SCRIPT"
  ! grep -Fq 'runtime set node' "$PNPM_LOG"
}

@test "no pinned runtime skips the runtime update with a message" {
  printf '%s' '{"name":"fixture"}' > package.json
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  ! grep -Fq 'runtime set node' "$PNPM_LOG"
  [[ "$output" == *"No Node.js version pinned"* ]]
}

@test "refresh-lockfile removes the lockfile and node_modules" {
  export REFRESH_LOCKFILE=true
  touch pnpm-lock.yaml
  mkdir -p node_modules/.pnpm
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [ ! -e pnpm-lock.yaml ]
  [ ! -e node_modules ]
}

@test "update-pnpm default stays on the pinned major from pnpm --version" {
  export STUB_PNPM_VERSION=11.5.0
  export UPDATE_PNPM=''
  run bash "$SCRIPT"
  grep -Fqx 'self-update 11' "$PNPM_LOG"
}

@test "update-pnpm explicit dist-tag is passed through" {
  export UPDATE_PNPM=next-12
  run bash "$SCRIPT"
  grep -Fqx 'self-update next-12' "$PNPM_LOG"
}

@test "self-update runs before the dependency update" {
  export UPDATE_PNPM=next-12
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  self_update_line="$(grep -Fn 'self-update next-12' "$PNPM_LOG" | cut -d : -f 1 | head -n 1)"
  update_line="$(grep -Fn 'update --recursive' "$PNPM_LOG" | cut -d : -f 1 | head -n 1)"
  [ -n "$self_update_line" ] && [ -n "$update_line" ]
  [ "$self_update_line" -lt "$update_line" ]
}

@test "update-pnpm=false skips self-update" {
  export UPDATE_PNPM=false
  run bash "$SCRIPT"
  ! grep -Fq 'self-update' "$PNPM_LOG"
}

@test "update-pnpm-minimum-release-age applies to self-update only" {
  export UPDATE_PNPM=next-12
  export UPDATE_PNPM_MINIMUM_RELEASE_AGE=0
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx 'update --recursive --latest --changeset' "$PNPM_LOG"
  grep -Fqx 'PNPM_CONFIG_MINIMUM_RELEASE_AGE=0 self-update next-12' "$PNPM_LOG"
}

@test "update-pnpm-minimum-release-age unset leaves self-update env alone" {
  export UPDATE_PNPM=next-12
  run bash "$SCRIPT"
  grep -Fqx 'self-update next-12' "$PNPM_LOG"
  ! grep -Fq 'PNPM_CONFIG_MINIMUM_RELEASE_AGE' "$PNPM_LOG"
}

@test "loaded refresh removes installation state and preserves unrelated .pnpm files" {
  export REFRESH_LOCKFILE=true UPDATE_DEPS=false STUB_CONFIG='{"nodeLinker":{"type":"loaded"}}'
  mkdir -p .pnpm/.pnpm
  touch .pnpm/.pnpm/lock.yaml .pnpm/keep
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [ ! -e .pnpm/.pnpm/lock.yaml ]
  [ -e .pnpm/keep ]
  grep -Fqx 'install' "$PNPM_LOG"
}

@test "refresh respects explicitly configured installation directories" {
  export REFRESH_LOCKFILE=true UPDATE_DEPS=false
  export STUB_CONFIG='{"nodeLinker":{"type":"loaded"},"modulesDir":"custom modules","virtualStoreDir":"unrelated-store"}'
  mkdir -p 'custom modules/.pnpm' .pnpm/.pnpm unrelated-store
  touch 'custom modules/.pnpm/lock.yaml' .pnpm/.pnpm/lock.yaml unrelated-store/lock.yaml
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [ ! -e 'custom modules/.pnpm/lock.yaml' ]
  [ -e .pnpm/.pnpm/lock.yaml ]
  [ -e unrelated-store/lock.yaml ]
}

@test "isolated refresh removes custom virtual store current lockfile only" {
  export REFRESH_LOCKFILE=true UPDATE_DEPS=false
  export STUB_CONFIG='{"virtualStoreDir":"custom store"}'
  mkdir -p 'custom store' .pnpm
  touch 'custom store/lock.yaml' 'custom store/keep' .pnpm/keep
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [ ! -e 'custom store/lock.yaml' ]
  [ -e 'custom store/keep' ]
  [ -e .pnpm/keep ]
}

# --- directories ----------------------------------------------------------

@test "directories: runs the whole pass in every listed directory" {
  export UPDATE_PNPM=next-12
  export DIRECTORIES=$'.\n.config/tools'
  mkdir -p .config/tools
  printf '%s' '{"name":"tools"}' > .config/tools/package.json
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx '/: self-update next-12' "$PNPM_CWD_LOG"
  grep -Fqx '/: runtime set node 24' "$PNPM_CWD_LOG"
  grep -Fqx '/: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
  grep -Fqx '/.config/tools: self-update next-12' "$PNPM_CWD_LOG"
  grep -Fqx '/.config/tools: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
  # The nested project pins no runtime.
  ! grep -Fq '/.config/tools: runtime set node' "$PNPM_CWD_LOG"
}

@test "directories: globs expand to the directories holding a package.json" {
  export DIRECTORIES='tools/*'
  mkdir -p tools/a tools/b tools/not-a-project
  printf '%s' '{}' > tools/a/package.json
  printf '%s' '{}' > tools/b/package.json
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx '/tools/a: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
  grep -Fqx '/tools/b: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
  ! grep -Fq '/tools/not-a-project' "$PNPM_CWD_LOG"
  ! grep -Fq '/: update' "$PNPM_CWD_LOG"
}

@test "directories: github-actions only applies to the repository root" {
  export INCLUDE_GITHUB_ACTIONS=true
  export DIRECTORIES=$'.\ntools'
  mkdir -p tools
  printf '%s' '{}' > tools/package.json
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx '/: update --recursive --latest --include-github-actions --changeset' "$PNPM_CWD_LOG"
  grep -Fqx '/tools: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
}

@test "directories: github-actions without the root is skipped with a notice" {
  export INCLUDE_GITHUB_ACTIONS=true
  export DIRECTORIES=tools
  mkdir -p tools
  printf '%s' '{}' > tools/package.json
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  ! grep -Fq -- '--include-github-actions' "$PNPM_LOG"
  [[ "$output" == *"does not include the repository root"* ]]
}

@test "directories: refresh-lockfile applies to each directory" {
  export REFRESH_LOCKFILE=true
  export DIRECTORIES=$'.\ntools'
  mkdir -p tools/node_modules
  printf '%s' '{}' > tools/package.json
  touch pnpm-lock.yaml tools/pnpm-lock.yaml
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [ ! -e pnpm-lock.yaml ]
  [ ! -e tools/pnpm-lock.yaml ]
  [ ! -e tools/node_modules ]
}

@test "directories: a missing directory fails before anything is updated" {
  export DIRECTORIES=$'.\nmissing'
  run bash "$SCRIPT"
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
  [ ! -s "$PNPM_LOG" ]
}

@test "directories: a failing update stops the run" {
  export DIRECTORIES=$'tools\n.'
  mkdir -p tools
  printf '%s' '{}' > tools/package.json
  export STUB_FAIL_UPDATE=1
  run bash "$SCRIPT"
  [ "$status" -ne 0 ]
  ! grep -Fq '/: update --recursive' "$PNPM_CWD_LOG"
}

@test "directories: an explicitly empty input fails instead of updating the root" {
  export DIRECTORIES=''
  run bash "$SCRIPT"
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
  [ ! -s "$PNPM_LOG" ]
}

@test "directories: an unset input defaults to the root" {
  unset DIRECTORIES
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx '/: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
}

@test "directories: aliases of one directory are updated once" {
  export DIRECTORIES=$'tools\ntools/.\nlink'
  mkdir -p tools
  printf '%s' '{}' > tools/package.json
  ln -s tools link
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [ "$(grep -c 'update --recursive' "$PNPM_CWD_LOG")" -eq 1 ]
}

@test "directories: a directory inside an enclosing workspace fails before anything is updated" {
  export DIRECTORIES=$'.\npackages/a'
  mkdir -p packages/a
  printf '%s' '{}' > packages/a/package.json
  touch pnpm-workspace.yaml
  run bash "$SCRIPT"
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"*"packages/a"*"belongs to the pnpm workspace"* ]]
  [ ! -s "$PNPM_LOG" ]
}

@test "directories: a nested project with its own pnpm-workspace.yaml is independent" {
  export DIRECTORIES=$'.\ntools'
  mkdir -p tools
  printf '%s' '{}' > tools/package.json
  touch pnpm-workspace.yaml tools/pnpm-workspace.yaml
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx '/tools: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
}

@test "directories: an exported CDPATH does not disturb the directory lookup" {
  export CDPATH=.
  export DIRECTORIES=$'.\ntools'
  mkdir -p tools
  printf '%s' '{}' > tools/package.json
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx '/tools: update --recursive --latest --changeset' "$PNPM_CWD_LOG"
}

# --- update-deps=audit ----------------------------------------------------

@test "audit: fixes by updating and leaves pnpm, the runtime, and the lockfile alone" {
  export UPDATE_DEPS=audit UPDATE_PNPM='' NODE='' REFRESH_LOCKFILE=true
  touch pnpm-lock.yaml
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx 'audit --fix=update' "$PNPM_LOG"
  grep -Fqx 'install --no-frozen-lockfile' "$PNPM_LOG"
  ! grep -Fqx 'audit --fix' "$PNPM_LOG"
  ! grep -Fq 'self-update' "$PNPM_LOG"
  ! grep -Fq 'runtime set' "$PNPM_LOG"
  ! grep -Fq -- '--recursive' "$PNPM_LOG"
  [ -e pnpm-lock.yaml ]
}

@test "audit: explicit update-pnpm and node are still honored" {
  export UPDATE_DEPS=audit UPDATE_PNPM=12 NODE=24
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx 'self-update 12' "$PNPM_LOG"
  grep -Fqx 'runtime set node 24' "$PNPM_LOG"
}

@test "audit: audit-fix=override only adds overrides, then installs" {
  export UPDATE_DEPS=audit AUDIT_FIX=override STUB_SUPPORTS_AUDIT_FIX_UPDATE=0
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  ! grep -Fq -- '--fix=update' "$PNPM_LOG"
  [ "$(grep -Fx -A1 'audit --fix' "$PNPM_LOG" | tail -n 1)" = 'install --no-frozen-lockfile' ]
}

@test "audit: audit-fix=both updates first, then adds overrides" {
  export UPDATE_DEPS=audit AUDIT_FIX=both STUB_AUDIT_FIX_UPDATE_EXIT=1
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [[ "$output" != *"::warning::"* ]]
  update_line="$(grep -Fnx 'audit --fix=update' "$PNPM_LOG" | cut -d: -f1)"
  override_line="$(grep -Fnx 'audit --fix' "$PNPM_LOG" | cut -d: -f1)"
  install_line="$(grep -Fnx 'install --no-frozen-lockfile' "$PNPM_LOG" | cut -d: -f1)"
  [ "$update_line" -lt "$override_line" ]
  [ "$override_line" -lt "$install_line" ]
}

@test "audit: vulnerabilities left after updating warn instead of failing" {
  export UPDATE_DEPS=audit STUB_AUDIT_FIX_UPDATE_EXIT=1
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [[ "$output" == *"::warning::"* ]]
  grep -Fqx 'install --no-frozen-lockfile' "$PNPM_LOG"
}

@test "audit: a pnpm without --fix=update fails instead of adding overrides" {
  export UPDATE_DEPS=audit STUB_SUPPORTS_AUDIT_FIX_UPDATE=0
  run bash "$SCRIPT"
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
  ! grep -Fq -- 'audit --fix' "$PNPM_LOG"
}

@test "audit: an invalid audit-fix fails" {
  export UPDATE_DEPS=audit AUDIT_FIX=bogus
  run bash "$SCRIPT"
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
  [ ! -s "$PNPM_LOG" ]
}

@test "audit: github-actions warns that it is skipped" {
  export UPDATE_DEPS=audit INCLUDE_GITHUB_ACTIONS=true
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [[ "$output" == *"github-actions updates are skipped"* ]]
}

@test "audit: runs in every listed directory" {
  mkdir tools
  echo '{"name":"tools"}' > tools/package.json
  export UPDATE_DEPS=audit DIRECTORIES=$'.\ntools'
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  grep -Fqx '/: audit --fix=update' "$PNPM_CWD_LOG"
  grep -Fqx '/tools: audit --fix=update' "$PNPM_CWD_LOG"
}

@test "audit: a changesets repository gets a notice that no changeset is generated" {
  export UPDATE_DEPS=audit
  mkdir .changeset
  echo '{}' > .changeset/config.json
  run bash "$SCRIPT"
  [ "$status" -eq 0 ]
  [[ "$output" == *"No changeset is generated"* ]]
}

@test "audit: no changeset notice without changesets or with changesets=false" {
  export UPDATE_DEPS=audit
  run bash "$SCRIPT"
  [[ "$output" != *"No changeset is generated"* ]]
  mkdir .changeset
  echo '{}' > .changeset/config.json
  export CHANGESETS=false
  run bash "$SCRIPT"
  [[ "$output" != *"No changeset is generated"* ]]
}
