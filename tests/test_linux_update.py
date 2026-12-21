#!/usr/bin/env python3
"""Tests fuer die Linux-Fassung: Update-Eintrag im Manifest, stilles
Selbst-Update der Programmdatei, Menueeintrag und die Launcher-Helfer.

Das echte Programm (PyInstaller-Onefile) prueft tests/linux_update_probe.py
in der CI.

  .venv/bin/python -m pytest tests/test_linux_update.py -v
"""
import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import update  # noqa: E402

URL = "https://www.schiller-offenburg.de/classmatcher/Schiller-Klassen-Mixer-v9.9.9-linux"
MANIFEST = {
    "version": "9.9.9",
    "win_url": "https://www.schiller-offenburg.de/classmatcher/X-v9.9.9.exe",
    "sha256": "win",
    "mac_url": "https://www.schiller-offenburg.de/classmatcher/X-v9.9.9.dmg",
    "mac_sha256": "mac",
    "linux_url": URL,
    "linux_sha256": "lin",
}


def fake_program(path: Path, version: str = "9.9.9", rc: int = 0) -> Path:
    """Kleines Shell-Programm, das wie die echte App auf --version antwortet
    und seine Umgebung in eine Datei daneben schreibt."""
    path.write_text(
        "#!/bin/sh\n"
        f'env > "$(dirname "$0")/env-$(basename "$0").txt"\n'
        f'[ "$1" = "--version" ] && echo "{version}"\n'
        f"exit {rc}\n")
    path.chmod(0o755)
    return path


# ── Manifest ─────────────────────────────────────────────────────────────

def test_check_for_update_uses_linux_entries_on_linux(monkeypatch):
    monkeypatch.setattr(update.platform, "system", lambda: "Linux")
    info = update.check_for_update("1.0.0", _fetcher=lambda cfg: MANIFEST,
                                   _config=lambda: {})
    assert info["update_available"] is True
    assert info["download_url"] == URL
    assert info["sha256"] == "lin"


def test_check_for_update_without_linux_entry_offers_nothing(monkeypatch):
    # Nie die Windows-EXE auf Linux anbieten.
    monkeypatch.setattr(update.platform, "system", lambda: "Linux")
    m = {k: v for k, v in MANIFEST.items() if not k.startswith("linux")}
    info = update.check_for_update("1.0.0", _fetcher=lambda cfg: m,
                                   _config=lambda: {})
    assert info["update_available"] is False
    assert info["download_url"] is None
    assert info["latest"] == "9.9.9"


def test_check_for_update_windows_and_mac_unchanged(monkeypatch):
    for system, url, sha in (("Windows", MANIFEST["win_url"], "win"),
                             ("Darwin", MANIFEST["mac_url"], "mac")):
        monkeypatch.setattr(update.platform, "system", lambda s=system: s)
        info = update.check_for_update("1.0.0", _fetcher=lambda cfg: MANIFEST,
                                       _config=lambda: {})
        assert (info["download_url"], info["sha256"]) == (url, sha)


# ── Programmpfad ─────────────────────────────────────────────────────────

def test_linux_binary_path_for_frozen_program_in_writable_folder(tmp_path):
    exe = fake_program(tmp_path / "Schiller-Klassen-Mixer")
    got = update.linux_binary_path(_system=lambda: "Linux", _frozen=True,
                                   _executable=str(exe))
    assert got == exe


def test_linux_binary_path_none_elsewhere(tmp_path):
    exe = fake_program(tmp_path / "Schiller-Klassen-Mixer")
    assert update.linux_binary_path(_system=lambda: "Darwin", _frozen=True,
                                    _executable=str(exe)) is None
    assert update.linux_binary_path(_system=lambda: "Linux", _frozen=False,
                                    _executable=str(exe)) is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root darf ueberall schreiben")
def test_linux_binary_path_none_in_readonly_folder(tmp_path):
    folder = tmp_path / "ro"
    folder.mkdir()
    exe = fake_program(folder / "Schiller-Klassen-Mixer")
    folder.chmod(0o555)
    try:
        assert update.linux_binary_path(_system=lambda: "Linux", _frozen=True,
                                        _executable=str(exe)) is None
    finally:
        folder.chmod(0o755)


# ── Version der neuen Datei ──────────────────────────────────────────────

def test_binary_version_reads_version_flag(tmp_path):
    assert update._binary_version(fake_program(tmp_path / "p", "1.6.29")) == (1, 6, 29)


def test_binary_version_empty_on_failure(tmp_path):
    assert update._binary_version(fake_program(tmp_path / "p", "1.6.29", rc=1)) == ()
    broken = tmp_path / "kaputt"
    broken.write_bytes(b"\x7fELF kaputt")
    broken.chmod(0o755)
    assert update._binary_version(broken) == ()


def test_binary_version_runs_with_fresh_pyinstaller_env(tmp_path, monkeypatch):
    # Aus der laufenden Onefile-App heraus gestartet, wuerde das neue
    # Programm sonst den Entpack-Ordner der laufenden App mitbenutzen.
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEIabc")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/lib")
    p = fake_program(tmp_path / "p")
    update._binary_version(p)
    env = (tmp_path / "env-p.txt").read_text().splitlines()
    assert "PYINSTALLER_RESET_ENVIRONMENT=1" in env
    assert "LD_LIBRARY_PATH=/opt/lib" in env


def test_child_env_drops_bundle_library_path_without_original(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEIabc")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    env = update.child_env(frozen=True)
    assert "LD_LIBRARY_PATH" not in env


def test_child_env_keeps_library_path_when_not_frozen(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/usr/local/lib")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    assert update.child_env(frozen=False)["LD_LIBRARY_PATH"] == "/usr/local/lib"


# ── Stilles Update ───────────────────────────────────────────────────────

class FakeDownload:
    """Stellvertreter fuer update.download_update: legt die "geladene"
    Datei in den Zielordner und ruft den Installer wie das Original."""

    def __init__(self, version="9.9.9", rc=0, ok=True):
        self.version, self.rc, self.ok = version, rc, ok
        self.calls = []

    def __call__(self, url, *, expected_sha256=None, _target_dir=None,
                 _installer=None):
        self.calls.append((url, expected_sha256, Path(_target_dir)))
        if not self.ok:
            return {"ok": False, "fallback_url": url}
        f = Path(_target_dir) / url.rsplit("/", 1)[-1]
        fake_program(f, self.version, self.rc)
        f.chmod(0o644)  # Browser-Downloads und urllib setzen kein x-Bit
        installed = bool(_installer(f))
        return {"ok": True, "path": str(f), "installed": installed}


@pytest.fixture
def installed(tmp_path):
    folder = tmp_path / "bin"
    folder.mkdir()
    return fake_program(folder / "Schiller-Klassen-Mixer", "1.6.28")


def run_update(installed, dl, **kw):
    args = dict(expected_sha256="lin", binary=installed,
                current_version="1.6.28", latest="9.9.9", _download=dl)
    args.update(kw)
    return update.download_linux_update(URL, **args)


def test_update_replaces_program_in_place(installed):
    dl = FakeDownload()
    res = run_update(installed, dl)
    assert res == {"ok": True, "installed": True, "path": str(installed)}
    assert update._binary_version(installed) == (9, 9, 9)
    assert installed.stat().st_mode & stat.S_IXUSR
    # Geladen wird neben die App (gleiches Dateisystem, atomares Ersetzen),
    # danach ist der Zwischenordner wieder weg.
    assert dl.calls[0][2].parent == installed.parent
    assert not dl.calls[0][2].exists()
    assert sorted(p.name for p in installed.parent.iterdir()
                  if not p.name.startswith("env-")) == [installed.name]


def test_update_running_program_keeps_its_file(installed):
    # Die laufende App haelt ihre alte Datei offen; os.replace tauscht nur
    # den Verzeichniseintrag, die geoeffnete Datei bleibt unveraendert.
    with open(installed, "rb") as running:
        before = running.read()
        run_update(installed, FakeDownload())
        running.seek(0)
        assert running.read() == before
    assert installed.read_bytes() != before


def test_update_without_checksum_is_refused(installed):
    dl = FakeDownload()
    res = run_update(installed, dl, expected_sha256=None)
    assert res["ok"] is False and res["fallback_url"] == URL
    assert dl.calls == []
    assert update._binary_version(installed) == (1, 6, 28)


def test_update_with_wrong_version_is_refused(installed):
    res = run_update(installed, FakeDownload(version="9.9.8"))
    assert res["ok"] is False and res["fallback_url"] == URL
    assert update._binary_version(installed) == (1, 6, 28)
    assert sorted(p.name for p in installed.parent.iterdir()
                  if not p.name.startswith("env-")) == [installed.name]


def test_update_not_newer_than_current_is_refused(installed):
    res = run_update(installed, FakeDownload(version="1.6.28"),
                     latest="1.6.28")
    assert res["ok"] is False
    assert update._binary_version(installed) == (1, 6, 28)


def test_update_with_broken_program_is_refused(installed):
    res = run_update(installed, FakeDownload(rc=1))
    assert res["ok"] is False
    assert update._binary_version(installed) == (1, 6, 28)


def test_update_download_failure_is_passed_through(installed):
    res = run_update(installed, FakeDownload(ok=False))
    assert res == {"ok": False, "fallback_url": URL}
    assert update._binary_version(installed) == (1, 6, 28)


def test_update_replace_failure_keeps_old_program(installed):
    def boom(a, b):
        raise OSError("schreibgeschuetzt")

    res = run_update(installed, FakeDownload(), _replace=boom)
    assert res["ok"] is False
    assert update._binary_version(installed) == (1, 6, 28)


# ── Menueeintrag ─────────────────────────────────────────────────────────

def test_desktop_entry_written_with_program_path(tmp_path):
    (tmp_path / "Mein Ordner").mkdir()
    exe = fake_program(tmp_path / "Mein Ordner" / "Schiller-Klassen-Mixer")
    icon = tmp_path / "logo.png"
    icon.write_bytes(b"PNG")
    home = tmp_path / "home"
    assert update.install_linux_desktop_entry(exe, _home=home, _icon=icon) is True
    entry = home / ".local/share/applications/schiller-klassen-mixer.desktop"
    text = entry.read_text()
    assert "[Desktop Entry]" in text
    assert f'Exec="{exe}"\n' in text
    assert "Name=Schiller-Klassen-Mixer\n" in text
    copied = home / ".local/share/icons/hicolor/256x256/apps/schiller-klassen-mixer.png"
    assert copied.read_bytes() == b"PNG"
    assert f"Icon={copied}\n" in text


def test_desktop_entry_idempotent_and_follows_moves(tmp_path):
    icon = tmp_path / "logo.png"
    icon.write_bytes(b"PNG")
    home = tmp_path / "home"
    a = fake_program(tmp_path / "a")
    assert update.install_linux_desktop_entry(a, _home=home, _icon=icon) is True
    assert update.install_linux_desktop_entry(a, _home=home, _icon=icon) is False
    b = fake_program(tmp_path / "b")
    assert update.install_linux_desktop_entry(b, _home=home, _icon=icon) is True
    entry = home / ".local/share/applications/schiller-klassen-mixer.desktop"
    assert f'Exec="{b}"\n' in entry.read_text()


def test_desktop_entry_escapes_special_characters(tmp_path):
    folder = tmp_path / 'a"b$c'
    folder.mkdir()
    exe = fake_program(folder / "x")
    home = tmp_path / "home"
    update.install_linux_desktop_entry(exe, _home=home, _icon=tmp_path / "fehlt.png")
    text = (home / ".local/share/applications/schiller-klassen-mixer.desktop").read_text()
    escaped = str(exe).replace('"', '\\\\"').replace("$", "\\\\$")
    assert f'Exec="{escaped}"\n' in text


def test_desktop_entry_never_raises(tmp_path):
    blocker = tmp_path / "home"
    blocker.write_text("eine Datei, kein Ordner")
    assert update.install_linux_desktop_entry(
        tmp_path / "x", _home=blocker, _icon=tmp_path / "fehlt.png") is False


# ── Routen ───────────────────────────────────────────────────────────────

@pytest.fixture
def linux_route(monkeypatch, tmp_path):
    import app
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app, "_auto_result", None)
    monkeypatch.setattr(update, "check_for_update", lambda v: {
        "update_available": True, "latest": "9.9.9", "download_url": URL,
        "sha256": "lin"})
    monkeypatch.setattr(update, "mac_bundle_path", lambda: None)
    monkeypatch.setattr(update, "linux_binary_path", lambda: tmp_path / "bin" / "X")
    return app


def test_check_update_reports_auto_install_on_linux(linux_route):
    data = linux_route.app.test_client().get("/api/check-update").get_json()
    assert data["auto_install"] is True


def test_download_route_uses_linux_update(linux_route, monkeypatch, tmp_path):
    app = linux_route
    seen = {}

    def fake(u, *, expected_sha256=None, binary=None, current_version=None,
             latest=None):
        seen.update(url=u, sha=expected_sha256, binary=binary,
                    current=current_version, latest=latest,
                    busy=app._update_lock.locked())
        return {"ok": True, "installed": True, "path": str(binary)}

    monkeypatch.setattr(update, "download_linux_update", fake)
    client = app.app.test_client()
    res = client.post("/api/download-update").get_json()
    again = client.post("/api/download-update").get_json()
    assert res["installed"] is True and again == res
    assert seen == {"url": URL, "sha": "lin", "binary": tmp_path / "bin" / "X",
                    "current": app.APP_VERSION, "latest": "9.9.9", "busy": True}


# ── Launcher ─────────────────────────────────────────────────────────────

def test_launcher_version_flag_prints_app_version(capsys):
    import app
    import launcher
    with pytest.raises(SystemExit) as ex:
        launcher._handle_version_flag(["prog", "--version"])
    assert ex.value.code == 0
    assert capsys.readouterr().out.strip() == app.APP_VERSION


def test_launcher_version_flag_ignores_other_arguments(capsys):
    import launcher
    launcher._handle_version_flag(["prog"])
    launcher._handle_version_flag(["prog", "-psn_0_123"])
    assert capsys.readouterr().out == ""


def test_launcher_restores_library_path_for_child_programs(monkeypatch):
    # Browser, xdg-open und notify-send sollen die System-Bibliotheken
    # laden, nicht die aus dem Entpack-Ordner der App.
    import launcher
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEIabc")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/lib")
    launcher._restore_linux_env()
    assert os.environ["LD_LIBRARY_PATH"] == "/opt/lib"
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEIabc")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    launcher._restore_linux_env()
    assert "LD_LIBRARY_PATH" not in os.environ
