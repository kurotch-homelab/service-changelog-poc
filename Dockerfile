FROM node:22-bookworm-slim
LABEL org.opencontainers.image.source="https://github.com/kurotch-homelab/service-changelog-poc"
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o node -g node -m 0700 /data
WORKDIR /app
COPY discord_delivery.py monitor.py html_source.py rollout.py services.json fixture.json ./
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/monitor
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["/usr/local/bin/monitor"]
CMD ["--dry-run"]
