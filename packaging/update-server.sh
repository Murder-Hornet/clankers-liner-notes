#!/bin/sh
# Put a downloaded version in place of the running one. Started by the server itself, see
# liner/updates.py, and not meant to be run by hand.
#   update-server.sh <folder of the server> <work folder with "new" in it> <version> <port> <result file>
# Files that are not part of the project, such as music kept in the same folder, stay where they are.
set -u
here=$1 work=$2 version=$3 port=$4 result=$5
mkdir -p "$work/old"
(cd "$work/new" && ls -A) > "$work/names"

finish() {  # true or false: whether the new version runs
  printf '{"ok": %s, "version": "%s"}\n' "$1" "$version" > "$result.part" && mv "$result.part" "$result"
}

put_in() {
  while IFS= read -r n; do
    if [ -e "$here/$n" ]; then mv "$here/$n" "$work/old/$n" || return 1; fi
    mv "$work/new/$n" "$here/$n" || return 1
  done < "$work/names"
}

put_back() {
  while IFS= read -r n; do
    if [ -e "$work/new/$n" ]; then  # was not moved yet, but the old one may have been
      [ -e "$work/old/$n" ] && mv "$work/old/$n" "$here/$n"
      continue
    fi
    [ -e "$here/$n" ] && mv "$here/$n" "$work/new/$n"
    [ -e "$work/old/$n" ] && mv "$work/old/$n" "$here/$n"
  done < "$work/names"
}

answers() {  # the server on our port says that it is the version in $1
  for _ in $(seq "${LINER_UPDATE_PATIENCE:-60}"); do
    "$here/.venv/bin/python" - "$port" "$1" <<'P' && return 0
import json, sys, urllib.request
try:
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{sys.argv[1]}/api/info", timeout=3) as r:
        sys.exit(json.load(r).get("version") != sys.argv[2])
except Exception:
    sys.exit(1)
P
    sleep 1
  done
  return 1
}

# Without a C compiler, keep what was compiled before.
command -v cc >/dev/null || cp -p "$here"/liner/_*.so "$work/new/liner/" 2>/dev/null

# The result is written first, because the new version reads it as it starts.
if put_in && finish true && "$here/packaging/install-server.sh" && answers "$version"; then
  rm -rf "$work"
  exit 0
fi
echo "Version $version did not start. Going back to the previous one."
rm -f "$result"
put_back
finish false
"$here/packaging/install-server.sh"
rm -rf "$work"
exit 1
