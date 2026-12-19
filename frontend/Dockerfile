# syntax=docker/dockerfile:1.7
# Frontend image: the Vite build served by unprivileged nginx on :8080. The same image runs in dev, qa, staging and
# production: the bundle calls the API on its own origin (the ALB routes /api, /ws, /webhooks to FastAPI) and the
# per-environment, non-secret settings come from /runtime-config.js, which Kubernetes mounts from a ConfigMap.
ARG NODE_IMAGE=node:22.24.0-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:1.29.8-alpine@sha256:0c79d56aee561a1d81c63f00eee5fb5fe29279560cdc55e91425133104c7fbe6

FROM ${NODE_IMAGE} AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# No VITE_* variables: production builds never contain environment URLs or demo credentials (.env.development is only
# read by the dev server).
RUN npm run build

FROM ${NGINX_IMAGE}
COPY nginx/default.conf /etc/nginx/conf.d/default.conf
COPY nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --from=build /src/dist /usr/share/nginx/html
# Security fixes published after the base image was built (the base stays pinned by digest; CI scans the result), and
# the image's user (uid 101) must not be able to change what it serves.
USER root
RUN apk upgrade --no-cache \
    && chown -R root:root /usr/share/nginx/html \
    && chmod -R a+rX,go-w /usr/share/nginx/html
USER 101
EXPOSE 8080
# nginx stops gracefully on SIGQUIT (finishes in-flight requests); the base image already sets STOPSIGNAL SIGQUIT.
