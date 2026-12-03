# GLM-Name – Ergebnis, 2026-12-03

Ursache: UI und System-Prompt nannten den Bot bereits GLM, aber die gespeicherten Testnachrichten enthielten noch `@Qwen`. Die UI zeigt solche alten Mentions mit dem heutigen Namen GLM. Der Server ordnete sie korrekt der internen ID `qwen` zu; dem Modell fehlte jedoch die Erklärung, dass alter Name und interne ID ebenfalls ihn meinen. Eine falsche Persona war nicht gesetzt. So las GLM die alten Mentions als Auftrag an einen anderen Bot.

Geändert:
- Der System-Prompt verbindet heutigen Namen, interne ID und frühere Namen ausdrücklich und nennt das tatsächlich geladene Modell (hier GLM-5.3 Full 744B · Maya-XS).
- Modellanfragen erhalten bei adressierten Nachrichten eine eindeutige Raum-Zuordnung zum heutigen Botnamen, auch für schon gespeicherte Nachrichten. Der gespeicherte Gesprächsverlauf wird nicht umgeschrieben.
- Bei „Kontext aus“ überspringt die Auswahl der aktuellen menschlichen Nachricht außerdem spätere Mentions an andere Bots. Die aktuelle Frage und die Werkzeugschleife bleiben enthalten.
- Die generische frühere Antwort allein beweist keinen Nachrichtenverlust; dieser Pfad ist jetzt gezielt gegen den Fehler abgesichert.

Fix-Commit: `9d63e5a` auf `experiment/glm53-llamacpp-native`, gepusht.
Deploy-Cherry-pick: `e81a43c` auf `deploy/ctxfix-cde1961` im Worktree `../deploy-ctxfix`, direkt auf dem zuvor laufenden Stand `7fdb960`.
Release: `20261203T162816Z`, mit `MAG_DEPLOY_ROOM_ONLY=1` ausgerollt. Keine zusätzlichen Modell-Layer-Commits übernommen. Installierte `maya-glm53.py` per SHA256 unverändert; Modell-PID und Startzeit unverändert. Blake und Noah bleiben pausiert.

Prüfung: CMake/Ninja-Build erfolgreich; zwei gezielte Tests aus `test_native.py` grün (Umbenennung mit alten/neuen Mentions bei Kontext aus; aktuelle Nachricht und Werkzeugschleife bei Kontext aus).

Live-Check: `@GLM Bitte antworte nur mit dem Ergebnis: 19 mal 7.`
Nachricht `01a23cbc800b00001d027f`, Mention serverseitig korrekt `qwen`.

Live-Antwort: **133**. Genau eine Live-Nachricht gepostet. Nach dem Deploy musste der geänderte Präfix einmal neu eingelesen werden; kein Modellneustart.
