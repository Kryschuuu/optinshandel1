# Examples

The CLI uses a deterministic in-memory demo when `--data` is omitted. To use your own data, create a JSON file containing either a list of `MarketSnapshot` objects or an object with a `snapshots` list.

Each snapshot requires `symbol`, `as_of`, `regime`, and optionally `quotes` and `earnings_events`. Nested quote/regime timestamps must not be later than the snapshot's point-in-time context. All datetimes must include a timezone. Monetary values should be JSON strings so they are parsed as `Decimal` without binary-float rounding.

No real market data or credentials are included in this repository. Do not put API keys in snapshot files.
