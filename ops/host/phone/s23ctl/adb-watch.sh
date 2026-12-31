#!/usr/bin/env bash
set -u
CTL="$(cd "$(dirname "$0")" && pwd)"
ADB="${ADB_BIN:-adb}"
TARGET_FILE="$CTL/adb-target"

if ! command -v "$ADB" >/dev/null 2>&1; then
  echo "adb fehlt"
  exit 0
fi

"$ADB" start-server >/dev/null 2>&1 || true

if [[ -s "$TARGET_FILE" ]]; then
  TARGET="$(head -n1 "$TARGET_FILE")"
  if [[ "$TARGET" =~ ^[a-zA-Z0-9_.:-]+$ ]]; then
    timeout 8 "$ADB" connect "$TARGET" >/dev/null 2>&1 || true
  fi
fi

if "$ADB" devices | awk 'NR>1 && $2=="device"{ok=1}END{exit !ok}'; then
  echo "S23/ADB-Verbindung vorhanden"
else
  echo "WARNUNG: Kein autorisiertes Android-Gerät erreichbar"
fi
