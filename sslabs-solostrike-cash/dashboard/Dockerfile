# Node 24 is LTS until April 2028 (20 reached end of life in April 2026, 22
# ends in April 2027) and is what the test suite runs on.
# Node.js 24.24.0: the December 9 2026 security release, pinned by digest
FROM node:24.24.0-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202
WORKDIR /app
# 1.4.82: installed from the lockfile, so every build gets the same, audited
# versions (Express 4.22.3 with the body-parser and qs fixes) instead of
# whatever npm resolved that day.
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force
COPY server.js ./
COPY public ./public
EXPOSE 3000
CMD ["node", "server.js"]
