#!/usr/bin/env bash
# Deploy one immutable image. Every failure path ends with the site serving
# traffic again: the previous release is restored when one exists, and
# maintenance mode is always switched off before this script exits non-zero.
set -Eeuo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
: "${IMAGE:?IMAGE must be an immutable GHCR SHA tag}"
: "${APP_VERSION:?APP_VERSION must be the commit SHA}"
: "${APP_DOMAIN:?APP_DOMAIN must be the public hostname}"

env_file="env/production.env"
test -s "${env_file}" || { echo "Missing ${env_file}" >&2; exit 1; }

compose() {
  docker compose --env-file "${env_file}" -f compose.yaml "$@"
}

previous_image=""
if [[ -f .last-image ]]; then
  previous_image="$(<.last-image)"
fi
had_previous_metadata=0
if [[ -f .deployment.env ]]; then
  cp .deployment.env .previous-deployment.env
  chmod 600 .previous-deployment.env
  had_previous_metadata=1
fi

deployed=0
recover() {
  local status=$?
  trap - EXIT
  if [[ "${deployed}" -eq 1 || "${status}" -eq 0 ]]; then
    exit "${status}"
  fi
  # Recovery must run every step even if one of them fails.
  set +e
  echo "Deployment ${APP_VERSION} failed (exit ${status}); recovering." >&2
  compose logs --tail 150 web worker >&2
  if [[ -n "${previous_image}" ]]; then
    echo "Restoring the previous release ${previous_image}." >&2
    if [[ "${had_previous_metadata}" -eq 1 ]]; then
      cp .previous-deployment.env .deployment.env
      chmod 600 .deployment.env
    fi
    IMAGE="${previous_image}" compose up -d --no-deps web worker
  fi
  # maintenance.sh recreates web from .deployment.env, which now names the
  # restored release (or the failed one when no earlier release exists).
  ./maintenance.sh off || echo "Could not switch maintenance mode off." >&2
  exit "${status}"
}
trap recover EXIT
# An interrupted SSH session must still run the recovery above.
trap 'exit 130' HUP INT TERM

printf 'IMAGE=%q\nAPP_VERSION=%q\nAPP_DOMAIN=%q\n' \
  "${IMAGE}" "${APP_VERSION}" "${APP_DOMAIN}" > .deployment.env
chmod 600 .deployment.env

export IMAGE APP_VERSION APP_DOMAIN
compose pull
compose up -d --remove-orphans

web_live=0
for _ in $(seq 1 60); do
  web_id="$(compose ps -q web)"
  if [[ -n "${web_id}" ]] && docker exec "${web_id}" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=3)" >/dev/null 2>&1; then
    web_live=1
    break
  fi
  sleep 2
done
if [[ "${web_live}" -ne 1 ]]; then
  echo "New web image failed liveness." >&2
  exit 1
fi

# A worker is not operational merely because its Python process is alive. Its
# health file is refreshed only after a successful durable-queue heartbeat.
worker_ready=0
for _ in $(seq 1 60); do
  worker_id="$(compose ps -q worker)"
  worker_health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' "${worker_id}" 2>/dev/null || true)"
  if [[ "${worker_health}" == "healthy" ]]; then
    worker_ready=1
    break
  fi
  sleep 2
done
if [[ "${worker_ready}" -ne 1 ]]; then
  echo "New worker failed queue readiness." >&2
  exit 1
fi

./maintenance.sh off
for _ in $(seq 1 60); do
  web_id="$(compose ps -q web)"
  if [[ -n "${web_id}" ]] && docker exec "${web_id}" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/readyz', timeout=5)" >/dev/null 2>&1; then
    deployed=1
    printf '%s' "${IMAGE}" > .last-image
    docker image prune -f --filter 'until=168h' >/dev/null || true
    echo "Deployment ${APP_VERSION} is ready."
    exit 0
  fi
  sleep 2
done

echo "New release failed the final readiness check." >&2
exit 1
