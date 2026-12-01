# The image the candidate runs in. The workflows build it from the TRUSTED checkout's pyproject.toml
# and uv.lock, in its own step with no secret. Installing a package can run its build code with
# network access, so a change to either file goes to a person before any image is built.
#   docker build -f trusted/sandbox/candidate.Dockerfile -t candidate-runtime trusted/
FROM python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=ghcr.io/astral-sh/uv:0.6.12@sha256:515b886e8eb99bcf9278776d8ea41eb4553a794195ef5803aa7ca6258653100d /uv /usr/local/bin/uv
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
