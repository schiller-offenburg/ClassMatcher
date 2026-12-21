#!/usr/bin/env python3
"""Probe des stillen Mac-Updates mit den echten Werkzeugen (nur macOS).

Spielt den ganzen Ablauf in einem Wegwerf-Ordner durch, mit einer echten,
vom Schulteam signierten DMG: App "installieren" (als aeltere Version
markiert), Update bereitlegen, beim "Start" atomar tauschen, zurueckholen,
erneut tauschen, aufraeumen. Gegenproben: nicht neuere Version, eine
manipulierte Kopie und eine DMG mit fremder Signatur duerfen nie
eingespielt werden.

  python3 -I tests/mac_update_probe.py Schiller-Klassen-Mixer-vX.Y.Z.dmg

Exit 0 = alles ok. /Applications bleibt unberuehrt.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import update  # noqa: E402

fehler = 0


def check(ok, text):
    global fehler
    print(("  ok    " if ok else "  FEHLER ") + text)
    if not ok:
        fehler += 1


def install_from_dmg(dmg: Path, apps: Path) -> Path:
    mp = Path(tempfile.mkdtemp(prefix="probe-mnt-"))
    subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen",
                    "-mountpoint", str(mp), str(dmg)], check=True,
                   capture_output=True)
    try:
        bundle = apps / update.MAC_APP_NAME
        subprocess.run(["ditto", str(mp / update.MAC_APP_NAME), str(bundle)],
                       check=True)
    finally:
        subprocess.run(["hdiutil", "detach", str(mp), "-force"],
                       capture_output=True)
        mp.rmdir()
    return bundle


def main() -> int:
    if sys.platform != "darwin" or len(sys.argv) != 2:
        print(__doc__)
        return 2
    dmg = Path(sys.argv[1]).resolve()
    work = Path(tempfile.mkdtemp(prefix="classmatcher-probe-"))
    try:
        apps = work / "Apps"
        apps.mkdir()
        bundle = install_from_dmg(dmg, apps)
        upd = update._mac_update_dir(bundle)
        exe = bundle / "Contents" / "MacOS" / "Schiller-Klassen-Mixer"
        print(f"Probe in {work}")
        echte_version = ".".join(map(str, update._bundle_version(bundle)))
        check(bool(echte_version), f"Version im Bundle gelesen: {echte_version}")
        # Laufende App als aeltere Version markieren (ihre eigene Signatur
        # prueft niemand, nur die des Updates).
        app_py = bundle / "Contents" / "Resources" / "app.py"
        app_py.write_text(app_py.read_text().replace(
            f'APP_VERSION = "{echte_version}"', 'APP_VERSION = "0.0.1"'))

        # atomarer Tausch mit renamex_np
        a, b = work / "swap-a", work / "swap-b"
        a.mkdir(); b.mkdir(); (a / "A").touch(); (b / "B").touch()
        check(update._rename_swap(a, b) and (a / "B").exists()
              and (b / "A").exists(), "renamex_np(RENAME_SWAP) tauscht")

        check(update.stage_mac_update(dmg, bundle, current_version=echte_version)
              is False, "gleiche Version wird nicht bereitgelegt")

        got = update.mac_bundle_path(_frozen=True, _executable=exe)
        check(got == bundle.resolve(), "mac_bundle_path erkennt die App")

        check(update.stage_mac_update(dmg, bundle, current_version="0.0.1"),
              "Update bereitgelegt (Signatur, Gatekeeper, Version)")
        check((upd / "neu" / update.MAC_APP_NAME).is_dir(), "…/neu vorhanden")
        check(not (upd / "teil").exists(), "keine halbe Kopie übrig")
        mounts = subprocess.run(["hdiutil", "info"], capture_output=True,
                                text=True).stdout
        check("classmatcher-dmg-" not in mounts, "DMG wieder ausgehängt")

        ino_alt = bundle.stat().st_ino
        new_exe = update.apply_staged_mac_update(bundle)
        check(new_exe is not None and Path(new_exe).is_file(),
              "Tausch liefert die neue ausführbare Datei")
        check(bundle.stat().st_ino != ino_alt, "Bundle wurde getauscht")
        check((upd / "alt" / bundle.name).stat().st_ino == ino_alt,
              "alte Version liegt in …/alt")
        check(update._verify_mac_app(bundle, update._run_tool),
              "getauschte App besteht codesign mit Team-Anforderung")
        r = subprocess.run(["spctl", "-a", "-t", "exec", "-vv", str(bundle)],
                           capture_output=True, text=True)
        check("Notarized Developer ID" in (r.stderr + r.stdout),
              "Gatekeeper: Notarized Developer ID")

        check(update.revert_mac_update(bundle) and bundle.stat().st_ino == ino_alt,
              "Zurückholen bringt die alte Version an den Pfad")
        check(update.stage_mac_update(dmg, bundle, current_version="0.0.1")
              and update.apply_staged_mac_update(bundle) is not None,
              "erneut bereitgelegt und getauscht")
        update.cleanup_mac_update(bundle)
        check(not upd.exists(), "Aufräumen entfernt den Update-Ordner")

        # Gegenprobe 1: manipulierte Kopie wird beim Start verworfen
        neu_app = upd / "neu" / update.MAC_APP_NAME
        neu_app.parent.mkdir(parents=True)
        subprocess.run(["ditto", str(bundle), str(neu_app)], check=True)
        plist = neu_app / "Contents" / "Info.plist"
        plist.write_bytes(plist.read_bytes().replace(b"</dict>",
                          b"<key>X</key><string>x</string></dict>"))
        ino = bundle.stat().st_ino
        check(update.apply_staged_mac_update(bundle) is None,
              "manipulierte Kopie wird nicht eingespielt")
        check(bundle.stat().st_ino == ino and not neu_app.exists(),
              "laufende App bleibt, Manipulation verworfen")

        # Gegenprobe 2: DMG mit ad-hoc signierter App (fremde Signatur)
        fremd = work / "fremd"
        (fremd / "stage").mkdir(parents=True)
        fremd_app = fremd / "stage" / update.MAC_APP_NAME
        subprocess.run(["ditto", str(bundle), str(fremd_app)], check=True)
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-",
                        str(fremd_app)], check=True, capture_output=True)
        fremd_dmg = fremd / "fremd.dmg"
        subprocess.run(["hdiutil", "create", "-volname", "fremd", "-srcfolder",
                        str(fremd / "stage"), "-ov", "-format", "UDZO",
                        str(fremd_dmg)], check=True, capture_output=True)
        check(update.stage_mac_update(fremd_dmg, bundle, current_version="0.0.1")
              is False,
              "DMG mit fremder Signatur wird abgelehnt")
        check(not (upd / "neu").exists(), "nichts bereitgelegt")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\nalles ok" if not fehler else f"\n{fehler} Fehler")
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
