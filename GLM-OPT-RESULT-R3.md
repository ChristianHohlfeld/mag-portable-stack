# GLM-Optimierung Runde 3: Kerne 14-27 zusätzlich (04.12.2026)

Gemessen auf Port 8196 wie in Runde 2: zweimal dieselbe kurze Frage mit je 96 Token, dann ein Prompt mit 2392 Token
(Prefill) und 96 Token Decode auf dem warmen Kontext, temperature 0. Alle Läufe mit `--interleave=all`, MTP n-max 1, sonst wie
`g3-i-32-m-ll`. Live war dafür gestoppt (beide MI50 voll), Noah blieb aus.

| Variante | CPUs | Threads | kurz 1 / 2 t/s | Prefill t/s | warm lang t/s | gegen Baseline (kurz 2) |
|---|---|---|---|---|---|---|
| Baseline (live-Config) | 28-55 | 28 | 3,82 / **4,01** | **13,64** | **4,18** | – |
| V1 | 14-55 (14 Kerne mit beiden SMT-Threads) | 42 | 1,59 / 1,93 | 13,59 | 3,16 | **−52 %** |
| V2 | 14-41 (28 verschiedene physische Kerne) | 28 | 3,81 / 3,95 | 13,66 | 4,14 | −1,5 % |

Mehr Threads machen den Decode langsamer: zwei Threads auf einem Kern bremsen die Barrieren der Experten-Matmuls aus.
V2 entspricht physisch der Baseline (wieder 28 verschiedene Kerne) und liegt im Rauschen.
**Keine Variante erreicht die geforderten +3 %, live geht nichts.** `g3-i-32-m-ll` bleibt unverändert, `models.json` ist
byte-gleich zur Rollback-Kopie `models.json.pre-r3-test.*`. Code ist nicht geändert.

## Ausfallfenster (Europe/Berlin)
GLM (qwen) war von 09:34:50 bis 09:51:32 gestoppt, also ~17 min. Blake (lena) lief durchgehend.

## Gesundheit danach
- `mag-model@qwen` active, modeld `ready`, Profil `g3-i-32-m-ll`, `mag-model@lena` active.
- Chat-Anfrage an :8193 „Antworte nur mit: GLM ok.“ → Antwort `GLM ok` (finish `stop`), Decode 4,14 t/s (09:59).
- Hinweis zur Messmethode: `chat_template_kwargs.enable_thinking=false` schaltet beim GLM-Template das Denken nicht ab
  (die Antwort kam als `reasoning_content`). Für die t/s-Werte ist das egal, sie sind in allen Runden gleich gemessen.
