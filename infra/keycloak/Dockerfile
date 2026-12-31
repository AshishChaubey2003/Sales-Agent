# Production Keycloak: `kc.sh build` runs here, so the server starts with `--optimized`.
# Development still uses the plain image and `start-dev` (compose.yaml).
FROM python:3.11-slim AS realm
COPY infra/keycloak/realm-export.json infra/keycloak/render_realm.py /realm/
RUN python /realm/render_realm.py /realm/realm-export.json /realm/sales-agent-realm.json

FROM quay.io/keycloak/keycloak:26.8.4 AS build
ENV KC_DB=postgres KC_HEALTH_ENABLED=true KC_HTTP_RELATIVE_PATH=/kc KC_CACHE=local
RUN /opt/keycloak/bin/kc.sh build

FROM quay.io/keycloak/keycloak:26.8.4
COPY --from=build /opt/keycloak/ /opt/keycloak/
COPY --from=realm /realm/sales-agent-realm.json /opt/keycloak/data/import/sales-agent-realm.json
ENV KC_DB=postgres KC_HEALTH_ENABLED=true KC_HTTP_RELATIVE_PATH=/kc KC_CACHE=local
# The base image's own non-root user (uid 1000) and entrypoint (kc.sh) stay.
