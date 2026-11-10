r"""Build the one-click Windows installer: ui\dist\Pointy-Setup-<version>.exe

    .venv\Scripts\python build_installer.py             # everything
    .venv\Scripts\python build_installer.py --app-only  # reuse build\engine's Python and packages

What it does:
1. The engine: Windows' official embeddable Python (a self-contained folder, nothing to install), with
   every package from requirements.txt installed into it, plus app\ and pointy.py.  -> build\engine\
2. The app: electron-builder packs ui\ and that engine into an NSIS installer that needs no admin rights,
   installs for the current user, adds Start menu and desktop shortcuts, and starts Pointy when it's done.

People who install it need nothing else: no Python, no Node. Speech and voice models still download on
first use, as in a checkout. Needs Node.js on the machine that builds, and an internet connection."""
import hashlib
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
ENGINE = BUILD / "engine"
UI = ROOT / "ui"
PY_VERSION = "3.12.8"  # the same Python the app is developed and tested on
PY_ZIP = f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"
# The SHA-256 of that zip, recorded on the first build: a changed or tampered download stops the build.
PY_SHA256 = "8d3f33be9eb810f23c102f08475af2854e50484b8e4e06275e937be61ce3d2fb"
LOCK = ROOT / "requirements-lock.txt"  # every package at the exact version that was built and tested


def step(text):
    print(f"\n== {text}", flush=True)


def run(cmd, cwd=None):
    print("  >", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True, shell=isinstance(cmd, str))


def python_runtime():
    step(f"Embeddable Python {PY_VERSION}")
    cache = BUILD / "cache" / Path(PY_ZIP).name
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        print("  downloading", PY_ZIP)
        urllib.request.urlretrieve(PY_ZIP, cache)
    digest = hashlib.sha256(cache.read_bytes()).hexdigest()
    if digest != PY_SHA256:
        cache.unlink()
        sys.exit(f"The Python download doesn't match the recorded checksum ({digest}). Not building with it.")
    py = ENGINE / "python"
    with zipfile.ZipFile(cache) as z:
        z.extractall(py)
    # The embeddable Python only looks where its ._pth file says. Add its site-packages, and the engine
    # folder itself (where app\ lives), and turn on `import site`.
    pth = next(py.glob("python3*._pth"))
    pth.write_text("\n".join([f"python{PY_VERSION.replace('.', '')[:3]}.zip", ".", r"Lib\site-packages", "..",
                              "import site", ""]), encoding="ascii")
    return py


def packages(py):
    step("Pointy's packages")
    # Installed with this (3.12, 64-bit Windows) Python's pip, into the bundled Python's site-packages:
    # the same wheels, without the embeddable Python needing pip of its own.
    run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location",
         "--only-binary=:all:", "--target", py / "Lib" / "site-packages", "-r", ROOT / "requirements.txt",
         "-c", LOCK])  # the packages' own dependencies at tested versions too, so a rebuild is the same app
    # To refresh the lock after changing requirements.txt (then build and test again):
    #   .venv\Scripts\python -m pip list --path build\engine\python\Lib\site-packages --format=freeze
    site = py / "Lib" / "site-packages"
    shutil.rmtree(site / "bin", ignore_errors=True)  # the packages' command-line tools: Pointy never runs them
    for junk in site.rglob("__pycache__"):
        shutil.rmtree(junk, ignore_errors=True)


def app_code():
    step("Pointy's code")
    shutil.copytree(ROOT / "app", ENGINE / "app", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(ROOT / "pointy.py", ENGINE / "pointy.py")


def check_engine(py):
    step("Checking the bundled engine imports everything")
    run([py / "python.exe", "-c", "import app.main, app.ears, app.mouth, app.uia, faster_whisper, piper, "
                                  "sounddevice, pynput, keyring, mss, comtypes, numpy, PIL; print('  engine ok')"],
        cwd=ENGINE)


def icon():
    step("App icon")
    from PIL import Image
    Image.open(UI / "icon.png").save(UI / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])


def installer():
    step("Installer (electron-builder)")
    run("npm ci --no-audit --no-fund", cwd=UI)  # exactly what package-lock.json says, nothing newer
    run("npx electron-builder --win nsis --publish never", cwd=UI)
    out = sorted((UI / "dist").glob("Pointy-Setup-*.exe"), key=lambda p: p.stat().st_mtime)
    if out:
        print(f"\nDone: {out[-1]}  ({out[-1].stat().st_size / 1e6:.0f} MB)")


def main():
    if sys.version_info[:2] != (3, 12) or sys.maxsize < 2 ** 32:
        sys.exit("Run this with 64-bit Python 3.12 (the venv): .venv\\Scripts\\python build_installer.py")
    if "--app-only" in sys.argv and (ENGINE / "python" / "python.exe").exists():
        step("Keeping the engine already in build/engine (--app-only); refreshing Pointy's code")
        shutil.rmtree(ENGINE / "app", ignore_errors=True)
        app_code()
        py = ENGINE / "python"
    else:
        shutil.rmtree(ENGINE, ignore_errors=True)
        py = python_runtime()
        packages(py)
        app_code()
    check_engine(py)
    icon()
    installer()


if __name__ == "__main__":
    main()
