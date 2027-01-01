# Examples

The CLI uses a deterministic in-memory demo when `--data` is omitted. To use your own data, create a JSON file containing either a list of `MarketSnapshot` objects or an object with a `snapshots` list.

Each snapshot requires `symbol`, `as_of`, `regime`, and optionally `quotes` and `earnings_events`. Nested quote/regime timestamps must not be later than the snapshot's point-in-time context. All datetimes must include a timezone. Monetary values should be JSON strings so they are parsed as `Decimal` without binary-float rounding.

`my_snapshots.json` is a bundled synthetic example (not market data) with eight `ABC` snapshots from 2026-01-15 to 2026-07-30. It is deliberately wide enough to exercise the chronological out-of-sample split documented in the root `README.md`. Replace it with your own file in the same format; do not commit real market data or credentials.

Use a separate state file for experiments, e.g. `python -m app paper --data examples/my_snapshots.json --state var/uebung.json --fresh`. Step-by-step guide (German): `docs/ANLEITUNG.md`.

No real market data or credentials are included in this repository. Do not put API keys in snapshot files.
