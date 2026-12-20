#!/usr/bin/env bash
# Root-owned forced command. No caller-provided paths, flags or shell commands.
set -euo pipefail
umask 077
cd /opt/digital-assistant
export DOCKER_CONFIG=$PWD/registry
exec 9>deployment.lock
flock -n 9 || exit 75
read -r action version digest template extra
[[ $version =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ && -z $extra ]] || exit 64
repo=swr.cn-north-4.myhuaweicloud.com/kuakua/digital-assistant
target=releases/$version
case "$action" in
  release)
    [[ $digest =~ ^sha256:[a-f0-9]{64}$ ]] || exit 64
    [[ $template =~ ^[a-f0-9]{64}$ ]] || exit 64
    spec=compose.yaml
    if [[ -d $target ]]; then
      spec="$target/compose.yaml"
      [[ $(cat "$target/digest") == "$digest" ]] || exit 65
    fi
    [[ $(sha256sum "$spec" | cut -d' ' -f1) == "$template" ]] || {
      echo 'Compose template mismatch. Install the reviewed template first.' >&2
      exit 65
    } ;;
  rollback)
    [[ -z $digest && -z $template && -f $target/digest ]] || exit 66
    digest=$(cat "$target/digest") ;;
  *) exit 64 ;;
esac
image=$repo@$digest
old=$(readlink current || true)
if [[ $action == release ]] || ! docker image inspect "$image" >/dev/null 2>&1; then
  docker pull "$image"
fi

stage=$(mktemp -d releases/.pending.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
if [[ ! -d $target ]]; then
  cp compose.yaml "$stage/compose.yaml"
  printf '%s\n' "$digest" > "$stage/digest"
  candidate=$stage
else
  candidate=$target
fi
compose() {
  local profile=$1
  shift
  APP_IMAGE="$repo@$(cat "$profile/digest")" docker compose --project-directory "$PWD" \
    --env-file .env -p digital-assistant -f "$profile/compose.yaml" "$@"
}
start() {
  compose "$1" up -d --pull never --remove-orphans --wait --wait-timeout 120 &&
    curl -fsS --max-time 10 -H 'Host: kuakua.liuliurq.com' http://127.0.0.1:8080/readyz &&
    curl -fsS --max-time 15 https://kuakua.liuliurq.com/readyz
}
compose "$candidate" config -q
recover() {
  trap - ERR HUP INT TERM
  echo 'Deployment failed' >&2
  compose "$candidate" stop || true
  if [[ -n $old ]]; then
    start "$old" || { echo 'Recovery failed' >&2; exit 2; }
    echo "Recovered $old" >&2
  fi
  exit 1
}
trap recover ERR HUP INT TERM
if [[ -n $old ]]; then compose "$old" stop || recover; fi
bin/backup.sh
start "$candidate" || recover
if [[ $candidate == "$stage" ]]; then mv "$stage" "$target"; fi
ln -sfn "$target" current.next
mv -Tf current.next current
trap - ERR HUP INT TERM
touch "$target"
echo "Active $version $digest"
mapfile -t versions < <(find releases -mindepth 1 -maxdepth 1 -type d -name 'v*' -printf '%T@ %p\n' | sort -rn | cut -d' ' -f2)
for path in "${versions[@]:5}"; do
  [[ $path != "$target" ]] || continue
  previous=$(cat "$path/digest")
  rm -rf -- "$path"
  if ! grep -qxF "$previous" releases/v*/digest; then
    docker image rm "$repo@$previous" >/dev/null || echo "Image retained $previous" >&2
  fi
done
