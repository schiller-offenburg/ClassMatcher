#!/usr/bin/env python3
"""Tests fuer das stille Selbst-Update auf dem Mac (update.py, app.py,
launcher.py).

Die macOS-Werkzeuge hdiutil, codesign und ditto ersetzt ein Stellvertreter
(FakeMac), der auf dem echten Dateisystem arbeitet: attach legt die App aus
der "DMG" in den Mountpoint, ditto kopiert, codesign liefert je Pfad einen
einstellbaren Rueckgabewert. Der echte Lauf auf einem Mac steckt in
tests/mac_update_probe.py.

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


def make_bundle(path: Path, marker: str) -> Path:
    """Minimal-Bundle: Info.plist mit CFBundleExecutable + Executable,
    dessen Inhalt die Version markiert."""
    macos = path / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    with open(path / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleExecutable": EXE_NAME,
                       "CFBundleIdentifier": update.MAC_BUNDLE_ID}, fh)
    (macos / EXE_NAME).write_text(marker)
    return path


def marker_of(bundle: Path) -> str:
    return (bundle / "Contents" / "MacOS" / EXE_NAME).read_text()


class FakeMac:
    """Stellvertreter fuer hdiutil/codesign/ditto mit Protokoll."""

    def __init__(self, dmg_content: Path | None = None):
        self.calls: list[list[str]] = []
        self.dmg_content = dmg_content   # Bundle, das "in der DMG" liegt
        self.attach_rc = 0
        self.ditto_rc = 0
        self.bad_signatures: list[str] = []  # Pfad-Teilstrings mit rc 1

    def __call__(self, cmd):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        tool = cmd[0]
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
        if tool == "ditto":
            if self.ditto_rc:
                return self.ditto_rc
            shutil.copytree(cmd[1], cmd[2], symlinks=True)
            return 0
        raise AssertionError(f"unerwarteter Befehl: {cmd}")

    def tools(self):
        return [" ".join(c[:2]) for c in self.calls]


@pytest.fixture
def mac(tmp_path):
    """Laufende App in tmp/Apps, neue Version als "DMG-Inhalt"."""
    apps = tmp_path / "Apps"
    apps.mkdir()
    bundle = make_bundle(apps / update.MAC_APP_NAME, "alt")
    new = make_bundle(tmp_path / "dmg-inhalt" / update.MAC_APP_NAME, "neu")
    dmg = tmp_path / "Schiller-Klassen-Mixer-v9.9.9.dmg"
    dmg.write_bytes(b"DMG")
    return {"bundle": bundle, "fake": FakeMac(new), "dmg": dmg,
            "upd": update._mac_update_dir(bundle), "tmp": tmp_path}


def stage(m):
    return update.stage_mac_update(m["dmg"], m["bundle"], _run=m["fake"])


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


# ── stage_mac_update ─────────────────────────────────────────────────────

def test_stage_puts_verified_copy_into_neu_and_detaches(mac):
    assert stage(mac) is True
    staged = mac["upd"] / "neu" / update.MAC_APP_NAME
    assert marker_of(staged) == "neu"
    assert not (mac["upd"] / "teil").exists()
    assert marker_of(mac["bundle"]) == "alt"       # laufende App unberuehrt
    assert "hdiutil detach" in mac["fake"].tools()


def test_stage_checks_team_and_bundle_id(mac):
    stage(mac)
    signs = [c for c in mac["fake"].calls if c[0] == "codesign"]
    assert len(signs) == 2                         # DMG-Inhalt + Kopie
    for c in signs:
        req = c[c.index("-R") + 1]
        assert req.startswith("=anchor apple generic")
        assert f'identifier "{update.MAC_BUNDLE_ID}"' in req
        assert f'certificate leaf[subject.OU] = "{update.MAC_TEAM_ID}"' in req
        assert "--strict" in c and "--deep" in c


def test_stage_rejects_foreign_signature(mac):
    mac["fake"].bad_signatures = ["classmatcher-dmg-"]  # Mountpoint
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert not (mac["upd"] / "teil").exists()
    assert "hdiutil detach" in mac["fake"].tools()
    assert "ditto" not in [c[0] for c in mac["fake"].calls]


def test_stage_rejects_broken_copy(mac):
    mac["fake"].bad_signatures = [os.sep + "teil" + os.sep]
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert not (mac["upd"] / "teil").exists()


def test_stage_fails_cleanly_when_attach_fails(mac):
    mac["fake"].attach_rc = 1
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert "hdiutil detach" not in mac["fake"].tools()


def test_stage_fails_cleanly_when_copy_fails(mac):
    mac["fake"].ditto_rc = 1
    assert stage(mac) is False
    assert not (mac["upd"] / "neu").exists()
    assert not (mac["upd"] / "teil").exists()


def test_stage_replaces_older_pending_update(mac):
    make_bundle(mac["upd"] / "neu" / update.MAC_APP_NAME, "uralt")
    assert stage(mac) is True
    assert marker_of(mac["upd"] / "neu" / update.MAC_APP_NAME) == "neu"


# ── apply_staged_mac_update / revert ─────────────────────────────────────

def test_apply_swaps_and_returns_new_executable(mac):
    stage(mac)
    exe = update.apply_staged_mac_update(mac["bundle"], _run=mac["fake"])
    assert exe == mac["bundle"] / "Contents" / "MacOS" / EXE_NAME
    assert marker_of(mac["bundle"]) == "neu"
    assert marker_of(mac["upd"] / "alt" / mac["bundle"].name) == "alt"
    assert not (mac["upd"] / "neu" / update.MAC_APP_NAME).exists()


def test_apply_without_pending_update_does_nothing(mac):
    assert update.apply_staged_mac_update(mac["bundle"], _run=mac["fake"]) is None
    assert marker_of(mac["bundle"]) == "alt"
    assert mac["fake"].calls == []


def test_apply_discards_pending_update_with_bad_signature(mac):
    stage(mac)
    mac["fake"].bad_signatures = [os.sep + "neu" + os.sep]
    assert update.apply_staged_mac_update(mac["bundle"], _run=mac["fake"]) is None
    assert marker_of(mac["bundle"]) == "alt"
    assert not (mac["upd"] / "neu").exists()


def test_apply_rolls_back_when_second_rename_fails(mac):
    stage(mac)
    calls = []

    def flaky_rename(src, dst):
        calls.append((src, dst))
        if len(calls) == 2:
            raise OSError("simulierter Fehler")
        os.rename(src, dst)

    assert update.apply_staged_mac_update(mac["bundle"], _run=mac["fake"],
                                          _rename=flaky_rename) is None
    assert marker_of(mac["bundle"]) == "alt"


def test_revert_restores_old_bundle(mac):
    stage(mac)
    update.apply_staged_mac_update(mac["bundle"], _run=mac["fake"])
    assert update.revert_mac_update(mac["bundle"]) is True
    assert marker_of(mac["bundle"]) == "alt"


# ── cleanup_mac_update ───────────────────────────────────────────────────

def test_cleanup_removes_leftovers_when_nothing_pending(mac):
    stage(mac)
    update.apply_staged_mac_update(mac["bundle"], _run=mac["fake"])
    (mac["upd"] / "teil").mkdir()
    update.cleanup_mac_update(mac["bundle"])
    assert not mac["upd"].exists()
    assert marker_of(mac["bundle"]) == "neu"


def test_cleanup_keeps_pending_update(mac):
    stage(mac)
    update.cleanup_mac_update(mac["bundle"])
    assert marker_of(mac["upd"] / "neu" / update.MAC_APP_NAME) == "neu"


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
    res = update.download_mac_update(
        "https://x/Schiller-Klassen-Mixer-v9.9.9.dmg", bundle=mac["bundle"],
        _download=_fake_download(mac["tmp"]),
        _stage=lambda dmg, b: True, _cache_dir=cache, _downloads_dir=downloads)
    assert res["ok"] is True and res["installed"] is True
    assert not cache.exists() or list(cache.iterdir()) == []
    assert not downloads.exists()


def test_download_mac_update_falls_back_to_downloads(mac):
    cache, downloads = mac["tmp"] / "cache", mac["tmp"] / "Downloads"
    res = update.download_mac_update(
        "https://x/Schiller-Klassen-Mixer-v9.9.9.dmg", bundle=mac["bundle"],
        _download=_fake_download(mac["tmp"]),
        _stage=lambda dmg, b: False, _cache_dir=cache, _downloads_dir=downloads)
    assert res["ok"] is True and res["installed"] is False
    assert Path(res["path"]) == downloads / "Schiller-Klassen-Mixer-v9.9.9.dmg"
    assert Path(res["path"]).is_file()


def test_download_mac_update_passes_download_error_through(mac):
    res = update.download_mac_update(
        "https://x/a.dmg", bundle=mac["bundle"],
        _download=_fake_download(mac["tmp"], ok=False),
        _stage=lambda dmg, b: True, _cache_dir=mac["tmp"] / "cache",
        _downloads_dir=mac["tmp"] / "Downloads")
    assert res == {"ok": False, "fallback_url": "https://x/a.dmg"}


# ── app.py: Route und Watchdog ───────────────────────────────────────────

@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)


def test_check_update_reports_auto_install_on_mac(monkeypatch, frozen, tmp_path):
    import app
    monkeypatch.setattr(update, "check_for_update",
                        lambda v: {"update_available": True, "latest": "9.9.9"})
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    data = app.app.test_client().get("/api/check-update").get_json()
    assert data["auto_install"] is True


def test_check_update_no_auto_install_elsewhere(monkeypatch, frozen):
    import app
    monkeypatch.setattr(update, "check_for_update",
                        lambda v: {"update_available": True, "latest": "9.9.9"})
    monkeypatch.setattr(update, "mac_bundle_path", lambda: None)
    data = app.app.test_client().get("/api/check-update").get_json()
    assert data["auto_install"] is False


def test_download_route_uses_mac_staging(monkeypatch, frozen, tmp_path):
    import app
    url = "https://www.schiller-offenburg.de/classmatcher/X-v9.9.9.dmg"
    monkeypatch.setattr(update, "check_for_update", lambda v: {
        "update_available": True, "download_url": url, "sha256": "ab"})
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    seen = {}

    def fake_mac(u, *, expected_sha256=None, bundle=None):
        seen.update(url=u, sha=expected_sha256, bundle=bundle,
                    busy=app._update_lock.locked())
        return {"ok": True, "installed": True, "path": str(bundle)}

    monkeypatch.setattr(update, "download_mac_update", fake_mac)
    res = app.app.test_client().post("/api/download-update").get_json()
    assert res["installed"] is True
    assert seen == {"url": url, "sha": "ab", "bundle": tmp_path / "X.app",
                    "busy": True}
    assert not app._update_lock.locked()


def test_watchdog_waits_while_update_runs():
    import app
    assert app._watchdog_should_exit(app.HEARTBEAT_TIMEOUT + 1) is True
    app._update_lock.acquire()
    try:
        assert app._watchdog_should_exit(app.HEARTBEAT_TIMEOUT + 1) is False
    finally:
        app._update_lock.release()
    assert app._watchdog_should_exit(1) is False


# ── launcher.py ──────────────────────────────────────────────────────────

def test_launcher_execs_new_version(monkeypatch, tmp_path):
    import launcher
    cwd = os.getcwd()
    exe = tmp_path / "X.app" / "Contents" / "MacOS" / EXE_NAME
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    monkeypatch.setattr(update, "apply_staged_mac_update", lambda b: exe)
    execs = []
    monkeypatch.setattr(launcher.os, "execv", lambda p, a: execs.append((p, a)))
    launcher._apply_pending_mac_update()
    os.chdir(cwd)
    assert execs and execs[0][0] == str(exe)


def test_launcher_reverts_when_exec_fails(monkeypatch, tmp_path):
    import launcher
    exe = tmp_path / "X.app" / "Contents" / "MacOS" / EXE_NAME
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    monkeypatch.setattr(update, "apply_staged_mac_update", lambda b: exe)
    reverted, cleaned = [], []
    monkeypatch.setattr(update, "revert_mac_update", lambda b: reverted.append(b))
    monkeypatch.setattr(update, "cleanup_mac_update", lambda b: cleaned.append(b))

    def boom(p, a):
        raise OSError("exec ging nicht")

    monkeypatch.setattr(launcher.os, "execv", boom)
    launcher._apply_pending_mac_update()
    assert reverted == [tmp_path / "X.app"]


def test_launcher_cleans_up_when_nothing_pending(monkeypatch, tmp_path):
    import launcher
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    monkeypatch.setattr(update, "apply_staged_mac_update", lambda b: None)
    cleaned = []
    monkeypatch.setattr(update, "cleanup_mac_update", lambda b: cleaned.append(b))
    launcher._apply_pending_mac_update()
    assert cleaned == [tmp_path / "X.app"]


def test_download_route_refuses_second_parallel_update(monkeypatch, frozen, tmp_path):
    # Tab neu geladen, waehrend das stille Update noch laeuft: kein zweiter
    # Download in denselben Zwischenordner.
    import app
    url = "https://www.schiller-offenburg.de/classmatcher/X-v9.9.9.dmg"
    monkeypatch.setattr(update, "check_for_update", lambda v: {
        "update_available": True, "download_url": url, "sha256": "ab"})
    monkeypatch.setattr(update, "mac_bundle_path", lambda: tmp_path / "X.app")
    called = []
    monkeypatch.setattr(update, "download_mac_update",
                        lambda *a, **k: called.append(1))
    assert app._update_lock.acquire(blocking=False)
    try:
        res = app.app.test_client().post("/api/download-update").get_json()
    finally:
        app._update_lock.release()
    assert res["ok"] is False and res["busy"] is True
    assert called == []
