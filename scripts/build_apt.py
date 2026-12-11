import argparse
import gzip
import lzma
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
PACKAGE = f"faultline_{VERSION}_amd64.deb"


def build_package(archive: Path, destination: Path, directory: Path) -> None:
    binary = directory / "usr/bin/faultline"
    binary.parent.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as release:
        member = release.getmember("faultline")
        if not member.isfile():
            raise SystemExit("The archive must contain a regular Faultline executable.")
        with release.extractfile(member) as source, binary.open("wb") as target:
            header = source.read(20)
            if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
                raise SystemExit("The archive must contain a Linux x86-64 executable.")
            target.write(header)
            shutil.copyfileobj(source, target)
    binary.chmod(0o755)
    info = directory / "DEBIAN"
    info.mkdir()
    (info / "control").write_text(
        f"Package: faultline\nVersion: {VERSION}\nArchitecture: amd64\n"
        "Section: utils\nPriority: optional\n"
        "Maintainer: AmitabhDey-byte <amitabhdey101@gmail.com>\n"
        "Depends: libc6 (>= 2.31), zlib1g\n"
        f"Installed-Size: {(binary.stat().st_size + 1023) // 1024}\n"
        "Homepage: https://github.com/AmitabhDey-byte/Faultline\n"
        "Description: Interactive terminal diagnostics\n"
        " Faultline explains failed commands using offline rules, a local model,\n"
        " or an explicitly authorized request to the user's inference provider.\n",
        encoding="utf-8",
    )
    doc = directory / "usr/share/doc/faultline"
    doc.mkdir(parents=True)
    shutil.copyfile(ROOT / "LICENSE", doc / "copyright")
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zgzip", "--build", directory, destination], check=True)


def build_index(repo: Path, key: str, home: Path | None, passphrase_stdin: bool) -> list[str]:
    contents = subprocess.check_output(["apt-ftparchive", "packages", "."], cwd=repo)
    (repo / "Packages").write_bytes(contents)
    (repo / "Packages.gz").write_bytes(gzip.compress(contents, mtime=0))
    (repo / "Packages.xz").write_bytes(lzma.compress(contents))
    release = subprocess.check_output([
        "apt-ftparchive", "-o", "APT::FTPArchive::Release::Origin=Faultline",
        "-o", "APT::FTPArchive::Release::Label=Faultline",
        "-o", "APT::FTPArchive::Release::Architectures=amd64", "release", ".",
    ], cwd=repo)
    (repo / "Release").write_bytes(release)
    gpg = ["gpg", "--homedir", str(home)] if home else ["gpg"]
    with (repo / "faultline-archive-keyring.asc").open("wb") as public_key:
        subprocess.run([*gpg, "--armor", "--export", key], stdout=public_key, check=True)
    sign = [*gpg, "--local-user", key, "--digest-algo", "SHA512"]
    if passphrase_stdin:
        sign.extend(["--batch", "--pinentry-mode", "loopback", "--passphrase-fd", "0"])
    subprocess.run([*sign, "--clearsign", "--output", repo / "InRelease", repo / "Release"], check=True)
    subprocess.run([*gpg, "--verify", repo / "InRelease"], check=True)
    return ["Packages", "Packages.gz", "Packages.xz", "faultline-archive-keyring.asc", "InRelease"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Debian package and optionally sign an APT index.")
    parser.add_argument("--archive", type=Path, default=ROOT / "dist" / f"faultline-{VERSION}-linux-x64.tar.gz")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/apt")
    parser.add_argument("--signing-key")
    parser.add_argument("--gpg-home", type=Path)
    parser.add_argument("--passphrase-stdin", action="store_true")
    args = parser.parse_args()
    if args.passphrase_stdin and not args.signing_key:
        parser.error("--passphrase-stdin requires --signing-key")
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="faultline-deb-") as temp:
        work = Path(temp)
        repo = work / "repo"
        repo.mkdir()
        build_package(args.archive, repo / PACKAGE, work / "package")
        assets = [PACKAGE]
        if args.signing_key:
            assets += build_index(repo, args.signing_key, args.gpg_home, args.passphrase_stdin)
        for name in assets:
            destination = args.output / name
            shutil.copyfile(repo / name, destination)
            print(destination)


if __name__ == "__main__":
    main()
