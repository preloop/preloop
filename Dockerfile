FROM python:3.11-slim@sha256:db3ff2e1800a8581e2c48a27c3995339d47bdf046da21c7627accd3d51053a93 AS python-base

FROM ghcr.io/astral-sh/uv:0.11.26@sha256:3d868e555f8f1dbc324afa005066cd11e1053fc4743b9808ca8025283e65efa5 AS uv

FROM python-base AS dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /usr/local/bin/uv
COPY requirements/docker-build.txt requirements/runtime.txt /tmp/requirements/
# VERSION and the local project are needed only for the editable install.
RUN uv pip install --system --prefix /install --no-cache --require-hashes \
      -r /tmp/requirements/docker-build.txt \
    && uv pip install --system --prefix /install --no-cache --require-hashes \
      -r /tmp/requirements/runtime.txt

FROM python-base AS runtime
WORKDIR /app

# Keep the client libraries and operational tools used at runtime.
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    libseccomp2 \
    libpq5 \
    libxml2 \
    libxmlsec1-openssl \
    curl \
    vim \
    procps \
    iproute2 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY --from=dependencies /install/ /usr/local/
COPY requirements/docker-build.txt requirements/runtime.txt requirements/
COPY pyproject.toml VERSION ./

# Copy application code (this changes most frequently, so put it last)
COPY backend/ backend/
COPY scripts/ scripts/

# Install only the local package. Deps came from the hashed runtime lock above.
# `--no-deps` is what OpenSSF Scorecard accepts for an editable install.
RUN pip install --no-cache-dir --no-build-isolation --no-deps -e .

# The server never invokes pip. Drop the installer tooling from the merged
# filesystem so a process in the container cannot import pip, setuptools or
# wheel. Earlier layers still contain those files; a scanner that reads each
# layer tarball will still see them. The SBOM is generated from the merged
# environment, which is the view this uninstall changes. Import is checked
# in the same layer: if the editable install needed setuptools at import
# time, this build fails instead of publishing a broken image.
RUN python -m pip uninstall -y pip setuptools wheel \
    && python -c "import preloop"

# The public commit this image is built from. The Preloop agent reads the source
# of exactly this commit from GitHub. Without it, it reads none. Kept last, so a
# new commit reuses every layer above.
ARG PRELOOP_SOURCE_COMMIT=""
ENV PRELOOP_SOURCE_COMMIT=$PRELOOP_SOURCE_COMMIT

# Expose the port
EXPOSE 8000

# Run the application
CMD ["python", "-m", "preloop.server"]
