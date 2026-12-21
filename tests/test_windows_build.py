"""Exercise the installer verification gates without installing software on a developer's PC."""
import hashlib
from pathlib import Path
import runpy
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
verify = runpy.run_path(str(ROOT / ".github/scripts/verify_windows.py"))["verify"]


@pytest.mark.parametrize("failure", [None, "installer", "app_arch", "cli_arch", "version", "desktop", "render"])
def test_checksum_only_after_installed_app_and_cli_pass(tmp_path, monkeypatch, failure):
    desktop = tmp_path / "desktop"
    (desktop / "dist").mkdir(parents=True)
    (desktop / "package.json").write_text('{"version": "1.2.3"}')
    installer = desktop / "dist/Freehand-Beta-Setup-1.2.3.exe"
    installer.write_bytes(b"test installer")
    work = tmp_path / "runner temp"
    work.mkdir()
    app = work / "installed/Freehand.exe"
    cli = work / "installed/resources/freehand/freehand.exe"
    monkeypatch.setenv("FREEHAND_BIN", "unrelated-cli")

    def run(args, *, check, cwd, timeout, env=None, **kwargs):
        assert check and cwd == work and timeout > 0
        if isinstance(args, str):
            assert args == f'"{installer}" /S /D={app.parent}'
            if failure == "installer":
                raise subprocess.CalledProcessError(1, args)
            cli.parent.mkdir(parents=True)
            for exe, case in ((app, "app_arch"), (cli, "cli_arch")):
                machine = b"\x4c\x01" if failure == case else b"\x64\x86"
                exe.write_bytes(b"MZ".ljust(60, b"\0") + b"\x40\0\0\0PE\0\0" + machine)
            return
        assert "FREEHAND_BIN" not in env
        if args[0] == cli:
            assert args[1:] == ["--version"]
            version = "0.0.1" if failure == "version" else "1.2.3"
            return subprocess.CompletedProcess(args, 0, stdout=f"freehand {version}\n")
        assert args[0] == app and env["FREEHAND_DESKTOP_SMOKE"] == "1"
        if failure == "desktop":
            raise subprocess.CalledProcessError(1, args)
        Path(env["FREEHAND_DESKTOP_SHOT"]).write_bytes(b"bad" if failure == "render" else b"\x89PNG\r\n\x1a\n")

    monkeypatch.setattr(subprocess, "run", run)
    checksum = installer.with_suffix(".exe.sha256")
    if failure:
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            verify(desktop, work)
        assert not checksum.exists()
    else:
        digest = hashlib.sha256(installer.read_bytes()).hexdigest()
        assert verify(desktop, work) == ("1.2.3", installer.name, digest)
        assert checksum.read_bytes() == f"{digest}  {installer.name}\n".encode()
