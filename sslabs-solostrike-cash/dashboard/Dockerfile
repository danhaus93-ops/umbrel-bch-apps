# Node 24 is LTS until April 2028 (20 reached end of life in April 2026, 22
# ends in April 2027) and is what the test suite runs on.
FROM node:24-bookworm-slim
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
