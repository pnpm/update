#!/usr/bin/env bats
# Unit tests for scripts/lib.sh. Run with `bats test`.

setup() {
  load '../scripts/lib.sh'
  TMP="$(mktemp -d)"
}

teardown() {
  rm -rf "$TMP"
}

# --- validate_update_deps -------------------------------------------------

@test "validate_update_deps accepts latest, ranges, audit, and false" {
  for value in latest ranges audit false; do
    run validate_update_deps "$value"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
  done
}

@test "validate_update_deps rejects an unknown value with an error annotation" {
  run validate_update_deps latests
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
  [[ "$output" == *"latests"* ]]
}

@test "validate_audit_fix accepts update, override, and both" {
  for value in update override both; do
    run validate_audit_fix "$value"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
  done
}

@test "validate_audit_fix rejects an unknown value with an error annotation" {
  run validate_audit_fix overrides
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
  [[ "$output" == *"overrides"* ]]
}

# --- pnpm_update_args -----------------------------------------------------

@test "pnpm_update_args: latest adds --recursive and --latest" {
  run pnpm_update_args latest false ''
  [ "$status" -eq 0 ]
  [ "${lines[0]}" = '--recursive' ]
  [ "${lines[1]}" = '--latest' ]
  [ "${#lines[@]}" -eq 2 ]
}

@test "pnpm_update_args: ranges omits --latest" {
  run pnpm_update_args ranges false ''
  [ "${lines[0]}" = '--recursive' ]
  [ "${#lines[@]}" -eq 1 ]
}

@test "pnpm_update_args: include-github-actions adds the flag" {
  run pnpm_update_args latest true ''
  [[ "$output" == *'--include-github-actions'* ]]
}

@test "pnpm_update_args: exclude patterns become negation selectors" {
  set -f
  run pnpm_update_args latest false 'webpack @types/*'
  [ "${lines[2]}" = '!webpack' ]
  [ "${lines[3]}" = '!@types/*' ]
}

@test "pnpm_update_args: glob patterns are not expanded against the tree" {
  # A path that "@types/*" would match if globbing were active.
  mkdir -p "$TMP/@types/node" && touch "$TMP/@types/node/x"
  cd "$TMP"
  set -f
  run pnpm_update_args ranges false '@types/*'
  # ranges => no --latest, so the pattern is the only arg after --recursive,
  # and it stays literal (a glob would have produced !@types/node instead).
  [ "${lines[1]}" = '!@types/*' ]
  [ "${#lines[@]}" -eq 2 ]
}

@test "pnpm_update_args: changeset arg is appended when set" {
  run pnpm_update_args latest false '' '--changeset'
  [ "${lines[2]}" = '--changeset' ]
}

@test "pnpm_update_args: --no-changeset is passed through" {
  run pnpm_update_args ranges false '' '--no-changeset'
  [ "${lines[1]}" = '--no-changeset' ]
}

@test "pnpm_update_args: no changeset arg when empty" {
  run pnpm_update_args latest true 'webpack' ''
  [[ "$output" != *changeset* ]]
}

# --- node_major_from_manifest ---------------------------------------------

@test "node_major_from_manifest: object form" {
  printf '%s' '{"devEngines":{"runtime":{"name":"node","version":"^24.4.0"}}}' > "$TMP/package.json"
  run node_major_from_manifest "$TMP/package.json"
  [ "$output" = '24' ]
}

@test "node_major_from_manifest: array form picks the node entry" {
  printf '%s' '{"devEngines":{"runtime":[{"name":"bun","version":"1.2"},{"name":"node","version":"26.5.0"}]}}' > "$TMP/package.json"
  run node_major_from_manifest "$TMP/package.json"
  [ "$output" = '26' ]
}

@test "node_major_from_manifest: no runtime pinned prints nothing" {
  printf '%s' '{"name":"x"}' > "$TMP/package.json"
  run node_major_from_manifest "$TMP/package.json"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "node_major_from_manifest: missing file prints nothing and succeeds" {
  run node_major_from_manifest "$TMP/does-not-exist.json"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

# --- resolve_directories --------------------------------------------------

@test "resolve_directories: the default resolves to the current directory" {
  cd "$TMP"
  run resolve_directories .
  [ "$status" -eq 0 ]
  [ "$output" = . ]
}

@test "resolve_directories: keeps input order, trims, and drops duplicates" {
  cd "$TMP"
  mkdir -p a b
  run resolve_directories $'  ./b/ \r\n\n.\na\nb\n./'
  [ "$status" -eq 0 ]
  [ "${lines[0]}" = b ]
  [ "${lines[1]}" = . ]
  [ "${lines[2]}" = a ]
  [ "${#lines[@]}" -eq 3 ]
}

@test "resolve_directories: a glob keeps only directories with a package.json" {
  cd "$TMP"
  mkdir -p tools/a tools/b tools/empty tools/node_modules
  touch tools/a/package.json tools/b/package.json tools/node_modules/package.json tools/file
  run resolve_directories 'tools/*'
  [ "$status" -eq 0 ]
  [ "${lines[0]}" = tools/a ]
  [ "${lines[1]}" = tools/b ]
  [ "${#lines[@]}" -eq 2 ]
}

@test "resolve_directories: ** recurses and skips node_modules" {
  cd "$TMP"
  mkdir -p x/y/z x/node_modules/dep
  touch x/package.json x/y/z/package.json x/node_modules/dep/package.json
  run resolve_directories 'x/**'
  [ "$status" -eq 0 ]
  [ "${lines[0]}" = x ]
  [ "${lines[1]}" = x/y/z ]
  [ "${#lines[@]}" -eq 2 ]
}

@test "resolve_directories: paths with spaces survive" {
  cd "$TMP"
  mkdir -p 'my tools/a'
  touch 'my tools/a/package.json'
  run resolve_directories $'my tools\nmy tools/*'
  [ "$status" -eq 0 ]
  [ "${lines[0]}" = 'my tools' ]
  [ "${lines[1]}" = 'my tools/a' ]
}

@test "resolve_directories: works when the caller disabled globbing" {
  cd "$TMP"
  mkdir -p tools/a
  touch tools/a/package.json
  set -f
  run resolve_directories 'tools/*'
  set +f
  [ "$status" -eq 0 ]
  [ "$output" = tools/a ]
}

@test "resolve_directories: a missing plain directory is an error" {
  cd "$TMP"
  run resolve_directories missing
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"*"missing"* ]]
}

@test "resolve_directories: a glob matching nothing is an error" {
  cd "$TMP"
  mkdir -p tools/empty
  run resolve_directories 'tools/*'
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"*"tools/*"* ]]
}

@test "resolve_directories: an empty input is an error" {
  cd "$TMP"
  run resolve_directories $'\n  \n'
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"* ]]
}

@test "resolve_directories: spellings of the same directory collapse to the first" {
  cd "$TMP"
  mkdir -p tools
  ln -s tools link
  run resolve_directories $'tools\ntools/.\nlink\n./tools/../tools'
  [ "$status" -eq 0 ]
  [ "$output" = tools ]
}

@test "resolve_directories: a glob match with a newline in its name is an error" {
  cd "$TMP"
  mkdir -p tools/a $'tools/a\nb'
  touch tools/a/package.json $'tools/a\nb/package.json'
  run resolve_directories 'tools/*'
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"*"newline"* ]]
}

# --- enclosing_workspace_dir ----------------------------------------------

@test "enclosing_workspace_dir: finds the nearest ancestor workspace up to the root" {
  mkdir -p "$TMP/a/b/c"
  touch "$TMP/pnpm-workspace.yaml" "$TMP/a/pnpm-workspace.yaml"
  run enclosing_workspace_dir "$TMP/a/b/c" "$TMP"
  [ "$status" -eq 0 ]
  [ "$output" = "$TMP/a" ]
}

@test "enclosing_workspace_dir: a directory with its own workspace file is independent" {
  mkdir -p "$TMP/a"
  touch "$TMP/pnpm-workspace.yaml" "$TMP/a/pnpm-workspace.yaml"
  run enclosing_workspace_dir "$TMP/a" "$TMP"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "enclosing_workspace_dir: prints nothing for the root or without any workspace" {
  mkdir -p "$TMP/a"
  run enclosing_workspace_dir "$TMP/a" "$TMP"
  [ -z "$output" ]
  touch "$TMP/pnpm-workspace.yaml"
  run enclosing_workspace_dir "$TMP" "$TMP"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "resolve_directories: a symlink to a directory with a newline in its path is an error" {
  cd "$TMP"
  mkdir -p tools $'tools\n' $'parent\n/child'
  ln -s $'tools\n' trailing
  ln -s $'parent\n/child' nested
  run resolve_directories $'tools\ntrailing'
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"*"newline"* ]]
  run resolve_directories nested
  [ "$status" -ne 0 ]
  [[ "$output" == *"::error::"*"newline"* ]]
}

@test "resolve_directories: an exported CDPATH does not disturb the lookup" {
  cd "$TMP"
  mkdir -p tools
  export CDPATH=.
  run resolve_directories tools
  unset CDPATH
  [ "$status" -eq 0 ]
  [ "$output" = tools ]
}
