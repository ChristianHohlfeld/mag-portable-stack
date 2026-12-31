# MAG auf den EPYC: Einbau, Abnahme, Rückweg

Ziel ist ein MZ32-AR0 Rev. 1.x mit EPYC 7K62, zunächst 384 GiB Nennkapazität, drei MI50, einer M10
(vier Chips), einer Crucial P3 Plus im M.2-Slot und der bisherigen SATA-SSD.
Die SSD zieht unverändert als Systemplatte um. Der Aufbau auf einer leeren
Maschine steht in [REBUILD.md](REBUILD.md). Die folgenden Ausbauvarianten
mit vier M10 und HiFiber sind Zukunftsoptionen.

## Karten und optionale Ausbaustufen

Das Board hat sieben Steckplätze. Nach der Gigabyte-Beschreibung ([Produktseite](https://www.gigabyte.com/Enterprise/Server-Motherboard/MZ32-AR0-rev-1x),
Revision und Einbau im Handbuch gegenprüfen):

| Platz | Anbindung | Bemerkung |
| --- | --- | --- |
| 7 | Gen4 x16 | nur mit zusätzlichen Kabeln (25CFM-450820-A4R), geteilt mit vier NVMe-Anschlüssen |
| 6, 4, 3 | Gen4 x16 | |
| 5 | Gen4 x8 | |
| 2 | Gen3 x0 oder x8 | x0, solange Platz 1 mit x16 läuft |
| 1 | Gen3 x16 oder x8 | für eine GPU verfügbar, HiFiber nur als Option |

Für die SATA-SSD den SlimSAS-4i-Anschluss für SATA und ein passendes
Breakout-Kabel (z. B. 25CFM-600800-A4R) verwenden. Die P3 Plus kommt direkt
in den M.2-Slot. Die vier passiven Karten brauchen freie Breite, ggf. Riser
und gerichteten Luftstrom. Mit den Annahmen des Prüfskripts ergeben sich
1.515 W vor und 831 W nach den drei 72-W-Grenzen. Das sind keine Messwerte.

Mit dem HiFiber in Platz 1 bleiben **fünf** Plätze für **sieben** Karten (3 MI50 + 4 M10), mit der vierten MI50 für acht. Möglich ist:

1. **3 MI50 und 2 M10** ohne weitere Teile: Planungsvariante, `preflight --m10 8`.
2. **x8/x8-Riser** an zwei x16-Plätzen (Bifurkation im BIOS): alle sieben Karten, je x8.
3. **HiFiber weglassen** oder nur mit zwei M.2 an x8 betreiben: Plätze 1 und 2 haben dann je x8.

Dazu zwei Lücken, die nur das Gerät beantwortet:

- **M10 und Treiber:** Maxwell läuft zuletzt mit dem NVIDIA-Zweig 580, und CUDA 13 kennt sm_50 nicht mehr. In NVIDIAs
  [Kartenliste zu 580](https://download.nvidia.com/XFree86/Linux-x86_64/580.95.05/README/supportedchips.html) steht die M10 aber **nicht**. Ein
  [einzelner Bericht](https://note.com/lucid_lily5988/n/n0a06c3e1d82d?hl=en) sagt, sie läuft mit 580. Deshalb am besten zuerst **eine** M10 einbauen und mit
  `drivers` und `preflight --m10 4` prüfen, bevor alle vier eingebaut werden.
- **Netzteil bei vier M10:** rechnerisch bis 2190 W, bevor die 72-W-Grenze der MI50 gesetzt ist, danach 1506 W (MI50 300/72 W, M10 225 W, CPU 240 W, Rest 150 W).
  Den Stromanschluss jeder Karte am Aufdruck prüfen: Serverkarten haben oft einen 8-poligen CPU-Stecker (EPS). Der sieht dem PCIe-Stecker ähnlich, ist aber anders belegt.

## A. Vor dem Umbau

Erst nach Freigabe und mit dem geprüften Checkout auf dem Intel-Rechner.
Der installierte Stack muss `ctx_per_slot` kennen.
Alte VMs und Chats bleiben außerhalb des Umzugs. Keine XML-Sicherung,
kein Anhalten oder Wiederherstellen von Gästen, kein Umsetzen ihrer
CPU-Zuordnung und kein Gasttest. Der Ablauf löscht keine Nutzdaten.
Vorhandene libvirt-Autostarts bleiben unverändert und können weiterhin
wirken. KVM wird als Fähigkeit des Hosts geprüft.
Vorher den alten Rechner, RAM-Steckplätze und Fehlerzähler dokumentieren.
BMC/Konsole, das SATA-SlimSAS-Kabel und den UEFI-Start prüfen. Der Bootloader
braucht einen zur Secure-Boot-Einstellung passenden Fallback. Bei Verschlüsselung
den Wiederherstellungsschlüssel unabhängig von der SSD bereithalten.

Der Intel-Host sah 378 GiB, obwohl EDAC 16 × 32 GiB meldete. Die Prüfung
verlangt mindestens 96 % von 384 GiB. Das ist eine Untergrenze. Abweichungen
pro Kanal und den fehlerhaften Speicher vor dem Produktivstart klären.
Wenn tatsächlich alle Module wieder verfügbar sind, 512 ausdrücklich prüfen.
Ausfallverdächtige Module vor dem Umzug ersetzen. Alle acht Kanäle A bis H
müssen nachweisbar sein. Bei unklaren SMBIOS-Bezeichnungen bleibt das offen.
Der Test mit vier Riegeln steht in [REBUILD](REBUILD.md#nvme-testrechner).
SMT einschalten. Bei `--m10 0` die M10 physisch ausbauen.

1. Laufende Arbeit abwarten. Der Umzug darf kein Training beenden. Im Wartungsfenster
   den Lehrer-Update-Timer mit `sudo systemctl stop mag-lehrer-update.timer` stoppen, ein eventuelles Update auslaufen lassen und
   den ruhenden Lehrerdienst mit `sudo systemctl stop mag-lehrer.service` beenden. Bei ausdrücklich geplanter
   Unterbrechung für ein Resume den laufenden Job nur über den Dienst beenden.
   Ein in der Oberfläche pausierter oder gestoppter Job setzt sich nicht selbst fort.
   Alte Aktivierungszustände aufschreiben.
2. Vision-Aufträge auslaufen lassen, laufende Benutzerdienste aktiv lassen.
   Der Benutzer-Manager muss erreichbar sein. Nach der getrennten Erfassung
   von System- und Benutzerdiensten stoppt `hold` Watch und Vision.
   `start` und Rückweg starten zuvor aktive Dienste und prüfen den Gateway.
   Alte BMC- und sonstige Host-Skripte anhand des Inventars prüfen.
3. Zustand von `amd64-microcode`, `ipmitool`, `iputils-arping`, `iputils-ping` und `python3-yaml` prüfen.
   Fehlendes erst im freigegebenen Wartungsfenster installieren. Mit
   `sudo update-initramfs -u` das Startabbild erneuern und nach dem Umbau
   die aktive Microcode-Version im Kernelprotokoll prüfen. Erst dann im Checkout ausführen.

```bash
sudo ops/hardware/migrate.sh check --local-only
sudo ops/hardware/migrate.sh prepare --yes
```

`prepare` führt Prüfung, lokale Momentaufnahme und `hold` aus. Es merkt sich
3 MI50 und 4 M10-Chips. Die Kopie erhält interne Hardlink-Gruppen.
Externe Sicherungslinks von `network_it*.ckpt` werden nicht verfolgt.
Die neue Kopie muss unabhängig sein. Andere externe Links, Symlinks und
Spezialdateien sperren die Vorbereitung. Bei Abweichungen die Kopie nicht
bearbeiten. Eine fehlende Kennung nur über `recover-id --yes` aus der
geprüften Generation holen. Auf dem aktuellen Host übernimmt es auch
die lokale WLAN-Passphrase über systemd und die Drucker-MAC aus der
DHCP-Reservierung. Wenn diese fehlt, `/etc/mag-stack/printer.mac`
lokal bereitstellen. Ohne Alt-Unit sind diese Datei und
`/etc/credstore/mag-bambu.psk` (root 0600) vor `prepare` erforderlich.
Drucker für die Abnahme einschalten und mit dem AP verbinden.
Bei abgebrochener Vorbereitung auf dem nachgewiesenen Altgerät mit
`sudo ops/hardware/migrate.sh abort --yes` eigene Sperren zurücknehmen.
Bei fehlender Kennung ausschließlich die geprüfte lokale Kopie mit
`sudo ops/hardware/migrate.sh recover-id --yes` wiederherstellen.
Fremde Sperren und unklare Zustände manuell untersuchen.
Die normale Sperre, die Lehrer-Sperre und die
Update-Sperre sind voneinander unabhängig. Ein bereits laufender Dienst
wird durch eine Startbedingung allein nie beendet. Bei einem Fehler den Grund prüfen und nicht ausschalten.
Bei unterbrochenem Hold nach Behebung `hold --yes` oder `prepare --yes`
wiederholen. Beide verwenden dieselbe Sicherung. Bei fehlender allgemeiner
Sperre nach abgeschlossenem Hold zuerst die Ursache klären, dann auf Intel
`hold --yes` wiederholen. Keine Sperrdateien von Hand löschen.
Nach einem Fehler bei der Rückkehr denselben Rückweg erneut aufrufen.
`before/phase` hält den Stand für diese Generation fest. Erst nach geprüften
Dateien, Netz und Diensten darf `abort --yes` die Lehrer- und Updatesperren
lösen. Der Lehrer und sein Timer müssen anschließend bewusst gestartet werden.
Der bisherige Weg mit explizitem `backup --local-only` bleibt verfügbar.
Die lokale Kopie unter `/var/lib/mag-hardware/before` enthält die Konfiguration,
CPU-Laufzeit (falls vorhanden), Paketnamen sowie unter `recovery`
die Lehrer-Jobs und den Trainer-Build aus `/opt/kern-lehrer-dienst/build-hip` einschließlich BUILD. Sie braucht Platz auf der SATA-SSD.
Ein Defekt der SSD kann alle Daten zerstören. Es gibt keine zweite Platte.
Die Installation formatiert keine Datenträger.

4. Vor dem Ausschalten prüfen, dass der Lehrer und sein Updater ruhen, die Sicherung
   zum aktuellen Job passt, `netplan generate` erfolgreich ist.
   Bei Abbruch auf Intel `sudo ops/hardware/migrate.sh release` verwenden.
   Lehrer und Updates bleiben separat gesperrt. Siehe Abschnitt C.

## B. Umbau

1. RAM in alle acht Kanäle (Reihenfolge im Handbuch), CPU, Kühler. **Zuerst ohne GPUs starten.**
2. BIOS: Version mit EPYC-7002-Unterstützung (Board Rev 1.x: vor dem CPU-Tausch prüfen, notfalls über die BMC aktualisieren), dann
   - *Above 4G Decoding* an, *SVM* an, *IOMMU* an
   - *NUMA nodes per socket*: **NPS1**
   - Platz 1 für den verbauten Grafikadapter konfigurieren. Die einzelne M.2 braucht keine Bifurkation.
   - Start im UEFI-Modus. Die SSD hat `EFI/BOOT/BOOTX64.EFI`, das Board findet sie ohne Eintrag.
3. Speichertest (memtest86+) bei abgezogener SATA-SSD einmal vollständig. Bei neuen Fehlern nicht weitergehen. Auf dem alten Rechner meldet ein Speicherkanal schon 50 korrigierte ECC-Fehler: Werden die alten Module übernommen, dieses finden und ersetzen.
4. Karten einbauen. Jede braucht gerichteten Luftstrom, MI50 und M10 haben keine eigenen Lüfter.
5. Einschalten. **Netz:** Jeder verkabelte Anschluss holt sich per DHCP eine Adresse. Sie kann neu sein, der Tailscale-Name bleibt. Bambu-WLAN, SSH, Tailscale und Adressen am Gerät prüfen.

## C. Nach dem Umbau

Den AP mit `sudo bash ops/network/install.sh check` und einem echten Client
prüfen. Die portable Konfiguration bleibt auch auf dem alten Board nutzbar.
Die Regeln für `en*` decken auch ens und enx ab. Vor `start` nur an der lokalen
Konsole mit einem aktiven LAN-Port, freier Produktivadresse und passendem
Gateway `sudo bash ops/network/lan.sh --console` ausführen. Nach jedem Boot
`sudo bash ops/network/lan.sh --check` prüfen. Siehe [LAN und Bambu](REBUILD.md).
Keine neue Tailscale-Identität anfordern, solange
die übernommene funktioniert. Die folgenden Befehle setzen eine M10 voraus.
Die alte `50-cloud-init.yaml` des Installers nennt den Anschluss des alten
Boards mit derselben Adresse. Sie bleibt beim `hold` liegen. Trägt der neue
Anschluss denselben Namen, gilt deshalb schon vor dem Wechsel die feste
Adresse. `lan.sh --console` legt sie zusammen mit der DHCP-Regel beiseite,
die Kopie liegt im Inventar. Der Rückweg legt sie unverändert zurück. Nie
von Hand ändern oder löschen: eine Abweichung stoppt Wechsel und Rückweg.
Der LAN-Wechsel protokolliert die Zieldatei vor dem Austausch. Bei Unterbrechung
an der Konsole denselben Befehl wiederholen. Die Prüfung kontrolliert das
zusammengeführte Netplan-Ergebnis für den aktiven Port, Adresse mit Präfix,
Standardroute und DNS sowie die laufende Verbindung. Konkurrierende Netzregeln
an der Konsole klären. `preflight`, Neuaufbau und Boot versuchen `dmi_sysfs`
zu laden. Als zweite Quelle dient die rohe SMBIOS-Tabelle. Fehlt beides, ist
die Kanalbelegung unbekannt und die Prüfung stoppt.

```bash
cd ~/mag-stack
sudo ops/hardware/migrate.sh preflight --mi50 3 --m10 4 --nvme 1 --cores 48 --ram-gib 384
sudo ops/hardware/migrate.sh drivers  # Bei Änderungen ist der Stopp vor --yes beabsichtigt
sudo ops/hardware/migrate.sh drivers --yes      # NVIDIA 580 statt 595-open
```

Rechner von Hand neu starten, dann:

```bash
sudo ops/hardware/migrate.sh preflight --mi50 3 --m10 4 --nvme 1 --cores 48 --ram-gib 384
sudo ops/hardware/migrate.sh toolchain --yes   # fehlende Compiler und ROCm ergänzen
# Ausschließlich nach einem vollständigen fehlerfreien Offline-Speichertest
# ohne SATA-SSD mit der endgültigen RAM-Bestückung bestätigen.
sudo ops/hardware/migrate.sh memory --passed --yes
sudo ops/hardware/migrate.sh runtime            # baut llama.cpp für EPYC, MI50, M10; testet den Speicher jeder Karte
sudo ops/hardware/migrate.sh configure          # plant und schreibt; startet noch nichts
sudo ops/hardware/migrate.sh start              # in der richtigen Reihenfolge, wartet auf das Modell
sudo ops/hardware/migrate.sh accept
```

- **FAIL** in `preflight`: Der Ablauf geht nicht weiter, bis es behoben ist (Karte fehlt, unter x8, zu wenig RAM, falscher Treiber, zu heiß, ECC-Fehler, kein KVM, NVMe fehlt).
- **OPEN**: kann nur ein Mensch am Gerät beantworten.
- `configure` ohne Angaben lässt das Modell auf der CPU, mit vier Plätzen und dem bisherigen Kontext. So läuft zuerst alles wie gewohnt.
- Schlägt `configure` fehl, liegt der vorige Stand sofort wieder da.

### Kern nach der Abnahme

Bei falschem NVIDIA-Treiber zuerst den Paketplan prüfen. Vor Last alle vier Chips
über den proprietären Zweig 580 und drei MI50 mit wirksamer Leistungsgrenze prüfen.
Wenn die M10 nicht bindet, ausgeschaltet ausbauen und `preflight` ausdrücklich
mit `--m10 0` und den übrigen Zahlen wiederholen. Die NVMe wird auch ohne
Dateisystem erkannt. Vor einer späteren manuellen Formatierung anhand Modell,
Seriennummer und Mounts die SATA-Systemplatte eindeutig ausschließen.

Nach jedem Boot die Prüfkette ab `preflight` einschließlich Speicherbestätigung,
`runtime`, `configure`, `start` und `accept` wiederholen, solange der Umbau
nicht abgenommen ist. Jede erneute Prüfung verwirft nachgelagerte Freigaben.
Die Bestätigung protokolliert die Aussage des Betreibers. Sie kann ein
externes Speichertestprogramm ohne angeschlossene SSD nicht auslesen.
Bei Fehlern und nach einem DIMM-Wechsel erneut offline testen. PCI-Adressen
der zwei Lehrer-Karten mit den aktuellen ROCm-Nummern 0 und 1 vergleichen.
Für diese Ente muss SMT aktiv sein, mit CPU 0 bis 55 verfügbar.
Der Dienst-Checkout ist `/opt/kern-lehrer-dienst`. Der andere Checkout ist
Arbeitsbereich und wird nicht verändert.

1. `sudo ops/hardware/migrate.sh kern --yes` vergleicht beide Kopien, die
   gespeicherte BUILD und die vom Binary mit `--kennung` ermittelte ID.
   Es installiert den Schutz und entsperrt nur den Lehrer.
2. Wenn der Dienst vorher lief, `sudo systemctl start mag-lehrer.service`.
   Bei einem planmäßig beendeten Lauf gibt es keine automatische Fortsetzung.
   Nur unterbrochene Läufe werden fortgesetzt. Sind vorübergehend weniger
   als 56 Worker frei, bleibt der Auftrag unterbrochen. Der Supervisor versucht
   es nach einer Minute erneut. Uploads speichern die Workerzahl vor der
   Annahme. Nur ein ausdrücklich neuer Auftrag bekommt vor seinem ersten Start
   eine Erststartmarkierung. Ein wartender Auftrag bleibt bis zum bewussten
   Stop reserviert. Fehlende Metadaten sind kein Anlass zum Neustart bei null. Vor jedem Lehrerstart auf EPYC prüft der
   Dienst den Boot, den Plan und die Hardware. Bei einer Fortsetzung muss in den **neuen** Zeilen von
   `training.log` im Jobverzeichnis `resumed at iteration` mit der gemerkten
   Runde und anschließend eine höhere Iteration stehen. Weder ein neuer
   Start bei null noch ein reiner Lernerimport ist zulässig.
3. Bei Fehlern den Lehrer gesperrt bzw. aus lassen. Keine leeren Dateien
   und keinen neuen Job über den Stand schreiben. Das Original und die
   lokale Kopie müssen für die Diagnose erhalten bleiben. Die Prüfungen
   umfassen den nativen Ladeversuch auf einer Wegwerfkopie mit der
   gespeicherten Konfiguration und einem Ende an der gespeicherten Runde.
   `goOnFrom` ist für neue Aufträge gesperrt. Der gepinnte Trainer kann
   Fehler bei `--weiter-von` mit Status 0 quittieren. Dieser Modus bleibt
   bis zu einem verbindlichen Fehler vor dem ersten Schreiben aus.
   Eine andere **gespeicherte** Workerzahl sperrt die Wiederaufnahme.
4. Erst nach beendeter Abnahme `sudo ops/hardware/migrate.sh updates --yes`.
   Bei unterbrochenem Training muss derselbe Job danach weitergekommen und
   wieder regulär beendet sein. Der Befehl startet nichts. Optional den
   ausschließlich prüfenden Timer starten mit `sudo systemctl start mag-lehrer-update.timer`.
   Eine andere Supervisor-Version braucht eine erneute Prüfung des Adapters.
   Vorhandene Updatefreigaben nicht automatisch übernehmen.

## D. Messen, dann erst entscheiden

Kurzer Test (Minuten) und echter Langkontext (auf der CPU Stunden) sind getrennt. Währenddessen antwortet kein Bot; danach läuft alles von selbst wieder an.

```bash
B="sudo ops/hardware/migrate.sh bench --yes"
$B smoke --config cpu --config hip:1 --config cuda:16
$B long --context 128k --config cpu --config hip:1 --config cuda:8 --config cuda:16
$B long --context 256k --config cpu --config cuda:16
$B long --context 256k --config hip:3 --with-kern-cards      # nur ohne Training; mit vier Karten auch hip:4
ops/hardware/bench.py compare /var/tmp/mag-bench             # alles in einer Tabelle
```

Belegt ein fremder Dienst eine Karte, sagt der Lauf das und endet, zum Beispiel der Bilddienst des Telefons
(`systemctl --user stop s23-vision-model`, danach wieder starten).

Ein vollständiges GLM oder Kimi (die Gewichte sind nicht auf dem Rechner):

```bash
$B long --context 128k --config cpu --gguf /pfad/modell-00001-of-000NN.gguf --name GLM --slots 1
$B long --context 128k --config hip:3 --with-kern-cards --moe-in-ram --gguf … --name GLM --slots 1
```

Die Tabelle nennt den wirklich belegten Kontext, Quantisierung, Lesen, Schreiben mit warmem Zwischenspeicher, erzeugte Token, Stop-Zeit, RAM und VRAM.
„Erreicht“ steht beim Ziel 25–30 Token/s nur nach einem echten Lauf mit mindestens 131072 belegten Token.

Umstellen auf das, was gewonnen hat:

```bash
sudo ops/hardware/migrate.sh configure --backend hip --count 1 --context 128k
sudo ops/hardware/migrate.sh start && sudo ops/hardware/migrate.sh accept
```

| Rechnerisch möglich (nicht gemessen) | 128K je Bot | 256K je Bot |
| --- | --- | --- |
| CPU | ja | ja |
| MI50, eine frei neben Kern (drei eingebaut) | ja, wenn kein anderer Dienst die Karte belegt | nein, 32,2 GB nötig |
| MI50, zwei frei neben Kern (vier eingebaut) | ja | ja |
| M10 | ab 8 Chips | ab 8 Chips |

Kern nimmt fest die MI50 Nummer 0 und 1, der Plan hält sie frei. Nimmt das Modell die dritte, hat Idol für H3-Videos nur noch zwei Karten; ob H3 damit läuft, ist offen.

## E. Zurück

| Lage | Befehl |
| --- | --- |
| Die neue Einstellung taugt nicht | `sudo ops/hardware/rollback.sh last` |
| Zurück in den alten Rechner, der neue läuft noch | `sudo ops/hardware/rollback.sh old --yes`, herunterfahren, SSD zurück, dort `sudo ops/hardware/migrate.sh release` |
| Der neue startet nicht mehr | SSD in den alten Rechner, dort `sudo ops/hardware/rollback.sh old --yes` |
| SSD defekt | [Neuaufbau](REBUILD.md). Ohne unabhängige Kopie sind die alten Inhalte verloren. |

`rollback.sh old` vergisst den Plan und legt Modell-Einstellung, Laufzeit und die alte NUMA-Datei zurück. Abweichende NVIDIA-Paketnamen brechen den Rückweg ab. Auf dem Altgerät werden AP-Dateien und Monitoring
aus dem lokalen Inventar wiederhergestellt. Die installierte lokale Firewall
für die S23- und Lehrerzugänge mit ihren systemd-Abhängigkeiten sowie der
needrestart-Schutz gegen unerwartete Dienstneustarts bleiben bestehen. Netplan an der lokalen Konsole
zurücksetzen lassen. Lokale Änderungen stoppen den Rückweg. `netplan try`
bestätigen und alte Adresse, Route und DNS prüfen. Bei Fehlern wird die
vorherige Konfiguration wieder angewandt. Eine geänderte DHCP-Lease kann die
Adressprüfung blockieren. Nach einer Umstellung ist `abort` gesperrt. Immer
`rollback.sh old --yes` verwenden, auch wenn die SSD schon wieder auf Intel steckt.
Lehrer und Timer bleiben
gesperrt. Vor dem Rückbau den Lehrer kontrolliert beenden und den Update-Timer
anhalten. Der neueste ruhende Stand wird unter `return.*` gesichert.
`latest` verweist auf diese Generation. Die ursprüngliche bleibt erhalten.
Eine andere Workerzahl darf gesichert werden. Die konkrete Fortsetzung
dieses Auftrags ist nur mit 56 Workern erlaubt.
Niemals ältere Jobs über neuere schreiben. Das Software-Release selbst geht wie immer mit `ops/rollback.sh RELEASE` zurück.

## Abnahme am Gerät

Nichts davon ist geprüft. Bitte einzeln abhaken:

- [ ] Netzteil: Nennleistung, Zahl der Leitungen, richtige Stecker je Karte
- [ ] Kühlung: jede MI50 und M10 unter Dauerlast; unter 82 °C, nie 90 °C
- [ ] Steckplätze: Aufteilung wie oben entschieden, Kabel für Platz 7, jede GPU mindestens x8 (`preflight` zeigt es)
- [ ] BIOS-Version für EPYC 7002, Above 4G, SVM, IOMMU, NPS1, Bifurkation
- [ ] RAM: acht Kanäle, Takt, Speichertest, `preflight` ohne ECC-Fehler
- [ ] SSD startet auf dem neuen Board, Netz und Tailscale da, Bambu-WLAN da
- [ ] M10: Treiber 580 bindet alle vier Chips; CUDA rechnet darauf
- [ ] Speichertest aller Karten (`runtime`) und ihre Übertragungsrate
- [ ] Modell auf MI50 und auf M10: läuft es, stimmt die Antwort, arbeitet der Drafter (MTP) dort
- [ ] Geschwindigkeit bei 128K und 256K auf CPU, 1/3/4 MI50, 4–16 M10; das Ziel 25–30 Token/s ist **offen**
- [ ] 72-W-Grenze: die MI50 rechnet damit deutlich langsamer; mehr Leistung ist allein Chris' Entscheidung
- [ ] GLM/Kimi: Gewichte beschaffen, Lizenz lesen, messen
- [ ] Kern-Training: startet, sieht seine zwei Karten, friert das Modell ein und gibt es frei
- [ ] Idol: ein Bild, ein 3D-Auftrag, ein H3-Video (mit zwei, drei oder vier Karten)
- [ ] Bilddienst des Telefons (`s23-vision-model`): hängt fest an Kartennummer 2; nach dem Umbau kann das eine andere Karte sein
- [ ] Eigene Skripte außerhalb des Repositorys (`mag-hw-wacht`, BMC-Abfragen): sind für das alte Board geschrieben
- [ ] Jeder Bot: eine echte Frage, Stop mitten in der Antwort, Diktat
- [ ] Ein Neustart ohne Zutun: danach neue vollständige Prüfkette ohne FAIL

Nach einem Kernel-Update braucht die M10 `linux-modules-nvidia-580-<Kernelversion>`, sonst startet ein Modell auf ihr nicht. Es sagt dann warum und weicht nicht auf die CPU aus.
