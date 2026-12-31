#!/usr/bin/env python3
"""mag-hw-wacht: mags Zeuge für Strom-, PCIe-, CPU- und Speicherfehler (Absturz 17.12.2026).

Warum: Am 17.12.2026 fiel mag zweimal aus (19:11 Power Unit Failure, 19:22 PCIe Fatal). Der Kernel
sieht davon nichts: Das BIOS behandelt PCIe-Fehler selbst ("APEI firmware first", _OSC ohne AER),
und bei Stromverlust endet das Journal einfach. Der einzige Zeuge ist der BMC (SEL). Den hat bisher
niemand gelesen, bis ein Mensch es von Hand tat.

Zwei Aufgaben (root, nur lesend: BMC über ipmitool, sysfs, Journal; kein Schreiben an GPUs,
Training, Lehrer-Dienst oder Update-Timer):

  mag-hw-wacht.py wacht     (mag-hw-wacht.timer, jede Minute)
      - neue SEL-Einträge -> dauerhaft in $STATE/sel-archiv.log (mit "sel get"-Details bei
        wichtigen Einträgen), eingeordnet; Wichtiges laut ins Journal (kern.crit) und als Zeile
        in $STATE/hardware-vorfaelle.log
      - eine Messzeile pro Minute (BMC-Sensoren, GPU-Leistung/-Temperatur/-Cap, Last) in
        $STATE/messwerte.jsonl, mit fsync - damit nach einem Stromausfall die letzten Minuten davor
        lesbar sind

  mag-hw-wacht.py bericht [--boot -1] [--ziel DIR]   (mag-absturz-bericht.timer, 2 min nach Boot)
      - war das Ende des vorigen Boots unsauber, schreibt es einen Absturzbericht (Deutsch):
        Zeitpunkt, SEL rund um das Ende mit Deutung, letzte Journalzeilen, Hardware-Fehler im
        Kernel, Messwerte vor dem Ende, Stand der Trainings. Ablage $STATE/absturz/ und
        absturz-auto-*.md; Hinweis laut ins Journal.

Rücknahme: systemctl disable --now mag-hw-wacht.timer mag-absturz-bericht.timer; Units und
/usr/local/lib/mag-hw-wacht löschen. $STATE (/var/lib/mag-schutz/hw-wacht) darf bleiben.
"""
import datetime as dt
import fcntl
import time
import glob
import json
import os
import re
import subprocess
import sys

STATE = os.environ.get("MAG_HW_STATE", "/var/lib/mag-schutz/hw-wacht")
JOBS = os.environ.get("MAG_HW_JOBS", "/var/lib/kern-lehrer/jobs")
MESS_MAX = 8 * 1024 * 1024  # messwerte.jsonl: danach wird einmal nach .1 rotiert (~ 2 x 4 Tage)

# Intel-BMC (S2600CW): Sensor "PCIe Fat Sensor", OEM-Ereignis. Event Data 1 (untere 4 Bit) = Art,
# Data 2 = Bus, Data 3 = Gerät[7:3]/Funktion[2:0] des meldenden Ports. Deutung nach Intels
# SEL-Leitfaden für S2600-Boards - der BMC schreibt das nicht selbst aus.
PCIE_FAT = {
    0x0: "Data Link Layer Protocol Error", 0x1: "Surprise Link Down", 0x2: "Completer Abort",
    0x3: "Unsupported Request", 0x4: "Poisoned TLP", 0x5: "Flow Control Protocol Error",
    0x6: "Completion Timeout", 0x7: "Receiver Buffer Overflow", 0x8: "ACS Violation",
    0x9: "Malformed TLP", 0xA: "ECRC Error", 0xB: "Received Fatal Message From Downstream",
    0xC: "Unexpected Completion", 0xD: "Received ERR_NONFATAL Message",
    0xE: "Uncorrectable Internal Error", 0xF: "MC Blocked TLP",
}


def run(cmd, timeout=30):
    try:
        # LC_ALL=C: unter systemd gilt LANG=de_DE, dann schreibt ipmitool "17.12.2026" statt "12/17/26"
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "LC_ALL": "C", "LANG": "C"}).stdout
    except Exception:
        return ""


def laut(text, prio="crit"):
    run(["logger", "-p", f"kern.{prio}", "-t", "mag-hw-wacht", text])


def schreibe_dauerhaft(pfad, text, modus="a"):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, modus) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


# ---------------------------------------------------------------- SEL
def sel_eintraege():
    """[(id:int, zeit:datetime|None, sensor, ereignis, richtung, roh)] aus 'ipmitool sel elist'.
    Der BMC antwortet manchmal leer (belegt, gerade gebootet): bis zu drei Versuche."""
    roh_text = ""
    for versuch in range(3):
        roh_text = run(["ipmitool", "sel", "elist"], 120)
        if roh_text.strip():
            break
        time.sleep(10)
    out = []
    for zeile in roh_text.splitlines():
        teile = [t.strip() for t in zeile.split("|")]
        if len(teile) < 5:
            continue
        try:
            rid = int(teile[0], 16)
        except ValueError:
            continue
        zeit = None
        try:
            zeit = dt.datetime.strptime(teile[1] + " " + teile[2].split()[0], "%m/%d/%y %H:%M:%S")
        except Exception:
            pass
        out.append((rid, zeit, teile[3], teile[4], teile[5] if len(teile) > 5 else "", zeile.strip()))
    return out


def einordnen(sensor, ereignis):
    """(klasse, stufe) - stufe: 'kritisch' | 'warnung' | 'info'."""
    s, e = sensor.lower(), ereignis.lower()
    if "power unit" in s:
        if "failure" in e:
            return "STROM_WEG_UNGESTEUERT", "kritisch"
        if "ac lost" in e:
            return "NETZSPANNUNG_WEG", "kritisch"
        if "power off" in e:
            return "AUS", "warnung"
        return "STROM", "warnung"
    if "critical interrupt" in s or "pcie fat" in s:
        return ("PCIE_FATAL", "kritisch") if "fat" in s else ("KRITISCHER_INTERRUPT", "kritisch")
    if "pcie cor" in s:
        return "PCIE_KORRIGIERT", "warnung"
    if s.startswith("processor") and any(k in s + e for k in ("err2", "ierr", "caterr", "thermal trip", "machine check")):
        return "CPU_FATAL", "kritisch"
    if "memory" in s:
        if "uncorrectable" in e:
            return "ECC_NICHT_KORRIGIERBAR", "kritisch"
        if "correctable" in e:
            return "ECC_KORRIGIERT", "warnung"
    if any(k in e for k in ("critical", "non-recoverable")) and any(k in s for k in ("voltage", "temperature", "fan", "temp")):
        return "SENSOR_GRENZE", "kritisch"
    if "watchdog" in s:
        return "WATCHDOG", "warnung"
    if "system firmwares" in s or "system event" in s or "management subsys" in s:
        return "BOOT", "info"
    return "SONST", "info"


def sel_detail(rid):
    return run(["ipmitool", "sel", "get", f"0x{rid:04x}"], 30)


def pcie_deutung(detail):
    try:
        with open("/sys/class/dmi/id/board_name") as board:
            if not board.read().strip().startswith("S2600CW"):
                return ""
    except OSError:
        return ""
    m = re.search(r"Event Data \(RAW\)\s*:\s*([0-9a-fA-F]{6})", detail)
    if not m:
        return ""
    d1, d2, d3 = (int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))
    bus, dev, fn = d2, d3 >> 3, d3 & 7
    port = f"0000:{bus:02x}:{dev:02x}.{fn}"
    unten = []
    for p in sorted(glob.glob("/sys/bus/pci/devices/*")):
        echt = os.path.realpath(p)
        if f"/{port}/" in echt + "/" and not echt.endswith(port):
            try:
                klasse = open(p + "/class").read().strip()
            except OSError:
                klasse = ""
            if not klasse.startswith("0x0604"):  # keine Brücken
                unten.append(os.path.basename(p))
    namen = []
    for u in unten:
        namen.append(run(["lspci", "-s", u], 10).strip() or u)
    art = PCIE_FAT.get(d1 & 0x0F, f"unbekannt (0x{d1 & 0x0F:x})")
    return (f"Deutung (Intel-OEM-Format, nicht vom BMC ausgeschrieben): Art = {art}; meldender Port {port}"
            + (f"; dahinter: {'; '.join(namen)}" if namen else ""))


def wacht_sel():
    """Neue SEL-Einträge archivieren und melden. Gibt die Zahl neuer kritischer Einträge zurück."""
    os.makedirs(STATE, exist_ok=True)
    letzt_pfad = os.path.join(STATE, "sel.letzte-id")
    info = run(["ipmitool", "sel", "info"], 20)
    m = re.search(r"Last Add Time\s*:\s*(.+)", info)
    stempel = (m.group(1).strip() if m else "") + "|" + (re.search(r"Entries\s*:\s*(\d+)", info) or [""])[0]
    stempel_pfad = os.path.join(STATE, "sel.stempel")
    try:
        alt_stempel = open(stempel_pfad).read()
    except OSError:
        alt_stempel = None
    if info and alt_stempel == stempel:
        return 0  # nichts Neues - die teure elist sparen
    eintraege = sel_eintraege()
    if not eintraege:
        return 0
    try:
        letzte = int(open(letzt_pfad).read().strip())
    except Exception:
        letzte = None
    erst = letzte is None
    hoechste = max(e[0] for e in eintraege)
    if letzte is not None and hoechste < letzte:
        letzte = -1  # SEL wurde geleert: alles ist neu
    neu = [e for e in eintraege if letzte is None or e[0] > letzte]
    archiv = os.path.join(STATE, "sel-archiv.log")
    vorfall = os.path.join(STATE, "hardware-vorfaelle.log")
    jetzt = dt.datetime.now().strftime("%F %T")
    kritisch = 0
    block = []
    boot_rauschen = 0
    for rid, zeit, sensor, ereignis, richtung, roh in neu:
        klasse, stufe = einordnen(sensor, ereignis)
        if klasse == "BOOT" and "system firmwares" in sensor.lower():
            boot_rauschen += 1
            continue
        block.append(f"[{jetzt}] {klasse:24s} {roh}\n")
        if stufe in ("kritisch", "warnung"):
            det = sel_detail(rid)
            extra = pcie_deutung(det) if klasse == "PCIE_FATAL" else ""
            block.append("    " + det.strip().replace("\n", "\n    ") + "\n")
            if extra:
                block.append("    " + extra + "\n")
            if stufe == "kritisch" and not erst:
                kritisch += 1
                zeile = f"{zeit:%F %T} {klasse} SEL 0x{rid:04x}: {sensor} - {ereignis}" if zeit else f"? {klasse} SEL 0x{rid:04x}: {sensor} - {ereignis}"
                if extra:
                    zeile += f" ({extra})"
                schreibe_dauerhaft(vorfall, zeile + "\n")
                laut(f"BMC meldet {zeile}. Archiv: {archiv}")
    if boot_rauschen:
        block.append(f"[{jetzt}] BOOT                     {boot_rauschen} x 'System Firmwares | Unknown Error' (BIOS-Rauschen bei jedem Boot, nur gezählt)\n")
    if erst:
        block.insert(0, f"[{jetzt}] === Erste Übernahme des vorhandenen SEL ({len(neu)} Einträge) ===\n")
    if block:
        schreibe_dauerhaft(archiv, "".join(block))
    schreibe_dauerhaft(letzt_pfad, str(hoechste), "w")
    schreibe_dauerhaft(stempel_pfad, stempel, "w")
    return kritisch


# ---------------------------------------------------------------- Messwerte
def gpu_werte():
    out = []
    for dev in sorted(glob.glob("/sys/bus/pci/devices/*")):
        try:
            if open(dev + "/vendor").read().strip() != "0x1002":
                continue
        except OSError:
            continue
        hw = glob.glob(dev + "/hwmon/hwmon*")
        if not hw:
            continue
        h = hw[0]

        def lies(n, teiler):
            try:
                return round(int(open(f"{h}/{n}").read()) / teiler, 1)
            except Exception:
                return None
        w = {"pci": os.path.basename(dev), "watt": lies("power1_average", 1e6), "cap": lies("power1_cap", 1e6),
             "rand_c": lies("temp1_input", 1e3), "kern_c": lies("temp2_input", 1e3), "hbm_c": lies("temp3_input", 1e3)}
        try:
            w["link"] = open(dev + "/current_link_width").read().strip()
        except OSError:
            pass
        out.append(w)
    return out


def bmc_sensoren():
    werte = {}
    for zeile in run(["ipmitool", "sdr", "elist", "full"], 30).splitlines():
        t = [x.strip() for x in zeile.split("|")]
        if len(t) == 5 and t[2] == "ok":
            m = re.match(r"(-?[\d.]+)\s", t[4] + " ")
            if m:
                werte[t[0]] = float(m.group(1))
    return werte


def wacht_messen():
    pfad = os.path.join(STATE, "messwerte.jsonl")
    try:
        if os.path.getsize(pfad) > MESS_MAX:
            os.replace(pfad, pfad + ".1")
    except OSError:
        pass
    try:
        last = open("/proc/loadavg").read().split()[0]
    except OSError:
        last = None
    zeile = {"zeit": dt.datetime.now().strftime("%F %T"), "last1": last, "gpu": gpu_werte(), "bmc": bmc_sensoren()}
    schreibe_dauerhaft(pfad, json.dumps(zeile, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- Absturzbericht
def boots():
    try:
        return json.loads(run(["journalctl", "--list-boots", "-o", "json"], 60) or "[]")
    except Exception:
        return []


def ts(us):
    return dt.datetime.fromtimestamp(int(us) / 1e6)


def sauber_beendet(boot_id):
    ende = run(["journalctl", "-b", boot_id, "-n", "400", "--no-pager", "-o", "short-precise"], 60)
    return bool(re.search(r"systemd-shutdown|Journal stopped|Reached target .*(Power-Off|Reboot|System Shutdown|Halt)|reboot: (Restarting|Power down)", ende))


def trainings_stand():
    zeilen = []
    for job in sorted(glob.glob(os.path.join(JOBS, "*", "job.json")), key=os.path.getmtime, reverse=True)[:5]:
        try:
            j = json.load(open(job))
        except Exception:
            continue
        d = os.path.dirname(job)
        cfg = j.get("config", {}) if isinstance(j.get("config"), dict) else {}
        ck = os.path.join(d, "learner.ckpt")
        ck_zeit = dt.datetime.fromtimestamp(os.path.getmtime(ck)).strftime("%F %T") if os.path.exists(ck) else "-"
        letzte = ""
        try:
            with open(os.path.join(d, "training.log"), "rb") as f:
                f.seek(max(0, os.path.getsize(f.name) - 4000))
                its = [l for l in f.read().decode("utf-8", "replace").splitlines() if l.startswith("it ")]
                letzte = its[-1][:110] if its else ""
        except OSError:
            pass
        pub = j.get("public", {}) if isinstance(j.get("public"), dict) else {}
        stats = pub.get("stats", {}) if isinstance(pub.get("stats"), dict) else {}
        zeilen.append(f"- `{os.path.basename(d)}` Aufgabe {cfg.get('task', '?')}, Zustand **{pub.get('state', '?')}**, "
                      f"Runde {stats.get('iteration', '?')} von {pub.get('total', '?')}, learner.ckpt {ck_zeit}\n  letzte Logzeile: `{letzte}`")
    return "\n".join(zeilen) or "- (keine Jobs gefunden)"


def bericht(boot_off=-1, ziel=None, immer=False):
    bl = boots()
    try:
        idx = {int(b["index"]): b for b in bl}
    except Exception:
        print("vorigen Boot nicht gefunden", file=sys.stderr)
        return 1
    # Ein Journal, das erst mit dem laufenden Boot beginnt (frisch
    # installierter Rechner), hat keinen vorigen Boot: nichts zu berichten.
    if idx and boot_off < 0 and boot_off not in idx and 0 in idx:
        print(f"Journal kennt keinen Boot {boot_off}: kein Bericht")
        return 0
    try:
        vor, nach = idx[boot_off], idx.get(boot_off + 1)
    except Exception:
        print("vorigen Boot nicht gefunden", file=sys.stderr)
        return 1
    vid = vor["boot_id"]
    v_anf, v_end = ts(vor["first_entry"]), ts(vor["last_entry"])
    n_anf = ts(nach["first_entry"]) if nach else dt.datetime.now()
    if sauber_beendet(vid) and not immer:
        print(f"Boot {boot_off} ({v_anf:%F %T} - {v_end:%F %T}) endete sauber: kein Bericht")
        return 0
    von, bis = max(v_anf, v_end - dt.timedelta(minutes=10)), n_anf + dt.timedelta(minutes=3)
    alle = sel_eintraege()
    sel = [e for e in alle if e[1] and von <= e[1] <= bis]
    sel_txt, deut = [], []
    rauschen = 0
    klassen = set()
    for rid, zeit, sensor, ereignis, richtung, roh in sel:
        k, stufe = einordnen(sensor, ereignis)
        if k == "BOOT" and "system firmwares" in sensor.lower():
            rauschen += 1
            continue
        klassen.add(k)
        sel_txt.append(f"{k:24s} {roh}")
        if stufe != "info":
            det = sel_detail(rid)
            raw = re.search(r"Event Data \(RAW\)\s*:\s*(\S+)", det)
            sid = re.search(r"Sensor ID\s*:\s*(.+)", det)
            sel_txt.append(f"{'':24s}   -> {sid.group(1).strip() if sid else ''}, Event Data {raw.group(1) if raw else '?'}")
            if k == "PCIE_FATAL":
                deut.append(pcie_deutung(det))
    if rauschen:
        sel_txt.append(f"(+ {rauschen} x 'System Firmwares | Unknown Error' beim Boot - BIOS-Rauschen)")
    # Einordnung
    if "PCIE_FATAL" in klassen or "CPU_FATAL" in klassen:
        urteil = "**Hardware-Fehler auf PCIe/CPU** (BMC). Der Kernel sieht das nicht (BIOS firmware-first)."
    elif "STROM_WEG_UNGESTEUERT" in klassen and "NETZSPANNUNG_WEG" in klassen:
        urteil = ("**Stromverlust ohne Befehl**: Power-Good fiel, danach meldete der BMC 'AC lost', also war auch seine "
                  "Standby-Versorgung weg. Das spricht für eine Unterbrechung am Netzeingang (Stecker, Leiste, Sicherung) "
                  "oder für ein Netzteil, das komplett abschaltet.")
    elif "AUS" in klassen:
        urteil = "**Aus per Befehl oder Taste** (Power off/down ohne 'Failure'): z. B. ipmitool/BMC-Web oder Netzschalter."
    elif not alle:
        urteil = "**BMC-SEL nicht lesbar** (ipmitool antwortete nicht) - Einordnung offen, von Hand prüfen: sudo ipmitool sel elist"
    elif not sel_txt:
        urteil = "**Kein BMC-Eintrag**: Absturz/Hänger ohne Hardware-Meldung (Kernel, Treiber) oder Reset ohne Spur."
    else:
        urteil = "siehe SEL"
    journal = run(["journalctl", "-b", vid, "-n", "25", "--no-pager", "-o", "short-precise"], 60)
    kern = run(["journalctl", "-b", vid, "-k", "-p", "err", "--no-pager", "-o", "short-precise"], 120)
    kern_hw = "\n".join([l for l in kern.splitlines() if re.search(r"Hardware Error|AER|amdgpu.*(fail|error|timeout|reset|hang)|mce|Oops|BUG|watchdog|EDAC", l, re.I)][-25:])
    mess = []
    for p in (os.path.join(STATE, "messwerte.jsonl.1"), os.path.join(STATE, "messwerte.jsonl")):
        try:
            for l in open(p):
                try:
                    m = json.loads(l)
                    z = dt.datetime.strptime(m["zeit"], "%Y-%m-%d %H:%M:%S")
                    if v_end - dt.timedelta(minutes=6) <= z <= v_end + dt.timedelta(minutes=2):
                        g = ", ".join(f"{x['pci'][5:]} {x.get('watt')}W/{x.get('cap')}W {x.get('kern_c')}°C" for x in m.get("gpu", []))
                        b = m.get("bmc", {})
                        mess.append(f"{m['zeit']}  Last {m.get('last1')}  12V {b.get('BB +12.0V')}  GPU: {g}")
                except Exception:
                    pass
        except OSError:
            pass
    name = f"absturz-auto-{v_end:%Y%m%d-%H%M}.md"
    text = f"""# Automatischer Absturzbericht mag: Boot-Ende {v_end:%d.%m.%Y %H:%M:%S}

Erzeugt {dt.datetime.now():%d.%m.%Y %H:%M:%S} von mag-hw-wacht (bericht). Alle Zeiten Ortszeit (MEZ).

- Voriger Boot: {v_anf:%d.%m. %H:%M:%S} bis **{v_end:%d.%m. %H:%M:%S}** (letzte Journalzeile), `{vid}`
- Nächster Boot ab: {n_anf:%d.%m. %H:%M:%S}
- Sauber heruntergefahren: **{'ja' if sauber_beendet(vid) else 'nein'}**

## Einordnung (automatisch, nach BMC)
{urteil}
{chr(10).join('- ' + d for d in deut if d)}

## BMC-SEL {von:%H:%M} bis {bis:%H:%M}
```
{chr(10).join(sel_txt) or '(keine Einträge)'}
```

## Messwerte der letzten Minuten vor dem Ende (mag-hw-wacht)
```
{chr(10).join(mess) or '(keine - die Wacht lief noch nicht)'}
```

## Letzte Journalzeilen des vorigen Boots
(Achtung: Bei Stromverlust fehlen oft die letzten Sekunden bis Minuten.)
```
{journal.strip()}
```

## Hardware-Meldungen des Kernels im vorigen Boot (Auszug)
```
{kern_hw or '(keine)'}
```

## Trainings (neueste Jobs)
{trainings_stand()}

## Was jetzt?
- Training: Der Lehrer setzt einen unterbrochenen Lauf nach der Schranke (mag-gesund.sh) selbst fort.
- Zwei kritische Hardware-Vorfälle in kurzer Folge: nicht nur neu starten, sondern Ursache klären
  (SEL, ECC, PCIe, Temperatur und Versorgung prüfen).
- Alle Vorfälle: /var/lib/mag-schutz/hw-wacht/hardware-vorfaelle.log, SEL-Archiv: sel-archiv.log
"""
    ziele = [ziel] if ziel else [os.path.join(STATE, "absturz")]
    for z in ziele:
        try:
            os.makedirs(z, exist_ok=True)
            p = os.path.join(z, name)
            schreibe_dauerhaft(p, text, "w")
            print(p)
        except OSError as e:
            print(f"{z}: {e}", file=sys.stderr)
    if not ziel:
        laut(f"mag war unsauber aus ({v_end:%d.%m. %H:%M:%S}): {urteil.replace('**', '')} Bericht: {STATE}/absturz/{name}")
    return 0


def sperre():
    """Ein Lauf zur Zeit (wacht und bericht fragen sonst gleichzeitig den BMC und bekommen nichts)."""
    os.makedirs(STATE, exist_ok=True)
    f = open(os.path.join(STATE, ".sperre"), "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def main(a):
    _s = sperre()
    if not a or a[0] == "wacht":
        os.makedirs(STATE, exist_ok=True)
        try:
            wacht_sel()
        finally:
            wacht_messen()
        return 0
    if a[0] == "bericht":
        off, ziel, immer = -1, None, False
        if "--boot" in a:
            off = int(a[a.index("--boot") + 1])
        if "--ziel" in a:
            ziel = a[a.index("--ziel") + 1]
        if "--immer" in a:
            immer = True
        return bericht(off, ziel, immer)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
