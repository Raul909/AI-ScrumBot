# ScrumBot - one small image for every surface (chat apps, REST API, MCP, scheduler).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Pick the integrations you need, e.g. --build-arg EXTRAS="openai,mcp"
ARG EXTRAS="anthropic,openai,discord,mcp"

COPY pyproject.toml README.md LICENSE ./
COPY scrumbot ./scrumbot
RUN pip install ".[${EXTRAS}]"

RUN useradd --create-home --uid 10001 scrumbot \
    && mkdir -p /app/resources /app/config \
    && chown -R scrumbot:scrumbot /app
USER scrumbot

ENV DATABASE_PATH=/app/resources/scrumbot.db \
    GATEWAY_PORT=8080
EXPOSE 8080
VOLUME ["/app/resources"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('GATEWAY_PORT', '8080'), timeout=4)"

ENTRYPOINT ["scrumbot"]
CMD ["run"]
