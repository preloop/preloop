# Claude Code for a team that runs its agents in Docker Compose, with the
# Preloop pieces baked in at image build by the image owner:
#
#   /usr/local/bin/preloop                      the CLI, at a fixed path
#   /etc/claude-code/managed-settings.json      the Preloop hook bundle: every
#                                               tool call goes through
#                                               `preloop agents permission-hook`
#   /etc/claude-code/managed-settings.d/*.json  the account's extension overlay,
#                                               exported by the owner into
#                                               managed/ before the build
#
# Managed settings are root-owned and read-only to the agent user, so nothing
# in the container can switch them off, and onboarding inside the container
# no longer needs to change ~/.claude/settings.json at all.
#
# Build context is the repository root (see docker-compose.yml).
#
#   PRELOOP_CLI=source   (default) build the CLI from this checkout
#   PRELOOP_CLI=release  download PRELOOP_VERSION from GitHub releases and
#                        verify it against the release's SHA256SUMS
ARG PRELOOP_CLI=source

# Index digest of golang:1.26-bookworm, which is 1.26.11 (cli/go.mod toolchain).
FROM golang:1.26-bookworm@sha256:ea47ee45f1284d60f9cc09cb2c3bb4f508c256b640bd8bb30342ff13d1adcb52 AS cli-source
WORKDIR /src/cli
COPY cli/go.mod cli/go.sum ./
RUN go mod download
COPY cli/ ./
COPY VERSION /src/VERSION
RUN CGO_ENABLED=0 go build \
      -ldflags "-X github.com/preloop/preloop/cli/internal/version.Version=$(cat /src/VERSION)" \
      -o /out/preloop ./cmd/preloop

FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS cli-release
ARG PRELOOP_VERSION
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
RUN test -n "$PRELOOP_VERSION" || { echo "set PRELOOP_VERSION with PRELOOP_CLI=release" >&2; exit 1; } \
    && asset="preloop-linux-${TARGETARCH:-amd64}" \
    && base="https://github.com/preloop/preloop/releases/download/v${PRELOOP_VERSION#v}" \
    && mkdir -p /out && cd /out \
    && curl -fsSLo "$asset" "$base/$asset" \
    && curl -fsSLo SHA256SUMS "$base/SHA256SUMS" \
    && grep -E "  \*?${asset}\$" SHA256SUMS | sed 's/\*//' | sha256sum -c - \
    && mv "$asset" preloop && chmod 755 preloop && rm SHA256SUMS

FROM cli-${PRELOOP_CLI} AS cli

FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
# Claude Code from npm, pinned by the lockfile's integrity hashes.
COPY examples/sandboxed-agent-rig/agent/package.json examples/sandboxed-agent-rig/agent/package-lock.json /opt/claude-code/
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git tini \
    && rm -rf /var/lib/apt/lists/* \
    && npm ci --omit=dev --prefix /opt/claude-code \
    && cp -a /opt/claude-code/node_modules/@anthropic-ai /usr/local/lib/node_modules/ \
    && ln -s /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /usr/local/bin/claude \
    && rm -rf /opt/claude-code \
    && claude --version
COPY --from=cli /out/preloop /usr/local/bin/preloop

# The image-owner step. The hook bundle is rendered offline (no account, no
# credential); each agent's own key reaches the hook later through its
# writable ~/.preloop volume when the agent is onboarded.
ENV PRELOOP_DISABLE_TELEMETRY=true
RUN install -d -m 755 /etc/claude-code/managed-settings.d \
    && HOME=/tmp preloop agents managed-config claude-code \
         --cli-path /usr/local/bin/preloop --platform linux --output /tmp/preloop-hooks \
    && install -m 644 /tmp/preloop-hooks/managed-settings.json /etc/claude-code/managed-settings.json \
    && rm -rf /tmp/preloop-hooks /tmp/.preloop
# Optional: the account's extension restrictions, exported by the owner with
#   preloop agents managed-config claude-code-extensions --platform linux --output managed
# Only numbered drop-ins (50-preloop-extensions.json) are installed, not the
# manifest, the preview or this directory's README.
COPY examples/claude-team-compose/managed/ /tmp/preloop-managed/
RUN find /tmp/preloop-managed -maxdepth 1 -name '[0-9][0-9]-*.json' -exec install -m 644 {} /etc/claude-code/managed-settings.d/ \; \
    && rm -rf /tmp/preloop-managed

# uid 10001: the agent user owns neither the managed settings nor, usually,
# the settings file bind-mounted from the host.
RUN useradd --uid 10001 --create-home --shell /bin/bash agent \
    && install -d -o agent -g agent /home/agent/.claude /home/agent/.preloop /home/agent/work
USER agent
WORKDIR /home/agent/work
ENV DISABLE_AUTOUPDATER=1
HEALTHCHECK --interval=60s --timeout=30s --start-period=30s --retries=3 \
    CMD ["preloop", "agents", "status", "--check"]
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sleep", "infinity"]
