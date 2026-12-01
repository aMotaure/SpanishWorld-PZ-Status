# SpanishWorld PZ Status

Estado en vivo y **firmado** del servidor Spanish World (Project Zomboid B42), para el
[SpanishWorld PZ Launcher](https://github.com/aMotaure/SpanishWorld-PZ-Launcher) y la web.

## Dónde leerlo

```
https://raw.githubusercontent.com/aMotaure/SpanishWorld-PZ-Status/live/pz-status.json
```

Se regenera cada minuto en el servidor y solo se publica cuando cambia algo (estado,
mantenimiento, avisos, reinicio, mods; jugadores como mucho cada 5 min; latido cada 6 h).
La caché del CDN de GitHub puede añadir unos minutos.

## Formato `sw-status/1`

```json
{"format":"sw-status/1","key_id":"st1","payload":"<JSON en texto>","sig":"<Ed25519 base64>"}
```

La firma es Ed25519 sobre `b"SpanishWorld/status/v1\n" + payload_utf8`. La clave pública
válida la distribuye el launcher en su configuración firmada. **No uses datos sin comprobar la firma
si vas a tomar decisiones con ellos.**

`payload`:

| campo | qué es |
|---|---|
| `seq` | entero creciente (rechaza valores menores que el último visto) |
| `issued_at` | UTC ISO 8601 |
| `server.state` | `up`, `starting`, `restarting`, `down`, `maintenance` |
| `server.since` | arranque del proceso (UTC) |
| `server.players` / `max_players` | jugadores conectados |
| `server.game_version`, `mod_count`, `open` | datos del servidor |
| `restart.next_at` | próximo reinicio (UTC); `kind` = `scheduled` o `manual` |
| `restart.schedule` | `{"tz":"Europe/Madrid","hours":[0,6,12,18]}` |
| `maintenance` | `{"active":bool,"until":UTC\|null,"message":texto\|null}` |
| `mods.loaded_at` | cuándo cargó el servidor sus mods |
| `mods.items` | `{"<id Workshop>":[versión cargada, versión en el Workshop]}` (unix) |
| `mods.pending` | ids con versión nueva en el Workshop que el servidor aún no ha cargado |
| `notices` | hasta 5 avisos `{id, level: info\|warn\|critical, title, body, until, link}` |

No contiene IP internas, nombres de jugadores ni datos de cuentas.

## Código

La rama `main` contiene el recolector (`collect.py`) que corre en el servidor
(Python 3, solo biblioteca estándar más `cryptography` si está). La rama `live` solo contiene
`pz-status.json`, con un único commit que se sobrescribe.

Operación en el servidor: `python3 ~/swapi/app/swapi.py --help`.
