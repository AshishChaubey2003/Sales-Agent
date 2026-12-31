# Production web image: both frontends built for one hostname, served by Caddy.
# Every build argument is public (it ends up in the browser). No secret goes here.
FROM node:22-slim AS build
WORKDIR /src

COPY frontend/admin-dashboard/package.json frontend/admin-dashboard/package-lock.json admin-dashboard/
RUN cd admin-dashboard && npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/customer-chat/package.json frontend/customer-chat/package-lock.json customer-chat/
RUN cd customer-chat && npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/admin-dashboard admin-dashboard
COPY frontend/customer-chat customer-chat

ARG PUBLIC_HOST
ARG CHAT_TENANT_ID=
ARG CHAT_PUBLIC_KEY=
ARG CHAT_VOICE_LANG=en-IN

# check:bundle fails the build on a secret name, a Groq key shape or a localhost URL.
RUN test -n "$PUBLIC_HOST" \
    && cd admin-dashboard \
    && VITE_OIDC_ISSUER="https://$PUBLIC_HOST/kc/realms/sales-agent" \
       VITE_API_BASE_URL=/api \
       VITE_TENANT_ID="$CHAT_TENANT_ID" \
       VITE_WIDGET_SCRIPT_URL="https://$PUBLIC_HOST/widget.js" \
       VITE_WIDGET_API_URL="https://$PUBLIC_HOST/api" \
       npm run build \
    && npm run check:bundle

# Before the first tenant exists the tenant id and key are empty. The chat page then
# says what is missing; rebuild this image once they are set (runbook, step 13).
RUN cd customer-chat \
    && VITE_API_BASE_URL="https://$PUBLIC_HOST/api" \
       VITE_TENANT_ID="$CHAT_TENANT_ID" \
       VITE_PUBLIC_KEY="$CHAT_PUBLIC_KEY" \
       VITE_VOICE_LANG="$CHAT_VOICE_LANG" \
       npm run build \
    && npm run check:bundle

FROM caddy:2.11.9-alpine
# Security fixes that are newer than the base image.
RUN apk upgrade --no-cache \
    && addgroup -S -g 10001 web && adduser -S -D -H -u 10001 -G web web \
    && mkdir -p /data/caddy /config/caddy \
    && chown -R web:web /data /config
COPY infra/caddy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /src/admin-dashboard/dist /srv/admin
COPY --from=build /src/customer-chat/dist /srv/chat
COPY --from=build /src/customer-chat/dist-widget /srv/widget
# A broken Caddyfile must fail here, not on the server.
RUN PUBLIC_HOST=build-check.example.test caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile \
    && rm -rf /data/caddy/* /config/caddy/* && chown -R web:web /data /config
USER web
