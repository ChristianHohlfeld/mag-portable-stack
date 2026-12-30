"""Validate the merged netplan get output, independently of live DHCP leases."""
from fnmatch import fnmatchcase
import sys
import yaml


def check(network, dev):
    ports = network['ethernets']
    p = ports[dev]
    if (p.get('dhcp4',False) is not False or p.get('addresses') != ['192.168.0.65/24']
            or p.get('nameservers',{}).get('addresses') != ['192.168.0.1','1.1.1.1']
            or 'gateway4' in p or 'routing-policy' in p or 'match' in p or 'set-name' in p):
        return False
    if p.get('routes') not in ([{'to':to,'via':'192.168.0.1'}] for to in ['default','0.0.0.0/0']):
        return False
    for group in ('ethernets','bridges','bonds','vlans','wifis','vrfs','tunnels'):
        for name, cfg in network.get(group,{}).items():
            if group == 'ethernets' and name == dev:
                continue
            if (cfg.get('set-name') == dev or dev in cfg.get('interfaces',[])
                    or 'match' in cfg and fnmatchcase(dev,cfg['match'].get('name','*'))
                    or 'gateway4' in cfg or 'routing-policy' in cfg
                    or cfg.get('dhcp4') and cfg.get('dhcp4-overrides',{}).get('use-routes',True)
                    or any(r.get('to') in ('default','0.0.0.0/0') for r in cfg.get('routes',[]))
                    or any(str(a).split('/')[0] == '192.168.0.65' for a in cfg.get('addresses',[]))):
                return False
    return True


if __name__ == '__main__':
    try:
        if check(yaml.safe_load(sys.stdin)['network'],sys.argv[1]):
            sys.exit(0)
    except (KeyError,AttributeError,TypeError,yaml.YAMLError):
        pass
    sys.exit('LAN: netplan get prüfen (Interface, IP/Präfix, Route, DNS, konkurrierende Regeln)')
