# syntax=docker/dockerfile:1
# TraceGuard web dashboard: Vite build, served by unprivileged nginx on port 8080.
#
#   docker build -t traceguard-web:dev web/
#   docker run --rm -p 127.0.0.1:8080:8080 --read-only --tmpfs /tmp traceguard-web:dev
#
# Endpoints are not baked in: mount /usr/share/nginx/html/config.json (schema in
# public/config.example.json). Without it the dashboard opens in Recorded mode.
# Runs as any non-root uid (e.g. 10001) with a read-only root filesystem and an emptyDir at /tmp.

# Base images pinned by version and digest (docker buildx imagetools inspect, 2026-12-19).
ARG NODE_IMAGE=node:24.24.0-alpine3.24@sha256:0a86784c21bbebb1d901d01fcfb06659da580c0d7e81a712d93e4fa2fb3a89f0
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:1.30.6-alpine3.24@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03

FROM ${NODE_IMAGE} AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# A stray public/config.json must not end up in the image: config is a deployment concern.
RUN npm run build && rm -f dist/config.json

FROM ${NGINX_IMAGE}
ARG VERSION=0.0.0-dev
ARG REVISION=unknown
ARG CREATED=unknown
ARG SOURCE=https://github.com/adityasystems99/TraceGuard
# the repository has no LICENSE file yet
ARG LICENSES=NOASSERTION
LABEL org.opencontainers.image.title="traceguard-web" \
      org.opencontainers.image.description="TraceGuard control-room dashboard (static SPA on nginx)" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}" \
      org.opencontainers.image.source="${SOURCE}" \
      org.opencontainers.image.licenses="${LICENSES}"

USER root
# nginx security fix. The pinned base ships nginx.org's nginx 1.30.6-r1, vulnerable to
# CVE-2026-113425, -118899, -121810, -123007, -123633 and -123634 (nginx.org advisories:
# "Not vulnerable: 1.30.7+"). No official nginx-unprivileged image with 1.30.7+ exists yet, so the
# official Alpine 3.24 main package is installed instead: nginx 1.30.9-r0, built from the
# unmodified, signed nginx.org 1.30.9 tarball; Alpine's security tracker lists all six as fixed
# in 1.30.7-r0. Its four dynamic modules are 1.30.6 builds pinned in /etc/apk/world and would
# block the upgrade; neither the base config nor TraceGuard's config loads them, so they are
# removed. apk keeps the image's unprivileged nginx.conf (pid and temp paths in /tmp); the
# package's own default is dropped. Check with scripts/ci/check_nginx_patch.py and return to an
# official image once one passes. The version check makes the build fail if the pin changes.
RUN apk del --no-cache nginx-module-geoip nginx-module-image-filter nginx-module-njs nginx-module-xslt \
 && apk add --no-cache "nginx=1.30.9-r0" \
 && rm -f /etc/nginx/nginx.conf.apk-new \
 && nginx -v 2>&1 | grep -qx "nginx version: nginx/1.30.9"
# Pick up fixed Alpine packages (busybox, openssl, zlib, ...) published after the pinned base image.
RUN apk upgrade --no-cache
# Render the server config into /tmp (writable emptyDir) instead of /etc/nginx/conf.d, so the
# root filesystem can be read-only. The pid and temp paths of this image are already in /tmp.
RUN sed -i 's#include /etc/nginx/conf.d/\*\.conf;#include /tmp/nginx/conf.d/*.conf;#' /etc/nginx/nginx.conf \
 && grep -q 'include /tmp/nginx/conf.d/\*.conf;' /etc/nginx/nginx.conf \
 && rm -f /etc/nginx/conf.d/default.conf \
 && mkdir -p /etc/nginx/templates \
 && printf '#!/bin/sh\nset -e\nmkdir -p /tmp/nginx/conf.d\n' > /docker-entrypoint.d/05-traceguard-tmp.sh \
 && chmod 0755 /docker-entrypoint.d/05-traceguard-tmp.sh
COPY --chmod=0644 nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
USER 101

ENV NGINX_ENVSUBST_OUTPUT_DIR=/tmp/nginx/conf.d \
    NGINX_ENVSUBST_FILTER=^TG_WEB_ \
    TG_WEB_CONNECT_SRC=""
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
# Alpine's nginx build compiles in a startup error log under /var/lib/nginx (mode 0750, owned by
# nginx), which the non-root user cannot open, so every start logged an [alert]. -e uses the path
# the previous nginx.org build used (a symlink to stderr); the base entrypoint still runs because
# the command starts with "nginx".
CMD ["nginx", "-e", "/var/log/nginx/error.log", "-g", "daemon off;"]
