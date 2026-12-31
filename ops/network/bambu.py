#!/usr/bin/env python3
"""Configure only the dedicated AIC USB interface. No global firewall flush."""
import ipaddress as ip
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

RUN = Path('/run/mag-bambu')
PROFILE = Path('/etc/mag-stack/bambu.json')


def aic(dev):
    # The driver binds the USB interface. The vendor driver hangs its network
    # device on the USB device above that (seen on the MZ32-AR0, 6.8.0-163).
    return any((d/'driver/module').resolve().name == 'aic8800_fdrv' for d in (dev, *dev.glob('*:*')))


def device(base=Path('/sys/class/net')):
    matches = [p.name for p in base.iterdir() if aic(p/'device')]
    if len(matches) != 1 or not re.fullmatch(r'[A-Za-z0-9_.-]{1,15}', matches[0]):
        raise ValueError('Expected exactly one AIC network interface')
    dev = (base/matches[0]/"device").resolve()
    if not (dev/"idVendor").exists():
        dev = dev.parent
    if (dev/"idVendor").read_text().strip() != "368b" or (dev/"idProduct").read_text().strip() != "8d85":
        raise ValueError("Unexpected USB adapter")
    mac = Path("/etc/mag-bambu/mac")
    if mac.exists() and mac.read_text().strip().lower() not in ("auto", (base/matches[0]/"address").read_text().strip().lower()):
        raise ValueError("Unexpected adapter address")
    return matches[0]


def uplink(routes):
    ports = {r.get("dev", "") for r in routes if r.get("dst") == "default"}
    if len(ports) != 1 or not re.fullmatch("en[a-zA-Z0-9_.-]{1,13}", next(iter(ports))):
        raise ValueError("Expected one Ethernet default route")
    return ports.pop()


def render(profile, interface, password, wan):
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,15}', interface):
        raise ValueError('invalid interface')
    if not re.fullmatch("en[a-zA-Z0-9_.-]{1,13}", wan):
        raise ValueError("Invalid default route")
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
        leases.append(f'dhcp-host={mac},{addr},infinite')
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
ap_isolate=1
ieee80211d=1
ieee80211w=1
max_num_sta=8
auth_algs=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
{option}={key}
"""
    # Internet only, DNS does not run on the AP.
    dhcp = f"""interface={interface}
bind-interfaces
port=0
dhcp-authoritative
dhcp-leasefile=/var/lib/mag-bambu/leases
dhcp-range={first},{last},{net.netmask},24h
dhcp-option=option:router,{host.ip}
dhcp-option=option:dns-server,9.9.9.9,1.1.1.1
""" + ''.join(line + '\n' for line in leases)
    blocked = "{ 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.0.2.0/24, 192.168.0.0/16, 198.18.0.0/15, 198.51.100.0/24, 203.0.113.0/24, 224.0.0.0/4, 240.0.0.0/4 }"
    firewall = f"""table inet mag_bambu
delete table inet mag_bambu
table inet mag_bambu {{
 chain in_ap {{
  type filter hook input priority -5; policy accept;
  iifname "{interface}" ip saddr {net} ct state established,related accept
  iifname "{interface}" udp sport 68 udp dport 67 accept
  iifname "{interface}" drop
 }}
 chain forward_ap {{
  type filter hook forward priority -5; policy accept;
  iifname "{interface}" oifname "{wan}" ip saddr {net} ip daddr != {blocked} accept
  iifname "{interface}" drop
  oifname "{interface}" iifname "{wan}" ip daddr {net} ct state established,related accept
  oifname "{interface}" drop
 }}
 chain nat_ap {{
  type nat hook postrouting priority srcnat; policy accept;
  iifname "{interface}" oifname "{wan}" ip saddr {net} masquerade
 }}
}}
"""
    return {'ap.conf': ap, 'dhcp.conf': dhcp, 'filter.nft': firewall}


def run(*args):
    return subprocess.check_output(args, text=True, timeout=15)


def lease_ok(rows, printer, now):
    for line in rows.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1].lower() == printer.lower() and fields[2] == '192.168.237.10':
            return fields[0] == '0' or int(fields[0]) > now
    return False


def main():
    if sys.argv[1:] == ['serve']:
        child = subprocess.Popen(['/usr/sbin/hostapd', str(RUN/'ap.conf')])
        try:
            while child.poll() is None:
                time.sleep(8)
                if child.poll() is None:
                    run('/usr/bin/python3', '-I', __file__, 'check')
            sys.exit('hostapd ended')
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
    profile = json.loads(PROFILE.read_text())
    interface = device()
    guard = Path('/sys/module/mag_wext_guard/parameters/entschaerft')
    if int(guard.read_text()) < 1:
        sys.exit('AIC guard is not active')
    addr = ip.IPv4Interface(profile['address'])
    routes = json.loads(run('ip', '-j', '-4', 'route', 'show'))
    wan = uplink(routes)
    printer = Path('/etc/mag-stack/printer.mac').read_text().strip()
    profile['reservations'][printer] = '192.168.237.10'
    if sys.argv[1:] in (['check'], ['accept']):
        # DHCP and firewall rendering is independent of the PSK.
        expected = render(profile,interface,os.urandom(32).hex(),wan)
        if (RUN/'dhcp.conf').read_text() != expected['dhcp.conf']:
            sys.exit('DHCP configuration changed')
        if sys.argv[1:] == ['accept']:
            leases = Path('/var/lib/mag-bambu/leases')
            pid = int(run('systemctl','show','mag-bambu-dhcp.service','-p','MainPID','--value'))
            if (pid <= 1 or (RUN/'dhcp.conf').stat().st_mtime > Path(f'/proc/{pid}').stat().st_ctime + 1
                    or not lease_ok(leases.read_text(),printer,time.time())
                    or 'Station '+printer.lower() not in run('iw','dev',interface,'station','get',printer)):
                sys.exit('Printer lease or association missing')
        info = run('iw', 'dev', interface, 'info')
        if 'type AP' not in info or 'ssid ' + profile['ssid'] not in info or str(addr) not in run('ip', '-4', '-o', 'addr', 'show', 'dev', interface).split():
            sys.exit('AP check failed')
        for proto, key in [('ipv6', 'disable_ipv6'), ('ipv4', 'forwarding')]:
            if Path(f'/proc/sys/net/{proto}/conf/{interface}/{key}').read_text().strip() != '1':
                sys.exit('AP forwarding changed')
        if (RUN/'wan').read_text() != wan or run('nft','-s','list','table','inet','mag_bambu') != (RUN/'active').read_text():
            sys.exit('Firewall or route changed')
        return
    for route in routes:
        dest = route.get('dst', 'default')
        if dest != 'default' and route.get('dev') != interface and ip.ip_network(dest, strict=False).overlaps(addr.network):
            sys.exit('AP network overlaps another route')
    secret = (Path(os.environ['CREDENTIALS_DIRECTORY']) / 'psk').read_text()
    os.umask(0o077)
    mac = Path('/etc/mag-stack/printer.mac')
    if not mac.is_file():
        sys.exit('Missing printer MAC')
    profile['reservations'][mac.read_text().strip()] = '192.168.237.10'
    for name, body in render(profile, interface, secret, wan).items():
        (RUN / name).write_text(body)
    run('dnsmasq', '--test', '--conf-file=' + str(RUN/'dhcp.conf'))
    run('nft', '-c', '-f', RUN/'filter.nft')
    run('nft', '-f', RUN/'filter.nft')
    (RUN/'wan').write_text(wan)
    (RUN/'active').write_text(run('nft','-s','list','table','inet','mag_bambu'))
    Path(f'/proc/sys/net/ipv6/conf/{interface}/disable_ipv6').write_text('1')
    Path(f'/proc/sys/net/ipv4/conf/{interface}/forwarding').write_text('1')
    run('ip', 'address', 'replace', str(addr), 'dev', interface)
    run('ip', 'link', 'set', interface, 'up')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
        sys.exit('MAG-BAMBU setup failed: ' + type(err).__name__)
