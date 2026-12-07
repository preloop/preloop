# Claude Code with the Preloop organization plugin baked into a plugin seed,
# for containers whose ~/.claude/plugins is read-only or disappears with the
# job (issue #2870).
#
#   /opt/claude-seed     the seed: known_marketplaces.json, marketplaces/preloop,
#                        cache/preloop/<plugin>/<version>. Claude Code reads it in
#                        place (CLAUDE_CODE_PLUGIN_SEED_DIR) and never writes it.
#
# The image holds no key and no option. url, org, enroll and rev arrive at run
# time from the organization's managed settings (claude.ai), or, for containers
# whose login does not fetch organization settings, from a managed-settings.json
# mounted at /etc/claude-code (see README.md).
#
# Build context is the repository root:
#
#   docker build -f examples/claude-org-plugin-image/Dockerfile -t org-plugin .
#
# The marketplace comes from github.com/preloop/claude-plugins (its default
# branch, or the branch or tag PLUGINS_REF), and the build fails unless the
# checkout is PLUGINS_COMMIT when that is set. Claude Code ignores a seed
# marketplace whose recorded source differs from the organization block's
# extraKnownMarketplaces entry, and the composed block names the repository
# with no ref: set PLUGINS_REF only when the block names the same ref. To bake a marketplace built from this checkout instead (CI
# and the sandboxed agent rig do), replace the `marketplace` stage:
#
#   sh runtime-plugins/claude-org-governance/build/build-marketplace.sh /tmp/mkt
#   docker build --build-context marketplace=/tmp/mkt ...
ARG PLUGINS_REF=
ARG PLUGINS_COMMIT=

# Empty unless the build replaces it with a local marketplace directory.
FROM scratch AS marketplace

FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
ARG PLUGINS_REF
ARG PLUGINS_COMMIT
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

COPY --from=marketplace / /opt/preloop-marketplace/
# Install into the seed. A local marketplace is registered by path; otherwise
# the public repository, under the same name ("preloop") the organization
# block declares in extraKnownMarketplaces. The install writes the user
# settings of the build user; they are removed so the plugin is enabled only
# by the organization's (or the image's managed) settings.
ENV PRELOOP_DISABLE_TELEMETRY=true \
    DISABLE_AUTOUPDATER=1
RUN set -eu; \
    export HOME=/tmp/seed-build CLAUDE_CODE_PLUGIN_CACHE_DIR=/opt/claude-seed; \
    if [ -e /opt/preloop-marketplace/.claude-plugin/marketplace.json ]; then \
      source=/opt/preloop-marketplace; \
    else \
      rm -rf /opt/preloop-marketplace; \
      source="preloop/claude-plugins${PLUGINS_REF:+#$PLUGINS_REF}"; \
    fi; \
    claude plugin marketplace add "$source"; \
    if [ -n "$PLUGINS_COMMIT" ]; then \
      test "$(git -C /opt/claude-seed/marketplaces/preloop rev-parse HEAD)" = "$PLUGINS_COMMIT"; \
    fi; \
    claude plugin install preloop@preloop; \
    claude plugin install preloop-strict@preloop; \
    rm -rf /tmp/seed-build; \
    chmod -R a+rX,go-w /opt/claude-seed; \
    ls /opt/claude-seed/cache/preloop

# Every container started from this image is one device row in Preloop, not
# one per container. Override per pool if pools should be told apart.
ENV CLAUDE_CODE_PLUGIN_SEED_DIR=/opt/claude-seed \
    PRELOOP_DEVICE_REF=claude-org-plugin-image

RUN useradd --create-home --uid 10001 agent \
    && install -d -o agent -g agent -m 700 /home/agent/.claude
USER agent
WORKDIR /home/agent
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sleep", "infinity"]
