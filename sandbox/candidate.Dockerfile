# The image the candidate runs in. Built from the candidate's lock file in its own step, with no
# secret in the build: dependencies are installed here, and nothing the candidate wrote is copied
# in except pyproject.toml and uv.lock (both are files a change cannot touch).
#   docker build -f sandbox/candidate.Dockerfile -t candidate-runtime candidate/
FROM python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=ghcr.io/astral-sh/uv:0.6.12 /uv /usr/local/bin/uv
RUN useradd --uid 1001 --create-home cand \
 && mkdir /data /opt/venv /app \
 && chown 1001:1001 /data /opt/venv /app
USER 1001
WORKDIR /build
COPY --chown=1001:1001 pyproject.toml uv.lock ./
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_PREFERENCE=only-system UV_LINK_MODE=copy
RUN uv sync --frozen --no-install-project --no-dev && rm -f /build/pyproject.toml /build/uv.lock
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
