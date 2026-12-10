#!/usr/bin/env bash
# push-image.sh - push the botbrig image to its registry (make push).
#
# It re-runs itself under _with_secrets (from ~/.bash_secrets) to load
# ~/.secrets/ghcr.env, a sops-encrypted dotenv holding GHCR_TOKEN (a classic token
# with write:packages) and optionally GHCR_USER: one YubiKey touch per push. The
# token exists only in this process. It logs in to a private, temporary auth file,
# pushes with it and deletes it, so it never touches your normal podman login.
#
# Without ghcr.env (another host, another person) it falls back to a plain
# `podman push`, which uses whatever `podman login` you already did.
#
# Usage: scripts/push-image.sh IMAGE
set -euo pipefail

SECRETS_FILE="${GHCR_SECRETS_FILE:-$HOME/.secrets/ghcr.env}"

die()  { echo "push: $*" >&2; exit 1; }
note() { echo "==> $*" >&2; }

IMAGE="${1:-}"
[[ -n "$IMAGE" ]] || die "usage: $0 IMAGE"

if [[ -z "${_GHCR_LOADED:-}" && -z "${GHCR_TOKEN:-}" && -e "$SECRETS_FILE" && -r "$HOME/.bash_secrets" ]]; then
  # shellcheck source=/dev/null
  . "$HOME/.bash_secrets"
  export _GHCR_LOADED=1
  note "loading $SECRETS_FILE"
  _with_secrets "$SECRETS_FILE" -- "$0" "$@"
  exit
fi

podman image exists "$IMAGE" || die "no local image $IMAGE; run make build first"

registry="${IMAGE%%/*}"
owner="${IMAGE#*/}"; owner="${owner%%/*}"

if [[ -z "${GHCR_TOKEN:-}" ]]; then
  note "no GHCR_TOKEN ($SECRETS_FILE not found or not loaded); pushing with your existing podman login"
  podman push "$IMAGE"
else
  authfile=$(umask 077; mktemp "${XDG_RUNTIME_DIR:-/tmp}/botbrig-push-auth.XXXXXX")
  trap 'rm -f "$authfile"' EXIT
  printf '{}\n' > "$authfile"
  printf '%s' "$GHCR_TOKEN" | podman login --authfile "$authfile" "$registry" \
    -u "${GHCR_USER:-$owner}" --password-stdin >/dev/null || die "login to $registry failed"
  note "logged in to $registry as ${GHCR_USER:-$owner} (temporary auth file)"
  podman push --authfile "$authfile" "$IMAGE"
  podman logout --authfile "$authfile" "$registry" >/dev/null 2>&1 || true
  note "logged out; temporary auth file removed"
fi

digest=$(podman image inspect --format '{{index .RepoDigests 0}}' "$IMAGE" 2>/dev/null || true)
note "pushed $IMAGE${digest:+ ($digest)}"
note "a new GHCR package is private: set it Public in its GitHub package settings"
