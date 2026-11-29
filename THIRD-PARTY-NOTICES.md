# Dependencies and attribution

XyFlow Browser's original code is licensed under the [MIT License](LICENSE),
copyright 2026 James Dye. Development used OpenAI Codex under James's direction.
The MIT grant does not relicense upstream packages, Chrome, Codex, or a desktop
host runtime. Their respective licenses and terms continue to apply.

The downloadable source distribution does not bundle third-party runtimes,
node_modules, Python site-packages, browser profiles, or installed applications.
The installer retrieves the dependencies declared in the lock files.

| Component | Role | Upstream |
| --- | --- | --- |
| Chrome DevTools MCP 1.13.0 | Browser backend, authored by Google LLC; Apache-2.0 according to its package metadata | [Source and license](https://github.com/ChromeDevTools/chrome-devtools-mcp) |
| MCP Python SDK 1.28.1 | Model Context Protocol adapter; MIT according to package metadata | [Source and license](https://github.com/modelcontextprotocol/python-sdk) |
| pywin32 312 | Current-user Windows named pipes and ACL support | [Project and license](https://github.com/mhammond/pywin32) |
| Python | Runtime; separately installed | [License](https://docs.python.org/3/license.html) |
| Node.js | Runtime; separately installed | [License](https://github.com/nodejs/node/blob/main/LICENSE) |
| Google Chrome | Separately installed browser | [Chrome](https://www.google.com/chrome/) |

The optional desktop helper accepts an initialized `@oai/sky` object supplied by
an authorized host. That runtime is neither included nor installed by this
project. No redistribution right or universal availability is claimed. Browser
coordination works without that integration. XyFlow is an independent project,
not an official Google or OpenAI product.

Direct and transitive Python versions are recorded in `requirements.lock.txt`;
Node dependency versions and integrity digests are in `package-lock.json`.
Installed dependencies contain their own license notices. Public test fixtures
use synthetic data and temporary browser profiles.
