# TraceGuard inference API (CPU-only).
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY traceguard ./traceguard
COPY deploy/model/bundle.pt ./deploy/model/bundle.pt
ENV TG_BUNDLE=/app/deploy/model/bundle.pt TG_KAFKA=kafka:9092
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --retries=6 CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "traceguard.serve.app:app", "--host", "0.0.0.0", "--port", "8000"]
