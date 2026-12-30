#!/usr/bin/env python3
"""Configure only the dedicated AIC USB interface. No global firewall flush."""
import ipaddress as ip
import json
import os
from pathlib import Path
import re
import subprocess
import sys

RUN = Path('/run/mag-bambu')
PROFILE = Path('/etc/mag-stack/bambu.json')


def device(base=Path('/sys/class/net')):
    matches = [p.name for p in base.iterdir()
               if (p/'device/driver/module').resolve().name == 'aic8800_fdrv']
    if len(matches) != 1 or not re.fullmatch(r'[A-Za-z0-9_.-]{1,15}', matches[0]):
        raise ValueError('Expected exactly one AIC network interface')
    return matches[0]


def render(profile, interface, password):
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,15}', interface):
        raise ValueError('invalid interface')
    ssid = profile['ssid']
    country = profile['country']
    channel = profile['channel']
    if ssid != 'MAG-BAMBU' or not re.fullmatch('[A-Z]{2}', country) or channel not in range(1, 14):
        raise ValueError('invalid AP settings')
    key = password.removesuffix('\n')
    if re.fullmatch(r'[0-9a-fA-F]{64}', key):
        option = 'wpa_psk'
    elif re.fullmatch(r'[ -~]{8,63}', key):
        option = 'wpa_passphrase'
    else:
        raise ValueError('invalid WLAN credential format')
    host = ip.IPv4Interface(profile['address'])
    net = host.network
    first, last = map(ip.IPv4Address, profile['pool'])
    def usable(addr):
        return addr in net and addr not in (net.network_address, net.broadcast_address)
    if not net.is_private or not usable(host.ip) or not usable(first) or not usable(last) or first > last or first <= host.ip <= last:
        raise ValueError('invalid DHCP pool')
    leases, seen, macs = [], {host.ip}, set()
    for mac, value in profile['reservations'].items():
        addr = ip.IPv4Address(value)
        if (not re.fullmatch(r'(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}', mac)
                or mac.lower() in macs or not usable(addr) or addr in seen):
            raise ValueError('invalid DHCP reservation')
        leases.append(f'dhcp-host={mac},{addr}')
        seen.add(addr)
        macs.add(mac.lower())
    ap = f"""interface={interface}
driver=nl80211
country_code={country}
ssid={ssid}
hw_mode=g
channel={channel}
ieee80211n=1
wmm_enabled=1
auth_algs=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
{option}={key}
"""
    # Isolated peripheral LAN. Suppress default route and DNS advertisements.
    dhcp = f"""interface={interface}
bind-interfaces
port=0
dhcp-authoritative
dhcp-leasefile=/var/lib/mag-bambu/leases
dhcp-range={first},{last},{net.netmask},12h
dhcp-option=option:router
dhcp-option=option:dns-server
""" + ''.join(line + '\n' for line in leases)
    firewall = f"""table inet mag_bambu
flush table inet mag_bambu
table inet mag_bambu {{
 chain in_ap {{
  type filter hook input priority -5; policy accept;
  iifname "{interface}" ct state established,related accept
  iifname "{interface}" udp sport 68 udp dport 67 accept
  iifname "{interface}" ip protocol icmp accept
  iifname "{interface}" drop
 }}
 chain forward_ap {{
  type filter hook forward priority -5; policy accept;
  iifname "{interface}" drop
  oifname "{interface}" drop
 }}
}}
"""
    return {'ap.conf': ap, 'dhcp.conf': dhcp, 'filter.nft': firewall}


def run(*args):
    return subprocess.check_output(args, text=True, timeout=15)


def main():
    profile = json.loads(PROFILE.read_text())
    interface = device()
    guard = Path('/sys/module/mag_wext_guard/parameters/entschaerft')
    if int(guard.read_text()) < 1:
        sys.exit('AIC guard is not active')
    addr = ip.IPv4Interface(profile['address'])
    if sys.argv[1:] == ['check']:
        info = run('iw', 'dev', interface, 'info')
        if 'type AP' not in info or 'ssid ' + profile['ssid'] not in info or str(addr) not in run('ip', '-4', '-o', 'addr', 'show', 'dev', interface).split():
            sys.exit('AP check failed')
        run('nft', 'list', 'table', 'inet', 'mag_bambu')
        return
    for route in json.loads(run('ip', '-j', '-4', 'route', 'show')):
        dest = route.get('dst', 'default')
        if dest != 'default' and route.get('dev') != interface and ip.ip_network(dest, strict=False).overlaps(addr.network):
            sys.exit('AP network overlaps another route')
    secret = (Path(os.environ['CREDENTIALS_DIRECTORY']) / 'psk').read_text()
    os.umask(0o077)
    for name, body in render(profile, interface, secret).items():
        (RUN / name).write_text(body)
    run('dnsmasq', '--test', '--conf-file=' + str(RUN/'dhcp.conf'))
    run('nft', '-c', '-f', RUN/'filter.nft')
    run('nft', '-f', RUN/'filter.nft')
    run('ip', 'address', 'replace', str(addr), 'dev', interface)
    run('ip', 'link', 'set', interface, 'up')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
        sys.exit('MAG-BAMBU setup failed: ' + type(err).__name__)
