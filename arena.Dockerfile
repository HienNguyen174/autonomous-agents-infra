FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN pip install --no-cache-dir fastapi uvicorn

WORKDIR /app
RUN mkdir -p /app/data && ln -s /app/data/board.json /app/board.json
COPY ./arena.py /app/arena.py

EXPOSE 8080
CMD ["uvicorn", "arena:app", "--host", "0.0.0.0", "--port", "8080"]
