# Backlog

What `noctk` does now, and what comes next. Each item should be small enough
to build, test and review on its own.

Status: **done**, **next** (planned soon) or blank (later).

## 1. Foundation

| Item | Status |
|---|---|
| Package, `src/` layout, `noctk --version` | done |
| pytest, ruff, mypy `--strict`, Makefile | done |
| CI on push and pull request | done |
| Logging: `--verbose`, `--log-json` | done |
| Settings from `~/.noctk.toml` and `NOCTK_*` variables | done |
| Parser registry: each parser registers itself | done |

## 2. Junos parsers

| Command | Status |
|---|---|
| `show bgp summary` | done |
| `show bgp neighbor` | done |
| `show interfaces terse` | done |
| `show interfaces extensive` (error counters) | done |
| `show isis adjacency` | done |
| `show chassis routing-engine` | done |
| `show chassis alarms`, `show system alarms` | done |
| `show interfaces diagnostics optics` | done |
| `show isis database` | next |
| `show route summary` | next |
| `show lldp neighbors` | |
| `show log messages` (time, process, message) | |

## 3. Analysis

| Item | Status |
|---|---|
| BGP triage: rank problem peers, worst first | done |
| Optics check: Rx power near or past the low threshold | done |
| Triage for interfaces, optics, alarms and routing engine | next |
| One `triage all` that reads several saved outputs and ranks everything | next |
| "First guess" for a BGP alarm: read State and Last Error, then list the next read-only commands | next |
| ISIS vs BGP cross-check: IGP down but BGP up, and the reverse | |
| Diff of two `show bgp summary` snapshots | |
| Error-counter delta between two interface snapshots | |
| Flap detector over a time window in logs | |
| Log correlation: line up events from two devices by time | |
| Port-to-device mapping that says "suspected" or "proven", with the evidence | |
| Severity rules in one table, with tests | |

## 4. Reports and tickets

| Item | Status |
|---|---|
| Ticket text: 2 to 4 plain sentences from a triage result | done (BGP) |
| Provider incident email, subject `Incident Report - <Circuit ID> (<route and capacity>) Link Issue - DD/MM/YYYY` | done |
| Optics message for a provider or colleague | done |
| Downtime from two times, or to now, with time zones | done |
| Ticket text for interfaces, optics and alarms | next |
| RCA request email that asks for the RCA only | |
| Short "message to senior" that lists what was checked | |
| `--format md` for every command | |
| Monthly report | |

## 5. Data

| Item | Status |
|---|---|
| SQLite incident store: add, list, close, search | |
| CSV and JSON export of incidents | |
| Circuit inventory file (YAML) with checks | |
| Read-only NetBox client, tested against a fake server | |

## 6. Quality

| Item | Status |
|---|---|
| Fuzz test: no parser crashes on random text | next |
| Property-based tests for the parsers | |
| Coverage report, gaps closed | |
| Benchmark: a 50 MB log file | |
| Shell completion for bash and zsh | |

## 7. Interface

| Item | Status |
|---|---|
| Read-only HTTP API around the parsers, with input size limits | |
| Small web page: paste output, see the triage | |
| Terminal UI for the incident list | |

## Rules for new work

- Read-only. `noctk` never logs in to a device and never changes anything.
- No real network data in the repo. Test files use documentation IP ranges,
  private AS numbers and `-lab` router names.
- Every parser refuses output it does not understand, with exit code 1.
- New behaviour comes with tests, including bad and odd input.
