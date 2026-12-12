from pathlib import Path


SOURCE_LIMIT = 256 * 1024
_MARKERS = (".git", ".hg", "pyproject.toml", "package.json", "Cargo.toml", "go.mod", "CMakeLists.txt")
_PRIVATE = {
    ".git", ".hg", ".faultline", ".ssh", ".aws", ".kube", ".venv", "venv", "node_modules", "site-packages",
    "dist-packages", ".envrc", ".netrc", ".npmrc", ".pypirc", "id_rsa", "id_ed25519",
}
_LOCKS = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "bun.lock", "bun.lockb", "go.sum"}


def project_root(directory: Path) -> Path:
    return next((folder for folder in (directory, *directory.parents)
                 if any((folder / mark).exists() for mark in _MARKERS)), directory)


def source_path(root: Path, path: Path) -> Path:
    raw = (root / path).absolute() if not path.is_absolute() else path
    try:
        relative = raw.relative_to(root)
    except ValueError:
        raise ValueError("source is outside the project") from None
    if any(
        name in _PRIVATE or name in _LOCKS or name in {"..", ".env"}
        or name.startswith((".env.", "credentials", "secrets", "private_key"))
        or name.endswith((".lock", ".pem", ".key", ".p12", ".pfx", ".kdbx"))
        or ":" in name
        for name in (part.casefold() for part in relative.parts)
    ):
        raise ValueError("source path is protected")
    try:
        resolved = raw.resolve(strict=True)
    except RuntimeError:
        raise ValueError("source path contains a symlink loop") from None
    if resolved != raw or not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError("source requires a regular in-project file without symlinks")
    return resolved


def read_source(path: Path) -> tuple[bytes, str, str]:
    with path.open("rb") as file:
        raw = file.read(SOURCE_LIMIT + 1)
    if len(raw) > SOURCE_LIMIT or b"\0" in raw:
        raise ValueError("source must be a small text file")
    encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    return raw, raw.decode(encoding), encoding
