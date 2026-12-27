# Cup sync

`cups/v1/active_cups.json` lists the GO Battle League cups that are running or start within 7 days, with
their rules and the top 20 of their PvPoke rankings. The Poke IV app reads it from
`https://frank-apps.github.io/goiv-website/cups/v1/active_cups.json`.

| File | What it is |
| --- | --- |
| `schedule.json` | Kept by hand: which cups, their Chinese and English names, start and end in UTC. PvPoke has no dates. A cup may carry its own `include`/`exclude` filters; they win over PvPoke's |
| `sync_cups.py` | Fetches PvPoke at its newest commit, builds the file, validates it, writes it only when the cups changed |
| `active_cups.schema.json` | The shape the output must have |
| `engine-manifest.json` | Species and move pools of the battle data bundled in the app. Regenerate with `--build-manifest` after the app's `battle-gamemaster.json` changes |
| `.github/workflows/sync-cups.yml` | Runs the script at 09:00 and 21:30 UTC and on demand, commits the file when it changed |

Every season: add the new cups to `schedule.json` with the names the game uses. A cup that is missing
from the schedule is simply not offered in the app.

Data: PvPoke (https://github.com/pvpoke/pvpoke), MIT License.
