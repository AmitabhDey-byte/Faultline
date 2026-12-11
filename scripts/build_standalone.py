import json
import platform
import subprocess
import sys
import tarfile
import tomllib
from importlib.metadata import version
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    release = project["version"]
    npm = json.loads((root / "package.json").read_text(encoding="utf-8"))
    if npm["version"] != release or version(project["name"]) != release:
        raise SystemExit("Install this release with the standalone extra and match the npm version.")
    architecture = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(platform.machine().lower())
    if sys.platform == "win32" and architecture == "x64":
        target = "windows"
    elif sys.platform.startswith("linux") and architecture:
        target = "linux"
    else:
        raise SystemExit("Build the standalone app on Windows x64 or Linux.")

    dist = root / "dist" / target
    build = root / "build" / target
    dist.mkdir(parents=True, exist_ok=True)
    build.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--console", "--name", "faultline",
        "--distpath", str(dist), "--workpath", str(build), "--specpath", str(build),
        "--paths", str(root), "--copy-metadata", project["name"], "--copy-metadata", "textual",
        "--collect-all", "textual", "--add-data", f"{root / 'shell'}:faultline/shell",
        str(root / "faultline" / "__main__.py"),
    ], cwd=root, check=True)
    if target == "linux":
        archive = root / "dist" / f"faultline-{release}-linux-{architecture}.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(dist / "faultline", arcname="faultline")
            bundle.add(root / "LICENSE", arcname="LICENSE")
        print(archive)


if __name__ == "__main__":
    main()
