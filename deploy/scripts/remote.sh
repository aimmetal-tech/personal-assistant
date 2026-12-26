#!/usr/bin/env bash
set -euo pipefail
umask 077
payload=${ENV_FILE:-}
unset ENV_FILE
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
printf '%s\n' "$DEPLOY_SSH_KEY" > "$dir/key"
printf '%s\n' "$DEPLOY_KNOWN_HOSTS" > "$dir/hosts"
unset DEPLOY_SSH_KEY
template=
if [[ $ACTION == release ]]; then
  template=$(sha256sum deploy/compose.yaml | cut -d' ' -f1)
fi
if [[ -n $payload ]]; then
  export LC_ALL=C
  ACTION="site:${#payload}:$ACTION"
fi
{
  printf '%s %s %s %s %s\n' "$ACTION" "$VERSION" "${BACKEND_DIGEST:-}" "${FRONTEND_DIGEST:-}" "$template"
  printf '%s' "$payload"
} |
  ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
    -o UserKnownHostsFile="$dir/hosts" -o ConnectTimeout=15 -i "$dir/key" \
    -p "$DEPLOY_PORT" "$DEPLOY_USER@$DEPLOY_HOST"
