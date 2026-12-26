FROM node:24.22.1-bookworm-slim@sha256:be8204d4bd327363357f532187b752ff62759c31bedf98e9e18fc08c9cbd605c AS base
WORKDIR /app
RUN npm install --global pnpm@12.6.0
COPY package.json pnpm-lock.yaml ./

FROM base AS build
RUN pnpm install --frozen-lockfile
COPY vite.config.ts tsconfig.json index.html ./
COPY src src
RUN pnpm run build

FROM base AS runtime
RUN pnpm install --prod --frozen-lockfile
COPY --from=build /app/dist dist
COPY server/index.mjs server/
ENV HOST=0.0.0.0 PORT=3000 NODE_ENV=production
USER node
EXPOSE 3000
CMD ["node", "server/index.mjs"]
