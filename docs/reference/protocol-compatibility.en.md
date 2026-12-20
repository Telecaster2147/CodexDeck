# Codex protocol compatibility

[Docs index](../README.md) · [简体中文](protocol-compatibility.md) / **English**

Codex rollout, SQLite, and structured-log formats are upstream implementation surfaces. CodexDeck
supports observed families through production readers and conservative fallback behavior rather than
claiming that every future Codex release has a stable internal schema.

## Validated rolling window

| Window | Codex CLI minor | Version used to build synthetic fixtures |
| --- | --- | --- |
| Current | `0.179.x` | `0.179.0` |
| Previous | `0.177.x` | `0.177.4` |

"Current" refers to the repository's validation window. Synthetic fixtures follow the upstream
protocol and SQLite migrations for each version. They cover command completion and turn termination
in paginated rollouts, and SQLite structured logs. Replay exercises the production incremental reader,
normalizer, state machine, and terminal association store. SQLite tests exercise the production reader
against the thread index and the `feedback_log_body` column. The `0.144.x` and `0.145.x` fixtures
remain in the historical replay suite.

`codexdeck doctor` reports observed CLI versions, known/unknown family counts, schema capabilities, and
the repository's validated fixture minors.

## Family registry

Known record families have one production owner and at least one anonymous fixture. Diagnostic-only
handlers may count or summarize an unknown shape but do not claim lifecycle or ownership. Counters have
bounded cardinality and an explicit `other` bucket.

## Adding a new upstream shape

1. Record the producing Codex CLI version.
2. Reduce the sample to the smallest structural record.
3. Remove text, paths, endpoints, IDs, credentials, and local project names.
4. Add it to the compatibility manifest before changing the normalizer.
5. Adjudicate lifecycle, attention, terminal, and uncertainty effects.
6. Replay it through production incremental/chunked reading, including partial-line behavior.
7. Add downstream snapshot and machine-output expectations.
8. Update the family owner and rolling-window documentation.

Do not add ad-hoc string matching in engine or presentation layers.

## Compatibility policy

Machine-output surfaces version their schemas independently:

- core JSON/NDJSON (`codexdeck monitor --format json|ndjson`): `schema_version: 1`;
- diagnostics (`codexdeck doctor --format json`): `doctor_schema_version: 2`;
- single-session export (`codexdeck export --session ...`): `export_schema_version: 3`.

Additive nullable fields with explicit privacy and bounds may retain the current schema version.
Deleting, renaming, changing a field's type or nullability, or changing field meaning requires the
relevant schema version to advance.

Starting with CodexDeck `1.0.0`, machine-output contracts remain backwards-compatible across `1.x`
releases without unannounced breaking changes; any breaking schema change bumps the corresponding
schema version and is called out in release notes. Replay manifests are repository test assets rather
than public APIs.

## Reporting a compatibility problem

Include the CodexDeck version, Codex CLI version, affected command/output surface, and a manually
reviewed/redacted `codexdeck doctor --format json` excerpt. Do not attach raw rollout files, transcript
bodies, tokens, endpoints, or unreviewed home paths.
