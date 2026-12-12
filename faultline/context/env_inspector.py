import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from .paths import read_source


_TOOLS = {"node": ("--version",), "gcc": ("--version",), "g++": ("--version",),
          "clang": ("--version",), "clang++": ("--version",), "rustc": ("--version",), "go": ("version",)}
_PY = re.compile(r"python(?:3(?:\.\d+)?)?\Z", re.I)
_IMPORT = re.compile(r"^\s*(?:from|import)\s+([a-zA-Z_]\w*)", re.M)
_MISSING_PY = re.compile(r"""No module named ['"]([a-zA-Z_]\w*)""")
_MISSING_JS = re.compile(r"""Cannot find (?:module|package) ['"](@[\w.-]+/[\w.-]+|[\w.-]+)""")
_JS_NAME = re.compile(r"(?:@[\w.-]+/)?[a-zA-Z0-9][\w.-]*\Z")
_DISTRIBUTIONS = {"PIL": "Pillow", "yaml": "PyYAML", "cv2": "opencv-python", "dotenv": "python-dotenv",
                  "bs4": "beautifulsoup4", "sklearn": "scikit-learn"}


def _version(path: Path, args: tuple[str, ...], directory: Path) -> str:
    # Only query the recognized executable from the original invocation.
    from ..shell import external_launch

    try:
        with external_launch() as env:
            result = subprocess.run(
                (str(path), *args), cwd=directory, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                timeout=0.75, encoding="utf-8", errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode == 0:
        for line in (result.stdout or result.stderr).splitlines():
            if line.strip():
                return line.strip()[:180]
    return ""


def _json_file(path: Path, root: Path) -> dict:
    try:
        path = path.resolve(strict=True)
        if path.is_relative_to(root):
            with path.open("rb") as file:
                data = file.read(128 * 1024 + 1)
            if len(data) <= 128 * 1024 and isinstance(value := json.loads(data), dict):
                return value
    except (OSError, UnicodeError, ValueError, RecursionError):
        pass
    return {}


def versions(
    argv: list[str] | None, directory: Path, root: Path, output: str, source: Path | None,
) -> dict[str, str]:
    result: dict[str, str] = {}
    chosen = shutil.which(argv[0]) if argv else None
    path = directory / chosen if chosen else None
    name = path.stem.lower() if path else ""
    python = path is not None and _PY.fullmatch(name)
    if path and (args := ("-I", "-S", "--version") if python else _TOOLS.get(name)):
        runtime = _version(path, args, directory)
        if runtime:
            result["Python" if python else name] = runtime
    if python:
        names = set(_MISSING_PY.findall(output))
        if source and source.suffix == ".py":
            try:
                _, code, _ = read_source(source)
                names.update(_IMPORT.findall(code))
            except (OSError, UnicodeError, ValueError):
                pass
        env = path.parent.parent
        sites: list[Path] = []
        if (env / "pyvenv.cfg").is_file():
            if os.name == "nt":
                sites = [env / "Lib" / "site-packages"]
            elif match := re.search(r"Python (\d+\.\d+)", result.get("Python", "")):
                sites = [env / "lib" / f"python{match[1]}" / "site-packages"]
        elif path.absolute() == Path(sys.executable).absolute() and not getattr(sys, "frozen", False):
            sites = [Path(sysconfig.get_path(kind)) for kind in ("purelib", "platlib")]
        wanted = {_DISTRIBUTIONS.get(name, name).lower() for name in sorted(names)[:16]}
        if sites and wanted:
            try:
                for package in importlib.metadata.distributions(path=list(dict.fromkeys(map(str, sites)))):
                    project = package.metadata.get("Name", "")
                    if project.lower() in wanted and package.version:
                        result[f"Python package {project}"] = package.version[:64]
            except (OSError, ValueError, UnicodeError):
                pass
    if name in {"node", "npm", "npx"} or (source and source.suffix in {".js", ".ts", ".mjs", ".cjs", ".tsx", ".jsx"}):
        manifest = _json_file((source.parent if source else directory) / "package.json", root)
        manifest = manifest or _json_file(root / "package.json", root)
        names = set(_MISSING_JS.findall(output))
        for field in ("dependencies", "devDependencies"):
            if isinstance(items := manifest.get(field), dict):
                names.update(items)
        for package in sorted(names)[:20]:
            if not _JS_NAME.fullmatch(package) or ".." in package:
                continue
            for base in dict.fromkeys((directory, root)):
                installed = _json_file(base / "node_modules" / package / "package.json", root)
                if isinstance(version := installed.get("version"), str):
                    result[f"JavaScript package {package}"] = version[:64]
                    break
    return result
