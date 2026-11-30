FROM python:3.11-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/root/.local/share/solana/install/active_release/bin:${PATH}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl git cron util-linux ca-certificates bzip2 procps libatomic1 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    openai playwright playwright-stealth requests fastapi uvicorn python-dotenv

RUN playwright install chromium --with-deps

RUN sh -c "$(curl -sSfL https://release.anza.xyz/stable/install)" || true

RUN curl --fail --location --retry 3 \
        https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 \
        --output /usr/local/bin/cloudflared \
    && chmod +x /usr/local/bin/cloudflared \
    && cloudflared --version

COPY ./entrypoint.sh /usr/local/bin/agent-entrypoint.sh
RUN chmod 0755 /usr/local/bin/agent-entrypoint.sh

WORKDIR /workspace
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/agent-entrypoint.sh"]
