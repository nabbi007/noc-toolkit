# noc-toolkit (`noctk`)

`noctk` reads saved Junos router output and turns it into answers a NOC
engineer needs. It tells you which BGP peer is down, which port has errors and
which optic is weak. It can also write the ticket text or the provider email
for you.

It only reads text you give it. It never logs in to a router and never changes
anything.

```
saved "show ..." output  ->  parser  ->  triage / ticket / report / email
```

- Python 3.12 or newer
- No outside packages at run time. It uses only the standard library.
- Works offline

## Install

```bash
git clone https://github.com/nabbi007/noc-toolkit.git
cd noc-toolkit
python3 -m pip install -e .          # the noctk command
python3 -m pip install -e ".[dev]"   # plus pytest, ruff and mypy
```

To run it without installing:

```bash
PYTHONPATH=src python3 -m noctk --help
```

## Quick start

Save the output of a router command to a file, then point `noctk` at it.

```console
$ noctk triage bgp tests/data/bgp_summary_flapping.txt
show bgp summary: 2 problem peers of 4, worst first
  #  PEER           AS     PROBLEM   REASON
  1  198.51.100.61  65040  down      Active for 38, 12 flaps
  2  192.0.2.45     64531  flapping  37 flaps, up 1:12
```

```console
$ noctk ticket bgp tests/data/bgp_neighbor_stuck.txt
BGP peer 192.0.2.21 (AS 64521, TRANSIT-B backup link) is in state Active. It has
flapped 3 times and the last error was Hold Timer Expired Error.
```

```console
$ noctk parse interfaces-terse --down tests/data/interfaces_terse_mx.txt
Admin up with link down: 5 physical, 2 logical

INTERFACE   ADMIN  LINK  FAMILY        ADDRESS
ge-0/0/3    up     down
ge-0/0/3.0  up     down  inet          192.0.2.13/30
...
```

Use `-` as the file name to read from standard input:

```bash
ssh router 'show bgp summary' | noctk triage bgp -
```

## Commands

| Command | What it does |
|---|---|
| `noctk parsers` | List the parsers and the router command each one reads |
| `noctk parse PARSER FILE` | Parse output and print it as a table or JSON |
| `noctk triage bgp FILE` | Rank BGP problems, worst first |
| `noctk ticket bgp FILE` | Write 2 to 4 plain sentences for a ticket |
| `noctk report optics FILE` | Write a short optics message for a provider or colleague |
| `noctk email provider FILE --circuit ID --route ROUTE --date DD/MM/YYYY` | Write an incident email, subject line first |
| `noctk downtime --start 'DD/MM/YYYY HH:MM' [--end ...] [--tz ZONE]` | Print how long an outage lasted |

`parse` and `triage` take `--format text` or `--format json`.

## Parsers

| Name | Router command | Extra flag |
|---|---|---|
| `bgp-summary` | `show bgp summary` | |
| `bgp-neighbor` | `show bgp neighbor` | |
| `interfaces-terse` | `show interfaces terse` | `--down`: only admin up with link down |
| `interfaces-errors` | `show interfaces extensive` | `--nonzero`: hide ports with no errors |
| `isis-adjacency` | `show isis adjacency` | |
| `optics` | `show interfaces diagnostics optics` | |
| `routing-engine` | `show chassis routing-engine` | |
| `alarms` | `show chassis alarms` / `show system alarms` | |

If a file is not the output the parser expects, `noctk` says so and exits
with code 1. It does not guess.

```console
$ noctk parse bgp-summary tests/data/random_text.txt
noctk: error: tests/data/random_text.txt: not 'show bgp summary' output: no 'Groups: ... Peers: ... Down peers: ...' line found
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done |
| 1 | The file is not the output the parser expects |
| 2 | Bad use: unknown parser, wrong flag, file can't be read |

## Settings

Settings come from, lowest to highest: built-in defaults, `~/.noctk.toml`,
`NOCTK_*` environment variables, then command-line flags.

```toml
# ~/.noctk.toml
log_level = "INFO"        # DEBUG, INFO, WARNING, ERROR, CRITICAL
output_format = "json"    # text or json
```

| Variable | Setting |
|---|---|
| `NOCTK_LOG_LEVEL` | `log_level` |
| `NOCTK_OUTPUT_FORMAT` | `output_format` |

Use `--config PATH` to read another file, `-v` for debug logs and
`--log-json` for one JSON log line per event on stderr.

## Adding a parser

Each parser is a module in `src/noctk/parsers/`. It registers itself with
the registry decorator, so the CLI finds it with no other change. Add a few
real-looking sample files to `tests/data/` and tests for each one, including
output that is not what the parser expects.

## Development

```bash
make test    # pytest
make lint    # ruff check and ruff format --check
make type    # mypy --strict
make check   # all three
```

CI runs the same checks on every push and pull request.

## Test data

Every file in `tests/data/` is made up. IP addresses come from the
documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `2001:db8::/32`),
AS numbers from the private range, and router names end in `-lab`. No real
network's output is in this repository.

## Roadmap

See [BACKLOG.md](BACKLOG.md).

## Licence

No licence yet. Add one before others use or contribute to it.
