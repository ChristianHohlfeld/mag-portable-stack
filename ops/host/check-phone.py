"""Validate local S23 settings without printing the device identity."""
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import re
import subprocess


def check(text, dns, serve):
    fields = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep or key in fields:
            raise ValueError
        fields[key] = value
    if fields.keys() != {'S23_PHONE_SERIAL', 'S23_ADB_ADDRESS', 'S23_WEB_ORIGIN'}:
        raise ValueError
    if not re.fullmatch('[a-zA-Z0-9-]+', fields['S23_PHONE_SERIAL']):
        raise ValueError
    address, port = fields['S23_ADB_ADDRESS'].split(':')
    if IPv4Address(address) not in IPv4Network('100.64.0.0/10') or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError
    endpoint = dns.rstrip('.') + ':8443'
    if not dns or fields['S23_WEB_ORIGIN'] != 'https://' + endpoint:
        raise ValueError
    if any(v and k.endswith(':8443') for k, v in (serve.get('AllowFunnel') or {}).items()):
        raise ValueError
    if (serve.get('TCP') or {}).get('8443') != {'HTTPS': True}:
        raise ValueError
    web = {k:v for k,v in (serve.get('Web') or {}).items() if k.endswith(':8443')}
    if web != {endpoint: {'Handlers': {'/': {'Proxy': 'http://127.0.0.1:18767'}}}}:
        raise ValueError


def status(*args):
    return json.loads(subprocess.check_output(['tailscale', *args, 'status', '--json'],
                                              timeout=15, stderr=subprocess.DEVNULL))


if __name__ == '__main__':
    try:
        check(Path('/etc/mag-stack/s23.env').read_text(), status()['Self']['DNSName'], status('serve'))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        raise SystemExit('S23: verify the private profile, tailnet name and exclusive HTTPS route')
