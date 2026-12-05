# apcupsd-json

A small JSON API for an APC UPS managed by [apcupsd](http://www.apcupsd.org/), plus a client that
watches that API and runs actions when the power situation changes.

- **`apcupsd-json serve`** runs on the machine the UPS is plugged into. It reads apcupsd's
  Network Information Server and serves the status as JSON over HTTP.
- **`apcupsd-json watch`** runs anywhere that can reach the API. It polls the status and fires
  rules: send a notification when the power goes out, shut this machine down when runtime gets
  low, run any command you like.

It needs only the Python standard library (3.11 or newer).

## Install

```sh
pipx install git+https://github.com/BeekrBonkr/apcupsd-json
# or, without installing:
python3 -m apcupsd_json --help
```

The systemd units in `systemd/` expect the command at `/usr/local/bin/apcupsd-json`. Adjust
`ExecStart` if yours is elsewhere (`which apcupsd-json`).

## Server

apcupsd must be running with its NIS enabled (`NETSERVER on`, the default, on port 3551).

```sh
apcupsd-json serve                      # 127.0.0.1:8080
apcupsd-json serve --host 0.0.0.0       # reachable from the network
```

| Endpoint  | Returns |
|-----------|---------|
| `/status` | curated summary, below |
| `/raw`    | every field apcupsd reports, as strings |
| `/health` | `{"ok": true}`, or HTTP 503 if apcupsd can't be reached |

Example `/status`:

```json
{
  "timestamp": "2026-01-01 12:00:00 +0000",
  "name": "example-ups",
  "model": "Back-UPS NS 1500M2",
  "serial": "0000000TEST0",
  "status": ["ONLINE"],
  "online": true,
  "on_battery": false,
  "low_battery": false,
  "comm_lost": false,
  "battery_percent": 100.0,
  "runtime_minutes": 12.8,
  "load_percent": 34.0,
  "load_watts": 306.0,
  "nominal_power_watts": 900.0,
  "line_voltage": 121.0,
  "battery_voltage": 27.4,
  "time_on_battery_seconds": 0,
  "cumulative_on_battery_seconds": 0,
  "transfer_count": 0,
  "last_transfer_reason": "Low line voltage",
  "last_transfer_off_battery": "N/A",
  "battery_date": "2023-06-03",
  "self_test": "NO",
  "shutdown_thresholds": {
    "battery_percent": 5.0,
    "runtime_minutes": 3.0,
    "max_seconds_on_battery": 0
  }
}
```

Fields the UPS doesn't report are `null`.

### Server options

Every option can also be set by environment variable, which is handy for an `EnvironmentFile=`
in systemd.

| Option | Variable | Default |
|--------|----------|---------|
| `--host` | `UPS_API_HOST` | `127.0.0.1` |
| `--port` | `UPS_API_PORT` | `8080` |
| `--nis-host` | `APCUPSD_NIS_HOST` | `127.0.0.1` |
| `--nis-port` | `APCUPSD_NIS_PORT` | `3551` |
| `--timeout` | `APCUPSD_NIS_TIMEOUT` | `5` seconds |
| `--cors-origin` | `UPS_API_CORS_ORIGIN` | not sent; use `*` for browser dashboards |
| `--hide-serial` | `UPS_API_HIDE_SERIAL=1` | serial included |
| `--quiet` | `UPS_API_QUIET=1` | requests logged |

The API is read-only and has no authentication. It listens on localhost by default. If you open
it to the network, keep it on a trusted LAN or VPN rather than the internet.

## Client (watch)

`watch` reads a TOML file of rules. Start from [`examples/watch.toml`](examples/watch.toml):

```toml
server = "http://ups-host:8080"
interval = 10

[[rule]]
name = "power out"
when = "on_battery"
message = "UPS on battery: {battery_percent}%, {runtime_minutes} min left"
webhook = "https://ntfy.sh/your-topic"
webhook_format = "text"

[[rule]]
name = "shut down this machine"
when = "on_battery"
runtime_below = 5
on_start = true
shutdown = true
```

```sh
apcupsd-json watch -c watch.toml --check     # validate and list the rules
apcupsd-json watch -c watch.toml --dry-run   # log what would happen, do nothing
apcupsd-json watch -c watch.toml
```

### How rules fire

A rule fires **once** when its condition becomes true, and again only after the condition has
cleared. With `for = N` the condition must hold for N seconds first, so a short flicker onto
battery doesn't trigger anything.

When `watch` starts, rules that are already true are skipped until they clear, so "power back"
doesn't fire on every restart. Set `on_start = true` on rules that should fire anyway, such as a
low-battery shutdown.

While the API can't be reached (or reports apcupsd as down), only `unreachable`/`reachable` rules
are evaluated. The others keep their state until data comes back. If the server is on the same
UPS as the client, losing it may mean the power is out, so consider an `unreachable` rule with a
`for` delay.

### Rule keys

| Key | Meaning |
|-----|---------|
| `name` | label used in logs and `{rule}` |
| `when` | `on_battery`, `online`, `low_battery`, `comm_lost`, `unreachable` or `reachable` |
| `battery_below` | also require `battery_percent` below this |
| `runtime_below` | also require `runtime_minutes` below this |
| `for` | seconds the condition must hold before firing (default 0) |
| `on_start` | fire if already true when `watch` starts (default false) |
| `message` | text for `{message}`; may use any status field, e.g. `{battery_percent}` |
| `run` | command to run, as a list or a string split like a shell would |
| `webhook` | URL to POST to |
| `webhook_format` | `json` (rule, message and full status) or `text` (just the message) |
| `webhook_headers` | extra headers, e.g. `{ Title = "Power out" }` for ntfy |
| `shutdown` | `true` runs `shutdown_command` |

A rule needs at least one of `run`, `webhook` or `shutdown`. Unknown keys are an error, so a typo
can't silently disable a shutdown rule.

Commands get `{placeholders}` filled in their arguments and these environment variables:
`UPS_RULE`, `UPS_WHEN`, `UPS_MESSAGE`, `UPS_STATUS_JSON`, and every status field in upper case
(`UPS_BATTERY_PERCENT`, `UPS_RUNTIME_MINUTES`, ...).

### Top-level keys

| Key | Default |
|-----|---------|
| `server` | required, e.g. `http://ups-host:8080` |
| `interval` | `10` seconds between polls |
| `timeout` | `5` seconds per request |
| `action_timeout` | `60` seconds per command or webhook |
| `shutdown_command` | `["systemctl", "poweroff"]` |

## Running as services

```sh
sudo cp systemd/apcupsd-json-serve.service /etc/systemd/system/
sudo systemctl enable --now apcupsd-json-serve

sudo mkdir -p /etc/apcupsd-json
sudo cp examples/watch.toml /etc/apcupsd-json/watch.toml   # then edit it
sudo cp systemd/apcupsd-json-watch.service /etc/systemd/system/
sudo systemctl enable --now apcupsd-json-watch
```

The watch unit runs as root so shutdown rules work. Logs go to the journal:
`journalctl -u apcupsd-json-watch -f`.

## UPS self-test helper

`scripts/selftest.sh` runs a UPS self-test through `apctest` and reports the result. apctest
only waits about 10 seconds, which is too short for many Back-UPS models, so the script waits
longer (45 s by default, or the first argument) before reading the stored result. It stops
apcupsd during the test and starts it again afterwards.

```sh
sudo scripts/selftest.sh 60
```

## Tests

```sh
python3 -m unittest discover -s tests
```

The tests use a fake apcupsd and a fake clock, so no UPS is needed.

## License

MIT
