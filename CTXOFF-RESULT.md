# Context aus – 2026-12-03

- Pro Bot im Bot-Blatt (Name im Room-Header antippen), bei den Statusangaben: **Context aus**. Gilt für lena, noah und qwen; gespeichert als `settings.json: context_off.<id>`. Fehlend/false bedeutet wie bisher Kontext an. Änderungen gelten ab dem nächsten Zug.
- Bei Context aus erhält die Modellanfrage den System-Prompt samt unveränderten Tool-Schemas, genau die aktuelle Nachricht mit ihren Anhängen und die eigene Tool-Schleife dieses Zugs. Frühere Raum-Nachrichten, Erinnerungsnachträge, alte Zielnotizen und private Selbstorientierung werden nicht mitgesendet. Das append-only Prompt-Log bleibt erhalten; Context an verwendet es wieder wie bisher. Keine Hintergrund-Bildbeschreibungen über fremden Verlauf für einen Bot mit Context aus.
- Fix-Commits auf `experiment/glm53-llamacpp-native`, gepusht: **56e0ded**, **a4c233b**.
- Isolierter Deploy in `../deploy-ctxfix`: cde1961 + bisheriger Fix 93fbfd9 + Cherry-picks dd0e024 und **7fdb960**. Release **20261203T155554Z**. Keine weiteren Modell-Layer-Commits übernommen.
- Deploy mit `MAG_DEPLOY_ROOM_ONLY=1`: Modell-Units/Modell-Installer und unabhängige Worker-Installer übersprungen. Installierte `maya-glm53.py` per SHA256 unverändert. Modell-PIDs vorher/nachher identisch: lena 1370749, noah 1370900, qwen 2213281. Kein Modellneustart.
- Checks: CMake/Ninja-Build; JS-/Shell-Syntax; drei gezielte Tests aus test_native.py grün (Isolation samt Tool-Schleife, Mention-Routing, Tool-Schritte). Isolationstest zusätzlich mit dem finalen Deploy-Binary grün. `/readyz` HTTP 200; Deploy-nginx-Smoke erfolgreich. Keine vollständige Testsuite.

Live mit Bot-ID qwen (aktuell GLM-5.3/Maya):

| Schalter | prefill prompt= | cached= | ms= | generated= | tps= |
| --- | ---: | ---: | ---: | ---: | ---: |
| Context aus aktiviert | 5544 | 5508 | 7565 | 222 | 2.511673 |
| Context aus deaktiviert, Kontext wieder an | 6271 | 5508 | 97978 | 98 | 2.255240 |

Der isolierte Zug meldete `context_off=true history=0 current=1 turn_tail=0`. Der gezielte Test prüft die tatsächlichen Modellanfragen auf Ausschluss früherer Nachrichten und Erhalt eigener Tool-Ergebnisse. Die kurzen Live-Zahlen sind kein Geschwindigkeitsbenchmark.

Endzustand live: **Context an für alle drei Bots** (`qwen: false`, lena/noah weiterhin Default). Blake und Noah bleiben wie vorgefunden pausiert, Qwen aktiv und idle. Der anfänglich abgewiesene lokale Settings-Aufruf änderte nichts; das Umschalten erfolgte anschließend über die bestehende Owner-Authentifizierung. Keine Secrets oder Rohtranskripte ausgelesen/ausgegeben.
