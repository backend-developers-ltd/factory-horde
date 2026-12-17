FROM docker.io/library/node:24-slim
WORKDIR /app
COPY package.json .
RUN npm install --omit=dev --no-audit --no-fund
COPY server.js .
USER node
CMD ["node", "server.js"]
