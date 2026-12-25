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
size=
if [[ $action =~ ^site:([1-9][0-9]{0,4}):(release|rollback)$ ]]; then
  size=${BASH_REMATCH[1]}
  action=${BASH_REMATCH[2]}
fi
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
stage=$(mktemp -d releases/.pending.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
if [[ -n $size ]]; then
  python3 -c '
import sys

allowed = [
    "SITE_LLM_BASE_URL",
    "SITE_LLM_API_KEY",
    "SITE_LLM_MODEL",
    "SITE_LLM_PROTOCOL",
    "SITE_EMBEDDING_API_KEY",
    "SITE_RERANK_BASE_URL",
    "SITE_RERANK_API_KEY",
    "SITE_RERANK_MODEL",
    "SITE_RERANK_PROTOCOL",
    "SITE_DASHSCOPE_BASE_URL",
    "SITE_DASHSCOPE_API_KEY",
    "SITE_DASHSCOPE_INTENT_MODEL",
]
size = int(sys.argv[1])
raw = sys.stdin.buffer.read(size + 1)
if len(raw) != size or b"\0" in raw:
    sys.exit("Invalid ENV_FILE payload")
try:
    lines = raw.decode().replace("\r\n", "\n").split("\n")
except UnicodeDecodeError:
    sys.exit("Invalid ENV_FILE encoding")
values = {}
for line in lines:
    if not line:
        continue
    key, sep, value = line.partition("=")
    if not sep or key not in allowed or key in values or "\r" in value:
        sys.exit("Invalid ENV_FILE entry")
    values[key] = value
if not values:
    sys.exit("No ENV_FILE entries")
for key in allowed:
    print(key, "=", values.get(key, ""), sep="")
' "$size" > "$stage/site"
fi
image=$repo@$digest
old=$(readlink current || true)
if [[ $action == release ]] || ! docker image inspect "$image" >/dev/null 2>&1; then
  docker pull "$image"
fi

if [[ ! -d $target ]]; then
  mkdir "$stage/version"
  cp compose.yaml "$stage/version/compose.yaml"
  printf '%s\n' "$digest" > "$stage/version/digest"
  candidate=$stage/version
else
  candidate=$target
fi
compose() (
  local profile=$1 site=$2 entry
  shift 2
  if [[ -f $site ]]; then
    while IFS= read -r entry; do export "$entry"; done < "$site"
  fi
  APP_IMAGE="$repo@$(cat "$profile/digest")" docker compose --project-directory "$PWD" \
    --env-file .env -p digital-assistant -f "$profile/compose.yaml" "$@"
)
start() {
  compose "$1" "$2" up -d --pull never --remove-orphans --wait --wait-timeout 120 &&
    curl -fsS --max-time 10 -H 'Host: kuakua.liuliurq.com' http://127.0.0.1:8080/readyz &&
    curl -fsS --max-time 15 https://kuakua.liuliurq.com/readyz
}
if [[ -n $size ]]; then
  compose "$candidate" "$stage/site" config --format json | python3 -c '
import json
import sys

services = json.load(sys.stdin)["services"]
with open(sys.argv[1]) as source:
    for line in source:
        key, value = line.rstrip("\n").split("=", 1)
        for name in ("web", "worker"):
            # Compose config escapes dollar signs for re-interpolation.
            if services[name]["environment"].get(key) not in (value, value.replace("$", "$$")):
                sys.exit("Compose template incompatible with ENV_FILE")
' "$stage/site"
else
  compose "$candidate" "$stage/site" config -q
fi
if [[ -f active.site ]]; then cp active.site "$stage/old"; fi
recover() {
  trap - ERR HUP INT TERM
  echo 'Deployment failed' >&2
  compose "$candidate" "$stage/site" stop || true
  if [[ -f $stage/old ]]; then mv -f "$stage/old" active.site; else rm -f active.site; fi
  if [[ -n $old ]]; then
    start "$old" active.site || { echo 'Recovery failed' >&2; exit 2; }
    echo "Recovered $old" >&2
  fi
  exit 1
}
trap recover ERR HUP INT TERM
if [[ -n $old ]]; then compose "$old" active.site stop || recover; fi
bin/backup.sh
start "$candidate" "$stage/site" || recover
if [[ $candidate != "$target" ]]; then
  mv "$candidate" "$target"
  candidate=$target
fi
if [[ -n $size ]]; then mv "$stage/site" active.site; else rm -f active.site; fi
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
