# Install XyFlow Browser on Windows

This public distribution is separate from the original private workstation installation. It uses its own pipe, client registration name and optional startup task. It does not copy browser profiles, passwords or an existing installation's state.

## Requirements

- Windows 10/11 x64 for the current-user Windows named-pipe transport.
- Python 3.12 or newer, including `venv` and `pip`, available as `python` or by full executable path.
- Node.js with npm. The pinned Chrome backend supports `^20.19.0 || ^22.12.0 || >=23`; Node 24 is used in release testing.
- Chrome 144 or newer for the supported existing-session consent flow.
- An MCP-capable client. The supplied registration script uses the Codex CLI; other clients can use the generated stdio configuration.
- Internet access for the initial dependency downloads. The local controller itself makes no model API calls.

The optional `desktop/recovery.mjs` integration requires a host that already supplies the supported `@oai/sky` runtime. It is not installed by these scripts and is not needed by the browser core.

## 1. Extract and install dependencies

Download the release ZIP, extract it to a directory you own, and open PowerShell there. A path with spaces is supported. Use a normal user terminal; administrator elevation is not needed. The scripts do not change PowerShell execution policy. If your organization blocks unsigned local scripts, follow its review/signing process.

```powershell
.\Install.ps1 -CheckOnly
.\Install.ps1
.\Test-Installation.ps1 -Json
```

If Python is not on PATH:

```powershell
.\Install.ps1 -PythonExe 'C:\Path To Python\python.exe'
```

The installer creates this directory's `.venv`, installs `requirements.lock.txt`, runs `npm ci` against `package-lock.json` with lifecycle scripts disabled, checks Python dependency consistency, and writes an absolute-path MCP example to `state/install/mcp.json`. It does **not** enroll Chrome, register a client, install a startup task, connect a browser, or change Windows sign-in. Diagnostics are read-only and do not establish live connection success.

If pip repeatedly retries an unrelated package mirror, inspect your existing pip configuration. An optional per-terminal diagnostic is `$env:PIP_CONFIG_FILE = 'nul'` before running the installer (use the lowercase spelling); this ignores pip configuration files in that terminal and its child processes, without editing global configuration. Environment variables such as `PIP_INDEX_URL` can still apply. Use your organization's required package index when applicable; the public dependency lock is intended for packages available from PyPI. Close the terminal afterward to discard that temporary variable.

Keep this directory in its final location before enrollment or registration: those steps generate absolute local paths. To relocate later, finish pending work and generate new configuration deliberately; never move or overwrite a live receipt database.

## 2. Choose and approve website scope

Review a plan for the ordinary website origins you intend agents to use. Origins contain scheme and hostname, with an optional port; do not include page paths, query strings or secrets.

```powershell
.\.venv\Scripts\python.exe -m browser_workstation.enrollment --origin https://example.com
```

When the displayed scope is correct, explicitly approve that same plan:

```powershell
.\.venv\Scripts\python.exe -m browser_workstation.enrollment --origin https://example.com --approve-displayed-scope
```

Repeat `--origin` for each approved origin. `--all-web` is an explicit alternative for ordinary HTTP(S) pages across the profile; it grants broader scope. For uploads, open `Upload-Settings.ps1` and choose **Files explicitly selected for upload (any local folder)**, or retain enrolled-folder mode and supply an existing absolute `--file-root` directory during enrollment. See [upload settings](UPLOAD-SETTINGS.md). You do not need to enroll a whole drive to select files across different project folders.

Enrollment writes `state/enrollment/broker.json` and an authorization receipt. It refuses to overwrite an existing enrollment and does not connect Chrome or copy credentials. Each installed copy must have its own state. To change approved scope later, preserve the original configuration and receipts and review a migration; do not erase the journal to clear an uncertain action.

## 3. Enable Chrome's normal connection flow

Open Chrome yourself. Navigate to `chrome://inspect/#remote-debugging` and enable its supported remote-debugging connection option. Chrome displays its own Allow prompt when the controller first requests the connection. The normal prompt can recur after a connection replacement; this release does not suppress or pre-approve it. These steps follow [Google's existing-session connection documentation](https://developer.chrome.com/blog/chrome-devtools-mcp-debug-your-browser-session).

Start the local broker and dashboard:

```powershell
.\Start-Controller.ps1
```

The initial dashboard status is not a browser connection. For the initial connection, use its **Reconnect transport** action once, then respond to Chrome's normal prompt. While that request is pending, use **Refresh** rather than reconnecting again. Check the connected status and inspect an intended ordinary page before considering onboarding complete. `-NoDashboard` starts only the broker. `-Foreground` runs the broker in that terminal so startup errors are visible; after all work has settled, Ctrl+C stops that foreground controller.

No existing Chrome, Codex or Windows session is restarted. A controller already occupying the selected pipe is preserved, rather than replaced. If background startup cannot be verified, the script reports the uncertainty and does not retry or terminate processes.

## 4. Register the MCP client

For Codex, inspect the planned effect and then opt in:

```powershell
.\Register-Codex.ps1
.\Register-Codex.ps1 -ApproveRegistration
```

This adds the **`xyflow-browser-public`** MCP server. It refuses to overwrite a registration with the same name. Use a fresh conversation or a supported catalog refresh; restarting shared applications is unnecessary. Registration itself does not start or connect the broker.

For another MCP client, import the resolved `mcpServers` entry in `state/install/mcp.json` using that client's supported settings. `plugin/mcp.json` in the source tree is a template with `__XYFLOW_PYTHON__` and `__XYFLOW_ADAPTER__` placeholders; do not install it unchanged. The generated configuration is local and should not be committed or shared.

The default named pipe is `\\.\pipe\xyflow-browser-public`. If another installation already owns it, choose a unique `-Pipe '\\.\pipe\xyflow-browser-yourname'` consistently for `Install.ps1`, `Start-Controller.ps1`, `Open-Controller.ps1`, `Register-Codex.ps1`, and `Install-Startup.ps1`. Registration also supports a unique `-Name`. Never point the public tools at another installation's pipe to acquire its state or receipts.

## 5. Optional startup

After enrollment and a successful manual connection test:

```powershell
.\Install-Startup.ps1
.\Install-Startup.ps1 -ApproveStartup
```

This registers **XyFlow Browser Public Controller** at the current user's Windows sign-in, with limited privileges and at most three one-minute failure restarts. The installer does not run the task immediately. It does not start Chrome or Codex, configure Windows auto-login, wake the PC, or restore power. Chrome consent can still require an interactive step after a new connection. Existing tasks are preserved.

## Validation and updates

Run `Test-Installation.ps1` for non-starting diagnostics. Use the [validation guide](../VALIDATION.md) for controlled tests; explicit isolated-Chrome acceptance uses temporary owned profiles, not your signed-in tabs. Never run enrolled-profile test commands on active work without reviewing their effects.

For an update, extract the new version to a new directory, review its migration instructions, and finish or reconcile existing actions before switching configuration. Preserve the old state and actor receipts. The installer is a setup tool, not an automatic in-place updater; it refuses a linked dependency directory or a currently occupied public pipe.

## Removal without losing evidence

Finish active work and reconcile uncertain actions first. Remove only the client registration you added (for the default, `codex mcp remove xyflow-browser-public`). If you enabled startup, disable **XyFlow Browser Public Controller** in Task Scheduler; disabling the trigger does not terminate an already-running broker. Stop your own foreground controller with Ctrl+C after its work has settled. For a background instance, identify its executable path and PID before stopping that specific process. Do not stop another installation or terminate Chrome to remove XyFlow.

Keep a protected copy of this installation's `state` directory while any receipts or recovery evidence matter. After the controller has stopped, the extracted code and dependency directories can be removed. Removing XyFlow does not change Chrome's remote-debugging preference; if you no longer need that preference, disable it through Chrome's settings yourself.
