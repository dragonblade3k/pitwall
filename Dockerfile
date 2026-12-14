# One image, three services: PITWALL_ROLE selects strategist (web + orchestrator), telemetry or rules.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PITWALL_CACHE_DIR=/tmp/openf1_cache
RUN useradd --create-home --uid 1000 pitwall
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY pitwall ./pitwall
COPY kb ./kb
# Read-only code, unprivileged user. The only writable path the app uses is /tmp (OpenF1 response cache).
RUN chmod -R a-w /app
USER 1000
EXPOSE 8080
CMD ["python", "-m", "pitwall.main"]
