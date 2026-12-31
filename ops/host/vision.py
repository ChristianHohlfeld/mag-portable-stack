"""Install only the selected GGUF pair, validating before publication."""
from pathlib import Path
import hashlib
import json
import re
import subprocess
import tempfile


def install(manifest, folder):
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        for name in ('model.gguf', 'mmproj.gguf'):
            dest = folder/name
            url, digest = (manifest[name][k] for k in ('url', 'sha256'))
            if dest.is_symlink():
                raise SystemExit('Refusing symlink for ' + name)
            if not re.fullmatch(r'https://huggingface\.co/[\w./-]+/resolve/[a-f0-9]{40}/[\w./-]+', url) or not re.fullmatch('[a-f0-9]{64}', digest):
                raise SystemExit('Specify an immutable Hugging Face URL and SHA256 for ' + name)
            part = dest if dest.exists() else Path(temp)/name
            if part != dest:
                subprocess.run(['curl','-fLsS','--proto','=https','--proto-redir','=https','--retry','3','-o',part,url], check=True)
            if part.stat().st_size != manifest[name]['bytes']:
                raise SystemExit('Unexpected size for ' + name)
            with part.open('rb') as f:
                if hashlib.file_digest(f,'sha256').hexdigest() != digest:
                    raise SystemExit('Unexpected hash for ' + name)
        for part in Path(temp).iterdir():
            (folder/part.name).hardlink_to(part)


if __name__ == '__main__':
    install(json.loads(Path('/etc/mag-stack/s23-vision.json').read_text()),
            Path.home()/'models/s23-vision')
