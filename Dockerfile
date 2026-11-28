FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
RUN pip install .

# Never run the server as root.
RUN useradd --create-home --uid 10001 mcp
USER mcp

# MCP over stdio: Claude launches this container and talks to it on stdin/stdout.
ENTRYPOINT ["safe-warehouse-mcp"]
