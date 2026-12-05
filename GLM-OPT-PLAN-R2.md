# GLM-Optimierung Runde 2: Plan (04.12.2026, nur Plan, live nichts geändert)

## Stand live (qwen :8193, `g3-i-32-m-ll`)
- 2× MI50, `--split-mode layer --fit on --fit-target 1024`. **ROCm0** (05:00, NUMA 0) hat Layer 0–17 komplett mit
  Experten (30,2 GB). **ROCm1** (83:00, NUMA 1) hat Layer 18–79 dicht, davon ~7 mit Experten (27,9 GB).
  → **Alle ~55 Host-Experten-Layer (~100 GB) gehören zu Layern von ROCm1, also zu NUMA 1.**
- 28 Threads auf CPUs 28-55 und `numactl --interleave=all`. Damit liegen die Threads auf beiden Knoten, und die Hälfte
  (14 Threads, CPUs 28-41) teilt sich die physischen Kerne 0-13 mit **Blake**. Die Hälfte der Experten-Seiten liegt auf
  Knoten 0, der voll ist (126 GB, ~0,7 GB frei).
- Knoten 1: 252 GB, ~115 GB frei, CPUs 14-27 + 42-55. Noah (Kerne 14-27) läuft nicht, die Kerne sind frei.
- Decode live 3,79 t/s. Kurztest ohne Blake-Last 4,0–4,1. Prefill ~13,5 t/s.
- Bericht 2.12.: Der Decode ist rechengebunden in den CPU-Experten-Kernels. Physische Kerne waren +9–13 % schneller als
  SMT-Geschwister, die Bandbreite ist nicht der Engpass.

## Die drei großen Hebel

### H1: Alles NUMA-lokal auf Knoten 1, kein Kern mehr mit Blake geteilt (größter Hebel)
- Änderung: Profil-Prefix `numactl --cpunodebind=1 --membind=1` (bzw. `--physcpubind=14-27,42-55 --membind=1`),
  `--load-mode none` (die Experten werden in Anon-Buffer auf Knoten 1 geladen, nicht in den interleaved Page-Cache),
  `--numa numactl`.
- Threads: **14 auf den physischen Kernen 14-27** (Variante A) gegen **28 auf 14-27 + 42-55** (Variante B). Kurz testen,
  der schnellere bleibt.
- Warum: Die Host-Experten gehören zu ROCm1 (Knoten 1). Damit gibt es keine Cross-Socket-Kohärenz mehr (im Bericht
  1–2 GB/Token Write-Traffic), keine SMT-Konkurrenz mit Blake und keinen Druck auf den vollen Knoten 0.
- Erwartung: **+15–30 % live** (≈ 4,4–4,9 t/s). Ein Teil davon kommt daher, dass Blakes Last nicht mehr bremst.
- Risiken: ~100 GB Anon auf Knoten 1 bei 115 GB frei ist knapp. Der Page-Cache der GGUF wird dabei verdrängt
  (ist reclaimable), aber **Prüfung vorher**: RAM-Floor im Launcher auf Knoten-1-Free umstellen, sonst Abbruch statt OOM.
  Das Laden aus der Datei dauert länger (einmalig). Kommt Noah zurück, kollidieren die Kerne 14-27. Lösung: das Profil
  nur anbieten bzw. nutzen, solange Noah aus ist, sonst zurück auf 28-55 (ein Profil mit `cpus` im Profil statt im Bot).
- Alternative ohne `--load-mode none`: mmap mit `--membind=1`. Dabei bleiben schon gecachte Seiten auf Knoten 0, bis sie
  verdrängt werden. Ein `drop_caches` auf dem Produktivhost machen wir nicht ohne Rücksprache.

### H2: Mehr Experten auf die MI50s, MTP-Layer zuerst
- **MTP-Layer 78 auf die GPU** (`-ot "blk\.78\.ffn_.*_exps=ROCm1"`): Der Draft läuft jeden Token durch diesen Layer.
  Seine Experten (2,4 GB) liegen vermutlich auf dem Host. Erwartung **+2–4 %**.
- **VRAM freimachen für Experten-Layer** (jeder Layer ≈ 1,8 GB spart ~1/55 der CPU-Arbeit, also ~2 %):
  KV f16 → `q8_0` (−1,4 GB) und `--fit-target 1024 → 512` (−1 GB). Zusammen mit H2 ≈ +1–2 Layer, also **+3–5 %**.
- Gleichmäßiger verteilen: ROCm0 hat 1,25 GB frei, ROCm1 1,6 GB. Beim Layer-Split ist nichts zu holen, `--fit`
  füllt beide schon. **Tensor-/Row-Split** lohnt nicht: Es gibt keinen P2P-Link über die Sockel, und der Engpass ist die
  CPU, nicht die GPU-Rechenzeit.
- Risiken: q8-KV bei GLM-DSA/MLA (Qualität, FA-Kernel auf gfx906). Ob `-ot` mit `--fit` zusammenspielt, muss sich zeigen.
  512 MiB Reserve kann bei langen Prompts zu OOM führen.

### H3: Threads und Batch
- Decode: Das ergibt sich aus H1 (A/B). Zum Vergleich der Bericht: Über ~21 Threads wächst der OpenMP-Spin, physische Kerne
  sind besser als SMT.
- Prefill: `--ubatch-size/--batch-size 512 → 1024`, CPU-Pfad bleibt. Erwartung **+5–10 %**. Op-Offload großer Batches
  (Upload aller Host-Experten pro ubatch) erst nach dem ChatGPT-Feedback.

**Zusammen realistisch: ~4,6–5,2 t/s live.** Obergrenze durch den seriellen GPU-Teil (~100 ms/Token): ≤ ~9–10 t/s.

## Reihenfolge, wenn freigegeben
1. H1 Variante A und B auf Port 8196 (GLM dafür kurz gestoppt, je 2× 96 Token), den besseren live nehmen.
2. H2 auf dem Nebenport, dann live.
3. H3 Prefill.
Vor jedem Schritt eine Kopie von `models.json`. Profil und Tests im Code anpassen, pushen, bis die CI grün ist.

## Fragen an ChatGPT
1. `--load-mode none` mit `numactl --membind=1`: Landen die CPU-Expertenbuffer verlässlich auf Knoten 1, und bleibt der
   Page-Cache beim Laden reclaimable (kein doppelter Bedarf von ~200 GB)? Oder ist mmap plus `--numa numactl` besser?
2. 14 physische Kerne gegen 28 SMT-Threads auf einem Sockel für IQ1_S-/IQ2_XXS-MoE auf AVX2 (Broadwell): Was ist erfahrungsgemäß besser?
3. Respektiert `--fit` eigene `-ot`-Overrides (MTP-Layer 78 auf ROCm1) und plant den Rest darum herum?
4. KV `q8_0` bei GLM-DSA (MLA + Indexer) mit Flash Attention auf gfx906: unterstützt und ohne Qualitätsverlust?
5. Gibt es eine bessere Layer-Zuordnung, z. B. die Host-Experten-Layer zwischen ROCm0 und ROCm1 aufteilen, sodass jede
   Karte ihre Host-Experten von ihrem eigenen Knoten bedient, mit Threads pro Knoten? Kann llama.cpp Threads pro Layer an
   einen Knoten binden, oder ist ein Knoten für alle Host-Experten besser?
