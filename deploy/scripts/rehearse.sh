#!/usr/bin/env bash
# Use a disposable Linux container with only deploy/ mounted at /src, no Docker socket.
set -euo pipefail
test ! -e /opt/digital-assistant
mkdir /opt/digital-assistant
cd /opt/digital-assistant
mkdir data bin backups releases registry
cp /src/scripts/{backup,deploy}.sh bin/
chmod +x bin/*.sh
cp /src/compose.yaml .
export PATH="$PWD/bin:$PATH"
cat > bin/docker <<'SH'
#!/usr/bin/env bash
case " $* " in
  *" stop "*)
    rm -f running
    if [[ -f fail-stop ]]; then rm fail-stop; exit 1; fi ;;
  *" up "*)
    echo "$APP_IMAGE" > running
    if [[ -f fail-up ]]; then rm fail-up; exit 1; fi ;;
esac
SH
cat > bin/curl <<'SH'
#!/usr/bin/env bash
if [[ $* == *https:* && -f fail-gateway ]]; then rm fail-gateway; exit 22; fi
test -s running
SH
chmod +x bin/{docker,curl}
python3 -c 'import sqlite3; db=sqlite3.connect("data/accounts.sqlite"); db.execute("CREATE TABLE sample AS SELECT 42 AS id")'
template=$(sha256sum compose.yaml | cut -d' ' -f1)
release() {
  local sha
  sha=$(printf %s "$1" | sha256sum | cut -d' ' -f1)
  bin/deploy.sh <<< "release v1.0.$1 sha256:$sha $template"
}
release 1
cp running initial
for failure in fail-stop fail-up fail-gateway; do
  touch "$failure"
  if release 2; then exit 1; fi
  test ! -e "$failure"
  test ! -e releases/v1.0.2
  test "$(readlink current)" = releases/v1.0.1
  cmp initial running
done
release 2
bin/deploy.sh <<< 'rollback v1.0.1'
cmp initial running
for i in 3 4 5 6; do release "$i"; done
test "$(find releases -mindepth 1 -type d | wc -l)" -eq 5
test "$(readlink current)" = releases/v1.0.6
if bin/deploy.sh <<< 'rollback v1.0.2'; then exit 1; fi
python3 - <<'PY'
from pathlib import Path
import sqlite3
copies=list(Path("backups").glob("*/accounts.sqlite"))
assert len(copies)==9, len(copies)
for path in copies:
    assert sqlite3.connect(path).execute("select id from sample").fetchone()==(42,)
print("Rollback, retention and SQLite backups verified")
PY
