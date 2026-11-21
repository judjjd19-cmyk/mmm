#!/usr/bin/env bash
# Forward-only GitHub -> GitLab backup. Keeps GitLab-only refs and refuses rewrites.
set -Eeuo pipefail

: "${GITLAB_PROJECT_PATH:?GITLAB_PROJECT_PATH must be set}"
if [[ ! "$GITLAB_PROJECT_PATH" =~ ^[a-zA-Z0-9_.-]+(/[a-zA-Z0-9_.-]+)+$ ]] || [[ "$GITLAB_PROJECT_PATH" == *'..'* ]]; then
  echo 'Invalid GitLab project path' >&2
  exit 2
fi

BACKUP_URL="${GITLAB_REMOTE_URL:-https://gitlab.com/${GITLAB_PROJECT_PATH}.git}"

if [[ -z "${GITLAB_REMOTE_URL:-}" ]]; then
  : "${GITLAB_TOKEN:?GitLab backup token is missing}"
  umask 077
  auth_file="$(mktemp "${RUNNER_TEMP:-/tmp}/gitlab-askpass.XXXXXXXX")"
  trap 'rm -f "$auth_file"' EXIT
  cat > "$auth_file" <<'ASKPASS'
#!/usr/bin/env bash
case "$1" in
  *Username*) printf '%s\n' oauth2 ;;
  *Password*) printf '%s\n' "$GITLAB_TOKEN" ;;
  *) exit 1 ;;
esac
ASKPASS
  chmod 700 "$auth_file"
  export GIT_ASKPASS="$auth_file" GIT_TERMINAL_PROMPT=0
fi

# `actions/checkout` creates the 'origin' remote. Get every branch and tag.
git fetch --prune --force origin \
  '+refs/heads/*:refs/remotes/origin/*' \
  '+refs/tags/*:refs/tags/*'

refs=()
declare -A expected=()
while IFS= read -r source; do
  [[ "$source" == refs/remotes/origin/HEAD ]] && continue
  target="refs/heads/${source#refs/remotes/origin/}"
  refs+=("${source}:${target}")
  expected["$target"]="$(git rev-parse "$source")"
done < <(git for-each-ref --format='%(refname)' refs/remotes/origin)
while IFS= read -r source; do
  target="$source"
  refs+=("${source}:${target}")
  expected["$target"]="$(git rev-parse "$source")"
done < <(git for-each-ref --format='%(refname)' refs/tags)
if (( ${#refs[@]} == 0 )); then
  echo 'No branches or tags to back up' >&2
  exit 1
fi

# All refs update together. No force, no prune, no delete: backup history is protected.
git -c credential.helper= push --atomic "$BACKUP_URL" "${refs[@]}"

# Compare Git object IDs for all GitHub heads/tags. Ignore peeled annotated tags.
declare -A found=()
while read -r sha ref; do
  [[ -n "${ref:-}" && "$ref" != *'^{}' ]] || continue
  found["$ref"]="$sha"
done < <(git -c credential.helper= ls-remote "$BACKUP_URL" 'refs/heads/*' 'refs/tags/*')

mismatch=0
for ref in "${!expected[@]}"; do
  if [[ "${found[$ref]:-MISSING}" != "${expected[$ref]}" ]]; then
    printf 'MISMATCH %s: GitHub=%s GitLab=%s\n' "$ref" "${expected[$ref]}" "${found[$ref]:-MISSING}" >&2
    mismatch=1
  fi
done
if (( mismatch != 0 )); then
  echo 'BACKUP VERIFY FAILED: at least one ref is missing or differs.' >&2
  exit 1
fi
printf 'BACKUP VERIFIED: %d branch/tag refs match GitLab (%s).\n' "${#expected[@]}" "$GITLAB_PROJECT_PATH"
