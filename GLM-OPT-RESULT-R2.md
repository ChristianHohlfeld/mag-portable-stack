# GLM-Optimierung Runde 2: Ergebnis (04.12.2026)

Grundlage: `GLM-OPT-PLAN-R2.md` und das Review `CHATGPT-REVIEW-R2.md` (Teilfreigabe). Umgesetzt in der Reihenfolge P0 → P4.
Alle Varianten liefen auf Port 8196. Die Live-Instanz war dafür gestoppt: Beide MI50 waren voll, eine Probe daneben ging nicht.
Gemessen wurde knapp. Kurz: zweimal dieselbe kurze Frage, je 96 Token. Lang: ein Prompt von ~2400 Token für die
Prefill-Messung, danach 96 Token Decode auf dem warmen Kontext. Durchgehend `temperature 0`, kein Thinking.

## Ergebnis
**Keine Variante war schneller als die laufende Konfiguration.** Live bleibt `g3-i-32-m-ll` unverändert:
2× MI50, `--fit on --fit-target 1024`, 28 Threads auf CPUs 28-55, `--interleave=all`, mmap, MTP mit `n-max 1`,
ubatch 512. Code und `models.json` sind nicht geändert, es gibt nur eine Rollback-Kopie
(`models.json.pre-r2-p1.*`).

| Live | vorher | nachher |
|---|---|---|
| Decode | 3,79 t/s (live, 03.12.); im Nebenport-Lauf 4,03 (kurz) / 4,11–4,23 (warm, lang) | unverändert (gleiche Konfiguration) |
| Prefill | ~13,5 t/s | unverändert, 13,6 |

## Was die einzelnen Maßnahmen brachten (Decode = 2. kurzer Lauf)
| Schritt | Variante | Decode t/s | Prefill t/s | Urteil |
|---|---|---|---|---|
| Basis | 28-55, interleave, t28/tb28, MTP 1 | **4,03** (warm lang 4,11 / 4,23) | **13,6** | bleibt |
| P1 A | `--physcpubind=14-27 --membind=1 --numa numactl`, t14 | 3,01 | – | −25 % |
| P1 B | 14-27,42-55, membind 1, t28 | 3,05 | – | −24 % |
| P1 C | 14-27,42-55, membind 1, t14/tb28, `--cpu-range 14-27` | 3,01 | – | −25 % |
| P2 | `--spec-type none` | 3,82 | – | −5 % |
| P2 | MTP `n-max 2` | 3,16 | – | −22 % |
| P2 | MTP `n-max 3` | 2,64 | – | −34 % |
| P3 | `--moe-cache-mib 1024` (`--moe-cache-cpu-share` kennt dieser Build nicht) | 2,15 | – | −47 % |
| P4 | `-b 1024 -ub 512` | 4,07 (warm lang) | 13,7 | ±0 |
| P4 | `-b 512 -ub 256` | 3,82 (warm lang) | 11,1 | schlechter |
| P4 | `-b 1024 -ub 1024` | 3,93 (warm lang) | **16,0** | Prefill +17 %, Decode −3 %, nicht übernommen |
| P4 | `-b/-ub 2048 --op-offload` | – | – | Start schlägt fehl: der MTP-Kontext bekommt seinen Compute-Puffer nicht (OOM auf ROCm0), `--fit` rechnet ihn nicht ein |
| Extra | `--poll 0` | 3,85 | – | −4 % |

## Warum NUMA 1 verliert
Der Decode ist rechengebunden (Bericht vom 2.12.). Die CPUs 28-55 sind die SMT-Geschwister von **28 verschiedenen
physischen Kernen**. Ruhen Blake und Noah, rechnet GLM also auf 28 Kernen. Mit der Bindung an Knoten 1 bleiben nur
14 physische Kerne, und mit SMT bringen auch 28 Threads darauf nichts. Lokaler Speicher wiegt den halbierten
Rechendurchsatz nicht auf. `--load-mode none` (lokale Anon-Kopie) habe ich deshalb nicht mehr getestet: Es setzt die
verlorene Bindung voraus, und es kosten ~100 GB von Knoten 1 bei 115 GB frei.

Was bleibt: Wenn Blake gleichzeitig rechnet, teilen sich 14 der 28 GLM-Threads den Kern mit ihm, und GLM wird langsamer.
Das ist die Lücke zwischen live 3,79 und den 4,0–4,2 auf dem Nebenport. Mit Flags lässt sie sich nicht schließen, ohne
dass GLM Kerne verliert.

## Nicht gemacht (laut Review nicht freigegeben oder nicht sinnvoll)
`--fit-target 512` pauschal, `-ot` mit `--fit on` (also auch das Verschieben der MTP-Layer, das `--fit off` mit
festgeschriebener Verteilung bräuchte), Q8-KV, `drop_caches`, Unified Memory, Tensor-Split.

## Ausfallzeit
GLM (qwen) war von **08:09:45 bis 08:50:03 gestoppt (~40 min)**: eine einzige Testsitzung mit 12 Varianten auf 8196,
danach dieselbe Konfiguration wieder gestartet. Blake (lena) lief die ganze Zeit. Nach dem Neustart liest der Room
seinen Prompt-Log einmal neu ein (ein paar Minuten).

## Nächste echte Hebel (nicht in dieser Runde)
- Prefill +17 % mit `ub 1024` gegen −3 % Decode: Das entscheidet Chris (lange Dokumente oder schnelle Antworten).
- Mehr Rechenleistung für die Host-Experten gibt es nur strukturell: GLM bekommt auch die Kerne 14-27, solange Noah aus
  ist (zusammen 28-55 + 14-27, also 42 Threads auf 28 Kernen, ungetestet), oder die dritte MI50.
