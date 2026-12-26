#!/usr/bin/env bash
set -euo pipefail
cd /opt/digital-assistant
umask 077
# deploy.sh already holds deployment.lock and has stopped all writers.
project=digital-assistant
check_stopped() {
  for service in web backend worker; do
    active=$(docker ps -q --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$service")
    if [[ -n $active ]]; then
      echo "$service is still active. Stop all writers first." >&2
      exit 67
    fi
  done
}
if [[ ${1:-} == --check-stopped ]]; then
  check_stopped
  exit 0
elif [[ ${1:-} == --deployment ]]; then
  check_stopped
else
  exec 9>deployment.lock
  flock 9
fi
stage=$(mktemp -d backups/.pending.XXXXXX)
writers=()
resume() {
  if (( ${#writers[@]} )); then
    docker start "${writers[@]}" >/dev/null
    writers=()
  fi
}
cleanup() {
  resume
  rm -rf -- "$stage"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
database=$(docker ps -q --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=postgres)
[[ -n $database ]] || exit 1
if [[ ${1:-} != --deployment ]]; then
  for service in backend worker; do
    ids=$(docker ps -q --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$service" --filter label=com.docker.compose.oneoff=False --filter status=running)
    if [[ -n $ids ]]; then
      while read -r id; do writers+=("$id"); done <<< "$ids"
    fi
  done
  if (( ${#writers[@]} )); then docker stop -t 120 "${writers[@]}" >/dev/null; fi
  check_stopped
fi
docker exec "$database" pg_dump -U da_owner -Fc assistant > "$stage/assistant.dump"
(
  cd data
  find . -type d -name files -prune -print0 |
    tar --null --exclude=previews -cf "../$stage/files.tar" -T -
)
resume
docker exec -i "$database" pg_restore --list < "$stage/assistant.dump" >/dev/null
(cd "$stage" && sha256sum assistant.dump files.tar > SHA256SUMS)
mv "$stage" "backups/$(date -u +%Y%m%dT%H%M%S%6NZ)"
find backups -mindepth 1 -maxdepth 1 -type d -name '????????T????????????Z' -mmin +10080 -exec rm -rf -- {} +
