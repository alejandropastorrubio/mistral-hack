# syntax=docker/dockerfile:1
# Arco single-tenant pilot image (Render paid plan with a disk, or a VPS with docker compose).
# Build from the repo root:  docker build -f deploy/pilot/Dockerfile -t arco-pilot .
#
# Only the files the server needs are copied, never .env or _local/ (client data and keys stay out
# of the image). All state lives under /app/_local, which must be a persistent disk or volume
# (Render disk, compose named volume). No VOLUME instruction on purpose: it would silently give a
# plain `docker run` an anonymous volume, and the entrypoint's "is this a real disk" check would pass.
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.12.0 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.12

# A fixed non-root user; the entrypoint fixes disk ownership as root and then drops to it.
RUN useradd --system --uid 10001 --create-home --home-dir /home/arco arco \
 && mkdir -p /app/_local \
 && chown -R arco:arco /app

WORKDIR /app
USER arco

# Dependencies first (cached until the lock changes). pyaudio is skipped as on Render: it needs
# PortAudio headers and only serves the local microphone helper, not the web server.
COPY --chown=arco:arco pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-install-package pyaudio

COPY --chown=arco:arco src ./src
COPY --chown=arco:arco web ./web
COPY --chown=arco:arco deploy/render/sessions ./deploy/render/sessions
COPY --chown=arco:arco deploy/render/media ./deploy/render/media
# Editable install (uv's default) keeps despatch's ROOT at /app, so _local resolves to /app/_local.
RUN uv sync --frozen --no-install-package pyaudio \
 && .venv/bin/python -c "import static_ffmpeg; static_ffmpeg.add_paths()"

USER root
# Scripts that root runs live outside the arco-owned /app tree, so the app user cannot edit them.
COPY deploy/pilot/entrypoint.sh deploy/pilot/arco_data.py /usr/local/lib/arco/
# Render SSH needs ~/.ssh (0700) for the user it logs in as (root here).
RUN ln -s /usr/local/lib/arco/arco_data.py /usr/local/bin/arco-data \
 && install -d -m 700 /root/.ssh
ENV PATH="/app/.venv/bin:$PATH" \
    DESPATCH_HOST=0.0.0.0 \
    DESPATCH_PORT=10000 \
    PORT=10000
EXPOSE 10000

# Liveness from inside the container: loopback requests without X-Forwarded-For pass the access
# gate, so this needs no password. It proves the process and the in-memory hub answer.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD /usr/local/bin/python3 -I -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:10000/hub/state?session=__healthcheck__', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/usr/local/lib/arco/entrypoint.sh"]
CMD ["python", "-m", "despatch.live"]
