# syntax=docker/dockerfile:1.7
# Argus dashboard: static build served by unprivileged nginx (port 8080, non-root).
FROM node:26-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
ARG VITE_API_URL=http://localhost:8000
# Public demo builds only (deploy/oracle-free): read-only login behind the "Use demo login" button.
ARG VITE_DEMO_USERNAME=""
ARG VITE_DEMO_PASSWORD=""
ENV VITE_API_URL=${VITE_API_URL} \
    VITE_DEMO_USERNAME=${VITE_DEMO_USERNAME} \
    VITE_DEMO_PASSWORD=${VITE_DEMO_PASSWORD}
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.31-alpine AS runtime
# Apply Alpine security fixes released after the base tag was built.
USER root
RUN apk upgrade --no-cache
ARG VITE_API_URL=http://localhost:8000
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
ENV API_ORIGIN=${VITE_API_URL}
USER 101
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
