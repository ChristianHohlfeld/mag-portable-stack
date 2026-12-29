# MAG auf den EPYC: Einbau, Abnahme, Rückweg

Zielrechner: EPYC 7K62 (48 Kerne), Gigabyte MZ32-AR0 Rev 1.x, 512 GB DDR4 ECC RDIMM, 3 MI50 (später 4), 4 Tesla M10
(16 Chips zu 8 GB), HiFiber-Adapter mit 4 M.2, dazu die vorhandene SATA-SSD. **Die SSD zieht um, nichts wird neu installiert.**

Alles läuft über `ops/hardware/migrate.sh`. Jeder Schritt darf wiederholt werden, keiner startet den Rechner neu, fasst
den Kern-Trainer an oder hebt eine Leistungsgrenze. `migrate.sh status` zeigt jederzeit, wo es steht.

**Nichts davon lief bisher auf der neuen Hardware.** Was offen ist, steht unten unter „Abnahme am Gerät“.

## Vorher entscheiden: die Karten passen so nicht alle

Das Board hat sieben Steckplätze. Nach der Gigabyte-Beschreibung ([Produktseite](https://www.gigabyte.com/Enterprise/Server-Motherboard/MZ32-AR0-rev-1x),
nur über Suchauszüge gelesen, bitte im Handbuch gegenprüfen):

| Platz | Anbindung | Bemerkung |
| --- | --- | --- |
| 7 | Gen4 x16 | nur mit zusätzlichen Kabeln (25CFM-450820-A4R), geteilt mit vier NVMe-Anschlüssen |
| 6, 4, 3 | Gen4 x16 | |
| 5 | Gen4 x8 | |
| 2 | Gen3 x0 oder x8 | x0, solange Platz 1 mit x16 läuft |
| 1 | Gen3 x16 oder x8 | hier sitzt der HiFiber (x4/x4/x4/x4) |

Mit dem HiFiber in Platz 1 bleiben **fünf** Plätze für **sieben** Karten (3 MI50 + 4 M10), mit der vierten MI50 für acht. Möglich ist:

1. **3 MI50 und 2 M10** ohne weitere Teile: vollständig vorbereitet, `preflight --m10 8`.
2. **x8/x8-Riser** an zwei x16-Plätzen (Bifurkation im BIOS): alle sieben Karten, je x8.
3. **HiFiber weglassen** oder nur mit zwei M.2 an x8 betreiben: Plätze 1 und 2 haben dann je x8.

Dazu zwei Lücken, die nur das Gerät beantwortet:

- **M10 und Treiber:** Maxwell läuft zuletzt mit dem NVIDIA-Zweig 580, und CUDA 13 kennt sm_50 nicht mehr. In NVIDIAs
  [Kartenliste zu 580](https://download.nvidia.com/XFree86/Linux-x86_64/580.95.05/README/supportedchips.html) steht die M10 aber **nicht**. Ein
  [einzelner Bericht](https://note.com/lucid_lily5988/n/n0a06c3e1d82d?hl=en) sagt, sie läuft mit 580. Deshalb am besten zuerst **eine** M10 einbauen und mit
  `drivers` und `preflight --m10 4` prüfen, bevor alle vier eingebaut werden.
- **Netzteil:** nach Datenblatt bis 2190 W, bevor die 72-W-Grenze der MI50 gesetzt ist, danach 1506 W (MI50 300/72 W, M10 225 W, CPU 240 W, Rest 150 W).
  Den Stromanschluss jeder Karte am Aufdruck prüfen: Serverkarten haben oft einen 8-poligen CPU-Stecker (EPS). Der sieht dem PCIe-Stecker ähnlich, ist aber anders belegt.

## A. Vor dem Umbau, auf dem alten Rechner

1. **Diesen Branch freigeben, mergen und normal ausrollen.** Ohne Hardware-Plan ändert er am Xeon nichts: gleiche CPU-Aufteilung, gleicher Modellstart.
2. Eine Platte mit genug Platz (Modelle eingeschlossen, etwa 1 TB) unter `/mnt/mag-backup` einhängen.
3. Dann, im Checkout `~/mag-stack`:

```bash
sudo ops/hardware/migrate.sh check      # muss mit „Bereit“ enden
sudo ops/hardware/migrate.sh backup     # Stunden; Raum, Bots, VMs, Modelle, Einstellungen, Kern-Daten mit Checkpoints
```

   Am Ende steht, wie viele Kern-Dateien mit Prüfsumme gesichert sind. **Nicht** in der Sicherung sind die H3-Gewichte
   (Lizenz) und Zwischenspeicher. Sie bleiben auf der SSD.

4. Direkt vor dem Ausschalten:

```bash
sudo ops/hardware/migrate.sh hold --yes
```

   Raum, Modell, Idol und VMs enden. Beim nächsten Start bleiben Modell und Idol aus, egal welche Hardware da ist. Kein Umbau doch? `sudo ops/hardware/migrate.sh release`.

5. Rechner herunterfahren, Sicherungsplatte abziehen.

### Umzug ohne Sicherungsplatte

Die SSD zieht einfach um, keine Sicherung auf einem anderen Datenträger. Auf der SSD bleibt nur der Stand davor
(`/var/lib/mag-hardware/before`, mit Markierung `local-only`): Hardware, Einstellungen, Paketliste, VM-Definitionen
und die bisherige llama.cpp-Laufzeit. Mehr braucht `rollback.sh old` nicht. Prüfsummen der Kern-Daten gibt es dann nicht, `accept` meldet sie als OPEN.
**Ein Defekt der SSD ist so nicht abgesichert.** Alle übrigen Prüfungen bleiben (Training, Idol, VMs, `--yes`).

Vor dem Ausschalten, im Checkout `~/mag-stack` (Schritte 1, 3 und 4 oben, ohne Platte):

```bash
cd ~/mag-stack
sudo ops/hardware/migrate.sh check --local-only     # muss mit „Bereit“ enden; WARN zur fehlenden Sicherung
sudo ops/hardware/migrate.sh backup --local-only    # Sekunden; nur der Stand davor, auf der SSD
sudo ops/hardware/migrate.sh hold --yes
sudo poweroff
```

Nach dem Umbau, ebenfalls aus `~/mag-stack`: genau wie in C (`preflight`, `drivers --yes`, Neustart, `preflight`, `runtime`,
`configure`, `start`, `accept`). Zurück geht es wie in E, außer bei „SSD defekt“: Dafür gibt es keine Sicherung.

## B. Umbau

1. RAM in alle acht Kanäle (Reihenfolge im Handbuch), CPU, Kühler. **Zuerst ohne GPUs starten.**
2. BIOS: Version mit EPYC-7002-Unterstützung (Board Rev 1.x: vor dem CPU-Tausch prüfen, notfalls über die BMC aktualisieren), dann
   - *Above 4G Decoding* an, *SVM* an, *IOMMU* an
   - *NUMA nodes per socket*: **NPS1**
   - Platz 1: **x4/x4/x4/x4**; Plätze mit Riser: x8/x8
   - Start im UEFI-Modus. Die SSD hat `EFI/BOOT/BOOTX64.EFI`, das Board findet sie ohne Eintrag.
3. Speichertest (memtest86+) einmal vollständig. Auf dem alten Rechner meldet ein Speicherkanal schon 29 korrigierte ECC-Fehler: Werden die alten Module übernommen, dieses finden und ersetzen.
4. Karten einbauen. Jede braucht gerichteten Luftstrom, MI50 und M10 haben keine eigenen Lüfter.
5. Einschalten. **Netz:** Jeder verkabelte Anschluss holt sich per DHCP eine Adresse. Sie kann neu sein, der Tailscale-Name bleibt. Das Bambu-WLAN hängt an seinem USB-Stick und ist nicht betroffen.

## C. Nach dem Umbau

```bash
cd ~/mag-stack
sudo ops/hardware/migrate.sh preflight          # weniger eingebaut: --mi50 3 --m10 8 --nvme 4
sudo ops/hardware/migrate.sh drivers --yes      # NVIDIA 580 statt 595-open
```

Rechner von Hand neu starten, dann:

```bash
sudo ops/hardware/migrate.sh preflight          # jetzt mit Treiber; gleiche Zahlen wie oben
sudo ops/hardware/migrate.sh runtime            # baut llama.cpp für EPYC, MI50, M10; testet den Speicher jeder Karte
sudo ops/hardware/migrate.sh configure          # plant und schreibt; startet noch nichts
sudo ops/hardware/migrate.sh start              # in der richtigen Reihenfolge, wartet auf das Modell
sudo ops/hardware/migrate.sh accept
```

- **FAIL** in `preflight`: Der Ablauf geht nicht weiter, bis es behoben ist (Karte fehlt, unter x8, zu wenig RAM, falscher Treiber, zu heiß, ECC-Fehler, kein KVM, NVMe fehlt).
- **OPEN**: kann nur ein Mensch am Gerät beantworten.
- `configure` ohne Angaben lässt das Modell auf der CPU, mit vier Plätzen und dem bisherigen Kontext. So läuft zuerst alles wie gewohnt.
- Schlägt `configure` fehl, liegt der vorige Stand sofort wieder da.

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
| SSD defekt | Ubuntu 24.04 auf neue SSD, dann `sudo bash ops/backup/system-restore.sh --repo /mnt/mag-backup/mag-system --apply` |

`rollback.sh old` vergisst den Plan und legt Modell-Einstellung, Laufzeit und NVIDIA-Pakete von vorher zurück. Chats, VMs, Modelle, Aufträge und
Kern-Daten ändert kein Rückweg. Das Software-Release selbst geht wie immer mit `ops/rollback.sh RELEASE` zurück.

## Abnahme am Gerät

Nichts davon ist geprüft. Bitte einzeln abhaken:

- [ ] Netzteil: Nennleistung, Zahl der Leitungen, richtige Stecker je Karte
- [ ] Kühlung: jede MI50 und M10 unter Dauerlast; unter 82 °C, nie 90 °C
- [ ] Steckplätze: Aufteilung wie oben entschieden, Kabel für Platz 7, jede GPU mindestens x8 (`preflight` zeigt es)
- [ ] BIOS-Version für EPYC 7002, Above 4G, SVM, IOMMU, NPS1, Bifurkation
- [ ] RAM: acht Kanäle, Takt, Speichertest, `preflight` ohne ECC-Fehler
- [ ] SSD startet auf dem neuen Board, Netz und Tailscale da, Bambu-WLAN da
- [ ] M10: Treiber 580 bindet alle 16 Chips; CUDA rechnet darauf
- [ ] Speichertest aller Karten (`runtime`) und ihre Übertragungsrate
- [ ] Modell auf MI50 und auf M10: läuft es, stimmt die Antwort, arbeitet der Drafter (MTP) dort
- [ ] Geschwindigkeit bei 128K und 256K auf CPU, 1/3/4 MI50, 4–16 M10; das Ziel 25–30 Token/s ist **offen**
- [ ] 72-W-Grenze: die MI50 rechnet damit deutlich langsamer; mehr Leistung ist allein Chris' Entscheidung
- [ ] GLM/Kimi: Gewichte beschaffen, Lizenz lesen, messen
- [ ] Kern-Training: startet, sieht seine zwei Karten, friert das Modell ein und gibt es frei
- [ ] Idol: ein Bild, ein 3D-Auftrag, ein H3-Video (mit zwei, drei oder vier Karten)
- [ ] Bilddienst des Telefons (`s23-vision-model`): hängt fest an Kartennummer 2; nach dem Umbau kann das eine andere Karte sein
- [ ] Eigene Skripte außerhalb des Repositorys (`mag-hw-wacht`, BMC-Abfragen): sind für das alte Board geschrieben
- [ ] Jeder Bot: eine echte Frage, Stop mitten in der Antwort, Browser der VM, Diktat
- [ ] Ein Neustart ohne Zutun: danach `migrate.sh accept` ohne FAIL

Nach einem Kernel-Update braucht die M10 `linux-modules-nvidia-580-<Kernelversion>`, sonst startet ein Modell auf ihr nicht. Es sagt dann warum und weicht nicht auf die CPU aus.
