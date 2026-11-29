# Reproduce the reliability demo

After [installing dependencies](INSTALL.md), run from the extracted project:

```powershell
.\.venv\Scripts\python.exe examples\reliability_demo.py
```

This launches a **separate, temporary, headless Chrome profile** and an HTTP
fixture bound only to the loopback interface. It does not connect your everyday
Chrome profile, start the shared broker, use an account, or call an AI model.

The script opens a synthetic transaction page, gives agent A a tab lease, checks
that agent B cannot take it, sends one submission, and resends the same request
identifier. It checks the durable receipt and the server-side count: one
submission, no second dispatch. It then closes its own browser and server.

JSON results appear in `test-results/reliability-demo.json`. To capture the
synthetic page for documentation, append `--screenshot`; the image is written
to `docs/assets/reliability-demo.jpg`. The page's result cards are populated
from the actual controller outcomes and local server counter.

This demonstrates a bounded case of duplicate-request suppression. It does not
claim that every remote website supplies exactly-once transactions. Unknown
action outcomes still require reconciliation before new input.

The broader suites exercise editor document identity, keyboard/reordering,
multiple frames, late reads, connection replacement, and recovery budgets.
See [validation](../VALIDATION.md) for reproducible commands and coverage limits.
