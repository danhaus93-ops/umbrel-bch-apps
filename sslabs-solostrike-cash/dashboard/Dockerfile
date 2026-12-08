# Node 24 is LTS until April 2028 (20 reached end of life in April 2026, 22
# ends in April 2027) and is what the test suite runs on.
FROM node:24-bookworm-slim
WORKDIR /app
COPY package.json ./
RUN npm install --omit=dev && npm cache clean --force
COPY server.js ./
COPY public ./public
EXPOSE 3000
CMD ["node", "server.js"]
