#!/usr/bin/env python3
"""Probe mit dem echten Linux-Programm (PyInstaller-Onefile), fuer die CI
und zum Nachpruefen von Hand:

  python3 -I tests/linux_update_probe.py <A> <B>

A ist der normale Build, B ein zweiter Build mit APP_VERSION 99.0.0.
Alles laeuft in einem Wegwerf-Ordner mit eigenem HOME, Port 5001 muss frei
sein. Geprueft wird:
- A meldet per --version seine Version, startet und antwortet auf HTTP
- der Browser bekommt eine Umgebung ohne den Bibliotheksordner der App
- der Menueeintrag entsteht im HOME
- /api/check-update meldet auto_install und die Version vom Server
- das Update laeuft mit der Umgebung der laufenden App: B ersetzt A, die
  laufende App arbeitet weiter, der naechste Start ist B
- abgelehnt werden falsche Pruefsumme, falsche Version, kaputte Datei
"""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import update  # noqa: E402

NAME = "Schiller-Klassen-Mixer"
B_VERSION = "99.0.0"
BASE = "http://127.0.0.1:5001"
failures = []


def check(ok, text):
    print(("  ok    " if ok else "  FEHLER ") + text, flush=True)
    if not ok:
        failures.append(text)
    return ok


def get(path, timeout=5):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def wait_for_server(proc, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            return None
        try:
            return json.loads(get("/api/version", 2)[1])["version"]
        except Exception:
            time.sleep(0.3)
    return None


def wait_port_free(seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        try:
            get("/api/version", 1)
            time.sleep(0.3)
        except Exception:
            return True
    return False


def stop(proc):
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
    wait_port_free()


def app_env_of(program):
    """Start-Umgebung des Python-Prozesses der laufenden App (der Kind-
    prozess des Bootloaders, erkennbar am LD_LIBRARY_PATH auf _MEI...)."""
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            if Path(f"/proc/{pid}/exe").resolve() != program.resolve():
                continue
            raw = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            continue
        env = dict(kv.split("=", 1) for kv in raw.decode().split("\0") if "=" in kv)
        if "_MEI" in env.get("LD_LIBRARY_PATH", ""):
            return env
    return None


def version_of(program):
    out = subprocess.run([str(program), "--version"], capture_output=True,
                         text=True, timeout=60,
                         env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    return out.stdout.strip() if out.returncode == 0 else f"rc={out.returncode}"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    a_src, b_src = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    a_version = version_of(a_src)
    print(f"A = {a_src} ({a_version}), B = {b_src} ({version_of(b_src)})")
    check(update._parse_version(a_version) != (), "A meldet per --version eine Version")
    check(version_of(b_src) == B_VERSION, f"B meldet {B_VERSION}")
    if not wait_port_free(2):
        print("Port 5001 ist belegt, Abbruch.")
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="classmatcher-linux-probe-"))
    proc = None
    try:
        home = tmp / "home"
        home.mkdir()
        bindir = tmp / "bin"
        bindir.mkdir()
        program = bindir / NAME
        shutil.copy2(a_src, program)
        browser = tmp / "browser.sh"
        browser.write_text('#!/bin/sh\nenv > "$(dirname "$0")/browser-env.txt"\n')
        browser.chmod(0o755)

        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("_PYI_", "PYINSTALLER_"))}
        env.update(HOME=str(home), BROWSER=str(browser))
        proc = subprocess.Popen([str(program)], env=env, cwd=tmp,
                                stdout=open(tmp / "app.log", "w"),
                                stderr=subprocess.STDOUT)
        check(wait_for_server(proc) == a_version, f"A startet und meldet {a_version}")

        # Browser: wird gestartet, ohne den Bibliotheksordner der App.
        benv = tmp / "browser-env.txt"
        for _ in range(50):
            if benv.exists() and benv.stat().st_size:
                break
            time.sleep(0.1)
        lines = benv.read_text().splitlines() if benv.exists() else []
        check(bool(lines), "Browser wurde gestartet")
        ld = [x for x in lines if x.startswith("LD_LIBRARY_PATH=")]
        check(not any("_MEI" in x for x in ld),
              f"Browser ohne _MEI im LD_LIBRARY_PATH ({ld or 'nicht gesetzt'})")

        # Menueeintrag
        entry = home / ".local/share/applications/schiller-klassen-mixer.desktop"
        for _ in range(50):
            if entry.exists():
                break
            time.sleep(0.1)
        text = entry.read_text() if entry.exists() else ""
        check(f'Exec="{program}"' in text, "Menueeintrag zeigt auf das Programm")
        icon = [x[5:] for x in text.splitlines() if x.startswith("Icon=")]
        check(bool(icon) and Path(icon[0]).is_file(), "Symbol liegt im HOME")

        # Update-Pruefung gegen den Server
        try:
            info = json.loads(get("/api/check-update", 30)[1])
        except Exception as e:  # noqa: BLE001
            info = {"error": str(e)}
        print(f"        check-update: {info}")
        check(info.get("auto_install") is True, "auto_install fuer beschreibbaren Ordner")
        check(bool(info.get("latest")), "Server liefert die aktuelle Version")

        # Update mit der Umgebung der laufenden App
        app_env = app_env_of(program)
        check(app_env is not None, "Umgebung der laufenden App gefunden")
        if app_env:
            bare = subprocess.run([str(b_src), "--version"], capture_output=True,
                                  text=True, timeout=60, env=app_env)
            print(f"        zum Vergleich B ohne Reset in App-Umgebung: "
                  f"rc={bare.returncode} {bare.stdout.strip()!r}")
            saved = dict(os.environ)
            os.environ.clear()
            os.environ.update(app_env)
            sys.frozen = True
            try:
                res = update.download_linux_update(
                    b_src.as_uri(), expected_sha256=sha(b_src), binary=program,
                    current_version=a_version, latest=B_VERSION)
            finally:
                del sys.frozen
                os.environ.clear()
                os.environ.update(saved)
            check(res == {"ok": True, "installed": True, "path": str(program)},
                  f"Update eingespielt: {res}")
        check(sha(program) == sha(b_src), "am Programmpfad liegt jetzt B")
        check(sorted(p.name for p in bindir.iterdir()) == [NAME],
              "kein Zwischenordner uebrig")
        try:
            status, _ = get("/", 5)
            v = json.loads(get("/api/version", 5)[1])["version"]
        except Exception as e:  # noqa: BLE001
            status, v = None, str(e)
        check(status == 200 and v == a_version,
              f"laufende App arbeitet weiter ({status}, {v})")

        stop(proc)
        proc = subprocess.Popen([str(program)], env=env, cwd=tmp,
                                stdout=open(tmp / "app2.log", "w"),
                                stderr=subprocess.STDOUT)
        check(wait_for_server(proc) == B_VERSION, f"naechster Start meldet {B_VERSION}")
        stop(proc)
        proc = None

        # Ablehnungen
        def attempt(label, src, expected_sha, latest):
            folder = tmp / label
            folder.mkdir()
            target = folder / NAME
            shutil.copy2(a_src, target)
            res = update.download_linux_update(
                Path(src).as_uri(), expected_sha256=expected_sha, binary=target,
                current_version=a_version, latest=latest)
            check(res.get("ok") is False and sha(target) == sha(a_src)
                  and sorted(p.name for p in folder.iterdir()) == [NAME],
                  f"{label}: abgelehnt, alte Datei unberuehrt")

        attempt("falsche-pruefsumme", b_src, "0" * 64, B_VERSION)
        attempt("falsche-version", b_src, sha(b_src), "98.0.0")
        broken = tmp / "kaputt"
        broken.write_bytes(b_src.read_bytes()[: b_src.stat().st_size // 2])
        attempt("kaputte-datei", broken, sha(broken), B_VERSION)
    finally:
        if proc is not None:
            stop(proc)
        for log in ("app.log", "app2.log"):
            if failures and (tmp / log).exists():
                print(f"--- {log}\n{(tmp / log).read_text()[-3000:]}")
        shutil.rmtree(tmp, ignore_errors=True)

    print("alles ok" if not failures else f"{len(failures)} Fehler")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
