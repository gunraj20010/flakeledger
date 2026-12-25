# FlakeLedger hosted ingest — stdlib Python only, no dependencies to install.
FROM python:3.12-slim
WORKDIR /app
COPY server.py ./
RUN useradd --create-home app && mkdir -p /data && chown app:app /data /app
USER app
ENV HOST=0.0.0.0 PORT=8765 FLAKELEDGER_DB=/data/flakeledger.db PYTHONUNBUFFERED=1
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8765')+'/health', timeout=4)"
CMD ["python3", "server.py"]
