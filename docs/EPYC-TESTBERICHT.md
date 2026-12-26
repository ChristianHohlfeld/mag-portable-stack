# Testbericht: MAG auf dem EPYC (ALI-146)

Stand 2026-12-26, Branch `epyc-migration-ali146` auf `main` `3152a7ab`.
Der Patch passt auch auf das inzwischen neuere `main` `e498db15`; dort liefen Raum (72), Hardware (25), Umzug (15), Modellwächter und Idol-Worker ebenfalls ohne Fehler.

**Kurz:** Die Automatik ist geprüft, die neue Hardware nicht. Es gibt sie hier noch nicht, und kein Test hat auf einer Grafikkarte
gerechnet. Ob 25–30 Token/s bei 128K–256K erreicht werden, ist **nicht gemessen**.

Jede Zeile trägt ihre Herkunft:

- **Gemessen**: am heutigen Rechner gelesen oder ausgeführt.
- **Mechanik**: der echte llama-server der gepinnten Version, aber mit einem 4 MB großen Zufallsmodell. Zeigt, wie Plätze und Speicher verwaltet werden, sagt nichts über Tempo oder Antworten.
- **Fixture**: erfundene Rechner aus Dateien und Attrappen der Systemwerkzeuge; Skripte und Planer sind die echten.

## Ergebnis

| Prüfung | Bestanden | Fehlgeschlagen | Herkunft |
| --- | --- | --- | --- |
| Hardware-Plan, Launcher, Units, Benchmark (`test_hardware.py`) | 25 | 0 | Fixture |
| Umzug und Rückweg (`test_migrate.py`) | 15 | 0 | Fixture |
| Vier Bot-Plätze (`test_slots_real.py`) | 12 | 0 | Mechanik |
| Raum, vollständige Regression | 72 | 0 | Testmodell der Suite |
| forma 15, Bot-Seiten 6, Telefon 3, Gitea-Aufräumen 6 | 30 | 0 | bestehende Suiten |
| **Einzeltests zusammen** | **154** | **0** | |
| Skripte ohne eigene Zählung: Modellwächter, SIGTERM am echten Server, Textfilter, Modelltext, statische Prüfung, 7 × Idol, 19 × Seite | 31 | 3 | bestehende Suiten |

Die drei Fehlschläge liegen am Testrechner und treten auf unverändertem `main` genauso auf:

- `test_page.py`, `test_workspace.py`: Chrome ist auf mag nicht installiert. Die Seite ist in diesem Branch unverändert.
- `ops/idol/tests/test_shape.py`: passt nicht zur installierten Bibliothek; läuft auch in der CI nicht mit.

Behoben wurde ein Fehler, den es schon vorher gab: `test_modeld.py` scheiterte auf mag immer, weil er den echten Schalter
`/etc/mag-stack/no-model-download` mitlas.

## Nach Thema

### Alte Xeon-Konfiguration

| Was | Ergebnis | Herkunft |
| --- | --- | --- |
| Startbefehl des Modellservers (55 Argumente) gleich dem von `main` 3152a7ab, dessen eigener Launcher zum Vergleich ausgeführt | gleich | Fixture |
| Plan auf dem echten Rechner ergibt die heutige Aufteilung (Modell 14-27/Knoten 1, Dienste 28-55, 4 Plätze, 262144) | gleich | Gemessen |
| Ohne Plan tut die Startprüfung nichts | bestanden | Fixture |
| Hardware-Check heute | 16 ok, 5 WARN, 0 FAIL, 1 OPEN | Gemessen |

Vergleichswert aus dem laufenden Betrieb der letzten drei Tage (nur Zeitangaben aus dem Protokoll, kurze Kontexte):
**Schreiben Median 16,2 Token/s** (307 Antworten, 2,4 bis 23,4), **Lesen Median 39,5 Token/s** (178 Prompts ab 200 Token). Bei diesem Lesetempo
bräuchten 128K auf dem Xeon rund 55 Minuten (gerechnet, nicht gemessen).

### EPYC-CPU (Fixture)

- NPS1: Modell auf Kern 0-31, Dienste 32-47 und 80-95. NPS2/NPS4: Speicher verschränkt. Modell und Dienste teilen nie einen Kern, auch nicht über Hyperthreads.
- Alle 18 betroffenen systemd-Units folgen dem Plan; systemd liest die erzeugten Zusätze ohne Beanstandung (`systemd-analyze verify`, Gemessen).

### 3 und 4 MI50, 16 M10-Chips (Fixture)

| Aufbau | Ergebnis |
| --- | --- |
| 3 MI50 | das Modell bekommt höchstens die dritte; zwei bleiben für Kern; 256K wird abgelehnt (32,2 GiB nötig) |
| 4 MI50 | 256K auf zwei Karten, Kerns Karten bleiben frei |
| 4 M10 | 16 Chips erkannt; 128K und 256K rechnerisch ab 8 Chips; nur ganze Karten |
| Beide Arten | getrennte Laufzeiten HIP und CUDA, nie ein gemeinsamer Speicher |

Gemessen am heutigen Rechner: Beide GPU-Laufzeiten lassen sich **übersetzen** (ROCm 6.3.4 für gfx906; CUDA 12.0 mit g++-12 für sm_50). Die HIP-Laufzeit
sieht genau die MI50, die ihr per Kennung gegeben werden. Die M10 im Rechner hat heute **keinen Treiber**, CUDA sieht sie also nicht.

### Fehlerhafte Hardware (Fixture)

Erkannt, bevor etwas startet: fehlende, vertauschte oder zu kleine Karte; MI50 oder M10 ohne Treiber; M10 mit drei statt vier Chips; falscher NVIDIA-Treiber; Verbindung unter x8;
zu wenig RAM; nicht korrigierbarer ECC-Fehler; NVMe fehlt; KVM fehlt; Karte zu heiß; laufendes Kern-Training; Karte fällt im Speichertest durch; fremder Dienst belegt eine Karte.

**Kein stilles Ausweichen auf die CPU:** Fehlt eine Karte, die Laufzeit oder der Treiber, startet der Server nicht und nennt den Grund. Bleiben Schichten auf der CPU, gilt der Benchmark als fehlgeschlagen.

Dazu im Modellwächter: Ein Modell auf der MI50 wird ab 90 °C angehalten und läuft ab 80 °C weiter, auch nach einem Neustart des Wächters.

### Vier isolierte Bot-Plätze (Mechanik)

| Prüfung | Ergebnis |
| --- | --- |
| Vier Plätze mit eigenem Anteil, vier Bots zugleich | bestanden |
| Jeder findet nur sein eigenes Gedächtnis wieder | 2996 von 3000 Token übernommen |
| Anfrage über dem eigenen Anteil | abgelehnt (HTTP 400), nicht gekürzt; die anderen behalten alles |
| Alle vier Anteile zugleich voll | 8124 von 8128 Token je Platz übernommen |
| **Stop eines Bots** | dessen Platz wird frei, der andere schreibt alle 400 Token zu Ende |
| **Cache-Wiederherstellung** | sichern, löschen, zurückholen: 2000 von 2000 Token übernommen |
| Geändertes Ende | weiter ab einem Haltepunkt, 5488 übernommen, 262 neu gelesen |
| **Neustart** des Servers | gesicherter Anfang aus der Datei: 2000 übernommen |

Voller Kontext, ebenfalls Mechanik: **131340** und **254547** Token wirklich in einem Platz belegt, nichts gekürzt, alles bis auf 16 Token aus dem warmen Zwischenspeicher übernommen, Stop unter 0,05 s.

### Umzug, Neustart, Rückweg (Fixture)

- Ganzer Weg vom Xeon zum EPYC und zurück: Am Ende sind Modell-Einstellung, Laufzeit und NVIDIA-Pakete wieder die alten. Raum, Bot-Plätze und Kern-Dateien sind Byte für Byte unverändert.
- Neuer Rechner fällt aus, SSD steckt wieder im alten: ein Befehl, alles läuft.
- Beim ersten Start auf fremder Hardware bleiben Modell und Idol aus.
- Jeder Schritt zweimal ergibt dasselbe wie einmal. Schlägt `configure` fehl, liegt der vorige Stand wieder da. Dieser Test hat einen echten Fehler gefunden, er ist behoben.
- Ohne Sicherung, ohne bestandene Prüfung, bei Kern-Training oder laufendem Idol-Auftrag geht es nicht weiter.
- Ein ausgeschaltetes Modell bleibt ausgeschaltet.

Einzeln mit den echten Werkzeugen geprüft (Gemessen, ohne Änderung am System): Der Wechsel auf NVIDIA 580 löst in `apt` auf und entfernt nur NVIDIA-Pakete (18 raus, 11 rein); die Netzwerkregel
wird angenommen; das Auflisten der Sicherung funktioniert.

## Was nicht geprüft ist

- Jede Rechnung auf MI50 oder M10: Tempo, Richtigkeit, Drafter (MTP), Speichertest, Übertragungsrate. Der GPU-Speichertest ist nur übersetzt.
- Das echte Nemotron-Modell mit 128K oder 256K, auch auf der CPU. Es hätte den laufenden Betrieb gestört.
- GLM und Kimi: Die Gewichte sind nicht vorhanden.
- `migrate.sh` und `rollback.sh` als Ganzes auf einem echten System; `backup` mit der echten Datenmenge.
- H3-Videos mit zwei oder vier Karten.
- Alle Punkte unter „Abnahme am Gerät“ in der [Anleitung](EPYC.md).

## Funde am heutigen Rechner

- **29 korrigierte ECC-Fehler** auf einem Speicherkanal des ersten Prozessors (`mc1`). Vor der Übernahme der Module prüfen.
- Die M10 steht nicht in NVIDIAs Kartenliste zum Treiber 580, dem letzten mit Maxwell.
- `s23-vision-model` hängt fest an MI50 Nummer 2 und belegt dort 4 GB. Daneben passt das Modell mit 128K nicht auf diese Karte.

## Wiederholen

```bash
bash ops/ci/check.sh
python3 ops/hardware/tests/test_hardware.py
python3 ops/hardware/tests/test_migrate.py
python3 ops/hardware/tests/test_slots_real.py LAUFZEIT_VERZEICHNIS nemotron_h_moe-dense.gguf 28-41
python3 ops/models/tests/test_modeld.py
python3 mag-room/tests/run_native_parallel.py
```
