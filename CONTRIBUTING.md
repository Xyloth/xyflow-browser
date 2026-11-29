# Contributing

Start with a concrete failure or workflow gap. Explain what was observed, what was expected, and which release was running. Keep page text, account identifiers, cookies, credentials, full URLs, and raw private logs out of public issues.

## Reproduce before changing the contract

Prefer a small synthetic page in `fixtures/` or a deterministic backend fixture. Distinguish fake-backend tests from real isolated Chrome and native-runtime tests. If a bug requires a particular vendor page, describe the behavior abstractly and reproduce its relevant mechanics locally.

Do not use a live signed-in profile as a test fixture. Do not replay an uncertain mutation to make a test pass. Keep the original failing result when it explains why the correction is necessary.

## Development setup and checks

Follow [installation](docs/INSTALL.md) to create project dependencies. The normal validation runner does not enroll an existing Chrome profile:

```powershell
.\.venv\Scripts\python.exe scripts/run_validation.py
.\.venv\Scripts\python.exe scripts/run_native_validation.py
```

Real isolated Chrome tests are opt-in:

```powershell
.\.venv\Scripts\python.exe scripts/run_validation.py --owned-chrome
```

The native fixture runner uses fake runtime responses and temporary coordination state. It does not prove that a real host's native runtime can reach a particular dialog. See [validation](VALIDATION.md) and the [demo](docs/DEMO.md) for more context.

## Review expectations

- Preserve actor ownership, stable target identity, epochs, leases, and request receipts across failure paths.
- Separate pre-dispatch failures, unknown input, input acknowledgment, and post-action observation.
- Do not replace unknown outcomes with new request IDs or erase them on elapsed time alone.
- Add a regression that reaches the intended failure branch, not merely an earlier schema rejection.
- Keep raw errors ephemeral where they may contain private data. Persist only normalized, bounded records.
- Update the tool schema, catalog, and capability notes together when behavior changes.
- Label source tests, release artifacts, and installed behavior accurately.

A pull request should explain the observed problem, the resulting behavior, relevant tests, and remaining limits. AI-assisted contributions are welcome; the contributor remains accountable for explaining the code and its evidence.

## Public evidence

Release summaries should contain counts, flags, versions, and abstract test outcomes. Do not publish runtime databases, enrollment files, browser profiles, tokens, screenshots of private sessions, or raw traces. Generated files and dependencies belong outside Git unless they are specifically reviewed release artifacts.

The [improvement workflow](IMPROVEMENTS.md) describes the local backlog. A logged suggestion is not authority to execute changes.
