# linux/amd64, like ubuntu-24.04 and all three private pools.
FROM python:3.11.18-slim-bookworm@sha256:0f6686ddd2ccdb042d2b5b15f1cc6f015b2fdf5dc159fcccd9d4ad9d70904898 AS python311
FROM docker:29.8.1-dind@sha256:754ce04dd9dee9ef015680b8529fc49608efb75f30322a54780e7aab32698a47 AS docker-tools
FROM ghcr.io/actions/actions-runner:2.338.2@sha256:4037925f16bd0626196684aff1853dabd242675c82efe08f0a2d376694738d19

USER root
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ARG NODE_VERSION=22.23.5
ARG GO_VERSION=1.26.11
ARG UV_VERSION=0.13.5
ARG GH_VERSION=2.106.1
ARG HELM_VERSION=3.19.0
ENV PATH=/opt/preloop-tool-seed/cache/Python/3.11.18/x64/bin:$PATH \
    RUNNER_TOOL_CACHE=/opt/hostedtoolcache \
    PRELOOP_DISABLE_TELEMETRY=true \
    PLAYWRIGHT_SKIP_BROWSER_GC=1

# The image pins upstream tools and takes Ubuntu package security updates on
# every build. The package manifest records the versions that were installed.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential bzip2 file git-lfs iproute2 iptables kmod libatomic1 \
        libbz2-1.0 libffi8 libgdbm6t64 liblzma5 libncursesw6 libreadline8t64 \
        libnsl2 libpq-dev libsqlite3-0 libssl3t64 libtcl8.6 libtirpc3t64 libtk8.6 libuuid1 openssh-client patchelf pkg-config \
        postgresql-client procps python3 python3-venv ripgrep rsync util-linux xvfb xz-utils zstd \
    && rm -rf /var/lib/apt/lists/*

COPY --from=python311 /usr/local/ /opt/preloop-tool-seed/cache/Python/3.11.18/x64/
COPY --from=docker-tools /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/lib/docker/cli-plugins/docker-compose
COPY install-tools.sh /usr/local/sbin/preloop-install-tools
RUN /usr/local/sbin/preloop-install-tools \
    && rm /usr/local/sbin/preloop-install-tools

COPY package.json package-lock.json /tmp/preloop-browser-seed/
COPY --from=frontend-lock package.json package-lock.json /tmp/preloop-frontend/
RUN (cd /tmp/preloop-browser-seed && npm ci --ignore-scripts --no-audit --no-fund) \
    && (cd /tmp/preloop-frontend && npm ci --ignore-scripts --no-audit --no-fund) \
    && node /tmp/preloop-frontend/node_modules/playwright/cli.js install-deps chromium \
    && export PLAYWRIGHT_BROWSERS_PATH=/opt/preloop-tool-seed/browsers \
    && node /tmp/preloop-frontend/node_modules/playwright/cli.js install chromium \
    && node /tmp/preloop-browser-seed/node_modules/playwright-mcp/cli.js install chromium \
    && rm -rf /tmp/preloop-browser-seed /tmp/preloop-frontend /var/lib/apt/lists/* /root/.npm /opt/preloop-tool-seed/browsers/.links \
    && dpkg-query -W -f='${Package}\t${Version}\n' > /opt/preloop-tool-seed/ubuntu-packages.tsv

COPY entrypoint.sh /usr/local/sbin/preloop-runner
COPY preloop-ci-offline /usr/local/sbin/preloop-ci-offline
COPY check-deps.sh /usr/local/bin/preloop-runner-check-deps
COPY smoke.sh /usr/local/bin/preloop-runner-smoke
ENV PATH=/home/runner/.local/bin:$PATH \
    PRELOOP_TEST_CONCURRENCY=2
ENTRYPOINT ["/usr/local/sbin/preloop-runner"]
