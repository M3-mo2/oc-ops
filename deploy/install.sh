#!/usr/bin/env bash
# Install the systemd user units for the oc-ops bridge and Telegram bot.
set -euo pipefail

ROOT="${OCOPS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
ENV_FILE="${HOME}/.ocops/env"

mkdir -p "$UNIT_DIR" "${HOME}/.ocops"

for unit in ocops-bridge.service ocops-bot.service; do
  sed "s|%h/oc-ops|${ROOT}|g" "${ROOT}/deploy/${unit}" > "${UNIT_DIR}/${unit}"
done

if [ ! -f "$ENV_FILE" ]; then
  install -m 600 "${ROOT}/deploy/env.example" "$ENV_FILE"
  echo "Created ${ENV_FILE} from deploy/env.example - edit it before starting the services."
fi

systemctl --user daemon-reload
systemctl --user enable ocops-bridge.service ocops-bot.service

echo "Enabled ocops-bridge.service and ocops-bot.service."
echo "Start them with: systemctl --user start ocops-bridge ocops-bot"
