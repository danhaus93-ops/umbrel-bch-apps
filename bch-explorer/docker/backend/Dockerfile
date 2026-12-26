# Re-authored for PUBLIC base images.
# Original base (builder+runtime): registry.melroy.org/melroy/docker-images/rust:1.100.0-node-26.13.1
# (its registry can't be reached from GitHub). That base = Node 26 + pnpm + Rust 1.100: we
# put it together from node:26 + rustup.
# Node.js 26.15.1: newer than the December 9 2026 security release (26.15.0; upstream's
# 26.13.1 is older), pinned by digest
FROM node:26.15.1-trixie@sha256:92161bd46fb90ae229ff170d73c37f231bb152f52d2264b72b8ac5d00c760f21 AS builder

ARG commitHash
ENV MEMPOOL_COMMIT_HASH=${commitHash}
ENV NODE_ENV=production

# pnpm as package.json asks for it (Node 26 no longer brings corepack), and Rust 1.100 for rust-gbt
RUN npm install -g pnpm@12.21.0 && \
    apt-get update && apt-get install -y --no-install-recommends curl build-essential ca-certificates && \
    curl https://sh.rustup.rs -sSf | sh -s -- -y --default-toolchain 1.100.0 --profile minimal && \
    rm -rf /var/lib/apt/lists/*
ENV PATH="/root/.cargo/bin:${PATH}"

WORKDIR /build

# main context is ./backend; these named contexts are supplied by the CI (--build-context)
COPY . .
COPY --from=backend . .
COPY --from=rustgbt . ../rust/
ENV FD=/build/rust-gbt

# Create the rust-gbt placeholder before preinstall (which builds + links the native module)
RUN mkdir rust-gbt

RUN pnpm preinstall
# pnpm caches install state here; deleting it forces re-linking of the freshly built rust-gbt binary.
RUN rm -rf node_modules/.pnpm-workspace-state-v1.json
RUN pnpm install --prod
RUN pnpm package

FROM node:26.15.1-trixie@sha256:92161bd46fb90ae229ff170d73c37f231bb152f52d2264b72b8ac5d00c760f21 AS runtime

ENV NODE_OPTIONS=--max-old-space-size=16384
ENV NODE_ENV=production

WORKDIR /backend

RUN chown 1000:1000 ./
COPY --from=builder --chown=1000:1000 /build/package ./package/
COPY --chown=1000:1000 explorer-config-template.json start.sh wait-for-it.sh ./
# Rename template to explorer-config.json
RUN mv explorer-config-template.json explorer-config.json

HEALTHCHECK --interval=40s --timeout=20s --start-period=40s --retries=5 \
  CMD node package/healthcheck.js

USER 1000

EXPOSE 8999

CMD ["/backend/start.sh"]
