FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt requirements-ml.txt ./
RUN pip install --no-cache-dir -r requirements-ml.txt
COPY . .
# Bake the embedding model into the image so the dense leg works offline.
RUN EMBED_CACHE_DIR=/app/.cache/models python -c "from triage.retrieval import FastEmbedEmbeddings as E;import os;E(cache_dir=os.environ['EMBED_CACHE_DIR']).embed_query('warm')"
RUN useradd -m app && mkdir -p /app/.cache && chown -R app /app/.cache
USER app
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')"
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
