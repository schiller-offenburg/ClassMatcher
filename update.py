"""
ClassMatcher – Auto-Update
Prüft die Schul-Homepage auf eine neuere Version und lädt sie herunter.
Auf Windows zusätzlich: tauscht die laufende EXE direkt am Speicherort
gegen die neue aus (Windows erlaubt Umbenennen der laufenden .exe).
Auf dem Mac still: die neue App wird geprüft (Signatur des Schulteams)
neben die laufende gelegt und beim nächsten Start getauscht.
Reines stdlib, keine zusätzliche Dependency. Jeder Netz- oder IO-Fehler
ist gnädig: der Check liefert dann einfach "kein Update", die App läuft
normal weiter.

Das sys.frozen-Gate (kein Updater wenn aus dem Quellcode gestartet) sitzt
bewusst in der Flask-Route, damit dieses Modul rein + testbar bleibt.
"""
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

# certifi bundlet ein Mozilla-CA-Bundle und ist Pflicht im PyInstaller-Build:
# der gebuendelte Python hat sonst keine erreichbaren System-CAs (auf Mac/Win
# greift PyInstaller die Plattform-Trust-Stores nicht automatisch ab), und
# HTTPS-Requests scheitern still mit CERTIFICATE_VERIFY_FAILED. Im Source-
# Mode ohne installiertes certifi fallen wir auf den System-Default zurueck.
try:
    import certifi
    _CA_FILE = certifi.where()
except Exception:
    _CA_FILE = None

# Wichtig: `www.`-Subdomain verwenden, sonst macht Mittwald 301 von
# https://schiller-offenburg.de/... auf http://www.schiller-offenburg.de/...
# (HTTPS->HTTP-Downgrade), den Python's urllib unter PyInstaller-Bundle
# nicht zulaesst. Mit `www.` 200 OK direkt ohne Redirect.
MANIFEST_URL = "https://www.schiller-offenburg.de/classmatcher/version.json"
# Download-URLs aus dem Manifest duerfen ausschliesslich von hier kommen:
# HTTPS auf die Schul-Homepage. Das verhindert, dass eine manipulierte
# Antwort (oder ein vom Client untergeschobener Wert) das Binary von einem
# fremden Host oder ueber unverschluesseltes HTTP zieht.
_ALLOWED_SCHEMES = ("https",)
_ALLOWED_HOSTS = (urlparse(MANIFEST_URL).hostname,)  # ("www.schiller-offenburg.de",)
_CONFIG_PATH = Path.home() / ".classmatcher.cfg"
# Diagnose-Log plattformuebergreifend: tempfile.gettempdir() liefert /tmp auf
# Unix und %TEMP% (existierend + schreibbar) auf Windows. Frueher war /tmp
# hartkodiert, das es auf Windows (der Zielplattform fuer Auto-Update) nicht
# gibt, weshalb dort nie ein Log entstand und die Schul-PC-Fehler blind blieben.
_LOG_PATH = Path(tempfile.gettempdir()) / "classmatcher-update.log"
_TIMEOUT = 12           # Sekunden, Manifest-Check (grosszuegig fuer langsame/Proxy-Schulnetze; Download nutzt _DOWNLOAD_TIMEOUT)
_DOWNLOAD_TIMEOUT = 60  # Sekunden Socket-Idle-Timeout beim Binary-Download


def url_is_allowed(url) -> bool:
    """True, wenn url HTTPS ist und auf einen freigegebenen Host zeigt.
    Verteidigt gegen HTTP-Downgrade und Download von fremden Hosts."""
    try:
        parsed = urlparse(str(url))
    except (ValueError, AttributeError):
        return False
    return (parsed.scheme in _ALLOWED_SCHEMES
            and parsed.hostname in _ALLOWED_HOSTS)


def _log_update(msg: str) -> None:
    """Best-effort-Diagnose-Log nach _LOG_PATH (System-Temp, plattformueberg.);
    jeder Fehler wird verschluckt."""
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(msg.rstrip("\n") + "\n")
    except Exception:
        pass


def _read_local_config() -> dict:
    """Optionale key=value-Zeilen aus ~/.classmatcher.cfg.
    Erkannte Schlüssel: proxy, update_check. Datei fehlt → leeres dict."""
    cfg: dict = {}
    try:
        for line in _CONFIG_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            cfg[key.strip().lower()] = val.strip()
    except OSError:
        pass
    return cfg


def _parse_version(s) -> tuple:
    """'1.5.10' → (1, 5, 10). Kaputte Eingabe → () (vergleicht als 'kleiner als alles')."""
    try:
        return tuple(int(p) for p in str(s).strip().split("."))
    except (ValueError, AttributeError):
        return ()


def _opener(cfg: dict):
    """urllib-Opener mit explizitem CA-Bundle + Proxy-Behandlung.

    SSL-Context nutzt certifi's CA-Bundle (sofern verfuegbar), damit
    HTTPS-Verifizierung im PyInstaller-Bundle funktioniert. Proxy
    kommt aus der Config oder vom System (ProxyHandler() ohne Args
    nutzt urllib.request.getproxies())."""
    if _CA_FILE:
        ctx = ssl.create_default_context(cafile=_CA_FILE)
    else:
        ctx = ssl.create_default_context()
    https_handler = urllib.request.HTTPSHandler(context=ctx)
    proxy = cfg.get("proxy")
    proxy_handler = (urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                     if proxy else urllib.request.ProxyHandler())
    return urllib.request.build_opener(proxy_handler, https_handler)


def _fetch_manifest(cfg: dict) -> dict:
    """Holt + parst version.json. Wirft bei jedem Problem (Netz, JSON, Proxy)."""
    with _opener(cfg).open(MANIFEST_URL, timeout=_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_for_update(current_version: str, *,
                     _fetcher=_fetch_manifest,
                     _config=_read_local_config) -> dict:
    """Prüft auf eine neuere Version. Liefert IMMER ein dict, wirft nie.

    Rückgabe: {update_available, current, latest, download_url, notes, sha256}.
    Bei deaktiviertem Check oder jedem Fehler: update_available=False.
    Die Unterstrich-Parameter sind Test-Nahtstellen.
    """
    result = {"update_available": False, "current": current_version,
              "latest": None, "download_url": None, "notes": None,
              "sha256": None}

    cfg = _config()
    if cfg.get("update_check", "").lower() in ("off", "false", "0", "no"):
        return result

    try:
        manifest = _fetcher(cfg)
        latest = str(manifest["version"])
        url = manifest["mac_url" if platform.system() == "Darwin" else "win_url"]
    except Exception as _e:
        # Diagnose-Log (best-effort): wird gebraucht, solange Auto-Update auf
        # manchen Schul-PCs noch nicht klappt. Schreibt nach _LOG_PATH (System-
        # Temp, damit es auch auf Windows entsteht).
        import traceback as _tb
        _log_update(f"[check_for_update] FEHLER {type(_e).__name__}: {_e}\n"
                    f"{_tb.format_exc()}---")
        return result  # offline, Proxy, 404, kaputtes JSON, fehlender Key -> gnaedig

    result["latest"] = latest
    result["notes"] = manifest.get("notes")

    cur, new = _parse_version(current_version), _parse_version(latest)
    if cur and new and new > cur:
        result["update_available"] = True
        result["download_url"] = url
        # Optionaler Integritaets-Hash aus dem Manifest (gegen den die
        # heruntergeladene Datei vor dem EXE-Tausch geprueft wird).
        # Plattform-korrekten Hash waehlen, KEIN Fallback auf den jeweils
        # anderen: der Windows-sha256 ist nie ein gueltiger DMG-Hash (und
        # umgekehrt). Fehlt der passende Hash, bleibt sha256=None und
        # download_update warnt + uebernimmt ohne Integritaetspruefung.
        sha_key = "mac_sha256" if platform.system() == "Darwin" else "sha256"
        sha = manifest.get(sha_key)
        result["sha256"] = str(sha) if sha else None
    # Erfolgs-Heartbeat: macht auf Schul-PCs sichtbar, dass ueberhaupt geprueft
    # wurde und welche Versionen verglichen wurden (current vs latest).
    _log_update(f"[check_for_update] ok: current={current_version} "
                f"latest={latest} update_available={result['update_available']}")
    return result


def download_update(download_url: str, *,
                    expected_sha256: str | None = None,
                    _config=_read_local_config,
                    _opener_factory=_opener,
                    _target_dir=None,
                    _installer=None) -> dict:
    """Lädt das Binary nach ~/Downloads/ und installiert es auf Windows
    direkt am laufenden EXE-Pfad (Rename-Tausch). Auf Mac bleibt es bei
    "Datei liegt in Downloads, User zieht App in /Applications".

    expected_sha256: optionaler Hex-Digest aus dem Manifest. Ist er gesetzt,
    wird die heruntergeladene Datei vor dem EXE-Tausch dagegen geprueft und
    der Tausch bei Abweichung abgebrochen. Fehlt er, wird eine deutliche
    Warnung geloggt (kein stiller Skip).

    Rückgabe:
      {ok: True, path: str, installed: bool}
        - installed=True  → laufende EXE wurde getauscht, neue ist beim
          nächsten Start aktiv (Windows-Pfad)
        - installed=False → Datei in Downloads, manueller Schritt
          erwartet (Mac-Pfad oder Windows ohne sys.frozen oder Rename-
          Fehler)
      {ok: False, fallback_url} bei Netz-/IO-Fehler im Download oder
        Hash-Mismatch

    Die Unterstrich-Parameter sind Test-Nahtstellen."""
    part = None
    try:
        cfg = _config()
        # Dateinamen aus der URL strikt auf den Basename reduzieren –
        # verhindert Pfad-Traversal (z.B. "../../etc/...") aus einer
        # manipulierten URL/Manifest-Antwort.
        raw_name = download_url.rsplit("/", 1)[-1] or "ClassMatcher-Update"
        filename = Path(raw_name).name or "ClassMatcher-Update"
        target_dir = Path(_target_dir) if _target_dir is not None else Path.home() / "Downloads"
        target_dir.mkdir(parents=True, exist_ok=True)
        final = target_dir / filename
        part = final.parent / (final.name + ".part")
        hasher = hashlib.sha256()
        with _opener_factory(cfg).open(download_url, timeout=_DOWNLOAD_TIMEOUT) as resp, \
                open(part, "wb") as fh:
            while chunk := resp.read(65536):
                fh.write(chunk)
                hasher.update(chunk)

        # Integritaets-Pruefung VOR dem EXE-Tausch.
        if expected_sha256:
            actual = hasher.hexdigest()
            if actual.lower() != str(expected_sha256).strip().lower():
                _log_update(
                    f"[download_update] SHA-256-Mismatch: erwartet "
                    f"{expected_sha256}, war {actual} – Tausch abgebrochen.")
                part.unlink(missing_ok=True)
                return {"ok": False, "fallback_url": download_url,
                        "error": "Prüfsumme stimmt nicht – Download verworfen."}
        else:
            _log_update("[download_update] WARNUNG: kein sha256 im Manifest – "
                        "Download wird OHNE Integritaetspruefung uebernommen.")

        part.replace(final)

        installer = _installer if _installer is not None else install_windows
        installed = bool(installer(final))
        return {"ok": True, "path": str(final), "installed": installed}
    except Exception:
        if part is not None:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        return {"ok": False, "fallback_url": download_url}


def install_windows(new_exe_path) -> bool:
    """Tauscht die laufende EXE am sys.executable-Pfad gegen new_exe_path.
    Liefert True bei Erfolg, False bei jedem Problem (kein frozen-Bundle,
    Schreibrechte fehlen, falsche Plattform). Der Aufrufer behandelt
    False als "manueller Tausch erforderlich" und zeigt entsprechende
    UI."""
    if platform.system() != "Windows":
        return False
    if not getattr(sys, "frozen", False):
        return False  # aus Source gestartet, kein Tausch sinnvoll
    new_path = Path(new_exe_path)
    if not new_path.is_file() or new_path.suffix.lower() != ".exe":
        return False
    current = Path(sys.executable).resolve()
    old = current.with_suffix(".exe.old")
    # Restliche .old-Reste aus früherem Update aufräumen (best-effort).
    try:
        old.unlink(missing_ok=True)
    except OSError:
        pass
    renamed = False
    try:
        # Windows lässt das Umbenennen der eigenen laufenden EXE zu.
        current.rename(old)
        renamed = True
        # Neue EXE an exakt den Pfad legen, an dem die alte war.
        shutil.move(str(new_path), str(current))
        return True
    except Exception:
        # Rollback: die alte EXE war schon weggebenannt, der move der neuen
        # scheiterte aber (AV-Lock, abgebrochener Cross-Volume-Copy). Einen
        # eventuellen Teil-Rest entfernen und die alte zurueckholen, sonst
        # bliebe KEINE startbare EXE am Pfad zurueck (App nicht mehr startbar).
        if renamed:
            try:
                if current.exists():
                    current.unlink()
            except Exception:
                pass
            try:
                old.rename(current)
            except Exception:
                pass
        return False


def cleanup_old_exe() -> None:
    """Beim App-Start: alte EXE-Reste vom letzten Update löschen. Best-
    effort, jeder Fehler wird stillschweigend ignoriert."""
    if platform.system() != "Windows" or not getattr(sys, "frozen", False):
        return
    try:
        old = Path(sys.executable).resolve().with_suffix(".exe.old")
        old.unlink(missing_ok=True)
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────────────────
# Mac: stilles Selbst-Update
# ──────────────────────────────────────────────────────────────────────────
# download_mac_update laedt die DMG in einen Cache-Ordner, stage_mac_update
# prueft die App darin (Developer ID des Schulteams, Notarisierung, neuere
# Version) und legt eine Kopie in einen versteckten Ordner neben der
# laufenden App. Beim naechsten Start tauscht apply_staged_mac_update die
# Bundles atomar, der Launcher startet per execv die neue Version, und erst
# wenn deren Server laeuft, raeumt cleanup_mac_update die alte weg. Kommt
# der Server nicht hoch, holt revert_mac_update die alte Version zurueck.
#
# Getauscht wird nie im laufenden Betrieb: PyInstaller laedt Module,
# Bibliotheken und Codecs auch spaeter noch aus dem Bundle nach. Ein Tausch
# unter der laufenden App wuerde diese Nachlader auf die Dateien der neuen
# Version lenken (falsche Archiv-Offsets, ImportError mitten in der Arbeit).

MAC_APP_NAME = "Schiller-Klassen-Mixer.app"
MAC_BUNDLE_ID = "de.schiller-offenburg.classmatcher"
MAC_TEAM_ID = "RCUHGXV7KC"  # Entwicklerteam der Schule bei Apple
# Nur eine App mit Developer-ID-Zertifikat (Zwischen- und Blattzertifikat)
# des Schulteams und der Bundle-ID des Klassen-Mixers wird eingespielt.
# Apple-Development- oder Distribution-Zertifikate desselben Teams reichen
# nicht. Das schuetzt auch dann, wenn jemand DMG und Pruefsumme auf der
# Homepage austauschen koennte.
_MAC_REQUIREMENT = (
    "=anchor apple generic"
    f' and identifier "{MAC_BUNDLE_ID}"'
    " and certificate 1[field.1.2.840.113635.100.6.2.6]"
    " and certificate leaf[field.1.2.840.113635.100.6.1.13]"
    f' and certificate leaf[subject.OU] = "{MAC_TEAM_ID}"')
_MAC_UPDATE_DIR = ".Schiller-Klassen-Mixer-Update"  # versteckt, neben der App
_MAC_TOOL_TIMEOUT = 180  # Sekunden je Werkzeug-Aufruf
# Feste Pfade: ein veraendertes PATH kann keine fremden Werkzeuge unterschieben.
_HDIUTIL = "/usr/bin/hdiutil"
_CODESIGN = "/usr/bin/codesign"
_DITTO = "/usr/bin/ditto"
_SPCTL = "/usr/sbin/spctl"
_RENAME_SWAP = 0x00000002  # renamex_np, <stdio.h>
_VERSION_RE = re.compile(r'^APP_VERSION\s*=\s*"([^"]+)"', re.M)


def _run_tool(cmd) -> int:
    """Startet ein macOS-Werkzeug und liefert den Rueckgabewert. Fehler
    landen im Diagnose-Log, geworfen wird nie."""
    cmd = [str(c) for c in cmd]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=_MAC_TOOL_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] {' '.join(cmd[:2])}: {type(e).__name__}: {e}")
        return 1
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        _log_update(f"[mac] {' '.join(cmd[:2])} rc={proc.returncode}: {tail}")
    return proc.returncode


def _rename_swap(a, b) -> bool:
    """Tauscht zwei Pfade in einem Schritt (renamex_np mit RENAME_SWAP,
    macOS 10.12+). Dazwischen gibt es keinen Moment ohne App am Pfad.
    False, wenn nicht verfuegbar oder gescheitert (dann Ersatzweg)."""
    if sys.platform != "darwin":
        return False
    try:
        import ctypes
        fn = ctypes.CDLL(None, use_errno=True).renamex_np
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        if fn(os.fsencode(str(a)), os.fsencode(str(b)), _RENAME_SWAP) != 0:
            _log_update(f"[mac] renamex_np errno={ctypes.get_errno()}")
            return False
        return True
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] renamex_np nicht nutzbar: {type(e).__name__}: {e}")
        return False


def _mac_update_dir(bundle) -> Path:
    return Path(bundle).parent / _MAC_UPDATE_DIR


def _rmtree(path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _bundle_version(app) -> tuple:
    """APP_VERSION aus Contents/Resources/app.py des Bundles (gehoert zu den
    signierten Ressourcen, ist also so vertrauenswuerdig wie die Signatur).
    () wenn nicht lesbar."""
    try:
        text = (Path(app) / "Contents" / "Resources" / "app.py").read_text(
            encoding="utf-8")
    except OSError:
        return ()
    m = _VERSION_RE.search(text)
    return _parse_version(m.group(1)) if m else ()


def mac_executable(bundle) -> Path:
    """Pfad der ausfuehrbaren Datei laut Info.plist (CFBundleExecutable)."""
    with open(Path(bundle) / "Contents" / "Info.plist", "rb") as fh:
        name = Path(str(plistlib.load(fh)["CFBundleExecutable"])).name
    return Path(bundle) / "Contents" / "MacOS" / name


def mac_bundle_path(*, _system=platform.system, _frozen=None, _executable=None):
    """Pfad der laufenden .app, wenn sie sich dort selbst ersetzen kann.

    None bei: kein Mac, Start aus dem Quellcode, kein .app-Bundle, App-
    Translocation (Gatekeeper startet unter Quarantaene aus einem
    schreibgeschuetzten Zufallspfad), Ordner ohne Schreibrecht (z. B. direkt
    aus der DMG gestartet oder Standardkonto in /Applications). Dann bleibt
    es beim Banner mit Download in den Downloads-Ordner."""
    if _system() != "Darwin":
        return None
    frozen = getattr(sys, "frozen", False) if _frozen is None else _frozen
    if not frozen:
        return None
    try:
        exe = Path(_executable if _executable is not None
                   else sys.executable).resolve()
        bundle = exe.parents[2]
    except (IndexError, OSError):
        return None
    if (exe.parent.name != "MacOS" or exe.parent.parent.name != "Contents"
            or bundle.suffix != ".app"):
        return None
    if "AppTranslocation" in bundle.parts:
        return None
    if not (os.access(bundle.parent, os.W_OK) and os.access(bundle, os.W_OK)):
        return None
    return bundle


def _verify_mac_app(app, _run) -> bool:
    return _run([_CODESIGN, "--verify", "--deep", "--strict",
                 "-R", _MAC_REQUIREMENT, str(app)]) == 0


def stage_mac_update(dmg_path, bundle, *, current_version, _run=_run_tool) -> bool:
    """Prueft die App in der DMG und legt eine Kopie bereit (…/neu).

    Bedingungen: Developer ID des Schulteams, Version im signierten Bundle
    neuer als current_version (kein Downgrade, keine Schleife bei falscher
    version.json), Kopie besteht codesign und Gatekeeper (notarisiert).
    Erst wird in …/teil kopiert; nur eine vollstaendige, gepruefte Kopie
    wird zu …/neu umbenannt. Bricht der Vorgang ab (App beendet, Platte
    voll), bleibt nichts Halbes liegen. Liefert True bei Erfolg."""
    upd = _mac_update_dir(bundle)
    teil, neu = upd / "teil", upd / "neu"
    mountpoint = Path(tempfile.mkdtemp(prefix="classmatcher-dmg-"))
    attached = False
    try:
        _rmtree(teil)
        if _run([_HDIUTIL, "attach", "-nobrowse", "-readonly", "-noautoopen",
                 "-mountpoint", mountpoint, dmg_path]) != 0:
            return False
        attached = True
        src = mountpoint / MAC_APP_NAME
        if not src.is_dir() or not _verify_mac_app(src, _run):
            _log_update("[mac] App in der DMG fehlt oder traegt nicht die "
                        "Developer ID des Schulteams, Update verworfen.")
            return False
        new_v, cur_v = _bundle_version(src), _parse_version(current_version)
        if not (new_v and cur_v and new_v > cur_v):
            _log_update(f"[mac] Version in der DMG {new_v} ist nicht neuer als "
                        f"{current_version}, Update verworfen.")
            return False
        teil.mkdir(parents=True)
        copy = teil / MAC_APP_NAME
        if (_run([_DITTO, src, copy]) != 0 or not _verify_mac_app(copy, _run)
                or _run([_SPCTL, "--assess", "--type", "execute", copy]) != 0):
            return False
        _rmtree(neu)
        teil.rename(neu)
        _log_update(f"[mac] Update bereitgelegt: {neu / MAC_APP_NAME}")
        return True
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] stage_mac_update: {type(e).__name__}: {e}")
        return False
    finally:
        # Auch wenn hdiutil einen Fehler meldete (Timeout), kann das Image
        # eingehaengt sein.
        if attached or os.path.ismount(mountpoint):
            _run([_HDIUTIL, "detach", mountpoint, "-force"])
        _rmtree(teil)
        try:
            mountpoint.rmdir()
        except OSError:
            pass


def apply_staged_mac_update(bundle, *, _run=_run_tool, _rename=os.rename,
                            _swap=_rename_swap):
    """Beim Start: liegt eine gepruefte neue Version bereit, wird getauscht.

    Die neue App kommt in einem Schritt an den Platz der laufenden
    (renamex_np), die alte wandert nach …/alt und bleibt dort, bis die neue
    laeuft. Verworfen wird ein Update, das die Signaturpruefung nicht mehr
    besteht oder nicht neuer ist als die installierte App (z. B. nach einer
    Installation von Hand). Rueckgabe: Pfad der neuen ausfuehrbaren Datei
    (der Launcher startet sie per execv) oder None; dann laeuft die
    bisherige Version unveraendert weiter."""
    bundle = Path(bundle)
    upd = _mac_update_dir(bundle)
    neu_app = upd / "neu" / MAC_APP_NAME
    if not neu_app.is_dir():
        return None
    try:
        if not _verify_mac_app(neu_app, _run):
            _log_update("[mac] Bereitgelegtes Update besteht die "
                        "Signaturpruefung nicht mehr, verworfen.")
            _rmtree(upd / "neu")
            return None
        if not _bundle_version(neu_app) > _bundle_version(bundle):
            _log_update("[mac] Bereitgelegtes Update ist nicht neuer als die "
                        "installierte App, verworfen.")
            _rmtree(upd / "neu")
            return None
        exe = mac_executable(neu_app)
        exe = bundle / "Contents" / "MacOS" / exe.name
        alt = upd / "alt"
        _rmtree(alt)
        alt.mkdir(parents=True)
        alt_app = alt / bundle.name
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] apply: {type(e).__name__}: {e}")
        return None

    if _swap(bundle, neu_app):
        # Jetzt liegt die neue App am Pfad, die alte unter …/neu.
        try:
            _rename(neu_app, alt_app)
        except Exception as e:  # noqa: BLE001
            # Die alte bleibt unter …/neu; ein spaeteres apply verwirft sie,
            # weil sie nicht neuer ist.
            _log_update(f"[mac] apply, alte Version nicht nach alt: {e}")
        _log_update(f"[mac] Update eingespielt: {bundle}")
        return exe

    # Ersatzweg ohne renamex_np: zwei Umbenennungen mit Ruecktausch
    try:
        _rename(bundle, alt_app)
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] apply: {type(e).__name__}: {e}")
        return None
    try:
        _rename(neu_app, bundle)
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] apply, Tausch gescheitert: {type(e).__name__}: {e}")
        try:
            _rename(alt_app, bundle)
        except Exception as e2:  # noqa: BLE001
            _log_update(f"[mac] apply, Ruecktausch gescheitert: {e2}")
        return None
    _log_update(f"[mac] Update eingespielt: {bundle}")
    return exe


def revert_mac_update(bundle, *, _swap=_rename_swap) -> bool:
    """Holt die alte Version aus …/alt zurueck (die neue startet nicht) und
    verwirft die neue. True bei Erfolg."""
    bundle = Path(bundle)
    upd = _mac_update_dir(bundle)
    alt_app = upd / "alt" / bundle.name
    if not alt_app.is_dir():
        return False
    if _swap(bundle, alt_app):
        _rmtree(upd / "alt")  # enthaelt jetzt die verworfene neue Version
        _log_update(f"[mac] alte Version zurueckgeholt: {bundle}")
        return True
    kaputt = upd / "kaputt"
    try:
        _rmtree(kaputt)
        kaputt.mkdir(parents=True)
        os.rename(bundle, kaputt / bundle.name)
        os.rename(alt_app, bundle)
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] revert: {type(e).__name__}: {e}")
        return False
    _rmtree(kaputt)
    _log_update(f"[mac] alte Version zurueckgeholt: {bundle}")
    return True


def cleanup_mac_update(bundle) -> None:
    """Nach dem Start der neuen Version: alte Version und Reste entfernen.

    Fehlt die App am Pfad (Tausch und Ruecktausch gescheitert), wird die
    alte aus …/alt zurueckgeholt und nichts geloescht. Ein noch
    bereitliegendes Update (…/neu) bleibt stehen."""
    bundle = Path(bundle)
    upd = _mac_update_dir(bundle)
    if not upd.exists():
        return
    if not (bundle / "Contents" / "Info.plist").is_file():
        alt_app = upd / "alt" / bundle.name
        if alt_app.is_dir():
            try:
                os.rename(alt_app, bundle)
                _log_update(f"[mac] App fehlte, alte Version zurueck: {bundle}")
            except Exception as e:  # noqa: BLE001
                _log_update(f"[mac] cleanup, Reparatur gescheitert: {e}")
        return
    if (upd / "neu" / MAC_APP_NAME).is_dir():
        for name in ("alt", "teil", "kaputt"):
            _rmtree(upd / name)
        return
    _rmtree(upd)


def download_mac_update(download_url: str, *, expected_sha256=None, bundle,
                        current_version, _download=download_update,
                        _stage=stage_mac_update, _cache_dir=None,
                        _downloads_dir=None) -> dict:
    """Stiller Mac-Weg: DMG in einen Cache laden (Pruefsumme wie bisher),
    App bereitlegen, DMG wieder loeschen.

    Rueckgabe wie download_update. installed=True: beim naechsten Start
    laeuft die neue Version. Scheitert das Bereitlegen, wandert die DMG in
    den Downloads-Ordner (installed=False), damit der Banner den Handweg
    anbieten kann."""
    cache = (Path(_cache_dir) if _cache_dir is not None
             else Path(tempfile.mkdtemp(prefix="classmatcher-update-")))
    try:
        cache.mkdir(parents=True, exist_ok=True)
        res = _download(download_url, expected_sha256=expected_sha256,
                        _target_dir=cache,
                        _installer=lambda p: _stage(
                            p, bundle, current_version=current_version))
        if not res.get("ok"):
            return res
        dmg = Path(res["path"])
        if res.get("installed"):
            dmg.unlink(missing_ok=True)
            return {"ok": True, "installed": True, "path": str(bundle)}
        downloads = (Path(_downloads_dir) if _downloads_dir is not None
                     else Path.home() / "Downloads")
        downloads.mkdir(parents=True, exist_ok=True)
        target = downloads / dmg.name
        shutil.move(str(dmg), str(target))
        return {"ok": True, "installed": False, "path": str(target)}
    except Exception as e:  # noqa: BLE001
        _log_update(f"[mac] download_mac_update: {type(e).__name__}: {e}")
        return {"ok": False, "fallback_url": download_url}
    finally:
        _rmtree(cache)
