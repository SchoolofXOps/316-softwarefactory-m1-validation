# The agent image: Claude Code plus everything CourseFlow needs to run its tests offline.
# Build from the root of your repository (the context needs pyproject.toml and uv.lock):
#   docker build -f factory/agent.Dockerfile -t factory-agent .
FROM node:22-slim

# Pinned in one place. Change it on purpose, not by accident.
ARG CLAUDE_CODE_VERSION=2.1.332
ARG UV_VERSION=0.6.12

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.12 /uv /usr/local/bin/uv

RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" && npm cache clean --force

# A non-root user. The work directory is where the repository copy lands at run time.
RUN useradd --create-home --uid 1001 --shell /bin/bash agent \
 && mkdir /work /opt/venv /opt/uv-python /opt/uv-cache \
 && chown agent:agent /work /opt/venv /opt/uv-python /opt/uv-cache \
 && git config --system user.name "factory-agent" \
 && git config --system user.email "factory-agent@example.invalid" \
 && git config --system init.defaultBranch main

# The virtual environment lives OUTSIDE /work. The agent's tests run from the repository copy,
# but nothing has to be downloaded at run time and the repository stays free of .venv.
# UV_OFFLINE makes any attempt to reach a package index fail fast instead of hanging.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_CACHE_DIR=/opt/uv-cache \
    UV_LINK_MODE=copy \
    UV_PYTHON_PREFERENCE=only-managed \
    PATH="/opt/venv/bin:${PATH}" \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

USER agent
WORKDIR /build
COPY --chown=agent:agent pyproject.toml uv.lock ./
RUN uv python install 3.12 \
 && uv sync --frozen --no-install-project \
 && rm -f /build/pyproject.toml /build/uv.lock

# From here on no run needs the network for packages.
ENV UV_OFFLINE=1
WORKDIR /work
CMD ["sleep", "infinity"]
