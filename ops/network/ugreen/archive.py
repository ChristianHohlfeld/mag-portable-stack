"""Acquire the pinned AX900 archive before installation. Never publish it."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile

NAME = "UGREEN_AIC-AX900_LinuxDriver_V1.1.zip"
SIZE = 3942645
SHA = "85d3e0d62d82f874ad3aa3fe12061658aeca570adfeccff526c055a5e6218bd6"
URL = "https://download.lulian.cn/2026-drive/" + NAME
CACHE = Path("/var/cache/mag")
HELP = (f"Benötigt wird {NAME} ({SIZE} Bytes, SHA-256 {SHA}). "
        "Private Kopie außerhalb des Repos bereitstellen und erneut starten mit "
        f'sudo MAG_UGREEN_ZIP="$HOME/Downloads/{NAME}" ./install.sh --epyc')


def verify(path):
    if not path.exists():
        raise ValueError("Angegebene ZIP-Datei fehlt")
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Keine reguläre ZIP-Datei oder Link")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("Keine reguläre Datei")
        data = f.read(SIZE + 1)
    if len(data) != SIZE or hashlib.sha256(data).hexdigest() != SHA:
        raise ValueError("Dateigröße oder SHA-256 falsch")
    return data


def download(path):
    url = os.environ.get("MAG_UGREEN_URL") or URL
    if not url.startswith("https://") or any(c in url for c in '"\\') or not url.isprintable():
        raise ValueError("Ungültige HTTPS-Quelle")
    cmd = ["curl", "-q", "--proto", "=https", "--proto-redir", "=https",
           "--max-time", "45", "--max-filesize", str(SIZE), "--retry", "2",
           "--fail", "--silent", "--location", "--output", str(path),
           "--write-out", "%{http_code}", "--config", "-"]
    if url == URL:
        cmd.extend(["--referer", "https://www.lulian.cn/download/462.html"])
    # Private mirror URLs can be signed. Keep them out of argv and diagnostics.
    result = subprocess.run(cmd, input=f'url = "{url}"\n', text=True, capture_output=True)
    if result.returncode or result.stdout != "200":
        status = result.stdout if result.stdout.isdigit() else "unbekannt"
        raise ValueError(f"Archiv fehlt, Download fehlgeschlagen (HTTP {status})")


def stage(directory, local=None):
    if directory.is_symlink():
        raise ValueError("Link statt Cache")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = directory.stat()
    if st.st_uid != os.geteuid() or st.st_mode & 0o022:
        raise ValueError("Cache-Besitzer oder Schreibrechte prüfen")
    target = directory / "ugreen.zip"
    if target.is_symlink():
        raise ValueError("Link statt Archiv")
    if target.exists():
        if target.stat().st_nlink != 1 or not target.is_file():
            raise ValueError("Ungültiger Cache-Eintrag")
        if not local:
            try:
                verify(target)
            except ValueError:
                raise ValueError("Cache /var/cache/mag/ugreen.zip beschädigt") from None
            return
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        pending = Path(tmp) / "pending"
        if local:
            pending.write_bytes(verify(Path(local)))
        else:
            download(pending)
        verify(pending)
        pending.chmod(0o600)
        os.replace(pending, target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", type=Path, help="verify a local archive without writing")
    mode.add_argument("--stage", type=Path, default=CACHE, help="private cache directory")
    args = parser.parse_args()
    try:
        if args.check:
            verify(args.check)
        else:
            stage(args.stage, os.environ.get("MAG_UGREEN_ZIP"))
    except (OSError, ValueError) as error:
        reason = error.strerror if isinstance(error, OSError) else str(error)
        raise SystemExit(f"UGREEN AX900: {reason}. {HELP}") from None
    print("UGREEN AX900 V1.1: Größe und SHA-256 geprüft")
