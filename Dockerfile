# Invoice extraction API (default) and CLI in one image.
#   docker build -t invoice-agent .
#   docker run --rm -p 8000:8000 invoice-agent                       # POST /extract on :8000
#   docker run --rm -v "$PWD/in:/data" invoice-agent invoice-agent extract /data --out /data/out
# With Claude: docker run --rm -p 8000:8000 --env-file .env -e INVOICE_AGENT_EXTRACTOR=claude invoice-agent
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# api: FastAPI + uvicorn, anthropic: Claude extractor, generate: synthetic PDFs / eval set
RUN pip install --no-cache-dir --prefix=/install ".[api,anthropic,generate]"

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    INVOICE_AGENT_EXTRACTOR=regex \
    INVOICE_AGENT_REVIEW_QUEUE=/app/review/review.jsonl
COPY --from=build /install /usr/local
RUN useradd --create-home --uid 10001 agent \
    && mkdir -p /app/review /data \
    && chown agent:agent /app/review /data
WORKDIR /app
USER agent
VOLUME ["/app/review"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["uvicorn", "invoice_agent.api:app", "--host", "0.0.0.0", "--port", "8000"]
