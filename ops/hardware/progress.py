"""The timer may be released only after the same job has actually progressed."""
import json
from pathlib import Path
import struct
import sys
import uuid


def state(root):
    jobs = root/'var/lib/kern-lehrer/jobs'
    jid = str(uuid.UUID(json.loads((jobs/'current.json').read_text())['id']))
    job = jobs/jid
    meta = json.loads((job/'job.json').read_text())['public']
    if meta['id'] != jid or meta['state'] not in ('done','stopped'):
        sys.exit('Kein ruhender Auftrag')
    with (job/'learner.ckpt').open('rb') as f:
        magic, it = struct.unpack('<Ii',f.read(8))
    if magic != 0x4b4c4e33 or it <= 0:
        sys.exit('Ungültiger Stand')
    return (jid,meta['build']), it, meta.get('interrupted')


if __name__ == '__main__':
    key, old, interrupted = state(Path(sys.argv[1]))
    current, now, pending = state(Path(sys.argv[2]))
    if current != key or pending or now < old + int(bool(interrupted)):
        sys.exit('Fortsetzung fehlt')
