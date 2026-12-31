# MAG auf einem leeren EPYC-Rechner

Dieser Weg richtet die Software auf einem frisch installierten Ubuntu Server
24.04 x86-64 ein. Er braucht Internet, die unten genannten Freigaben und den
Checkout. Er formatiert keine Platte. Bei vorhandener MAG-SSD stattdessen
[den Umzug](EPYC.md) verwenden. Der Neuaufbau erzeugt einen neuen Raum mit
neuen VMs. Frühere Chats, VM-Inhalte, Gitea-Daten, Schlüssel und Lernstände
sind ohne eine erhaltene Kopie nicht rekonstruierbar.

## Vor dem ersten Lauf

- Den regulären Benutzer `chris` mit sudo-Recht anlegen. Die fest eingebundene
  Kern-Version benutzt dieses Konto in ihren Units. Eine über Ethernet erreichbare
  Ubuntu-Installation mit Paketquellen einschließlich universe und multiverse,
  Git, Python 3, curl für den automatischen Treiberdownload, KVM, BMC-Zugang und ausreichend Platz für die gewählten Modelle
  voraussetzen. Bei Secure Boot müssen die DKMS-Module vertrauenswürdig signiert
  und der Schlüssel auf diesem Board zugelassen sein.
- An einem Testrechner eigene DNS-Namen und eine eigene Tailnet-Identität
  verwenden. Keine Produktivadresse umhängen. Bei fehlendem LAN vor dem
  Download DHCP im Ubuntu-Installer einrichten. Eine Vorlage liegt unter
  `ops/network/80-mag-ethernet.yaml`. Sie erweitert kein produktives Netplan
  automatisch. Konflikte mit vorhandenen Regeln und mehrere Standardrouten vermeiden.
- Drei MI50 mit je 32 GiB, eine Tesla M10 mit vier Chips, 48 physische Kerne,
  NPS1, 384 GiB Nennkapazität und eine NVMe sind das Prüfprofil. Lüftung und Versorgung
  bereits vor Last und vor dem Setzen der Softwaregrenzen dimensionieren.
- Eine [private Kopie des UGREEN-Archivs](#wlan) für den Fall bereithalten,
  dass der Herstellerdownload ausfällt.

```bash
git clone https://github.com/ChristianHohlfeld/mag-portable-stack.git ~/mag-stack
cd ~/mag-stack
# Zum Review vor einem Merge genau den geprüften PR-Commit auschecken.
sudo ./install.sh --epyc
```

Der Aufruf setzt nach einem Stopp bei der ersten unvollständigen Phase fort.
`sudo ./install.sh --list` zeigt den Fortschritt. Der Installer übernimmt auf
diesem Board automatisch das EPYC-Profil. Der Parameter macht die Auswahl
explizit. Für eine absichtlich ausgebaute M10 bei jedem Lauf
`sudo MAG_M10_CHIPS=0 ./install.sh --epyc` verwenden. Das ist kein Ersatz für
die Abnahme mit der M10. Nach einem Treiberwechsel oder einer Schlüsselregistrierung
kann ein Neustart und derselbe Aufruf nötig sein. Kein Neustart erfolgt automatisch.

Vor `hardware` den vollständigen fehlerfreien Offline-Speichertest auf der
endgültigen Bestückung bestätigen. Nur nach bestandenem Test als root mit
`install -m 0600 /proc/sys/kernel/random/boot_id /etc/mag-stack/memory-passed`.
Bei einem neuen Boot erneut prüfen. Die Bestätigung ersetzt keine Messung.
Vor der Lehrerfreigabe und der Abschlussprüfung müssen der Speichertest und
die GPU-Protokolle zu Boot, Release, Kartenprofil und Plan passen. Bei veraltetem
Nachweis im Wartungsfenster ohne laufende GPU-Aufträge nach der RAM-Prüfung
mit `sudo ./install.sh --epyc --recheck` wiederholen. Dafür müssen die
Installation einschließlich Lehrer, Commit und Kartenprofil identisch sein.
Die Wiederholung prüft bestehende Binärdateien unter der Auftragssperre,
erneuert die Belege und kontrolliert den Betrieb. Sie startet weder Deployment
noch Lehrer und verändert keine Jobs. Nach Abbruch oder Fehler die Ursache
beheben und im freien Wartungsfenster denselben `--epyc --recheck` wiederholen.
Der vorherige Nachweis ist ungültig. Während der Prüfung keine neuen
Idol-Aufträge annehmen. Bei unterbrochener Erstinstallation ohne
Bestandsjob nur die GPU-Phase mit `--epyc --only gpu` erneuern und danach die
Installation fortsetzen.
Die Beispielwerte in host.env einschließlich Kontakt und Domains ersetzen.
Phasenmarken gelten pro Release und Kartenprofil. Eine Wiederholung ab
einer Phase verwirft alle nachfolgenden Marken vor dem ersten Schreibzugriff
der Phase. Lokale Skriptänderungen müssen vor Ort abgeglichen werden.

## Zwischenstand ohne Karten und ohne DNS

Der Rechner kann in Betrieb gehen, bevor die Grafikkarten eingebaut sind und
bevor DNS auf ihn zeigt. `--interim` ist kein Ersatz für die Installation,
sondern ihr erster Teil.

```bash
sudo ./install.sh --epyc --interim
```

- Es darf keine MI50 und keine M10 am Bus sein, sonst bricht `hardware` ab.
  Der Plan nennt keine Karte, das Modell läuft auf der CPU. `gpu`, Idol, der
  Bilddienst des Telefons und der Start des Lehrers entfallen. ROCm, der
  Lehrer-Build, seine Units, die Slice und die Wächter werden installiert, der
  Lehrer bleibt über `/etc/mag-stack/teacher-install-hold` gesperrt. Eine
  Bestätigung des Speichertests wird hier nicht verlangt und nicht angelegt.
- Nötig sind `access.json`, `/etc/credstore/mag-bambu.psk` und
  `/etc/mag-stack/printer.mac`. `hf-token` und `/etc/kern-lehrer.env` erst mit
  den Karten.
- Solange DNS für Raum und Bots nicht auf die Tailscale-Adresse zeigt oder die
  beiden CNAMEs `_acme-challenge.<Name>` nicht zu den Konten in
  `/etc/mag-acme/acme-dns.json` passen, wird kein Zertifikat angefordert und
  der Raum ohne eigenen vhost ausgerollt. Mit `MAG_TS_ROOM_PORT=8444` in
  `/etc/mag-stack/host.env` ist er dann unter
  `https://<MagicDNS-Name>:8444` nur im Tailnet erreichbar, mit derselben
  Besitzerprüfung wie unter der Domain (`ops/tailscale/room-by-name.sh`). Die
  Seiten der Bots brauchen die Wildcard und fehlen bis dahin. Spätere Deploys
  in diesem Zustand mit `sudo MAG_DEPLOY_NO_INGRESS=1 bash ops/deploy.sh`.
  Sind die Einträge gesetzt, holen `sudo ./install.sh --epyc --interim --only tls`
  und danach `--only deploy` die beiden Zertifikate, den vhost der Domain und
  die Seiten der Bots nach; Karten braucht das nicht.
- Hat ein anderer Dienst des Rechners schon Tailscale Serve auf 8447, die
  Modell-API mit `MAG_LLM_PORT` in `host.env` auf einen freien Port legen. Ein
  fremder Eintrag bleibt unverändert.
- Wird der Knoten in der Tailscale-Konsole umbenannt, einmal
  `sudo bash ops/tailscale/apply-gitea-funnel.sh`: Zertifikat, nginx, Gitea und
  alle Serve-Einträge ziehen auf den neuen Namen um. Ein Knoten mit Tag braucht
  das Attribut `funnel` für seinen Tag, und der Rechner selbst gilt dann nicht
  mehr als Besitzer (von ihm aus antwortet nur `/readyz` mit 200).
- Telefon und Lehrerzugang bleiben aus, bis ihre Tailnet-Freigaben wie unten
  geprüft sind. Ohne die Telefondienste antwortet hinter 8443 nichts.
- Ein WLAN-Hotspot, den NetworkManager vorher auf dem Stick betrieben hat, wird
  an `mag-bambu.service` übergeben: die udev-Regel nimmt nur diesen Stick aus
  NetworkManager heraus, sein Verbindungsprofil bleibt liegen.
- Ein von Hand eingerichtetes Bambu Gateway aus demselben Quellstand wird
  übernommen und nicht neu gebaut oder gestartet. `ops/host/gateway/parse-3mf.patch`
  gehört zum Quellstand.
- Vor `peripherals` sperrt der Filter TCP 4844 und UDP 2021 für alles außer
  Loopback; das Gateway ist danach nur noch über seinen Serve-Port im Tailnet
  erreichbar. Die Prüfung (Probe von einer fremden Schnittstelle, siehe
  „Gateway“ unten) machen und erst dann
  `/etc/mag-stack/gateway-firewall-reviewed` anlegen.
- Die Gewichte des Modells lädt die Phase `deploy` einmal, wenn sie fehlen
  (rund 27 GB). Der Raum meldet den Bot bis dahin als „downloading“.
- Ohne Zugang zu den beiden privaten S23-Repos: Git-Bundles als
  `s23-agent-control.bundle` und `mag-s23-remote.bundle` in ein Verzeichnis
  legen und `MAG_SOURCE_BUNDLES=/pfad` beim Aufruf mitgeben. Die Commits
  werden wie beim Abruf geprüft.

Abschluss mit Karten, bestandenem Speichertest, DNS, Zertifikaten und den
übrigen Eingaben: `sudo ./install.sh --epyc`. Jede Phase läuft dann erneut,
der Plan ohne Karten wird ersetzt, und erst diese Installation endet mit der
Abnahme unten.

## Externe Eingaben

Vorlagen liegen unter `ops/install/templates`. Nur Namen und nicht geheime
Einstellungen in Git ablegen. Ein privater Passwortmanager mit eigenem
Wiederherstellungszugang hält die benötigten Geheimnisse unabhängig vom MAG-Host.
Die Dateien auf der Maschine über einen geschützten Kanal bereitstellen.
Werte weder als Argumente noch im Terminalprotokoll, Issue oder Testbericht ablegen.

| Pfad | Inhalt und Rechte |
| --- | --- |
| `/etc/mag-stack/host.env` | Owner, Domains und optionale Tailnet-Adresse, ohne Geheimnisse |
| `/var/lib/magbot/room/access.json` | Autorisierte Tailscale-Logins, magbot 0640, keine Testidentität |
| `/etc/mag-acme/acme-dns.json` | ACME-Konten, root 0600. CNAMEs vorab einrichten |
| `/etc/credstore/tailscale.authkey` | Optionaler kurzlebiger Beitrittsschlüssel, root 0600. Alternativ interaktiver Login |
| `/etc/credstore/mag-bambu.psk` | WLAN-Passphrase oder PSK, root 0600. systemd übergibt sie separat. Laufzeitdatei unter /run im geschützten Verzeichnis |
| `/etc/mag-stack/hf-token` | Hugging-Face-Lesezugang mit Idol-Freischaltung, root 0600 |
| `/etc/default/mag-room` | Generierte Push-Schlüssel und optional Brave, root 0600 |
| `/etc/kern-lehrer.env` | Geprüfte lokale Umgebungsdatei, root 0600. Kommentar, wenn keine Variablen nötig sind |

DNS für die Raumdomain und die Wildcard der Bots muss auf die neue Tailscale-IP
zeigen. Nur Gitea und die vorgesehenen öffentlichen Routen dürfen über den
Funnel an 443 gehen. Die vorhandene MAG-Konfiguration verwendet 8443 bereits.
Der neue Lehrer nutzt deshalb Tailscale Serve auf 8448 zum lokalen Port 8799.
Seine API hat keinen eigenen Anmeldeschlüssel. Vor der ersten Freigabe den
Zugriff in den Tailnet-Grants auf vertrauenswürdige Geräte einschränken und
von einem unberechtigten Gerät verifizieren. Erst dann als root die leere
Datei `/etc/mag-stack/teacher-acl-reviewed` anlegen. Sie dokumentiert die
externe Prüfung. Der Installer kann die Tailnet-Policy nicht selbst beurteilen.
Ein fremder Listener auf 8448 oder eine öffentliche Freigabe führt zum Abbruch.

## LAN und Bambu

Boot und erste Installation über ein verkabeltes LAN mit DHCP und genau einer
IPv4-Standardroute. Das AP-Skript bestimmt den Uplink über die Route, unabhängig
von der Portnummer. Mehrdeutige Routen führen zum Abbruch. Die feste Adresse
192.168.0.65/24, Gateway 192.168.0.1 und DNS 192.168.0.1 sowie 1.1.1.1 stellt
`sudo bash ops/network/lan.sh --console` nach einer Kollisionsprüfung mit
`netplan try` zur Bestätigung. Nur an der Konsole, mit freier Adresse und im
passenden Netz verwenden. Bei abweichendem Netz DHCP beibehalten.

<a id="wlan"></a>

Der UGREEN AX900 wechselt von a69c:5721, 5723 oder 5724 über den Ladezustand
zum Betriebsgerät 368b:8d85. `ops/network/ugreen` enthält den Patch,
DKMS-Konfiguration, den Herstellerlink, Archivhash und neun Firmware-Hashes.
Der EPYC-Preflight prüft das Archiv vor der Paketinstallation. Er nutzt
zuerst eine ausdrücklich angegebene Datei, dann den lokalen Cache, sonst
den Herstellerlink mit der zugehörigen Downloadseite als Referenz. Für
einen eigenen HTTPS-Spiegel kann lokal MAG_UGREEN_URL gesetzt werden.
Keine signierten Links oder Zugangsdaten ins Repo schreiben.

**Neuaufbau bei HTTP 403 oder ausgefallenem Hersteller**

Die unveränderte Datei unabhängig vom Server privat aufbewahren, etwa
im eigenen Dateispeicher. Auf dem neuen Rechner außerhalb des Checkouts
ablegen. Weder alte SSD noch Sicherungsplatte sind nötig. Aus dem
Repo-Stamm auf dem neuen Ubuntu ausführen.

```bash
zip="$HOME/Downloads/UGREEN_AIC-AX900_LinuxDriver_V1.1.zip"
python3 -I ops/network/ugreen/archive.py --check "$zip"
sudo MAG_UGREEN_ZIP="$zip" ./install.sh --epyc
```

Der erste Befehl mit Python prüft ohne Schreibzugriff. Der Installer
übernimmt nur das geprüfte Original (3.942.645 Bytes, SHA-256
`85d3e0d62d82f874ad3aa3fe12061658aeca570adfeccff526c055a5e6218bd6`)
atomar als `/var/cache/mag/ugreen.zip` mit Modus 0600. Bei einem zweiten
Lauf genügt `sudo ./install.sh --epyc`. Ein beschädigter Cache erfordert
erneut eine gültige explizite Datei. Bei einer falschen oder fehlenden
Eingabe bricht der Installer mit dem Dateinamen und dem Wiederholungsbefehl
ab. Nur der Treiberbezug funktioniert damit offline. Der übrige Neuaufbau
benötigt weiterhin Internet.

Für einen separaten Nachweis auf einer Wegwerfmaschine mit Docker aus dem
Repo-Stamm als normaler Benutzer
`bash ops/install/tests/driver.sh --local-zip /pfad/zum/original.zip`
ausführen. Der Test baut und installiert beide Module in Ubuntu 24.04 ohne
sie zu laden. Der PR-Test verlangt den erfolgreichen Download und den Build
für die installierten Ubuntu-Kernelheader. Ein Ausfall der Quelle stoppt die CI.
Ubuntu 24.04 mit GA-Kernel 6.8 verwenden. Erst nach Prüfung des WEXT-Schutzes
darf der AP starten. Keine Abfragen über alte Wireless Extensions ausführen.

`MAG-BAMBU` nutzt nl80211, WPA2-CCMP, DE, Kanal 6, Client-Isolation und
192.168.237.1/24. DHCP .50–.99 für 24 Stunden, Drucker .10 über die echte
MAC in `/etc/mag-stack/printer.mac` (eine Zeile, root 0600). DNS 9.9.9.9
und 1.1.1.1. Nur öffentliche IPv4-Ziele über den LAN-Uplink erhalten NAT.
Die Firewall sperrt private Netze und den Zugriff auf den Host außer DHCP
und Antworten. Kein globaler Flush. Bei geänderter Tabelle oder Route startet
der AP neu. Mit Drucker und Kamera nach Kaltstart und Umstecken prüfen.
Der alte isolierte Hotspot bleibt inaktiv.

## Hostdienste

- `ops/host/base.sh` installiert den Hardware-Zeugen und den Absturzbericht.
  Berichte liegen unter `/var/lib/mag-schutz/hw-wacht`. Nur S2600CW bekommt
  die Intel-spezifische SEL-Deutung. BMC-Sensoren am Gigabyte verifizieren.
- `peripherals` baut [Bambu Gateway v3.2.0](https://github.com/leolobato/bambu-gateway/tree/135d90bcaa9e08e34f89ea2703ed89203c20ac8e)
  direkt aus der Quelle (MIT, © 2026 Leonardo Lobato). Keine fertigen Assets in
  Git. `~/bambu-gateway/env` und `~/bambu-gateway/data/printers.json` gehören
  chris mit 0600. Vorlagen `bambu-gateway.env` und `printers.json` nutzen.
  Seriennummer und Drucker-Zugangscode nur vor Ort eintragen. Das Gateway
  lauscht wie auf dem Altgerät auf allen IPv4-Adressen an TCP 4844.
  Der installierte nftables-Filter sperrt fremde Eingänge auf TCP 4844
  und UDP 2021. Zugriff auf die Steuerports per Loopback haben nur root und
  der lokale Betreiber. Netzwerkweite Druckersuche bleibt damit aus.
  Zusätzlich UDP 2021 prüfen. Vor der Freigabe mit der Host- und Router-Firewall
  auf die vorgesehenen Clients begrenzen, keinen öffentlichen Zugang einrichten.
  Die lokale Datei `/etc/mag-stack/gateway-firewall-reviewed` nach dieser Prüfung
  als root anlegen. Der Installer prüft die beiden Listener und /api/health.
  Die Prüfung mit einem echten Druckauftrag steht aus. Tailscale 8447 führt
  getrennt davon zu 127.0.0.1:18790 für die Modell-API.
- Nur die für Dienste benötigten Konten, keine Kennworthashes, kein globales
  NOPASSWD und keine Kopie des kompletten Paketzustands. Zusätzliche Benutzer,
  SSH-Zugriff und Rechte anhand der eigenen Freigabe neu einrichten.
  Das Inventar liefert keine vollständigen root-only Konfigurationen.

### S23 auf dem leeren Rechner

Der Benutzer `chris` braucht privaten HTTPS-Lesezugang über einen Git-Credential-Helper
für die beiden Repos von ChristianHohlfeld. Zugangsdaten nie in die URL schreiben.
Die ZIPs, privaten Checkouts, Firmware und Binärdateien gehören nicht in dieses Repo.

1. Das Telefon per ADB als chris autorisieren. Die Adresse des Telefons im
   Tailnet mit Port und die Seriennummer nur in `/etc/mag-stack/s23.env`
   aus der Vorlage eintragen (root 0600). Für S23_WEB_ORIGIN die vollständige
   HTTPS-Origin des neuen MagicDNS-Namens mit Port 8443 ohne abschließenden
   Schrägstrich verwenden. Die Tailnet-Grants vor der Phase `funnel`
   einschränken und prüfen. Erst danach als root die lokale Datei
   `/etc/mag-stack/s23-acl-reviewed` anlegen. Nach Einrichtung der Route
   von einem unbefugten Gerät die Ablehnung prüfen. 8443 darf nur im Tailnet
   auf 127.0.0.1:18767 führen. Der Installer prüft zusätzlich die Origin
   und die Weiterleitung und lehnt einen öffentlichen S23-Funnel ab.
2. `s23-agent-control@82d1506f41b968ff3840c68054fadbe19ebfb6f1` liefert
   die Vergleichsbasis für die Dateien in `ops/host/s23-files.json`.
   `restore-phone.py` prüft zuerst den privaten Quelltext und die Rekonstruktion
   per SHA-256. Der Zwischenstand von s23fast.py entspricht bytegenau der
   Hostdatei. Danach folgen lokale Zugriffsbeschränkungen mit eigener Hashprüfung.
   s23hid.py verwendet wie dort S23_SERIAL oder die
   Datei ~/s23ctl/serial. Ohne Ziel bricht es ab. Die frühere feste Adresse
   entfällt. s23d und s23pub erhalten lokale Anpassungen für ADB, validierte
   Eingaben und Authentifizierung nur per Bearer-Header. Der Token wird in
   ~/s23pub/token erzeugt. Die Veröffentlichung per Tunnel bleibt aus.
   Der Dienst mag-s23-local beschränkt die lokalen Steuerports inklusive ADB
   per nftables auf das Eigentümerkonto und root. Browser- und Proxy-Header
   werden bei den lokalen Python-Steuerdiensten abgewiesen. Die Bridge mit
   geprüftem Tailnet-Ursprung hat einen eigenen Zugang. Bilddateien liegen
   unter ~/s23hid/frames und die Beschreibungen in ~/s23-vision/s23-live.log.
   Nur der Eigentümer soll diese Verzeichnisse lesen können. Nach Neustarts
   die Dienste, ihre Rechte und die Tabelle mag_s23 erneut prüfen.
3. Der native Pfad verwendet `mag-s23-remote@4ebcbd8d149b6de86ebbf8642ab06dbaff264d11`,
   Go 1.23.12, scrcpy 4.1 und einen neuen ARM64-Build von s23udp aus diesem
   Quellstand. Für diesen Neubau wurde Android NDK r25c gewählt. Download
   und Lizenz vorab berücksichtigen. Keine Ausführung von deploy-mag.sh.
   Auf mag startet Cron webrtc-watch.sh. Beim Neuaufbau führt systemd den
   Wächter einmal aus. Er wählt die LAN-Route oder die aktuellen Tailnet-Adressen
   und wechselt erst bei freier Bridge. Keine parallelen Cronstarts. Auf dem
   Handy Bild, Steuerung, LAN-Wechsel und erneute Kopplung prüfen.
4. Der manuelle Bilddienst auf 127.0.0.1:8710 braucht den **anderen**
   scrcpy-Server 5.0.1, PyAV 19.0.1 und Pillow 12.3.0. Die Prüfsummen beider
   Server stammen aus dem jeweiligen install_release.sh von Genymobile/scrcpy.
   Wie auf dem Host laufen s23-frames und s23-watch automatisch. Ohne manuellen
   Start können sie keine aktuellen Frames beziehen. Nur auf einem Rechner mit
   vertrauenswürdigen lokalen Nutzern `~/s23hid/s23ctl.sh start` als chris
   ausführen. Die lokale API kann das Telefon einschließlich ADB-Shell steuern.
   Nie auf einen anderen Listener weiterleiten. Über `~/s23hid/s23ctl.sh status`
   den Fortschritt der Frames, das Bild und die Vision-Ausgabe prüfen.
   `~/s23hid/s23ctl.sh stop` beendet auch beide Leser.
5. Die beiden GGUF-Dateien stimmen laut Hostinventar in Größe und SHA-256 mit
   Qwen/Qwen3-VL-4B-Instruct-GGUF bei `1cd86afb9a95c410a6038ab3b40d8b578c892266`
   überein. Das Manifest enthält Q4_K_M und den F16-Projektor. Der Installer prüft
   beides vor der Veröffentlichung. Die Unit benutzt Port 8711, die dritte MI50
   und den Pfad hip-gfx906 als Verweis auf den HIP-Build derselben llama.cpp-Revision.
   Die Verfügbarkeit dieser Karte und Bilderkennung unter Last am Gerät prüfen.

**Offen und historische Stände**

- Ob die private Vergleichsbasis je komplett installiert war, ist unbekannt.
  Die laufende Go-Datei meldete `vcs.modified=true`. Ursache und Änderungen
  sowie die Revision des bisherigen Android-Helfers sind unbekannt. Die
  folgenden SHA-256-Werte dienen nur zum Vergleich mit dem Altgerät.
  Für die neue Bridge und den Helfer ist keine Binärgleichheit belegt.
  - s23-webrtc `35aef336487bc2d13f79e3dc553d2acaeccbf99b8be8d551d0e3fbf5572de455`
  - s23udp `17007019fc4941bc4b1ec6ff874e4a8af045dd4253e899dea91648e11e198d7f`
- Die ursprünglich heruntergeladene Hugging-Face-Revision ist unbekannt.
- ws-scrcpy ist entfernt und inaktiv. Keine Installation oder Aktivierung.
  Gesicherte Basis NetrisTV/ws-scrcpy `cd6cea6ebde17af6685c2b325183fc24bef9d52b`,
  letzter gesicherter Umbau in mag-s23-remote `8f706fd931b1bebbab6c766f51ef129dafffbf1b`.
  Ursprüngliche Remote-URL, Absicht hinter fünf fehlenden Dateien und mögliche
  spätere Änderungen sind unbekannt. Historische Patches nicht kombinieren.
  Open Terminal und ein zweiter API-Start bleiben ebenfalls aus.

## Lehrer und Modelle

Der Installer verwendet den in `ops/install/kern.sh` festgelegten Kern-Commit.
Die Units, Werkzeuge, Slice und Wächter werden aus diesem Stand bezogen. Der privilegierte Teil kommt aus einem separaten, root-eigenen Checkout. Der
Benutzer baut den HIP-Trainer in `/opt/kern-lehrer-dienst` mit gfx906. BindPaths bildet dies innerhalb beider Dienste auf `/opt/kern-lehrer` ab. Die Kennung unter `build-hip/BUILD`
muss mit dem freigegebenen Studio übereinstimmen. Das Installationsprofil
begrenzt sudoers auf die drei GPU-Operationen. Der Timer für automatische
Updates und seine Aufträge bleiben durch eine systemd-Bedingung gesperrt.
Erst nach Prüfung von Studio, Quellstand und Auftragsdateien kann der Betreiber
`/etc/mag-stack/allow-kern-updates` anlegen und den Timer starten. Änderungen
am Quellstand und an Root-Dateien brauchen eine eigene Prüfung.
Der Timer prüft ausschließlich die freigegebene Version und beendet keinen
Dienst. Die Jobsperre gilt auch für Deploy und die Annahme neuer Aufträge. Keine fremden Aufträge auf
dem Testrechner ausführen.

Der Inferenzserver startet zunächst auf der CPU. Die GPU-Tests müssen die
drei AMD-Geräte und vier NVIDIA-Chips einzeln bestätigen. Ein blockierter
Treiber, fehlende Gewichte oder fehlende Modell-Slots gelten als Fehler.
Die H3-Videogewichte dürfen nur vom persönlich berechtigten Eigentümer auf
dessen Rechner bezogen werden. Nach seiner ausdrücklichen Freigabe kann
die leere Datei `/etc/mag-stack/owner-approved-h3` vor der Idol-Phase den
Download und Build unter dem Eigentümerkonto einschalten. Keine Gewichte in Git.

Der Resume-Adapter prüft die exakte Supervisor-Datei und unterbindet das
Umschalten von --resume auf --weiter-von. Der Abgleich lässt sich ohne
Training mit `python3 ops/install/tests/test_teacher.py /pfad/zu/lehrer_remote.py`
gegen den festgelegten Stand ausführen. Updates mit verändertem Supervisor
erst nach Anpassung und Wiederholung dieses Tests freigeben.

## Abnahme vor dem Merge

1. Geheimnisfreie Bestandsliste abgleichen. `sudo python3 ops/install/inventory.py`
   listet ausgewählte Pfade ohne Inhalte. Eine geprüfte JSON-Liste als Argument
   meldet Abweichungen. Zusätzlich ausführende Benutzer, Timer, Geräte,
   Firmwarequellen, Skripte außerhalb dieser Pfade, Firewall und Netzwerk
   separat abgleichen. Keine Rohkonfigurationen in den öffentlichen PR laden.
2. Auf einer frischen Wegwerfmaschine ohne alte Platte, Restore oder vorbereitete
   Verzeichnisse installieren. Fehlerfälle für fehlende Zugänge, Treiber und
   Dienste testen. Nach Behebung erneut aufrufen. Ein weiterer Lauf muss
   vorhandene Identitäten, Daten, Backups, VM-Images und Schlüssel erhalten.
3. Zwei echte Neustarts. Jeweils nach erneuter RAM-Bestätigung `sudo ./install.sh --epyc --recheck` und
   `systemctl --failed` auswerten. Vor der Freigabe die Versionsstände und
   Testergebnisse ohne Zugangsdaten protokollieren.
4. Eine echte Anmeldung von einem berechtigten Gerät, Ablehnung eines
   unberechtigten Geräts, DNS/TLS, SSH, Gitea, VM-Netz und Isolation,
   WLAN-Wiederverbindung, Druckeradresse und DHCP-Lease nachweisen.
5. Je Bot eine Chatfrage, warmen Präfix, vier Slots, Stop während der Ausgabe,
   Browser und Diktat testen. Ein Bild und einen 3D-Auftrag prüfen. H3 nur
   bei vorliegender Berechtigung. Temperatur, Leistungsgrenzen, PCIe und ECC
   unter Last kontrollieren.
6. Einen eigenen kurzen Testjob auf dem neuen System trainieren. Checkpoint,
   BUILD, Worker, Wiederaufnahme bei der gespeicherten Iteration und anschließenden
   Fortschritt belegen. GPU-Sperren und Rückgabe an MAG kontrollieren.
7. SATA-Rückweg separat gemäß EPYC.md prüfen. Der Neuaufbau liefert keinen
   Beweis für einen erfolgreichen physischen Rückbau.

`--probe`, die Fixture-Tests und die statische CI sind Teilprüfungen. Keine
davon ersetzt diese Abnahme.


## NVMe-Testrechner

Nur auf frisch installiertem Ubuntu Server 24.04.4, alte SATA-SSD getrennt,
eigener Hostname `mag-lab`, DHCP mit eigener Adresse, SVM aktiv. Keine
Produktivdaten oder Zugangsdaten bereitstellen. Keine Grafikkarten und
kein WLAN-Stick erforderlich. Im geprüften Checkout zuerst die Belegung prüfen. Der Modulaufruf gilt
für den laufenden Boot. Alternativ wird die SMBIOS-Tabelle gelesen.

```bash
sudo modprobe dmi_sysfs || sudo test -r /sys/firmware/dmi/tables/DMI
sudo python3 -I ops/hardware/mag_hw.py check --profile epyc --mi50 0 --m10 0 --ram-gib 32 --ram-slots H1,C1,G1,D1 --nvme 1 --cores 48
```

Bei nur zwei erkannten Testmodulen ist FAIL richtig. Die Zuordnung stammt
aus SMBIOS Typ 17. Das Board nennt seine Plätze `DIMM_P0_A0` bis `DIMM_P0_H1`:
anzugeben sind Kanalbuchstabe und Ziffer wie aufgedruckt, `H0` und `H1` sind
zwei Plätze desselben Kanals. Wenn das BIOS auch deaktivierte Module als bestückt meldet,
ist nur die Abweichung zur Linux-Speichermenge belegbar. Im BIOS/BMC klären.
Erst nach fehlerfreier Speicherprüfung auf dem Testaufbau weiterarbeiten.

```bash
sudo bash ops/install/lab.sh install && sudo reboot
# nach dem Neustart
cd ~/mag-stack
sudo bash ops/install/lab.sh check
systemctl --failed
```

Der Test installiert die Basis mit `--probe`, lokalem Testzugang und ohne
Produktivnetz, AP, Tailnet, Lehrer, Bot-VMs, Idol und LLM-Download. Er prüft
Basisdienste und HTTP-Endpunkte, KVM-Gerät und libvirt. Dies testet weder
eine laufende VM noch den späteren SSD-Umzug. Das Testprofil bleibt getrennt.
Kein Wechsel in ein Produktivprofil auf derselben Installation.
