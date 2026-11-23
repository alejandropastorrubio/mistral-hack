FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libportaudio2 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.9.11 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project && uv pip install --python .venv fastapi pypdf 'psycopg[binary]>=3.2,<4'
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH="/app/src" MARX_EXTENDED_CLIP=1
COPY src src
COPY web web
COPY fixtures fixtures
COPY deploy/hclg/*.mp4 _local/video/
COPY deploy/hclg/*.json _local/sessions/
COPY deploy/hclg/start.sh .
CMD ["sh", "start.sh"]
