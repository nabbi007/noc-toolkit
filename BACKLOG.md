# noc-toolkit: 60 prompts for Model Feedback sessions

Project: Python 3.12 CLI called `noctk`. It reads router output and makes NOC reports.
Rule: one prompt = one session. Small, testable, real. Rate honestly.
Rule: commit before each new session (clean tree needed).

## A. Foundation (1-6)
1. Create the Python package `noctk` with pyproject.toml, src layout, and a `noctk --version` command using argparse.
2. Add pytest, ruff and mypy config. Add a Makefile with `test`, `lint`, `type` targets.
3. Add a GitHub Actions workflow that runs lint, type check and tests on push.
4. Add a logging module with a `--verbose` flag and JSON log option.
5. Add a config loader that reads `~/.noctk.toml` and env vars, with tests.
6. Add a plugin system: each parser registers itself with a decorator. Add tests.

## B. Junos parsers (7-18)
7. Parse `show bgp summary` into dataclasses. Use sample files in tests/data.
8. Parse `show bgp neighbor` (state, last error, flaps).
9. Parse `show interfaces terse`.
10. Parse `show interfaces extensive` error counters.
11. Parse `show isis adjacency`.
12. Parse `show isis database`.
13. Parse `show route summary`.
14. Parse `show chassis routing-engine` CPU and memory.
15. Parse `show chassis alarms` and `show system alarms`.
16. Parse `show interfaces diagnostics optics` (Rx/Tx power, thresholds).
17. Parse `show lldp neighbors`.
18. Parse `show log messages` lines into time, process, message.

## C. Analysis (19-30)
19. Write a BGP triage function: given parsed neighbors, return a ranked list of problems.
20. Write an optics check: flag Rx power near the low alarm threshold.
21. Write a flap detector for interface and BGP logs inside a time window.
22. Write a CPU sample store (SQLite) and a trend check that needs at least 10 samples before it says "rising".
23. Write a port-to-device mapper that reports "strongly suspected" or "proven" with the evidence used.
24. Write an ISIS vs BGP cross-check: IGP down but BGP up, and the reverse.
25. Write a diff tool for two `show bgp summary` snapshots.
26. Write an error-counter delta tool for two interface snapshots.
27. Write an uptime and last-reboot report from parsed output.
28. Write a "first guess" BGP routine: read State and Last Error, then print the next read-only commands.
29. Write a log correlation: line up events from two devices by time.
30. Write a severity scorer with unit tests and a clear table of rules.

## D. Reports and tickets (31-40)
31. Make a ticket text generator: 2-4 plain sentences from a triage result.
32. Make a provider incident email generator with the subject format `Incident Report - <Circuit ID> (<route and capacity>) Link Issue - DD/MM/YYYY`.
33. Make an RCA request email generator. It asks for an RCA only.
34. Make a short "message to senior" generator that lists what was inspected.
35. Make a monthly report PDF in plain black and white (reportlab).
36. Add a "what to improve" section builder for the monthly report.
37. Make a Markdown to PDF exporter with tests.
38. Add Jinja2 templates for all texts. Move strings out of code.
39. Add a downtime calculator from two timestamps and "now". Test time zones.
40. Add a `--format json|text|md` switch to every command.

## E. Data and storage (41-46)
41. Add a SQLite incident store with a migration system.
42. Add an `incidents` command: add, list, close, search.
43. Add CSV and JSON export for incidents.
44. Add a circuit inventory file (YAML) loader with schema checks.
45. Add a NetBox API client (read-only) with retry and a mock server in tests.
46. Add a cache layer for the NetBox client with expiry.

## F. Quality and operations (47-54)
47. Add property-based tests (hypothesis) for the parsers.
48. Raise test coverage above 90% and report gaps.
49. Add a fuzz test: parsers must never crash on random text.
50. Add a benchmark for parsing a 50 MB log file. Fix the slowest part.
51. Add a Dockerfile, small image, non-root user.
52. Add pre-commit hooks (ruff, mypy, secrets scan).
53. Write a security review of the project. Fix what you find.
54. Add shell completion for bash and zsh.

## G. Interface (55-60)
55. Add a small FastAPI service that wraps the parsers (read-only).
56. Add input size limits and validation to the API.
57. Add a simple HTML page that lets me paste router output and see the triage.
58. Add a Textual terminal UI for the incident list.
59. Write the README with install, examples and a command table.
60. Review the whole repo. List the 10 worst problems, then fix the top 3.

## Spare ideas (follow-ups inside a session)
- "Now add tests for the edge cases you skipped."
- "Refactor what you just wrote; keep behaviour the same."
- "Explain each change in a before/after table."
