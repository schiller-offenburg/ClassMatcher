#!/usr/bin/env bash
# Reicht eine Datei (ZIP mit der App oder die DMG) bei Apple zur Notarisierung
# ein, wartet auf das Ergebnis und heftet das Ticket an.
#
#   macos/notarisieren.sh <datei> [<anheft-ziel>]
#
# <anheft-ziel> ist das, woran das Ticket geheftet wird: bei einem ZIP die
# App daneben, bei einer DMG die DMG selbst (Standard: <datei>).
#
# Erwartet in der Umgebung: NOTARY_KEY_FILE (Pfad zur .p8), NOTARY_KEY_ID,
# NOTARY_ISSUER_ID. Wird die Datei nicht angenommen, druckt das Skript Apples
# Pruefprotokoll und bricht ab.
set -euo pipefail

DATEI="$1"
ZIEL="${2:-$1}"
AUTH=(--key "$NOTARY_KEY_FILE" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER_ID")

echo "Notarisierung: $(basename "$DATEI") wird eingereicht"
OUT=$(xcrun notarytool submit "$DATEI" "${AUTH[@]}" --wait --timeout 45m --output-format json) || true
echo "$OUT"
ID=$(printf '%s' "$OUT" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("id",""))' 2>/dev/null || true)
STATUS=$(printf '%s' "$OUT" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || true)

if [ -n "$ID" ]; then
  # Protokoll immer zeigen: bei Erfolg stehen dort ggf. Warnungen
  xcrun notarytool log "$ID" "${AUTH[@]}" || true
fi
if [ "$STATUS" != "Accepted" ]; then
  echo "::error::Notarisierung von $(basename "$DATEI") nicht angenommen (Status: ${STATUS:-unbekannt})"
  exit 1
fi

# Direkt nach der Annahme kennt Apples Ticket-Dienst das Ticket manchmal
# noch nicht: bis zu fuenf Versuche.
for i in 1 2 3 4 5; do
  if xcrun stapler staple "$ZIEL"; then
    xcrun stapler validate "$ZIEL"
    exit 0
  fi
  echo "Anheften fehlgeschlagen (Versuch $i), neuer Versuch in 20 s"
  sleep 20
done
echo "::error::Ticket liess sich nicht an $(basename "$ZIEL") heften"
exit 1
