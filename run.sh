#!/bin/bash
set -e
cd "$(dirname "$0")"

# Virtual Environment anlegen falls nicht vorhanden
if [ ! -d ".venv" ]; then
    echo "Erstelle Virtual Environment…"
    python3 -m venv .venv
fi

# Aktivieren
source .venv/bin/activate

# Flask installieren falls nicht vorhanden
if ! python3 -c "import flask" 2>/dev/null; then
    echo "Installiere Flask…"
    pip install -q flask
fi

echo ""
echo "╔══════════════════════════════════════╗"
echo "║        ClassMatcher startet          ║"
echo "╠══════════════════════════════════════╣"
echo "║  → http://localhost:5001             ║"
echo "║  Browser öffnet sich gleich          ║"
echo "║  Beenden mit Ctrl+C                  ║"
echo "╚══════════════════════════════════════╝"
echo ""

# Browser öffnen (nach kurzer Verzögerung)
if command -v xdg-open >/dev/null 2>&1; then OPEN=xdg-open; else OPEN=open; fi
(sleep 1.2 && "$OPEN" "http://localhost:5001") &

python3 app.py
