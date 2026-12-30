import importlib.metadata
import json
import os
import re
import shutil
import sys
import sysconfig
from pathlib import Path

from .paths import read_source


_PY = re.compile(r"python(?:3(?:\.\d+)?)?\Z", re.I)
_VENV_VERSION = re.compile(r"^version(?:_info)?[ \t]*=[ \t]*(\d{1,3}\.\d{1,3}(?:\.\d{1,3})?)", re.M)
_IMPORT = re.compile(r"^\s*(?:from|import)\s+([a-zA-Z_]\w*)", re.M)
_MISSING_PY = re.compile(r"""No module named ['"]([a-zA-Z_]\w*)""")
_MISSING_JS = re.compile(r"""Cannot find (?:module|package) ['"](@[\w.-]+/[\w.-]+|[\w.-]+)""")
_JS_NAME = re.compile(r"(?:@[\w.-]+/)?[a-zA-Z0-9][\w.-]*\Z")
_DISTRIBUTIONS = {"PIL": "Pillow", "yaml": "PyYAML", "cv2": "opencv-python", "dotenv": "python-dotenv",
                  "bs4": "beautifulsoup4", "sklearn": "scikit-learn"}


def _venv_version(config: Path) -> str:
    try:
        with config.open("rb") as file:
            contents = file.read(8192).decode("utf-8-sig")
    except (OSError, UnicodeError):
        return ""
    match = _VENV_VERSION.search(contents)
    return match[1] if match else ""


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
    if path is not None and _PY.fullmatch(name):
        names = set(_MISSING_PY.findall(output))
        if source and source.suffix == ".py":
            try:
                _, code, _ = read_source(source)
                names.update(_IMPORT.findall(code))
            except (OSError, UnicodeError, ValueError):
                pass
        env = path.parent.parent
        sites: list[Path] = []
        config = env / "pyvenv.cfg"
        version = ""
        if config.is_file():
            version = _venv_version(config)
            if os.name == "nt":
                sites = [env / "Lib" / "site-packages"]
            elif version:
                major_minor = ".".join(version.split(".")[:2])
                sites = [env / "lib" / f"python{major_minor}" / "site-packages"]
        elif path.absolute() == Path(sys.executable).absolute() and not getattr(sys, "frozen", False):
            version = sys.version.split()[0]
            sites = [Path(sysconfig.get_path(kind)) for kind in ("purelib", "platlib")]
        if version:
            result["Python"] = f"Python {version}"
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
