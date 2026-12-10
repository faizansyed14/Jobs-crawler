# syntax=docker/dockerfile:1
# Build the React app, then serve it with nginx over HTTPS (also proxies /api).
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ENV VITE_API_BASE=/api
RUN npm run build

# Non-root nginx (uid 101). TLS cert is mounted read-only. Sign-in is checked
# by the API (UI_USERNAME / UI_PASSWORD in .env), not here.
FROM nginxinc/nginx-unprivileged:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8443
