#!/usr/bin/env python3
"""Tests fuer das stille Selbst-Update auf dem Mac (update.py, app.py,
launcher.py).

Die macOS-Werkzeuge hdiutil, codesign, spctl und ditto ersetzt ein
Stellvertreter (FakeMac), der auf dem echten Dateisystem arbeitet: attach
legt die App aus der "DMG" in den Mountpoint, ditto kopiert, codesign und
spctl liefern je Pfad einen einstellbaren Rueckgabewert. Der echte Lauf auf
einem Mac steckt in tests/mac_update_probe.py.

  .venv/bin/python -m pytest tests/test_mac_update.py -v
"""
import os
import plistlib
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import update  # noqa: E402

EXE_NAME = "Schiller-Klassen-Mixer"


def make_bundle(path: Path, marker: str, version: str = "1.0.0") -> Path:
    """Minimal-Bundle wie PyInstaller: Info.plist mit CFBundleExecutable,
    Executable (Inhalt markiert die Fassung), Resources/app.py mit
    APP_VERSION."""
    macos = path / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    with open(path / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleExecutable": EXE_NAME,
                       "CFBundleIdentifier": update.MAC_BUNDLE_ID}, fh)
    (macos / EXE_NAME).write_text(marker)
    res = path / "Contents" / "Resources"
    res.mkdir()
    (res / "app.py").write_text(f'import x\nAPP_VERSION = "{version}"\n')
    return path


def marker_of(bundle: Path) -> str:
    return (bundle / "Contents" / "MacOS" / EXE_NAME).read_text()


class FakeMac:
    """Stellvertreter fuer hdiutil/codesign/spctl/ditto mit Protokoll."""

    def __init__(self, dmg_content: Path | None = None):
        self.calls: list[list[str]] = []
        self.dmg_content = dmg_content   # Bundle, das "in der DMG" liegt
        self.attach_rc = 0
        self.ditto_rc = 0
        self.bad_signatures: list[str] = []  # Pfad-Teilstrings, codesign rc 1
        self.not_notarized: list[str] = []   # Pfad-Teilstrings, spctl rc 3

    def __call__(self, cmd):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        tool = Path(cmd[0]).name
        if tool == "hdiutil" and cmd[1] == "attach":
            if self.attach_rc:
                return self.attach_rc
            mp = Path(cmd[cmd.index("-mountpoint") + 1])
            shutil.copytree(self.dmg_content, mp / update.MAC_APP_NAME,
                            symlinks=True)
            return 0
        if tool == "hdiutil" and cmd[1] == "detach":
            mp = Path(cmd[2])
            for child in mp.iterdir():
                shutil.rmtree(child)
            return 0
        if tool == "codesign":
            target = cmd[-1]
            return 1 if any(b in target for b in self.bad_signatures) else 0
        if tool == "spctl":
            target = cmd[-1]
            return 3 if any(b in target for b in self.not_notarized) else 0
        if tool == "ditto":
            if self.ditto_rc:
                return self.ditto_rc
            shutil.copytree(cmd[1], cmd[2], symlinks=True)
            return 0
        raise AssertionError(f"unerwarteter Befehl: {cmd}")

    def tools(self):
        return [" ".join([Path(c[0]).name] + c[1:2]) for c in self.calls]


def no_swap(a, b):
    """Kein atomarer Tausch verfuegbar (wie auf Linux): Ersatzweg testen."""
    return False


def fake_swap(a, b):
    """Atomarer Tausch nachgestellt (renamex_np gibt es nur auf macOS)."""
    tmp = str(a) + ".swap"
    os.rename(a, tmp)
    os.rename(b, a)
    os.rename(tmp, b)
    return True


@pytest.fixture
def mac(tmp_path):
    """Laufende App 1.0.0 in tmp/Apps, neue Version 1.1.0 als DMG-Inhalt."""
    apps = tmp_path / "Apps"
    apps.mkdir()
    bundle = make_bundle(apps / update.MAC_APP_NAME, "alt", "1.0.0")
    new = make_bundle(tmp_path / "dmg-inhalt" / update.MAC_APP_NAME, "neu",
                      "1.1.0")
    dmg = tmp_path / "Schiller-Klassen-Mixer-v1.1.0.dmg"
    dmg.write_bytes(b"DMG")
    return {"bundle": bundle, "fake": FakeMac(new), "dmg": dmg, "new": new,
            "upd": update._mac_update_dir(bundle), "tmp": tmp_path}


def stage(m, current="1.0.0"):
    return update.stage_mac_update(m["dmg"], m["bundle"], _run=m["fake"],
                                   current_version=current)


def apply(m, **kw):
    kw.setdefault("_swap", fake_swap)
    return update.apply_staged_mac_update(m["bundle"], _run=m["fake"], **kw)


# ── mac_bundle_path ──────────────────────────────────────────────────────

def _exe(bundle):
    return bundle / "Contents" / "MacOS" / EXE_NAME


def test_bundle_path_found_for_writable_app(mac):
    got = update.mac_bundle_path(_system=lambda: "Darwin", _frozen=True,
                                 _executable=_exe(mac["bundle"]))
    assert got == mac["bundle"].resolve()


def test_bundle_path_none_outside_mac_or_source_mode(mac):
    exe = _exe(mac["bundle"])
    assert update.mac_bundle_path(_system=lambda: "Windows", _frozen=True,
                                  _executable=exe) is None
    assert update.mac_bundle_path(_system=lambda: "Darwin", _frozen=False,
                                  _executable=exe) is None


def test_bundle_path_none_when_not_inside_app_bundle(tmp_path):
    exe = tmp_path / "bin" / EXE_NAME
    exe.parent.mkdir()
    exe.write_text("x")
    assert update.mac_bundle_path(_system=lambda: "Darwin", _frozen=True,
                                  _executable=exe) is None


def test_bundle_path_none_when_translocated(tmp_path):
    # Gatekeeper startet Apps mit Quarantaene-Flag aus einem zufaelligen,
    # schreibgeschuetzten Pfad. Dort waere ein Tausch sinnlos.
    bundle = make_bundle(tmp_path / "AppTranslocation" / "X1" / "d"
                         / update.MAC_APP_NAME, "alt")
    assert update.mac_bundle_path(_system=lambda: "Darwin", _frozen=True,
                                  _executable=_exe(bundle)) is None


def test_bundle_path_none_when_folder_not_writable(mac):
    apps = mac["bundle"].parent
    apps.chmod(0o555)
    try:
        assert update.mac_bundle_path(_system=lambda: "Darwin", _frozen=True,
                                      _executable=_exe(mac["bundle"])) is None
    finally:
        apps.chmod(0o755)


# ── Version und Pruefanforderung ─────────────────────────────────────────

def test_bundle_version_read_from_signed_app_py(mac):
    assert update._bundle_version(mac["bundle"]) == (1, 0, 0)
    assert update._bundle_version(mac["tmp"] / "fehlt.app") == ()


def test_requirement_demands_developer_id_of_school_team():
    req = update._MAC_REQUIREMENT
    assert req.startswith("=anchor apple generic")
    assert f'identifier "{update.MAC_BUNDLE_ID}"' in req
    assert f'certificate leaf[subject.OU] = "{update.MAC_TEAM_ID}"' in req
    # Developer ID: Zwischenzertifikat + Blatt-Zertifikat (sonst gingen auch
    # Apple-Development-/Distribution-Zertifikate desselben Teams durch)
    assert "certificate 1[field.1.2.840.113635.100.6.2.6]" in req
    assert "certificate leaf[field.1.2.840.113635.100.6.1.13]" in req


def test_tools_called_with_absolute_paths(mac):
    stage(mac)
    for c in mac["fake"].calls:
        assert c[0].startswith("/usr/"), c[0]


# ── stage_mac_update ─────────────────────────────────────────────────────

def test_stage_puts_verified_copy_into_neu_and_detaches(mac):
    assert stage(mac) is True
    staged = mac["upd"] / "neu" / update.MAC_APP_NAME
    assert marker_of(staged) == "neu"
    assert not (mac["upd"] / "teil").exists()
    assert marker_of(mac["bundle"]) == "alt"       # laufende App unberuehrt
    assert "hdiutil detach" in mac["fake"].tools()


def test_stage_checks_signature_twice_and_gatekeeper_once(mac):
    stage(mac)
    signs = [c for c in mac["fake"].calls if Path(c[0]).name == "codesign"]
    assert len(signs) == 2                         # DMG-Inhalt + Kopie
    for c in signs:
        assert c[c.index("-R") + 1] == update._MAC_REQUIREMENT
        assert "--strict" in c and "--deep" in c
    gk = [c for c in mac["fake"].calls if Path(c[0]).name == "spctl"]
    assert len(gk) == 1 and (os.sep + "teil" + os.sep) in gk[0][-1]


def test_stage_rejects_foreign_signature(mac):
    mac["fake"].bad_signatures = ["classmatcher-dmg-"]  # Mountpoint
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert not (mac["upd"] / "teil").exists()
    assert "hdiutil detach" in mac["fake"].tools()
    assert "ditto" not in [Path(c[0]).name for c in mac["fake"].calls]


def test_stage_rejects_not_notarized_app(mac):
    mac["fake"].not_notarized = [os.sep + "teil" + os.sep]
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()


def test_stage_rejects_broken_copy(mac):
    mac["fake"].bad_signatures = [os.sep + "teil" + os.sep]
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert not (mac["upd"] / "teil").exists()


def test_stage_rejects_version_not_newer(mac):
    # Downgrade (alte, echt signierte DMG) oder falsche version.json:
    # die Version im signierten Bundle entscheidet.
    assert stage(mac, current="1.1.0") is False
    assert stage(mac, current="1.2.0") is False
    assert not (mac["upd"] / "neu").exists()


def test_stage_fails_cleanly_when_attach_fails(mac):
    mac["fake"].attach_rc = 1
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert "hdiutil detach" not in mac["fake"].tools()


def test_stage_detaches_when_attach_reports_error_but_mounted(mac, monkeypatch):
    # hdiutil kann in den Timeout laufen und trotzdem einhaengen.
    fake = mac["fake"]
    real = fake.__call__

    def attach_then_fail(cmd):
        rc = real(cmd)
        return 1 if Path(str(cmd[0])).name == "hdiutil" and cmd[1] == "attach" else rc

    monkeypatch.setattr(update.os.path, "ismount", lambda p: True)
    assert update.stage_mac_update(mac["dmg"], mac["bundle"], _run=attach_then_fail,
                                   current_version="1.0.0") is False
    assert "hdiutil detach" in fake.tools()


def test_stage_fails_cleanly_when_copy_fails(mac):
    mac["fake"].ditto_rc = 1
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert not (mac["upd"] / "teil").exists()


def test_stage_replaces_older_pending_update(mac):
    make_bundle(mac["upd"] / "neu" / update.MAC_APP_NAME, "uralt", "1.0.5")
    assert stage(mac) is True
    assert marker_of(mac["upd"] / "neu" / update.MAC_APP_NAME) == "neu"


# ── apply_staged_mac_update ──────────────────────────────────────────────

def test_apply_swaps_atomically_and_returns_new_executable(mac):
    stage(mac)
    swaps = []

    def swap(a, b):
        swaps.append((Path(a), Path(b)))
        return fake_swap(a, b)

    exe = apply(mac, _swap=swap)
    assert exe == mac["bundle"] / "Contents" / "MacOS" / EXE_NAME
    assert swaps == [(mac["bundle"], mac["upd"] / "neu" / update.MAC_APP_NAME)]
    assert marker_of(mac["bundle"]) == "neu"
    assert marker_of(mac["upd"] / "alt" / mac["bundle"].name) == "alt"
    assert not (mac["upd"] / "neu" / update.MAC_APP_NAME).exists()


def test_apply_falls_back_to_two_renames_without_swap(mac):
    stage(mac)
    exe = apply(mac, _swap=no_swap)
    assert exe is not None
    assert marker_of(mac["bundle"]) == "neu"
    assert marker_of(mac["upd"] / "alt" / mac["bundle"].name) == "alt"


def test_apply_without_pending_update_does_nothing(mac):
    assert apply(mac) is None
    assert marker_of(mac["bundle"]) == "alt"
    assert mac["fake"].calls == []


def test_apply_discards_pending_update_with_bad_signature(mac):
    stage(mac)
    mac["fake"].bad_signatures = [os.sep + "neu" + os.sep]
    assert apply(mac) is None
    assert marker_of(mac["bundle"]) == "alt"
    assert not (mac["upd"] / "neu").exists()


def test_apply_discards_pending_update_older_than_installed(mac):
    # Bereitgelegt war 1.1.0, inzwischen hat jemand 1.2.0 von Hand
    # installiert: nicht zurueck auf 1.1.0.
    stage(mac)
    shutil.rmtree(mac["bundle"])
    make_bundle(mac["bundle"], "hand", "1.2.0")
    assert apply(mac) is None
    assert marker_of(mac["bundle"]) == "hand"
    assert not (mac["upd"] / "neu").exists()


def test_apply_rolls_back_when_second_rename_fails(mac):
    stage(mac)
    calls = []

    def flaky_rename(src, dst):
        calls.append((src, dst))
        if len(calls) == 2:
            raise OSError("simulierter Fehler")
        os.rename(src, dst)

    assert apply(mac, _swap=no_swap, _rename=flaky_rename) is None
    assert marker_of(mac["bundle"]) == "alt"


# ── revert / cleanup / Reparatur ─────────────────────────────────────────

def test_revert_restores_old_bundle(mac):
    stage(mac)
    apply(mac)
    assert update.revert_mac_update(mac["bundle"]) is True
    assert marker_of(mac["bundle"]) == "alt"


def test_cleanup_removes_leftovers_when_nothing_pending(mac):
    stage(mac)
    apply(mac)
    (mac["upd"] / "teil").mkdir()
    update.cleanup_mac_update(mac["bundle"])
    assert not mac["upd"].exists()
    assert marker_of(mac["bundle"]) == "neu"


def test_cleanup_keeps_pending_update(mac):
    stage(mac)
    update.cleanup_mac_update(mac["bundle"])
    assert marker_of(mac["upd"] / "neu" / update.MAC_APP_NAME) == "neu"


def test_cleanup_restores_old_app_when_bundle_is_missing(mac):
    # Tausch und Ruecktausch gescheitert: unter dem App-Pfad liegt nichts,
    # die einzige App steckt in …/alt. Aufraeumen darf sie nie loeschen.
    stage(mac)
    calls = []

    def both_fail(src, dst):
        calls.append(1)
        if len(calls) >= 2:
            raise OSError("simulierter Fehler")
        os.rename(src, dst)

    assert apply(mac, _swap=no_swap, _rename=both_fail) is None
    assert not mac["bundle"].exists()
    update.cleanup_mac_update(mac["bundle"])
    assert marker_of(mac["bundle"]) == "alt"


def test_revert_half_done_is_repaired_by_cleanup(mac, monkeypatch):
    stage(mac)
    apply(mac)
    real = os.rename
    calls = []

    def second_fails(src, dst):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("simulierter Fehler")
        real(src, dst)

    monkeypatch.setattr(update.os, "rename", second_fails)
    assert update.revert_mac_update(mac["bundle"]) is False
    monkeypatch.setattr(update.os, "rename", real)
    update.cleanup_mac_update(mac["bundle"])
    assert mac["bundle"].exists()


# ── download_mac_update ──────────────────────────────────────────────────

def _fake_download(tmp, ok=True):
    def dl(url, *, expected_sha256=None, _target_dir=None, _installer=None):
        if not ok:
            return {"ok": False, "fallback_url": url}
        p = Path(_target_dir) / url.rsplit("/", 1)[-1]
        p.write_bytes(b"DMG")
        return {"ok": True, "path": str(p), "installed": bool(_installer(p))}
    return dl


def test_download_mac_update_stages_and_removes_dmg(mac):
    cache, downloads = mac["tmp"] / "cache", mac["tmp"] / "Downloads"
    seen = {}

    def st(dmg, b, current_version=None):
        seen["current"] = current_version
        return True

    res = update.download_mac_update(
        "https://x/Schiller-Klassen-Mixer-v1.1.0.dmg", bundle=mac["bundle"],
        current_version="1.0.0", _download=_fake_download(mac["tmp"]),
        _stage=st, _cache_dir=cache, _downloads_dir=downloads)
    assert res["ok"] is True and res["installed"] is True
    assert seen["current"] == "1.0.0"
    assert not cache.exists() or list(cache.iterdir()) == []
    assert not downloads.exists()


def test_download_mac_update_falls_back_to_downloads(mac):
    cache, downloads = mac["tmp"] / "cache", mac["tmp"] / "Downloads"
    res = update.download_mac_update(
        "https://x/Schiller-Klassen-Mixer-v1.1.0.dmg", bundle=mac["bundle"],
        current_version="1.0.0", _download=_fake_download(mac["tmp"]),
        _stage=lambda dmg, b, current_version=None: False,
        _cache_dir=cache, _downloads_dir=downloads)
    assert res["ok"] is True and res["installed"] is False
    assert Path(res["path"]) == downloads / "Schiller-Klassen-Mixer-v1.1.0.dmg"
    assert Path(res["path"]).is_file()


def test_download_mac_update_passes_download_error_through(mac):
    res = update.download_mac_update(
        "https://x/a.dmg", bundle=mac["bundle"], current_version="1.0.0",
        _download=_fake_download(mac["tmp"], ok=False),
        _stage=lambda dmg, b, current_version=None: True,
        _cache_dir=mac["tmp"] / "cache", _downloads_dir=mac["tmp"] / "Downloads")
    assert res == {"ok": False, "fallback_url": "https://x/a.dmg"}


# ── app.py: Route und Watchdog ───────────────────────────────────────────

URL = "https://www.schiller-offenburg.de/classmatcher/X-v9.9.9.dmg"


@pytest.fixture
def frozen(monkeypatch):
    import app
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app, "_auto_result", None)
    monkeypatch.setattr(update, "linux_binary_path", lambda: None)
    return app


@pytest.fixture
def mac_route(frozen, monkeypatch, tmp_path):
    monkeypatch.setattr(update, "check_for_update", lambda v: {
        "update_available": True, "latest": "9.9.9", "download_url": URL,
        "sha256": "ab"})
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    return frozen


def test_check_update_reports_auto_install_on_mac(mac_route):
    data = mac_route.app.test_client().get("/api/check-update").get_json()
    assert data["auto_install"] is True


def test_check_update_no_auto_install_elsewhere(mac_route, monkeypatch):
    monkeypatch.setattr(update, "mac_bundle_path", lambda: None)
    data = mac_route.app.test_client().get("/api/check-update").get_json()
    assert data["auto_install"] is False


def test_download_route_uses_mac_staging(mac_route, monkeypatch, tmp_path):
    app = mac_route
    seen = {}

    def fake_mac(u, *, expected_sha256=None, bundle=None, current_version=None):
        seen.update(url=u, sha=expected_sha256, bundle=bundle,
                    current=current_version, busy=app._update_lock.locked())
        return {"ok": True, "installed": True, "path": str(bundle)}

    monkeypatch.setattr(update, "download_mac_update", fake_mac)
    res = app.app.test_client().post("/api/download-update").get_json()
    assert res["installed"] is True
    assert seen == {"url": URL, "sha": "ab", "bundle": tmp_path / "X.app",
                    "current": app.APP_VERSION, "busy": True}
    assert not app._update_lock.locked()


def test_download_route_reuses_result_within_session(mac_route, monkeypatch):
    # Tab neu geladen nach erledigtem Bereitlegen: nicht noch einmal laden.
    app = mac_route
    calls = []

    def fake_mac(u, **kw):
        calls.append(u)
        return {"ok": True, "installed": True, "path": "/X.app"}

    monkeypatch.setattr(update, "download_mac_update", fake_mac)
    client = app.app.test_client()
    first = client.post("/api/download-update").get_json()
    second = client.post("/api/download-update").get_json()
    assert first == second and calls == [URL]


def test_download_route_refuses_second_parallel_update(mac_route, monkeypatch):
    # Tab neu geladen, waehrend das stille Update noch laeuft: kein zweiter
    # Download in denselben Zwischenordner.
    app = mac_route
    called = []
    monkeypatch.setattr(update, "download_mac_update",
                        lambda *a, **k: called.append(1))
    assert app._update_lock.acquire(blocking=False)
    try:
        res = app.app.test_client().post("/api/download-update").get_json()
    finally:
        app._update_lock.release()
    assert res["ok"] is False and res["busy"] is True
    assert res["fallback_url"] == URL
    assert called == []


def test_watchdog_waits_while_update_runs_but_not_forever():
    import app
    t = app.HEARTBEAT_TIMEOUT
    assert app._watchdog_should_exit(t + 1) is True
    assert app._watchdog_should_exit(1) is False
    app._update_lock.acquire()
    try:
        assert app._watchdog_should_exit(t + 1) is False
        assert app._watchdog_should_exit(t + app.UPDATE_GRACE + 1) is True
    finally:
        app._update_lock.release()


# ── launcher.py ──────────────────────────────────────────────────────────

@pytest.fixture
def launcher(monkeypatch, tmp_path):
    cwd = os.getcwd()
    import launcher as mod
    os.chdir(cwd)
    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT", raising=False)
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    return mod


def test_launcher_execs_new_version_with_fresh_pyinstaller_env(launcher, monkeypatch, tmp_path):
    exe = tmp_path / "X.app" / "Contents" / "MacOS" / EXE_NAME
    monkeypatch.setattr(update, "apply_staged_mac_update", lambda b: exe)
    execs = []
    monkeypatch.setattr(launcher.os, "execv", lambda p, a: execs.append(
        (p, a, os.environ.get("PYINSTALLER_RESET_ENVIRONMENT"))))
    monkeypatch.setattr(launcher.sys, "argv", ["x", "--arg"])
    launcher._apply_pending_mac_update()
    assert execs == [(str(exe), [str(exe), "--arg"], "1")]


def test_launcher_reverts_when_exec_fails(launcher, monkeypatch, tmp_path):
    exe = tmp_path / "X.app" / "Contents" / "MacOS" / EXE_NAME
    monkeypatch.setattr(update, "apply_staged_mac_update", lambda b: exe)
    reverted = []
    monkeypatch.setattr(update, "revert_mac_update", lambda b: reverted.append(b))

    def boom(p, a):
        raise OSError("exec ging nicht")

    monkeypatch.setattr(launcher.os, "execv", boom)
    launcher._apply_pending_mac_update()
    assert reverted == [tmp_path / "X.app"]
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in os.environ


def test_launcher_apply_does_not_clean_up(launcher, monkeypatch):
    # Die alte Version bleibt liegen, bis die neue ihren Server oben hat.
    monkeypatch.setattr(update, "apply_staged_mac_update", lambda b: None)
    cleaned = []
    monkeypatch.setattr(update, "cleanup_mac_update", lambda b: cleaned.append(b))
    launcher._apply_pending_mac_update()
    assert cleaned == []


def test_launcher_cleans_up_after_server_start(launcher, monkeypatch, tmp_path):
    cleaned = []
    monkeypatch.setattr(update, "cleanup_mac_update", lambda b: cleaned.append(b))
    launcher._finish_mac_update()
    assert cleaned == [tmp_path / "X.app"]


def test_launcher_falls_back_to_previous_version_when_server_fails(launcher, monkeypatch, tmp_path):
    bundle = make_bundle(tmp_path / "X.app", "alt")
    monkeypatch.setattr(update, "mac_bundle_path", lambda: bundle)
    monkeypatch.setattr(update, "revert_mac_update", lambda b: True)
    execs = []
    monkeypatch.setattr(launcher.os, "execv", lambda p, a: execs.append(p))
    launcher._fallback_to_previous_mac_version()
    assert execs == [str(bundle / "Contents" / "MacOS" / EXE_NAME)]


def test_launcher_no_fallback_without_previous_version(launcher, monkeypatch):
    monkeypatch.setattr(update, "revert_mac_update", lambda b: False)
    execs = []
    monkeypatch.setattr(launcher.os, "execv", lambda p, a: execs.append(p))
    launcher._fallback_to_previous_mac_version()
    assert execs == []


# ── Serverstart ohne Namensaufloesung ────────────────────────────────────

def test_server_bind_does_not_resolve_hostname(launcher, monkeypatch):
    # http.server ruft beim Binden socket.getfqdn() auf; haengt mDNS, bleibt
    # der Server zwischen bind und listen stehen (gesehen auf macOS 27 und
    # dem CI-Runner). Der Launcher schaltet das ab.
    import http.server
    import socket as socket_mod

    def haengt(*a, **k):
        raise AssertionError("getfqdn darf nicht aufgerufen werden")

    monkeypatch.setattr(socket_mod, "getfqdn", haengt)
    monkeypatch.setattr(http.server.HTTPServer, "server_bind",
                        http.server.HTTPServer.server_bind)
    launcher._skip_reverse_dns()
    srv = http.server.HTTPServer(("127.0.0.1", 0),
                                 http.server.BaseHTTPRequestHandler)
    try:
        assert srv.server_name == "127.0.0.1"
        assert srv.server_port == srv.socket.getsockname()[1]
    finally:
        srv.server_close()
