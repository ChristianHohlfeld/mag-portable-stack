# GLM auf zwei MI50 – Ergebnis (03.12.2026)

## Umgestellt
- `ops/models/maya-glm53.py`: native llama.cpp-Profile (`-ll`, 32K, RAM interleave über alle NUMA-Knoten)
  gibt es jetzt für jede Kartenmenge, nicht nur für eine Karte. Start mit `--device ROCm0,ROCm1`,
  `--split-mode layer --fit on --fit-target 2048` (pro Karte): llama.cpp füllt beide MI50 mit Layern/Experten,
  der Rest der Experten bleibt im RAM. `HIP_VISIBLE_DEVICES` in Profilreihenfolge. llama.cpp braucht keinen
  P2P-Link, daher Gerätecheck „staged“ (die Karten hängen an verschiedenen Sockeln).
- Test angepasst (`ops/models/tests/test_maya_glm53.py`).
- Auf mag installiert: `maya-glm53.py` nach `/usr/local/lib/mag-models/`; `models.json` → qwen:
  `maya.devices = [0000:05:00.0, 0000:83:00.0]`, `numa_nodes = [0, 1]`, neue Profile `g3-i-32-n-ll` /
  `g3-i-32-m-ll` („2× MI50 · llama.cpp nativ · 32K · 14 Threads · MTP on“), Default `g3-i-32-m-ll`.
  Alte Konfiguration gesichert: `/usr/local/lib/mag-models/models.json.pre-dual-mi50.1796333661`
  (Rückweg: zurückkopieren, `systemctl restart mag-modeld`; oder im Blatt Profil `g1-i-32-m-ll` wählen).

## Ablauf
1. Testlauf auf Port 8196 mit der bisher leeren MI50 0000:83:00.0 (gleicher Befehl aus dem Code): geladen,
   Antwort erzeugt (~2,6 t/s nur mit Karte 2, entfernter NUMA-Knoten), danach beendet.
2. Kurzer Wechsel: `mag-modeld ctl qwen stop` → Config getauscht → `mag-modeld` neu gestartet →
   `ctl qwen start`. Rund 1 Minute bis „listening“. Eine gerade laufende GLM-Antwort wurde dabei abgebrochen.

## Live-Stand
- `mag-modeld status`: qwen `ready`, aktives Profil `g3-i-32-m-ll`.
- VRAM: 0000:05:00.0 ≈ 32,7 GB, 0000:83:00.0 ≈ 32,0 GB belegt → GLM läuft auf beiden MI50.
- Erste Live-Prefill nach dem Neustart: 5574 Tokens mit 9,6 t/s. Eine kurze Decode-Messung direkt am Port war
  nicht möglich (8193 nimmt von meinem Nutzer keine Verbindung an); kein Benchmark gemacht.

## Commit / CI
- Commit `d39fabc` „Run native llama.cpp GLM on every MI50 of the profile“, Branch
  `experiment/glm53-llamacpp-native`, PR #722.
- CI für `d39fabc`: Build and test ✅, Model shutdown ✅, No secrets ✅.

## Offen
- Dritte MI50 noch nicht erkannt; sobald sie da ist, `maya.devices` ergänzen, dann gibt es `g7-i-32-m-ll`.
- NUMA-Knoten 0 hat wegen der per BIST deaktivierten Riegel nur ~126 GB und ist fast voll; interleave weicht
  dann auf Knoten 1 aus. Behebung der Riegel ist Hardware/BIOS (nicht angefasst).

## Nachzug (03.12.2026, spät): Decode gemessen und nachoptimiert
- Kurzer Decode-Check auf dem Live-Port (`sudo curl`, 20 Token Prompt, 96 Token Antwort, MTP an):
  2× MI50 mit 14 Threads **3,03 t/s**, also nicht klar schneller als vorher.
- `--fit` verteilt richtig: ROCm0 hat 18 Layer mit allen Experten, ROCm1 die übrigen 62 Layer dicht und davon
  ~7 mit Experten. Auf dem Host liegen jetzt rund 55 statt 70 Experten-Layer. Der Engpass ist die CPU-Rechenzeit
  für diese Experten (Bericht 2026-12-02).
- Kurztests auf Port 8196 (GLM live kurz gestoppt), je 2× 96 Token: 21 Threads, Margin 1 GiB: 3,45 / 3,65 t/s;
  **28 Threads, Margin 1 GiB: 4,12 / 4,03 t/s**.
- Übernommen (Commit `1b73d89`): bei mehreren Karten 28 Threads (die ganze Maske 28-55) und `--fit-target 1024`.
  Eine Karte bleibt bei 14 Threads und 2048, wie qualifiziert. Profil heißt jetzt
  „2× MI50 · llama.cpp nativ · 32K · 28 Threads · MTP on“.
- Live danach: qwen `ready`, `g3-i-32-m-ll`, VRAM 33,5 GB und 33,1 GB. Decode **3,79 t/s** (vorher 2,6–3,1).
  Prefill im Room 13,2–13,9 t/s (vorher 9,6).
- Sicherung vor diesem Schritt: `/usr/local/lib/mag-models/models.json.pre-dual-t28.*`.
- Hinweis: 28-55 sind die SMT-Geschwister der Kerne von Blake (0-13) und Noah (14-27, Noah läuft gerade nicht).
  Antworten Blake und GLM gleichzeitig, teilen sie sich diese Kerne.
- CI für `1b73d89`: Build and test ✅, Model shutdown ✅, No secrets ✅.
