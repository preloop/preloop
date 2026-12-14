#!/usr/bin/env bash
# Run from a disposable checkout with native-dev dependencies installed.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
suite=scripts/e2e-rig/governed_tools
export PRELOOP_DISABLE_TELEMETRY=true PYTHONPATH="$PWD/backend"
export JOURNEY_EVIDENCE
JOURNEY_EVIDENCE=${JOURNEY_EVIDENCE:-$(mktemp -d)}
echo "Journey evidence in $JOURNEY_EVIDENCE"

tests() {
    .venv/bin/pytest --import-mode=prepend -rs --tb=short "$suite/journey.py" "$@"
}
if [[ -n ${JOURNEY_URL:-} ]]; then
    for setting in JOURNEY_RESTART JOURNEY_CHAT JOURNEY_CHAT_CA; do
        if [[ -z ${!setting:-} ]]; then
            echo "$setting is required when JOURNEY_URL is set" >&2
            exit 2
        fi
    done
    unset JOURNEY_TMP
    tests "$@"
    exit
fi

# Fail before creating accounts if a different service owns a test port.
.venv/bin/python - <<'PYTHON'
import socket
for port in (15439, 18439, 19371):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
PYTHON
export JOURNEY_TMP
JOURNEY_TMP=$(mktemp -d)
export JOURNEY_URL=http://127.0.0.1:15439 JOURNEY_API=http://127.0.0.1:18439
export PRELOOP_URL="$JOURNEY_URL" VITE_API_PROXY_TARGET="$JOURNEY_API"
export MCP_OAUTH_ALLOWED_CIDRS=127.0.0.1/32 REGISTRATION_ENABLED=true
unset JOURNEY_BIND JOURNEY_PORT JOURNEY_FAKE
export DEBUG=false RATE_LIMIT_ENABLED=false REQUIRE_EMAIL_VERIFICATION=false
export PRELOOP_SERVICE_ROLE=all LITELLM_LOCAL_MODEL_COST_MAP=True
unset OPENAI_API_KEY ANTHROPIC_API_KEY PRELOOP_BOOTSTRAP_TOKEN
export POSTGRES_PASSWORD SECRET_KEY
POSTGRES_PASSWORD=$(openssl rand -hex 16)
SECRET_KEY=$(openssl rand -hex 32)
project="journey-$(openssl rand -hex 6)"
export JOURNEY_IMAGE="${JOURNEY_IMAGE:-$project}"
export JOURNEY_CHAT_CA="$JOURNEY_TMP/ca.pem"

# Replace host ports and keep the provider alias on this project's network.
compose() {
    docker compose --profile chat --env-file /dev/null -p "$project" -f docker-compose.yml -f - "$@" <<'YAML'
services:
  postgres:
    ports: !override ["127.0.0.1::5432"]
  nats:
    ports: !override ["127.0.0.1::4222"]
  chat-worker:
    image: ${JOURNEY_IMAGE}
    depends_on: !override
      chat-fake:
        condition: service_started
    environment:
      CHAT_SLACK_CLIENT_ID: ""
      CHAT_SLACK_CLIENT_SECRET: ""
      SSL_CERT_FILE: /fake-ca.pem
      PYTHONPATH: /app/backend
      LITELLM_LOCAL_MODEL_COST_MAP: "True"
    volumes:
      - ./backend:/app/backend:ro
      - ${JOURNEY_CHAT_CA}:/fake-ca.pem:ro
  chat-fake:
    image: ${JOURNEY_IMAGE}
    environment:
      PRELOOP_DISABLE_TELEMETRY: "true"
    volumes:
      - ./scripts/e2e-rig/governed_tools:/fake:ro
      - ${JOURNEY_CHAT_CA}:/cert.pem:ro
      - ${JOURNEY_TMP}/key.pem:/key.pem:ro
    ports: ["127.0.0.1::443"]
    networks:
      default:
        aliases: [slack.com]
    command: [python, -m, uvicorn, chat_fake:app, --app-dir, /fake,
              --host, 0.0.0.0, --port, "443", --ssl-certfile, /cert.pem,
              --ssl-keyfile, /key.pem]
YAML
}

cleanup() {
    if [[ -n ${vite:-} ]]; then kill "$vite" 2>/dev/null || true; fi
    local result=0
    compose down -v --remove-orphans || result=1
    if [[ $JOURNEY_IMAGE == "$project" ]] && docker image inspect "$project" >/dev/null 2>&1; then
        docker image rm "$project" || result=1
    fi
    rm -rf "$JOURNEY_TMP" || result=1
    if (( $1 != 0 )); then exit "$1"; fi
    exit "$result"
}
trap 'cleanup "$?"' EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=slack.com' \
    -addext 'subjectAltName=DNS:slack.com,IP:127.0.0.1' \
    -keyout "$JOURNEY_TMP/key.pem" -out "$JOURNEY_CHAT_CA" 2>"$JOURNEY_TMP/tls.log"
if [[ $JOURNEY_IMAGE == "$project" ]]; then docker build -t "$project" .; fi
compose up -d --wait postgres nats
db_port=$(compose port postgres 5432)
nats_port=$(compose port nats 4222)
export DATABASE_URL="postgresql+psycopg://postgres:$POSTGRES_PASSWORD@$db_port/preloop"
export NATS_URL="nats://$nats_port"
.venv/bin/python scripts/init_db.py --force >"$JOURNEY_TMP/init.log" 2>&1
compose up -d --wait chat-worker
export JOURNEY_CHAT
JOURNEY_CHAT="https://$(compose port chat-fake 443)"
(cd frontend && exec node_modules/.bin/vite --host 127.0.0.1 --port 15439 --strictPort) \
    >"$JOURNEY_TMP/vite.log" 2>&1 &
vite=$!
for _ in {1..60}; do
    kill -0 "$vite" || { echo "Vite failed to start" >&2; exit 1; }
    if curl -fs "$JOURNEY_URL" >/dev/null; then break; fi
    sleep .5
done
curl -fs "$JOURNEY_URL" >/dev/null
tests "$@"
