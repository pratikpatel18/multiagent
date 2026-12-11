# Dashboard image: Streamlit only (talks to the API over HTTP), non-root.
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app
RUN useradd --create-home --uid 1000 app && mkdir /app && chown app:app /app
WORKDIR /app
RUN pip install "streamlit>=1.52,<2" "httpx>=0.28,<1"

USER app
COPY --chown=app:app dashboard ./dashboard

EXPOSE 8501
# headless: skips Streamlit's first-run email prompt, which would block the container
CMD ["streamlit", "run", "dashboard/app.py", "--server.port", "8501", "--server.address", "0.0.0.0", "--server.headless", "true", "--browser.gatherUsageStats", "false"]
