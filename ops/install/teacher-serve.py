"""Opt-in tailnet-only endpoint, separate from Gitea and other MAG listeners."""
import json
from pathlib import Path
import subprocess
import sys

PORT = '8448'
TARGET = 'http://127.0.0.1:8799'


def present(config, dns):
    key = f'{dns}:{PORT}'
    match = lambda addr: addr.endswith(':' + PORT)
    if any(match(k) and v for k, v in (config.get('AllowFunnel') or {}).items()):
        raise ValueError('Refusing to expose a teacher over Funnel')
    handler = (config.get('TCP') or {}).get(PORT)
    web = {k: v for k, v in (config.get('Web') or {}).items() if match(k)}
    if handler is None and not web:
        return False
    if handler != {'HTTPS': True} or web != {key: {'Handlers': {'/': {'Proxy': TARGET}}}}:
        raise ValueError('Tailscale Serve port in use or configuration differs')
    return True


def read(*args):
    return json.loads(subprocess.check_output(['tailscale', *args], timeout=15))


def main():
    if not Path('/etc/mag-stack/teacher-acl-reviewed').is_file():
        sys.exit('Review the tailnet ACL for port 8448 before enabling the teacher (REBUILD.md).')
    subprocess.run(['/usr/local/lib/mag-stack/firewall.sh','check'], check=True)
    dns = read('status', '--json')['Self']['DNSName'].rstrip('.')
    if not present(read('serve', 'status', '--json'), dns):
        if '--check' in sys.argv:
            sys.exit('Missing private teacher listener')
        subprocess.run(['tailscale', 'serve', '--bg', '--https=' + PORT, TARGET], check=True, timeout=60)
        if not present(read('serve', 'status', '--json'), dns):
            sys.exit('Teacher listener not confirmed')


if __name__ == '__main__':
    main()
