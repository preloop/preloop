#!/usr/bin/env sh

set -eu

PRELOOP_REPO="${PRELOOP_REPO:-preloop/preloop}"
INSTALL_DIR="${INSTALL_DIR:-}"
PRELOOP_DEFAULT_VERSION="${PRELOOP_DEFAULT_VERSION:-}"
# Latest published CLI, unless the caller or a release-asset pin set one.
# The server version does not choose the binary.
PRELOOP_VERSION="${PRELOOP_VERSION:-$PRELOOP_DEFAULT_VERSION}"
# The HTTP endpoint stamps the origin into the script before download.
installer_instance_url=''

# When PRELOOP_CONFIRM is set to a truthy value, every interactive prompt in
# this script (and downstream `preloop` commands invoked from it) is treated
# as if the user accepted the default. This makes the installer suitable for
# unattended automation (CI, Dockerfiles, configuration management, etc.).
preloop_confirm_set() {
  case "$(printf '%s' "${PRELOOP_CONFIRM:-}" | tr '[:upper:]' '[:lower:]')" in
    1|y|yes|true|on) return 0 ;;
    *) return 1 ;;
  esac
}

detect_os() {
  case "$(uname -s)" in
    Linux) echo "linux" ;;
    Darwin) echo "darwin" ;;
    MINGW*|MSYS*|CYGWIN*|Windows_NT) echo "windows" ;;
    *)
      echo "Unsupported operating system: $(uname -s)" >&2
      exit 1
      ;;
  esac
}

# detect_arch maps the host CPU to a release asset arch (amd64|arm64).
#
# On Windows, 32-bit Git Bash / MSYS reports `uname -m` as i686 even on
# 64-bit machines. Prefer PROCESSOR_ARCHITEW6432 / PROCESSOR_ARCHITECTURE
# (set by Windows) so those shells install the correct amd64/arm64 binary.
detect_arch() {
  machine="$(uname -m 2>/dev/null || true)"
  wow64="$(printf '%s' "${PROCESSOR_ARCHITEW6432:-}" | tr '[:upper:]' '[:lower:]')"
  proc="$(printf '%s' "${PROCESSOR_ARCHITECTURE:-}" | tr '[:upper:]' '[:lower:]')"

  case "$wow64" in
    amd64) echo "amd64"; return ;;
    arm64) echo "arm64"; return ;;
  esac

  case "$proc" in
    amd64|x86_64) echo "amd64"; return ;;
    arm64|aarch64) echo "arm64"; return ;;
    x86)
      echo "Unsupported architecture: 32-bit Windows (x86)." >&2
      echo "Preloop ships 64-bit Windows builds only. On 64-bit Windows, use" >&2
      echo "PowerShell: irm https://preloop.ai/install/cli.ps1 | iex" >&2
      exit 1
      ;;
  esac

  case "$machine" in
    x86_64|amd64) echo "amd64" ;;
    arm64|aarch64) echo "arm64" ;;
    i386|i686)
      # Common false report from 32-bit Git Bash on 64-bit Windows when
      # PROCESSOR_* env vars are unavailable. Prefer amd64 there; true
      # 32-bit hosts should have been caught via PROCESSOR_ARCHITECTURE=x86.
      os_name="$(uname -s 2>/dev/null || true)"
      case "$os_name" in
        MINGW*|MSYS*|CYGWIN*|Windows_NT)
          echo "amd64"
          return
          ;;
      esac
      echo "Unsupported architecture: ${machine}" >&2
      exit 1
      ;;
    *)
      echo "Unsupported architecture: ${machine:-unknown}" >&2
      exit 1
      ;;
  esac
}

resolve_version() {
  if [ -n "$PRELOOP_VERSION" ]; then
    echo "${PRELOOP_VERSION#v}"
    return
  fi

  # The public release list includes release candidates and excludes drafts.
  page=1
  while :; do
    releases="$(curl -fsSL "https://api.github.com/repos/${PRELOOP_REPO}/releases?per_page=10&page=${page}")" || return 1
    tags="$(printf '%s\n' "$releases" | sed -n 's/.*"tag_name":[[:space:]]*"\([^"]*\)".*/\1/p')"
    [ -n "$tags" ] || break

    for tag in $tags; do
      if ! printf '%s\n' "$tag" | grep -Eq '^v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?(\+[0-9A-Za-z.-]+)?$'; then
        continue
      fi
      asset_url="https://github.com/${PRELOOP_REPO}/releases/download/${tag}/${ASSET}"
      status="$(curl -sSI -o /dev/null -w '%{http_code}' "$asset_url")" || return 1
      case "$status" in
        200|302)
          echo "${tag#v}"
          return
          ;;
        404) ;;
        *)
          echo "Could not check the CLI asset for ${tag} (HTTP ${status})." >&2
          return 1
          ;;
      esac
    done
    page=$((page + 1))
  done
  echo "Could not find a published Preloop release with ${ASSET}." >&2
  return 1
}

resolve_install_dir() {
  if [ -n "$INSTALL_DIR" ]; then
    echo "$INSTALL_DIR"
    return
  fi

  # Prefer a user-local Windows path that does not require elevation.
  if [ "${OS:-}" = "windows" ] && [ -n "${LOCALAPPDATA:-}" ]; then
    echo "${LOCALAPPDATA}/Preloop/bin"
    return
  fi

  if [ -w "/usr/local/bin" ]; then
    echo "/usr/local/bin"
  else
    echo "${HOME}/.local/bin"
  fi
}

# prompt_default_yes prompts the user with a [Y/n] style question and writes
# the answer (lower-cased, with empty input treated as "y") to stdout.
# Callers invoke this inside a command substitution, which captures stdout,
# so the prompt itself MUST go to stderr: otherwise the user sees nothing
# while `read` blocks and the captured value would contain the prompt text.
# When PRELOOP_CONFIRM is set, the prompt is skipped and "y" is echoed.
prompt_default_yes() {
  prompt_text="$1"
  if preloop_confirm_set; then
    printf '%s y (PRELOOP_CONFIRM)\n' "$prompt_text" >&2
    echo "y"
    return
  fi
  if [ ! -t 0 ]; then
    echo "n"
    return
  fi
  printf '%s ' "$prompt_text" >&2
  # 2>/dev/null must come first so the shell's "cannot open /dev/tty" error
  # is silenced when there is no controlling terminal.
  if read -r answer 2>/dev/null < /dev/tty; then
    if [ -z "$answer" ]; then
      echo "y"
    else
      printf '%s\n' "$answer" | tr '[:upper:]' '[:lower:]'
    fi
  else
    # EOF or an unavailable terminal never accepts a default.
    echo "n" >&2
    echo "n"
  fi
}

OS="$(detect_os)"
ARCH="$(detect_arch)"
BIN_DIR="$(resolve_install_dir)"
EXT=""
if [ "$OS" = "windows" ]; then
  EXT=".exe"
fi

# Latest published CLI. PRELOOP_VERSION, or a release-asset pin in
# PRELOOP_DEFAULT_VERSION, still wins. The server version is not consulted.
ASSET="preloop-${OS}-${ARCH}${EXT}"
VERSION="$(resolve_version)"
TAG="v${VERSION}"

URL="https://github.com/${PRELOOP_REPO}/releases/download/${TAG}/${ASSET}"
CHECKSUMS_URL="https://github.com/${PRELOOP_REPO}/releases/download/${TAG}/SHA256SUMS"

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT INT TERM

mkdir -p "$BIN_DIR"
DOWNLOAD_PATH="${TMP_DIR}/preloop${EXT}"
if ! curl -fsSL "$URL" -o "$DOWNLOAD_PATH"; then
  echo "Could not download CLI ${VERSION} for ${OS}/${ARCH}; install a matching local build for an unpublished version." >&2
  exit 1
fi

# The download is installed only when its SHA-256 matches the release's
# SHA256SUMS. A mismatch always stops the install and deletes the file. When
# the check cannot run (SHA256SUMS unreachable, no entry for this asset, no
# hash tool) the install also stops, unless PRELOOP_INSTALL_ALLOW_UNVERIFIED=1
# is set, which installs with a warning.
unverified() {
  if [ "${PRELOOP_INSTALL_ALLOW_UNVERIFIED:-}" = "1" ]; then
    echo "Warning: $1; continuing without verification (PRELOOP_INSTALL_ALLOW_UNVERIFIED=1)." >&2
    return 0
  fi
  rm -f "$DOWNLOAD_PATH"
  echo "Error: $1, so the download cannot be verified. Installation stopped." >&2
  echo "Retry later, or set PRELOOP_INSTALL_ALLOW_UNVERIFIED=1 to install without verification." >&2
  exit 1
}

if curl -fsSL "$CHECKSUMS_URL" -o "${TMP_DIR}/SHA256SUMS"; then
  expected_hash="$(awk -v asset="$ASSET" '$2 == asset || $2 == "*" asset { print tolower($1); exit }' "${TMP_DIR}/SHA256SUMS")"
  actual_hash=""
  if command -v sha256sum >/dev/null 2>&1; then
    actual_hash="$(sha256sum "$DOWNLOAD_PATH" | awk '{print tolower($1)}')"
  elif command -v shasum >/dev/null 2>&1; then
    actual_hash="$(shasum -a 256 "$DOWNLOAD_PATH" | awk '{print tolower($1)}')"
  fi
  if [ -z "$expected_hash" ]; then
    unverified "SHA256SUMS has no checksum for ${ASSET}"
  elif [ -z "$actual_hash" ]; then
    unverified "no SHA-256 tool (sha256sum or shasum) is available"
  elif [ "$actual_hash" != "$expected_hash" ]; then
    rm -f "$DOWNLOAD_PATH"
    echo "Error: SHA256 verification failed for ${ASSET}: the download does not match the release's SHA256SUMS. The file was deleted and nothing was installed." >&2
    exit 1
  else
    echo "  SHA256 verified"
  fi
else
  unverified "could not download SHA256SUMS"
fi

chmod +x "$DOWNLOAD_PATH"
mv "$DOWNLOAD_PATH" "${BIN_DIR}/preloop${EXT}"

PRELOOP_BIN="${BIN_DIR}/preloop${EXT}"

# Seed the install identifier the CLI reports during its daily version check
# (distinguishes installed clients in adoption telemetry; a random UUID, no
# user data). The CLI generates one on first run if this seeding is skipped.
CLIENT_ID_FILE="${HOME}/.preloop/client_id"
if [ ! -f "$CLIENT_ID_FILE" ]; then
  mkdir -p "${HOME}/.preloop" && chmod 700 "${HOME}/.preloop" || true
  if command -v uuidgen >/dev/null 2>&1; then
    uuidgen | tr '[:upper:]' '[:lower:]' > "$CLIENT_ID_FILE" 2>/dev/null || true
  elif [ -r /proc/sys/kernel/random/uuid ]; then
    cat /proc/sys/kernel/random/uuid > "$CLIENT_ID_FILE" 2>/dev/null || true
  fi
  [ -f "$CLIENT_ID_FILE" ] && chmod 600 "$CLIENT_ID_FILE" || true
fi

# Print the command that puts BIN_DIR on PATH, for this terminal and for new
# ones, in the syntax and startup file of the user's login shell.
# shellcheck disable=SC2088 # The tilde is for the shell the user pastes into.
print_path_fix() {
  path_dir="$BIN_DIR"
  case "$BIN_DIR" in
    "$HOME"/*) path_dir="\$HOME/${BIN_DIR#"$HOME"/}" ;;
  esac
  echo "Note: ${BIN_DIR} is not on your PATH. To fix it, run:"
  login_shell="${SHELL:-}" # Containers often leave it unset.
  case "${login_shell##*/}" in
    fish)
      echo "  fish_add_path \"${path_dir}\""
      return
      ;;
    zsh) startup_file="~/.zshrc" ;;
    bash)
      startup_file="~/.bashrc"
      # Terminal windows on macOS are login shells, which skip ~/.bashrc.
      [ "$OS" != "darwin" ] || startup_file="~/.bash_profile"
      ;;
    *) startup_file="~/.profile" ;;
  esac
  echo "  echo 'export PATH=\"${path_dir}:\$PATH\"' >> ${startup_file} && export PATH=\"${path_dir}:\$PATH\""
}

echo "Installed preloop ${VERSION} to ${PRELOOP_BIN}"
case ":$PATH:" in
  *":${BIN_DIR}:"*) ;;
  *)
    print_path_fix
    ;;
esac

# Step 1: discover local AI agents BEFORE asking the user to authenticate, so
# they can see what Preloop found and decide whether to log in / sign up to
# onboard them. The discover command itself is read-only and never mutates
# local files or the user's account, so it is safe to run unconditionally.
#
# A person at a terminal gets one line per agent: the details are in the
# review that `preloop agents onboard` opens. Unattended runs keep the full
# listing they have always printed.
instance_source="installer URL"
if [ -n "${PRELOOP_URL:-}" ]; then
  instance_source="PRELOOP_URL"
fi
if [ -f "$HOME/.preloop/config.yaml" ] && [ -z "${PRELOOP_URL:-}" ]; then
  instance_source="active CLI profile"
  # Read the active profile locally before running any authenticated command.
  # A reinstall from another host must not redirect existing credentials.
  PRELOOP_URL=$("$PRELOOP_BIN" accounts current | sed -n 's/^API URL: //p')
  [ -n "$PRELOOP_URL" ] || exit 1
fi
PRELOOP_URL="${PRELOOP_URL:-${installer_instance_url:-}}"
export PRELOOP_URL
if [ -n "$PRELOOP_URL" ] && [ ! -e "$HOME/.preloop/config.yaml" ]; then
  # Validate the whole value, including any embedded newline, before using
  # it as the single quoted value in the YAML file.
  case "$PRELOOP_URL" in
    *[!a-zA-Z0-9._~:/%\[\]-]*) echo "Invalid instance URL." >&2; exit 1 ;;
  esac
  if ! printf '%s\n' "$PRELOOP_URL" | LC_ALL=C grep -Eq '^https?://([[:alnum:]._-]+|\[[[:xdigit:]:]+\])(:[0-9]+)?(/[[:alnum:]._~/%-]*)?$'; then
    echo "Expected an HTTP(S) instance URL without credentials or a query." >&2
    exit 1
  fi
  mkdir -p "$HOME/.preloop"
  seed=$(mktemp "$HOME/.preloop/.install-config.XXXXXX")
  printf "api_url: '%s'\n" "$PRELOOP_URL" > "$seed"
  ln "$seed" "$HOME/.preloop/config.yaml" 2>/dev/null || [ -f "$HOME/.preloop/config.yaml" ]
  rm -f "$seed"
fi
interactive_setup=0
# A terminal fd alone does not imply this process has a controlling tty.
# Keep the probe in a subshell because a failed redirect on ':' can exit sh.
if ! preloop_confirm_set && ( : < /dev/tty ) 2>/dev/null; then
  interactive_setup=1
fi
discovered_agents=0
echo ""
echo "Looking for AI agents on this machine..."
if [ "$interactive_setup" = "1" ]; then
  discover_output="$("$PRELOOP_BIN" agents discover --brief --no-onboard-prompt 2>&1)" && discover_ok=1 || discover_ok=0
else
  discover_output="$("$PRELOOP_BIN" agents discover --no-onboard-prompt 2>&1)" && discover_ok=1 || discover_ok=0
fi
if [ "$discover_ok" = "1" ]; then
  printf '%s\n' "$discover_output"
  if printf '%s' "$discover_output" | grep -q '^Found '; then
    discovered_agents=1
  fi
else
  printf '%s\n' "$discover_output" >&2
  echo "(Continuing - agent discovery is optional.)"
fi

# Read answers only from the controlling terminal, never from script bytes.
if [ "$interactive_setup" = "0" ] && ! preloop_confirm_set; then
  echo "Onboarding skipped: no interactive terminal. To continue, run:"
  echo "  preloop login"
  echo "  preloop agents onboard"
  exit 0
fi

run_setup_command() {
  if preloop_confirm_set; then
    "$PRELOOP_BIN" "$@"
  else
    "$PRELOOP_BIN" "$@" < /dev/tty
  fi
}

# Step 2: the Preloop instance to connect to. The CLI talks to Preloop Cloud
# (https://preloop.ai) by default and works identically against a
# self-hosted open-source instance. A pre-set PRELOOP_URL decides it;
# otherwise the sign-in question below offers a self-hosted URL as one of
# its answers. The URL is exported so `preloop login`, `preloop signup` and
# `preloop agents onboard` all target the same instance (and persist it to
# ~/.preloop/config.yaml).
PRELOOP_CLOUD_URL="https://preloop.ai"
target_url="${PRELOOP_URL:-$PRELOOP_CLOUD_URL}"
url_fixed=0
echo ""
if [ -n "${PRELOOP_URL:-}" ]; then
  url_fixed=1
  echo "Preloop instance: ${target_url} (from ${instance_source})"
else
  echo "Preloop instance: ${target_url} (Preloop Cloud)"
fi
PRELOOP_URL="$target_url"
export PRELOOP_URL

# existing_login_identity echoes the identity lines of an already-verified
# login and returns 0; it returns 1 when there is no usable session.
#
# `preloop auth status` exits 0 in every case, including its degraded verdicts
# ("Authenticated (stored login could not be refreshed)", "Authenticated
# (token may be invalid or server unreachable)") which mean the CLI never
# confirmed the session with the server. Only the exact "Authenticated" line
# counts as signed in; everything else must fall through to a real login.
existing_login_identity() {
  status_output="$("$1" auth status 2>/dev/null || true)"
  printf '%s\n' "$status_output" | grep -q '^Authenticated$' || return 1
  printf '%s\n' "$status_output" | grep -E '^  (User|Email|Org):' || true
  return 0
}

# onboard_discovered opens the review for the agents found above. The review
# is the question: it shows the whole plan and takes one confirmation, and
# cancelling it is the "not now". PRELOOP_CONFIRM is passed on, so an
# unattended install applies the defaults without a prompt.
onboard_discovered() {
  if [ "$discovered_agents" = "1" ]; then
    echo ""
    if [ -n "${PRELOOP_ONBOARD_AGENT:-}" ]; then
      run_setup_command agents onboard -- "$PRELOOP_ONBOARD_AGENT"
    elif preloop_confirm_set; then
      echo "Choose agents with 'preloop agents onboard --agents <id,id>' or use '--all' for every runnable agent."
    else
      run_setup_command agents onboard
    fi
  fi
}

# Step 3: sign in, unless this machine already has a verified session, in
# which case say who it belongs to and go straight to the review.
if identity_lines="$(existing_login_identity "$PRELOOP_BIN")"; then
  echo "Already signed in to ${target_url}:"
  [ -n "$identity_lines" ] && printf '%s\n' "$identity_lines"
  echo "Run 'preloop login --force' to switch accounts."
  onboard_discovered
  exit 0
fi

instance_label="$(printf '%s' "$target_url" | sed -e 's#^[a-zA-Z]*://##' -e 's#/.*$##')"
if [ "$discovered_agents" = "1" ]; then
  prompt="Sign in to ${instance_label} to set up these agents?"
else
  prompt="Sign in to ${instance_label}?"
fi
if [ "$url_fixed" = "1" ]; then
  prompt="${prompt} [Y] sign in, [s] sign up, [n] not now:"
else
  prompt="${prompt} [Y] sign in, [s] sign up, [u] use a self-hosted URL, [n] not now:"
fi

if preloop_confirm_set; then
  printf '%s y (PRELOOP_CONFIRM)\n' "$prompt"
  auth_choice="y"
else
  printf '%s ' "$prompt"
  if read -r auth_choice 2>/dev/null < /dev/tty; then
    auth_choice="$(printf '%s' "$auth_choice" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
    [ -z "$auth_choice" ] && auth_choice="y"
  else
    auth_choice="n"
  fi
fi

auth_command=""
case "$auth_choice" in
  y|yes|l|login) auth_command="login" ;;
  s|signup|register|r) auth_command="signup" ;;
  u|url|self-hosted)
    if [ "$url_fixed" = "1" ]; then
      auth_command="login"
    else
      echo "A self-hosted instance is your own open-source Preloop, for example"
      echo "http://localhost:8000 (install one with: curl -fsSL https://preloop.ai/install/oss | sh)."
      printf 'Preloop instance URL: '
      custom_url=""
      if read -r custom_url 2>/dev/null < /dev/tty; then
        custom_url="$(printf '%s' "$custom_url" | tr -d '[:space:]')"
      fi
      if [ -n "$custom_url" ]; then
        target_url="$custom_url"
        PRELOOP_URL="$target_url"
        export PRELOOP_URL
        echo "Preloop instance: ${target_url}"
        auth_command="login"
      else
        echo "No URL given."
      fi
    fi
    ;;
  *) auth_command="" ;;
esac

if [ -n "$auth_command" ]; then
  # The level review follows sign-in on the controlling terminal.
  if run_setup_command "$auth_command" --no-runner; then
    onboard_discovered
  else
    echo "Authentication encountered an error or was aborted."
  fi
else
  echo "Skipped authentication. To continue, run:"
  echo "  preloop login"
  echo "  preloop agents onboard"
fi
