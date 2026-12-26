FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PAPER_HOST=0.0.0.0 \
    PAPER_PORT=8795 \
    PAPER_DATA_DIR=/data

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY paper.py server.py config.py providers.py auth.py oidc.py coach.py storage.py doctor.py setup_wizard.py ./
COPY web ./web

RUN useradd --create-home --shell /bin/sh paper \
    && mkdir -p /data \
    && chown -R paper:paper /app /data

USER paper
VOLUME ["/data"]
EXPOSE 8795

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8795/healthz', timeout=3)" || exit 1

CMD ["python", "server.py"]
