# syntax=docker/dockerfile:1
#
# Frontend image for the isolated E2E stack (M1-14b): production BUILD served by
# `vite preview`. It is separate from frontend/Dockerfile (development server
# with HMR) and is built from the frontend source with the frontend directory as
# build context (see docker-compose.e2e.yml).
#
# `vite preview` is a preview tool, not a production server: acceptable for test
# use only. It listens on loopback inside its own network namespace and proxies
# /api to the API service (preview inherits server.proxy from vite.config.ts).
FROM node:22-slim
WORKDIR /app
# The unprivileged `node` user owns the tree: Vite writes a temporary file under
# node_modules when it loads vite.config.ts.
RUN chown node:node /app
USER node
COPY --chown=node:node package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY --chown=node:node . .
RUN npm run build
ENV NODE_ENV=production
EXPOSE 4173
CMD ["./node_modules/.bin/vite", "preview", "--host", "127.0.0.1", "--port", "4173", "--strictPort"]
