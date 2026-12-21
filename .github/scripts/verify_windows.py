"""Exercise the NSIS installer on a disposable Windows runner before uploading it."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def require_x64(exe):
    # NSIS itself can be 32-bit. The two installed executables must be AMD64.
    with exe.open("rb") as binary:
        binary.seek(0x3C)
        binary.seek(int.from_bytes(binary.read(4), "little"))
        if binary.read(6) != b"PE\0\0\x64\x86":
            raise ValueError(f"Expected a Windows x64 executable at {exe}")


def smoke_test(app_dir, version, work):
    app = app_dir / "Freehand.exe"
    cli = app_dir / "resources" / "freehand" / "freehand.exe"
    require_x64(app)
    require_x64(cli)
    env = dict(os.environ, FREEHAND_HOME=str(work / "home"))
    env.pop("FREEHAND_BIN", None)
    result = subprocess.run([cli, "--version"], cwd=work, env=env, check=True, timeout=30,
                            stdout=subprocess.PIPE, text=True)
    if result.stdout.strip() != f"freehand {version}":
        raise ValueError(f"Bundled CLI version does not match desktop {version}")

    # Smoke mode checks the local service and Electron bridge, captures the UI and shuts down its service.
    shot = work / "welcome.png"
    env.update(FREEHAND_DESKTOP_SMOKE="1", FREEHAND_DESKTOP_SHOT=str(shot))
    subprocess.run([app, "--disable-gpu"], cwd=work, env=env, check=True, timeout=90)
    if not shot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("The installed desktop app did not render a PNG")


def verify(desktop, work):
    version = json.loads((desktop / "package.json").read_text(encoding="utf-8"))["version"]
    installer = desktop / "dist" / f"Freehand-Beta-Setup-{version}.exe"
    app_dir = work / "installed"
    # NSIS requires /D to come last, without quotes even if the path contains spaces.
    subprocess.run(f'"{installer}" /S /D={app_dir}', check=True, timeout=180, cwd=work)
    smoke_test(app_dir, version, work)

    sha256 = hashlib.sha256()
    with installer.open("rb") as binary:
        for chunk in iter(lambda: binary.read(1024 * 1024), b""):
            sha256.update(chunk)
    digest = sha256.hexdigest()
    checksum = installer.with_suffix(".exe.sha256")
    checksum.write_text(f"{digest}  {installer.name}\n", encoding="ascii", newline="\n")
    return version, installer.name, digest


if __name__ == "__main__":
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("Run the installer check on a disposable Windows Actions runner.")
    work = Path(tempfile.mkdtemp(prefix="freehand-", dir=os.environ["RUNNER_TEMP"]))
    version, filename, digest = verify(Path(__file__).resolve().parents[2] / "desktop", work)
    revision = os.environ["GITHUB_SHA"]
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"build={version}-{revision[:8]}", f"installer={filename}", sep="\n", file=output)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print(f"### Freehand {version} for Windows x64 (unsigned preview)\n", file=summary)
        print(f"Installed and tested the desktop app and bundled CLI from commit {revision}.\n", file=summary)
        print(f"SHA-256 of {filename}\n\n    {digest}", file=summary)
