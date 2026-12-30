# Only the document packages: they need no system library but the C library.
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim
COPY src/clio_agent/runtime/document_stack /stack
ENV UV_PROJECT_ENVIRONMENT=/runtime
RUN uv sync --frozen --project /stack --no-install-project
ENTRYPOINT ["/runtime/bin/python", "/stack/smoke.py", "/evidence"]
