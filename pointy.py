r"""Start Pointy: py pointy.py  (opens the Electron app in ui/, which runs this file again with --backend
as its engine). How it all fits together: HOW_IT_WORKS.md."""
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    if "--backend" in sys.argv:
        from app.main import main
        main()
    else:
        ui = Path(__file__).with_name("ui")
        if not (ui / "node_modules").exists():
            subprocess.run("npm install", cwd=ui, shell=True, check=True)
        try:
            sys.exit(subprocess.run("npm start", cwd=ui, shell=True).returncode)
        except KeyboardInterrupt:  # Ctrl+C reaches the app too; it closes itself
            pass
