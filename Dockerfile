FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VERITY_ENVIRONMENT=production \
    VERITY_BIND_HOST=0.0.0.0 \
    VERITY_PORT=8001

WORKDIR /app

COPY pyproject.toml README.md ./
COPY app/ ./app/
COPY bench/ ./bench/

RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 --shell /usr/sbin/nologin verity

USER 10001:10001

EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=2)"

CMD ["python", "-m", "app.runtime"]
