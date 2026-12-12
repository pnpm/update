#!/usr/bin/env bash
# Pure helpers for the pnpm/update action, kept in a sourceable library so they
# can be unit-tested (see test/lib.bats) without running the whole action.
# Nothing here has side effects or calls pnpm/git — the action wires these into
# its steps.

# Validate the `update-deps` input. Prints a GitHub error annotation and returns
# non-zero on an unknown value.
validate_update_deps() {
  case "$1" in
    latest | ranges | false) return 0 ;;
    *)
      echo "::error::Invalid value for the update-deps input: ${1}. Expected latest, ranges, or false."
      return 1
      ;;
  esac
}

# Print the arguments for `pnpm update`, one per line, given:
#   $1  update-deps           (latest|ranges — the caller handles "false")
#   $2  include-github-actions (true|false)
#   $3  exclude               (whitespace-separated name patterns)
#   $4  changeset-arg         (--changeset, --no-changeset, or empty)
# The exclude string is deliberately word-split; the caller runs with `set -f`
# so patterns like "@types/*" reach pnpm as negation selectors rather than
# globbing against the working tree.
pnpm_update_args() {
  local update_deps="$1" include_actions="$2" exclude="$3" changeset_arg="${4:-}" pattern
  printf '%s\n' --recursive
  [ "$update_deps" = latest ] && printf '%s\n' --latest
  [ "$include_actions" = true ] && printf '%s\n' --include-github-actions
  [ -n "$changeset_arg" ] && printf '%s\n' "$changeset_arg"
  # shellcheck disable=SC2086 # intentional word splitting; caller sets -f
  for pattern in $exclude; do
    printf '!%s\n' "$pattern"
  done
  return 0
}

# Print the pinned Node.js major from a package.json's `devEngines.runtime`,
# handling both the single-object and array forms. Prints nothing (and returns
# 0) when no Node.js runtime is pinned or the file is unreadable.
node_major_from_manifest() {
  local file="${1:-package.json}" pinned
  pinned="$(jq -r '
    .devEngines.runtime // empty
    | if type == "array" then .[] else . end
    | select(.name == "node") | .version // empty
  ' "$file" 2>/dev/null | head -n 1)"
  [ -n "$pinned" ] || return 0
  printf '%s' "$pinned" | grep -oE '[0-9]+' | head -n 1
}

# Resolve the `directories` input into the list of directories to update, one
# per line, in input order and without duplicates. The input holds one entry
# per line:
#   - a plain path must be an existing directory;
#   - a glob (`*`, `?`, `[...]`, and `**` where bash supports globstar) expands
#     to the matching directories that contain a package.json, skipping
#     anything inside node_modules. A glob matching nothing is an error, so a
#     typo cannot silently drop a directory from the update.
# Unlike the helpers above, this one reads the filesystem (relative to the
# current directory). The body is a subshell so the shell options it flips
# don't leak into the caller. Errors go to stderr as GitHub annotations, since
# stdout is the result.
resolve_directories() (
  set +f
  shopt -s nullglob
  shopt -s globstar 2>/dev/null || true
  seen=$'\n'
  count=0

  emit() {
    local dir="$1"
    while [ "${dir#./}" != "$dir" ]; do dir="${dir#./}"; done
    while [ "${dir%/}" != "$dir" ] && [ "$dir" != / ]; do dir="${dir%/}"; done
    [ -n "$dir" ] || dir=.
    case "$seen" in
      *$'\n'"$dir"$'\n'*) return 0 ;;
    esac
    seen="$seen$dir"$'\n'
    count=$((count + 1))
    printf '%s\n' "$dir"
  }

  while IFS= read -r entry || [ -n "$entry" ]; do
    # Trim surrounding whitespace (YAML block scalars and CRLF checkouts).
    entry="${entry#"${entry%%[![:space:]]*}"}"
    entry="${entry%"${entry##*[![:space:]]}"}"
    [ -n "$entry" ] || continue
    case "$entry" in
      *[*?[]*)
        # Unquoted on purpose: expand the glob. IFS is emptied so a pattern
        # containing spaces is not word-split.
        IFS=
        # shellcheck disable=SC2206
        matches=($entry)
        unset IFS
        matched=0
        for match in ${matches[@]+"${matches[@]}"}; do
          case "/$match/" in
            */node_modules/*) continue ;;
          esac
          if [ ! -d "$match" ] || [ ! -f "$match/package.json" ]; then
            continue
          fi
          matched=1
          emit "$match"
        done
        if [ "$matched" -eq 0 ]; then
          echo "::error::The directories pattern \"${entry}\" matches no directory with a package.json." >&2
          exit 1
        fi
        ;;
      *)
        if [ ! -d "$entry" ]; then
          echo "::error::The directories entry \"${entry}\" is not a directory." >&2
          exit 1
        fi
        emit "$entry"
        ;;
    esac
  done <<< "$1"

  if [ "$count" -eq 0 ]; then
    echo "::error::The directories input is empty." >&2
    exit 1
  fi
)
