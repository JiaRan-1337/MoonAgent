import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if sys.platform != "win32":
    raise SystemExit("Use Windows Python")

root = Path(__file__).resolve().parent
with TemporaryDirectory() as tmp:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onefile",
            "--console",
            "--noupx",
            "--paths",
            "src",
            "--add-data",
            str(root / "src/openmoon/web") + ";openmoon/web",
            "--distpath",
            str(root),
            "--specpath",
            tmp,
            "--workpath",
            tmp,
            "--collect-data",
            "jsonschema_specifications",
            "--collect-data",
            "certifi",
            "--copy-metadata",
            "openai",
            "--log-level",
            "WARN",
            "--noconfirm",
            str(root / "OpenMoon.py"),
        ],
        cwd=root,
        check=True,
    )
