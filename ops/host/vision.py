"""Install only the selected GGUF pair, validating before publication."""
from pathlib import Path
import hashlib
import json
import re
import subprocess

manifest = json.loads(Path('/etc/mag-stack/s23-vision.json').read_text())
folder = Path.home()/'models/s23-vision'
folder.mkdir(exist_ok=True, parents=True)
for name in ('model.gguf', 'mmproj.gguf'):
    url, digest = (manifest[name][k] for k in ('url', 'sha256'))
    if not re.fullmatch(r'https://huggingface\.co/[\w./-]+/resolve/[a-f0-9]{40}/[\w./-]+', url) or not re.fullmatch('[a-f0-9]{64}', digest):
        raise SystemExit('Specify an immutable Hugging Face URL and SHA256 for ' + name)
    dest = folder/name
    part = dest if dest.exists() else folder/(name+'.part')
    if not dest.exists():
        subprocess.run(['curl','-fLsS','--proto','=https','--proto-redir','=https','--retry','3','-o',part,url], check=True)
    with part.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest() != digest:
            raise SystemExit('Unexpected hash for ' + name)
    if dest != part:
        dest.hardlink_to(part)
        part.unlink()
