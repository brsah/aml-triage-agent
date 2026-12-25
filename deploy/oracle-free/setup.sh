#!/usr/bin/env bash
# One-command setup of the public Argus demo on an Oracle Cloud Always Free Ubuntu VM (Arm).
# Works the same on any Ubuntu 24.04 VM with >= 16 GB RAM (for example a Google Cloud trial VM).
# Safe to re-run: secrets are generated once, the seed never repeats work.
#   APP_DOMAIN=argus-demo.duckdns.org API_DOMAIN=argus-demo-api.duckdns.org ./setup.sh
set -euo pipefail
cd "$(dirname "$0")"

# 1. Docker (Ubuntu packages; no third-party repositories).
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  sudo apt-get update
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    docker.io docker-compose-v2 iptables-persistent openssl
  sudo usermod -aG docker "$USER"
fi
DOCKER="docker"
docker info >/dev/null 2>&1 || DOCKER="sudo docker" # group change applies at next login

# 2. Oracle's Ubuntu images reject inbound traffic except SSH in iptables, in addition to
#    the VCN security list: open HTTP/HTTPS (the security list is opened in the console).
for rule in "tcp 80" "tcp 443" "udp 443"; do
  read -r proto port <<<"$rule"
  sudo iptables -C INPUT -p "$proto" --dport "$port" -j ACCEPT 2>/dev/null \
    || sudo iptables -I INPUT -p "$proto" --dport "$port" -j ACCEPT
done
sudo netfilter-persistent save >/dev/null

# 3. Secrets, generated once into .env (git-ignored, readable only by you).
if [ ! -f .env ]; then
  : "${APP_DOMAIN:?set APP_DOMAIN, e.g. APP_DOMAIN=argus-demo.duckdns.org}"
  : "${API_DOMAIN:?set API_DOMAIN, e.g. API_DOMAIN=argus-demo-api.duckdns.org}"
  rand() { openssl rand -hex "$1"; }
  umask 077
  cat > .env <<EOF
APP_DOMAIN=${APP_DOMAIN}
API_DOMAIN=${API_DOMAIN}
POSTGRES_PASSWORD=$(rand 24)
RABBITMQ_PASSWORD=$(rand 24)
ARGUS_JWT_SECRET=$(rand 32)
ARGUS_BOOTSTRAP_ADMIN_PASSWORD=$(rand 12)
ARGUS_DEMO_USERNAME=demo
ARGUS_DEMO_PASSWORD=${ARGUS_DEMO_PASSWORD:-demo-$(rand 6)}
ARGUS_LLM_MODEL=qwen2.5:3b
EOF
  echo "wrote $(pwd)/.env"
fi
set -a; . ./.env; set +a

# 4. Build for this machine's CPU (Arm on Oracle, x86 elsewhere) and start everything.
# api, worker and migrate share one backend image: build it once (parallel builds of the same
# image collide while pulling base layers), plus the frontend.
$DOCKER compose build migrate frontend
$DOCKER compose up -d
until $DOCKER compose exec -T ollama ollama list >/dev/null 2>&1; do sleep 2; done
$DOCKER compose exec -T ollama ollama pull "$ARGUS_LLM_MODEL"

# 5. Documents + first admin, then demo data. CPU-only investigations take a while.
# Values are passed explicitly: `sudo docker` would not see this shell's environment.
$DOCKER compose run --rm \
  -e ARGUS_BOOTSTRAP_ADMIN_PASSWORD="$ARGUS_BOOTSTRAP_ADMIN_PASSWORD" api argus bootstrap
$DOCKER compose run --rm -e ARGUS_DEMO_USERNAME="$ARGUS_DEMO_USERNAME" \
  -e ARGUS_DEMO_PASSWORD="$ARGUS_DEMO_PASSWORD" api argus demo-seed

cat <<EOF

Argus demo is up.
  Dashboard : https://${APP_DOMAIN}
  API health: https://${API_DOMAIN}/health
  Demo login (read-only, one click on the sign-in page): ${ARGUS_DEMO_USERNAME} / ${ARGUS_DEMO_PASSWORD}
  Admin login: admin / password in $(pwd)/.env (ARGUS_BOOTSTRAP_ADMIN_PASSWORD)
EOF
