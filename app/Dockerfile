# The web app for people (see README.md):
#   docker build -t agent-app examples/adk-agents/app
# One process: the Node server serves the built UI and talks to the agent.
# Node runs the TypeScript server directly (type stripping, Node >= 22.18).

FROM node:22-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY tsconfig.json vite.config.ts ./
COPY web ./web
RUN npm run build

FROM node:22-slim
WORKDIR /app
ENV NODE_ENV=production STATIC_DIR=/app/dist PORT=3000
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force
COPY server ./server
COPY --from=build /app/dist ./dist
# The image's `node` user; the chart runs it read-only, without capabilities.
USER 1000
EXPOSE 3000
CMD ["node", "server/main.ts"]
