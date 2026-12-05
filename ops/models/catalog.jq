# The installed manifest with the repository's catalog of selectable models
# (jq -f catalog.jq --slurpfile repo <rendered models.json> --arg pick
# "<bot>:<id>" installed.json). The catalog is only a list: mag-modeld reads
# .bots alone, so carrying it over changes no running model. With pick, one
# bot's model takes the catalog entry; the slot (port, CPUs, NUMA node, GPU,
# room name) stays the bot's. Without pick nothing else changes.
def slot_keys: ["room_name", "gpu", "cpus", "threads", "port", "numa"];
$repo[0].catalog as $catalog |
(if $catalog == null then del(.catalog) else .catalog = $catalog end) |
if ($pick // "") == "" then .
else
  ($pick | split(":")) as $p |
  if ($p | length) != 2 then error("pick is <bot>:<catalog id>")
  elif (.bots | has($p[0]) | not) then error("unknown bot: " + $p[0])
  elif ($catalog | type) != "object" or ($catalog | has($p[1]) | not) then error("unknown catalog model: " + $p[1])
  elif ($catalog[$p[1]].slots | index($p[0])) == null then error($p[1] + " is not for " + $p[0])
  else
    .bots[$p[0]] |= (with_entries(select(.key as $k | slot_keys | index($k))) +
                     ($catalog[$p[1]].spec | with_entries(select(.key as $k | slot_keys | index($k) | not))))
  end
end
