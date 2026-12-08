#!/usr/bin/env sh
# Tests for the CLI version install-cli.sh picks for a target instance.
#
# A script fetched from one host may install a CLI for another instance
# (PRELOOP_URL, or the account of a CLI that is already configured). The CLI
# defaults to the latest published release, including release candidates.
#
# Everything is local: a stub instance on 127.0.0.1, a curl wrapper that
# answers GitHub release URLs with a fixture binary, and a temporary HOME and
# install directory. Nothing reaches preloop.ai, GitHub or the real ~/.preloop.
#
# Run: sh scripts/test_install_cli_instance_version.sh
set -eu

SCRIPT_DIR="$(CDPATH="" cd -- "$(dirname -- "$0")" && pwd)"
INSTALLER="${SCRIPT_DIR}/install-cli.sh"
if ! REAL_CURL="$(command -v curl)"; then
  echo "SKIP: curl is required to contact the stub instance" >&2
  exit 0
fi
PYTHON="$(command -v python3 || true)"
if [ -z "$PYTHON" ]; then
  echo "SKIP: python3 is required for the stub instance" >&2
  exit 0
fi

TEST_ROOT="$(mktemp -d)"
SERVER_PID=""
cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null || true
  rm -rf "$TEST_ROOT"
}
trap cleanup EXIT INT TERM

export PRELOOP_DISABLE_TELEMETRY=true

# Stub instance: GET /api/v1/version answers from $TEST_ROOT/version.json when
# that file exists, otherwise from the max_client_version in $TEST_ROOT/accepts.
# The installer must not call it. The log shows a regression that does.
cat > "$TEST_ROOT/stub.py" <<'EOF'
import http.server, json, os, sys
root = sys.argv[1]
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        with open(os.path.join(root, "requests.log"), "a") as log:
            log.write(self.path + "\n" + str(self.headers) + "\n")
        if self.path != "/api/v1/version":
            self.send_response(404); self.end_headers(); return
        preset = os.path.join(root, "version.json")
        if os.path.exists(preset):
            data = open(preset, "rb").read()
        else:
            accepts = open(os.path.join(root, "accepts")).read().strip()
            body = {"server_version": accepts or "0.9.0"}
            if accepts:
                body["min_client_version"] = body["max_client_version"] = accepts
            data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *args):
        pass
server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
open(os.path.join(root, "port"), "w").write(str(server.server_port))
server.serve_forever()
EOF
: > "$TEST_ROOT/accepts"
"$PYTHON" -I "$TEST_ROOT/stub.py" "$TEST_ROOT" &
SERVER_PID=$!
i=0
while [ ! -s "$TEST_ROOT/port" ]; do
  i=$((i + 1))
  [ "$i" -lt 100 ] || { echo "stub instance did not start" >&2; exit 1; }
  sleep 0.1
done
STUB_URL="http://127.0.0.1:$(cat "$TEST_ROOT/port")"
# A port nothing listens on: bind, read the port, close.
DEAD_URL="http://127.0.0.1:$("$PYTHON" -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"

# curl wrapper: GitHub URLs get fixtures and are logged; everything else
# (the stub instance) goes to the real curl.
mkdir -p "$TEST_ROOT/bin"
cat > "$TEST_ROOT/bin/curl" <<EOF
#!/bin/sh
url=""; out=""; prev=""
for arg in "\$@"; do
  [ "\$prev" = "-o" ] && out="\$arg"
  case "\$arg" in http://*|https://*) url="\$arg" ;; esac
  prev="\$arg"
done
case "\$url" in
  "https://api.github.com/repos/example/fixture/releases?per_page=10&page=1")
    echo "\$url" >> "$TEST_ROOT/github.log"
    printf '%s\n' '[' '  {"tag_name": "v2.2.0-beta.1"},' '  {"tag_name": "v2.1.1"}' ']'
    ;;
  "https://api.github.com/repos/example/fixture/releases?per_page=10&page=2")
    echo "\$url" >> "$TEST_ROOT/github.log"
    printf '%s\n' '[' '  {"tag_name": "v2.1.0-rc.12"},' '  {"tag_name": "v2.0.0"}' ']'
    ;;
  https://github.com/*/SHA256SUMS)
    cp "$TEST_ROOT/fixture-sha256sums" "\$out"
    ;;
  https://github.com/*)
    if [ "\$1" = "-sSI" ]; then
      case "\$url" in
        */v2.1.1/*) printf 404 ;;
        */v2.1.0-rc.12/*)
          if [ "\${FIXTURE_FINAL:-}" = 1 ]; then printf 404; else printf 302; fi
          ;;
        */v2.0.0/*) printf 302 ;;
        *) exit 7 ;;
      esac
    else
      echo "\$url" >> "$TEST_ROOT/github.log"
      cp "$TEST_ROOT/fixture-preloop" "\$out"
    fi
    ;;
  http://127.0.0.1:*)
    exec "$REAL_CURL" "\$@"
    ;;
  *)
    echo "test curl refused \$url" >&2
    exit 7
    ;;
esac
EOF
chmod +x "$TEST_ROOT/bin/curl"

# Fixture CLI: answers what the installer's post-install steps ask.
cat > "$TEST_ROOT/fixture-preloop" <<'EOF'
#!/bin/sh
case "$1 ${2:-}" in
  "accounts current") echo "API URL: ${FIXTURE_ACCOUNT_URL:-}" ;;
esac
exit 0
EOF

fixture_hash=$("$PYTHON" -I -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$TEST_ROOT/fixture-preloop")
for fixture_asset in preloop-linux-amd64 preloop-linux-arm64 preloop-darwin-amd64 preloop-darwin-arm64 preloop-windows-amd64.exe preloop-windows-arm64.exe; do
  printf '%s  %s\n' "$fixture_hash" "$fixture_asset"
done > "$TEST_ROOT/fixture-sha256sums"

pass=0
fail=0

# run_installer CASE [VAR=VALUE...] runs the installer with a fresh HOME and
# install directory; output goes to $TEST_ROOT/CASE.out.
run_installer() {
  name="$1"; shift
  case_root="$TEST_ROOT/$name"
  mkdir -p "$case_root/home" "$case_root/install"
  : > "$TEST_ROOT/github.log"
  : > "$TEST_ROOT/requests.log"
  env -i PATH="$TEST_ROOT/bin:/usr/bin:/bin" HOME="$case_root/home" \
    INSTALL_DIR="$case_root/install" PRELOOP_DISABLE_TELEMETRY=true \
    PRELOOP_CONFIRM=1 PRELOOP_REPO=example/fixture "$@" \
    sh "$INSTALLER" > "$TEST_ROOT/$name.out" 2>&1 < /dev/null || {
      echo "installer exited non-zero in $name:" >&2
      cat "$TEST_ROOT/$name.out" >&2
      return 1
    }
}

check() {
  label="$1"; shift
  if "$@"; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    echo "FAIL: $label" >&2
    [ -f "$TEST_ROOT/$name.out" ] && sed 's/^/  | /' "$TEST_ROOT/$name.out" >&2
  fi
}

downloaded() {
  grep -q "/releases/download/v$1/preloop-" "$TEST_ROOT/github.log"
}

# 1. The target instance's version does not choose the CLI. A pinned script
# default holds, and the instance is not asked.
echo "1.4.2" > "$TEST_ROOT/accepts"
run_installer instance PRELOOP_DEFAULT_VERSION=2.0.0 PRELOOP_URL="$STUB_URL"
check "server version ignored" downloaded 2.0.0
check "pinned default installed" grep -q "^Installed preloop 2.0.0 " "$TEST_ROOT/instance.out"
check "pinned default verified" grep -q "SHA256 verified" "$TEST_ROOT/instance.out"
check "instance not asked" sh -c "! grep -q /api/v1/version '$TEST_ROOT/requests.log'"
check "no acceptance note" sh -c "! grep -q accepts '$TEST_ROOT/instance.out'"
check "no missing-version warning" sh -c "! grep -q 'did not report' '$TEST_ROOT/instance.out'"

# 2. An explicit PRELOOP_VERSION wins and the instance is not asked.
run_installer explicit PRELOOP_DEFAULT_VERSION=2.0.0 PRELOOP_URL="$STUB_URL" PRELOOP_VERSION=v1.0.2
check "explicit version downloaded" downloaded 1.0.2
check "explicit version: no GitHub release lookup" sh -c "! grep -q api.github.com '$TEST_ROOT/github.log'"
check "explicit version: instance not asked" sh -c "! grep -q /api/v1/version '$TEST_ROOT/requests.log'"
check "explicit version: no note" sh -c "! grep -q '^Installing CLI' '$TEST_ROOT/explicit.out'"

# 3. An unreachable instance is irrelevant: the script default is installed,
# with no warning that the instance failed to report a version.
run_installer unreachable PRELOOP_DEFAULT_VERSION=2.0.0 PRELOOP_URL="$DEAD_URL"
check "unreachable: default downloaded" downloaded 2.0.0
check "unreachable: no warning" sh -c "! grep -q 'did not report' '$TEST_ROOT/unreachable.out'"

# 4. An instance that accepts 1.0.0 and newer, with no maximum, does not
# change an unpinned install. The CLI is the latest published release.
printf '%s\n' '{"server_version":"9.9.9","min_client_version":"1.0.0","max_client_version":""}' > "$TEST_ROOT/version.json"
run_installer floor PRELOOP_URL="$STUB_URL"
rm -f "$TEST_ROOT/version.json"
check "floor: latest downloaded" downloaded 2.1.0-rc.12
check "floor: instance not asked" sh -c "! grep -q /api/v1/version '$TEST_ROOT/requests.log'"
check "floor: no warning" sh -c "! grep -q 'did not report' '$TEST_ROOT/floor.out'"

# 4b. A released server that still pins min and max to itself (1.0.1) also
# does not choose the binary. The CLI error names PRELOOP_VERSION for that
# bound; the installer keeps installing the latest release.
printf '%s\n' '{"server_version":"1.0.1","min_client_version":"1.0.1","max_client_version":"1.0.1"}' > "$TEST_ROOT/version.json"
run_installer bounded PRELOOP_URL="$STUB_URL"
rm -f "$TEST_ROOT/version.json"
check "bounded server: latest downloaded" downloaded 2.1.0-rc.12
check "bounded server: instance not asked" sh -c "! grep -q /api/v1/version '$TEST_ROOT/requests.log'"

# 5. No PRELOOP_URL and no configured CLI behaves as before: the default.
echo "1.4.2" > "$TEST_ROOT/accepts"
run_installer plain PRELOOP_DEFAULT_VERSION=2.0.0
check "plain: default downloaded" downloaded 2.0.0
check "plain: no lookup" sh -c "! grep -q /api/v1/version '$TEST_ROOT/requests.log'"
check "plain: no note" sh -c "! grep -q '^Installing CLI' '$TEST_ROOT/plain.out'"

# 6. Unpinned script (from the repository) with no target: latest release.
run_installer latest
check "latest: GitHub release candidate downloaded" downloaded 2.1.0-rc.12
run_installer latest_final FIXTURE_FINAL=1
check "latest final: GitHub final release downloaded" downloaded 2.0.0

# 7. PRELOOP_URL equal to the instance that served the script: its pin holds.
sed "s#^installer_instance_url=''#installer_instance_url='$STUB_URL'#" "$INSTALLER" > "$TEST_ROOT/served.sh"
INSTALLER_SAVED="$INSTALLER"
INSTALLER="$TEST_ROOT/served.sh"
run_installer served PRELOOP_DEFAULT_VERSION=2.0.0 PRELOOP_URL="$STUB_URL/"
INSTALLER="$INSTALLER_SAVED"
check "served: own pin downloaded" downloaded 2.0.0
check "served: no lookup" sh -c "! grep -q /api/v1/version '$TEST_ROOT/requests.log'"

# 8. A CLI already configured for an instance: that instance decides.
name=configured
mkdir -p "$TEST_ROOT/$name/home/.preloop" "$TEST_ROOT/$name/install"
printf "api_url: '%s'\n" "$STUB_URL" > "$TEST_ROOT/$name/home/.preloop/config.yaml"
cp "$TEST_ROOT/fixture-preloop" "$TEST_ROOT/$name/install/preloop"
chmod +x "$TEST_ROOT/$name/install/preloop"
run_installer configured PRELOOP_DEFAULT_VERSION=2.0.0 FIXTURE_ACCOUNT_URL="$STUB_URL"
check "configured: script default downloaded" downloaded 2.0.0
check "configured: instance version not asked" sh -c "! grep -q /api/v1/version '$TEST_ROOT/requests.log'"

echo "Passed: $pass, Failed: $fail"
[ "$fail" -eq 0 ]
