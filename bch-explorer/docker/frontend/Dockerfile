# Re-authored for PUBLIC base images.
# Original builder base: registry.melroy.org/melroy/docker-images/debian-pnpm:26.13.1-trixie
# (its registry can't be reached from GitHub).
# Node.js 26.15.1: newer than the December 9 2026 security release (26.15.0; upstream's
# 26.13.1 is older), pinned by digest
# (built on the machine's own processor: the web page is the same for all of them)
FROM --platform=$BUILDPLATFORM node:26.15.1-trixie@sha256:92161bd46fb90ae229ff170d73c37f231bb152f52d2264b72b8ac5d00c760f21 AS builder

ARG commitHash
ENV DOCKER_COMMIT_HASH=${commitHash}
ENV CYPRESS_INSTALL_BINARY=0
ENV NODE_ENV=production
ENV SKIP_SYNC=1

# pnpm as package.json asks for it (Node 26 no longer brings corepack)
RUN npm install -g pnpm@12.21.0

WORKDIR /build
COPY . .
RUN apt-get update && apt-get install -y --no-install-recommends build-essential rsync && rm -rf /var/lib/apt/lists/*
RUN cp explorer-frontend-config.sample.json explorer-frontend-config.json
RUN pnpm install
RUN pnpm build

FROM nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8

WORKDIR /patch

COPY entrypoint.sh .
COPY wait-for .
COPY --from=builder /build/dist/explorer /var/www/explorer
COPY nginx.conf /etc/nginx/
COPY nginx-explorer.conf explorer-api.conf /etc/nginx/conf.d/

RUN chmod +x /patch/entrypoint.sh
RUN chmod +x /patch/wait-for

RUN chown -R 1000:1000 /patch && chmod -R 755 /patch && \
        chown -R 1000:1000 /var/cache/nginx && \
        chown -R 1000:1000 /var/log/nginx && \
        chown -R 1000:1000 /etc/nginx/nginx.conf && \
        chown -R 1000:1000 /etc/nginx/conf.d && \
        chown -R 1000:1000 /var/www/explorer

RUN touch /var/run/nginx.pid && \
        chown -R 1000:1000 /var/run/nginx.pid

USER 1000

ENTRYPOINT ["/patch/entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
