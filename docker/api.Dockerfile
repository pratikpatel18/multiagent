# API image: python 3.11, CPU-only torch, non-root, embedding model baked in.
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app \
    HF_HOME=/home/app/.cache/huggingface FAISS_INDEX_PATH=/data/faiss/internal.index

RUN useradd --create-home --uid 1000 app \
 && mkdir -p /app /data/faiss /home/app/.cache/huggingface \
 && chown -R app:app /app /data /home/app
WORKDIR /app

# deps first (cached until pyproject.toml changes); CPU torch avoids a ~2 GB CUDA download
COPY pyproject.toml .
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu \
 && python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/req.txt \
 && pip install -r /tmp/req.txt

USER app
RUN python -c "from sentence_transformers import SentenceTransformer as S; S('sentence-transformers/all-MiniLM-L6-v2')"
COPY --chown=app:app . .

EXPOSE 8000
CMD ["uvicorn", "api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
