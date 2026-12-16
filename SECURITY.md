# Security and Privacy Policy

## Design Boundaries

- **Monitor package (`codexdeck`)**: Operates read-only against local Codex state, rollout files, structured logs, and process metadata. It does not attach to PTYs, inject terminal input, send signals, proxy network traffic, or collect telemetry.
- **Management package (`codexdeck-management`)**: Optional commands and F2–F4 dashboard actions explicitly modify local Home configuration, rotation state, session indexes/files, or background processes when invoked by the user.
- **Private filesystem permissions**: Newly created private config and state directories use mode `0700`, and private configuration files use mode `0600`.

## Diagnostic Exports and Redaction

- `codexdeck monitor --format json|ndjson` and `codexdeck export` omit terminal transcript bodies and apply best-effort credential redaction. Custom tokens and sensitive command arguments may still be visible.
- Outputs may still contain workspace paths, redacted task summaries, process commands, and error strings. Always inspect and redact `codexdeck doctor --format json` and exported reports before sharing them publicly.

## Reporting a Vulnerability

Do not disclose sensitive details, credentials (`auth.json`, `.env`, API tokens), or private session logs in public GitHub issues.

- Report security or privacy vulnerabilities privately through [GitHub Security Advisories](https://github.com/Telecaster2147/CodexDeck/security).
- For non-sensitive bug reports, use the repository [issue templates](https://github.com/Telecaster2147/CodexDeck/issues/new/choose) and review all output for private paths or identifiers before submitting.
