#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="yt-studio-mcp-20261228"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${HOME}/.config/mcp-youtube-studio"
CLIENT_DEST="${CONFIG_DIR}/client.json"
SRC_CLIENT="${1:-}"

mkdir -p "${CONFIG_DIR}"
chmod 700 "${CONFIG_DIR}"

if [[ -n "${SRC_CLIENT}" ]]; then
  if [[ ! -f "${SRC_CLIENT}" ]]; then
    echo "Blad: podany plik nie istnieje: ${SRC_CLIENT}" >&2
    exit 1
  fi
  cp "${SRC_CLIENT}" "${CLIENT_DEST}"
  chmod 600 "${CLIENT_DEST}"
  echo "Skopiowano plik klienta OAuth do ${CLIENT_DEST} (chmod 600)."
elif [[ ! -f "${CLIENT_DEST}" ]]; then
  LATEST="$(ls -t "${HOME}"/Downloads/client_secret_*.json 2>/dev/null | head -n 1 || true)"
  if [[ -n "${LATEST}" ]]; then
    cp "${LATEST}" "${CLIENT_DEST}"
    chmod 600 "${CLIENT_DEST}"
    echo "Skopiowano najnowszy plik z Pobranych: ${LATEST} -> ${CLIENT_DEST} (chmod 600)."
  else
    echo "Brak pliku ${CLIENT_DEST} ani ~/Downloads/client_secret_*.json." >&2
    echo "1. Skonfiguruj ekran zgody OAuth (Audience -> Test users):" >&2
    echo "   https://console.cloud.google.com/auth/overview?project=${PROJECT_ID}" >&2
    echo "2. Utworz klienta Desktop app i pobierz JSON:" >&2
    echo "   https://console.cloud.google.com/auth/clients/create?project=${PROJECT_ID}" >&2
    echo "3. Ponow: bash ${REPO_DIR}/setup.sh" >&2
    exit 1
  fi
fi

echo "--- Autoryzacja kanalu: osobisty ---"
python3 "${REPO_DIR}/autoryzuj.py" --kanal osobisty

echo "--- Autoryzacja kanalu: modelarnia ---"
python3 "${REPO_DIR}/autoryzuj.py" --kanal modelarnia

echo "--- Kontrola zdrowia i tokenow ---"
python3 "${REPO_DIR}/mcp_serwer.py" --health --sprawdz-token
