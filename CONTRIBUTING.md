# Contributing

This repository is an archived experiment, but contributions are still useful if
they make the codebase easier to reuse or test.

Good contribution types:

- documentation fixes
- reproducibility improvements
- CI and packaging improvements
- safer configuration defaults
- new telemetry ideas backed by evidence
- simplifications that remove unnecessary complexity

Less useful contribution types:

- unvalidated trading claims
- large rewrites without a concrete bug or measurement
- speculative dependency additions

## Development

Run tests locally:

```sh
python3 -m pytest -q
```

For runtime checks:

```sh
cp .env.example .env
./stack.sh up
```

## Pull requests

Please keep changes small and focused. A good PR explains:

- what changed
- why it changed
- how it was validated
- whether behavior changed intentionally
