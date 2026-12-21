#!/bin/bash
# build_linux.sh – Baut die Linux-Fassung als einzelne Programmdatei
#   dist/Schiller-Klassen-Mixer
#
# Aufruf: ./build_linux.sh [python]
# Das Python braucht flask, pyinstaller und certifi; mit Pillow entsteht
# zusaetzlich ein quadratisches Symbol fuers Programmmenue (sonst nimmt die
# App das Logo).
set -euo pipefail
cd "$(dirname "$0")"

PY="${1:-python3}"
ROOT="$PWD"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/icon"
"$PY" - "$ROOT/static/logo.png" "$WORK/icon/schiller-klassen-mixer.png" <<'PYEOF' \
  || echo "Hinweis: ohne Pillow kein quadratisches Symbol"
import sys
from PIL import Image
src = Image.open(sys.argv[1]).convert("RGBA")
side = max(src.size)
square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
square.paste(src, ((side - src.width) // 2, (side - src.height) // 2))
square.resize((256, 256), Image.LANCZOS).save(sys.argv[2])
PYEOF

ICON_ARGS=()
if [ -f "$WORK/icon/schiller-klassen-mixer.png" ]; then
  ICON_ARGS=(--add-data "$WORK/icon:icon")
fi

# Programmname OHNE Versionsnummer, damit das Selbst-Update die eigene Datei
# ersetzt; die Version steht erst im Dateinamen auf der Homepage.
"$PY" -m PyInstaller --noconfirm --onefile --name Schiller-Klassen-Mixer \
  --distpath "$ROOT/dist" --workpath "$WORK/build" --specpath "$WORK" \
  --add-data "$ROOT/static:static" \
  --add-data "$ROOT/app.py:." \
  --add-data "$ROOT/matcher.py:." \
  --add-data "$ROOT/update.py:." \
  "${ICON_ARGS[@]}" \
  --collect-data certifi \
  "$ROOT/launcher.py"

echo "fertig: dist/Schiller-Klassen-Mixer ($(grep -m1 '^APP_VERSION' app.py))"
