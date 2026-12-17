FROM node:24-slim
ENV NODE_ENV=production HOME=/tmp
WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund

COPY . .

USER 1000:1000
EXPOSE 8000
CMD ["sh", "start.sh"]
