## UGREEN AX900 V1.1

[Originalarchiv des Herstellers](https://www.lulian.cn/download/462.html).
Im Originalarchiv V1.1 tragen die geänderten Dateien aic_priv_cmd.c
den Hinweis © Aicsemi 2018–2024 und rwnx_main.c © RivieraWaves 2012–2019.
Beide Kernelmodule nennen GPL. Das ZIP enthält keinen gemeinsamen
Lizenztext für die angepassten Dateien. Der Hersteller liefert die
Quellen und die Firmware separat. MODULE_LICENSE belegt keine Erlaubnis,
das Gesamtarchiv oder die Firmware weiterzuverbreiten.

Der lokale MAG-Patch aus dem DKMS-Stand 89c3c7148facc3db9c0a7566afab65d476717827
erkennt die rückportierte cfg80211-Signatur anhand der Kernel-Header.
Die lokale Änderung entsteht erst beim Bauen durch adapt.py.
Das Repo enthält die eigenen Ergänzungen, Positionen und Hashes der Ein-
und Ausgaben. Die Lizenz GPL-2.0 (COPYING) gilt für die eigene Anpassung.
Das ursprüngliche Archiv und die erzeugten Dateien bleiben lokal.
Das separate mag_wext_guard-Modul stammt aus kernengine.de und trägt
seinen eigenen GPL-Hinweis. Herstellerrechte an älteren Patchkontexten
sind damit nicht geklärt.

build.sh prüft das ZIP einschließlich lokaler Kopien und alternativer
HTTPS-Quellen (MAG_UGREEN_URL) vor dem Entpacken, danach die Firmware
einzeln. Die Quelle muss genau denselben SHA-256 liefern. Bei Abweichung
abbrechen. Kein fremder Treiber als stiller Ersatz.
