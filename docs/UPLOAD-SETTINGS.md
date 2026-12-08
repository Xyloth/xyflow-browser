# Upload settings

**Version 0.5.4.** This guide describes the owner setting and upload path in this source tree. It does not establish that an existing controller has been upgraded, that Chrome is connected, or that a particular website accepted a file. Check the running version and upload diagnostics in `browser_status`; see [validation](../VALIDATION.md) for the scope of recorded tests.

XyFlow can upload an explicitly selected, ordinary local file from any local folder. The owner chooses this once; each new project folder does not need enrollment. The task still supplies the exact file and identifies its upload control on the intended page.

## Choose a mode

| Owner setting | Behavior |
|---|---|
| **Files explicitly selected for upload (any local folder)** (`selected_local_files`) | Accept the exact local file chosen for an authorized upload, without a separately approved parent folder. |
| **Only folders approved in the connection setup** (`enrolled_roots`) | Retain the existing folder-based scope. An installation with no configured roots cannot upload in this mode. |
| **Disable uploads** (`disabled`) | Leave browsing available while stopping upload input. |

An installation with no separate upload setting retains its previous folder-based behavior. Upgrading source alone does not select a new mode.

## Use the owner panel

1. Open the XyFlow controller dashboard and select **Upload settings**. Alternatively, run `Upload-Settings.ps1` from the installation folder.
2. Select **Files explicitly selected for upload (any local folder)**.
3. Select **Save upload setting**. The panel confirms the saved choice.

For a nondefault controller configuration, run:

```powershell
.\Upload-Settings.ps1 -Config 'C:\XyFlow\state\enrollment\broker.json'
```

Use the configuration belonging to the controller you intend to change. The default is `state\enrollment\broker.json` under this installation.

Once the 0.5.4 controller and helper are active, the setting is read again for uploads. Changing modes does not restart Chrome, disconnect its approved connection, or edit connection enrollment. Initial activation of an older running controller is a separate upgrade step; saving a setting cannot replace its loaded code.

Disabling uploads does not undo a file input that already happened. The selected-file path also checks for a changed setting while queued. A legacy folder-based upload already admitted to the upstream handler is not recalled by a later setting change.

## Use the owner CLI

Run these commands from the XyFlow installation directory. Replace the example configuration path with the controller's actual configuration.

Inspect without changing anything:

```powershell
.\.venv\Scripts\python.exe -m browser_workstation.upload_access status --config 'C:\XyFlow\state\enrollment\broker.json'
```

Enable explicitly chosen files from any local folder:

```powershell
.\.venv\Scripts\python.exe -m browser_workstation.upload_access set --config 'C:\XyFlow\state\enrollment\broker.json' --mode selected_local_files --approve-owner-change
```

Use `--mode enrolled_roots` to restore folder-based scope, or `--mode disabled` to turn uploads off. The `set` command requires `--approve-owner-change`; status does not. An assistant may perform an already-authorized owner setting change through this local CLI. Browser MCP actions cannot grant themselves a different mode.

The status result includes the policy path, mode, revision, and whether the owner has reviewed the setting. A missing separate setting reports `revision: "legacy"` and `owner_reviewed: false`. Changing the mode writes a new revision atomically and preserves the previous bytes with private change records in the adjacent `upload-access.history` directory. Concurrent panels cannot silently overwrite a newer choice; refresh the older panel before saving again.

## What a selected-file upload does

`browser_upload` continues to use a fresh observation, exact page/document identity, a lease, and its request receipt. The owner setting does not select a destination or submit the surrounding form.

In selected-file mode, the helper validates the current setting and canonical file, applies an exact-file scope to the normal upstream upload handler, and rechecks the policy revision, file identity, and page immediately before input. It restores the previous scope when the handler settles. Uploads through that helper are serialized; a caller timeout does not release a still-running upload or permit a blind replay. Upstream Chrome, destination, and handler refusals remain attributed to the action that returned them.

Select an absolute path to an existing, readable regular file. JPG, PDF, other extensions, Unicode names, and files without extensions are supported by this local validation; the website can impose its own formats and size limits. Normal local symlinks resolve to their canonical file. URLs, relative paths, network/UNC paths, device paths, alternate data streams, directories, and special devices are outside this setting.

## Understand the result

| Code | Meaning and next step |
|---|---|
| `UPLOAD_NOT_CONFIGURED` | Folder-based mode has no configured roots. The owner can select chosen-file mode through Upload settings. |
| `UPLOAD_OUTSIDE_CONFIGURED_ROOTS` | Folder-based mode does not include the selected file. Choose the intended owner mode; renaming the file extension does not change scope. |
| `UPLOAD_DISABLED` | The owner selected disabled uploads. |
| `UPLOAD_SETTINGS_INVALID` | The setting is malformed, oversized, or unreadable. Inspect the owner setting; do not infer a Chrome connection problem. |
| `UPLOAD_PATH_UNSUPPORTED` | Supply an ordinary local file's absolute path, rather than a folder, URL, network path, or special device. |
| `UPLOAD_FILE_UNAVAILABLE` | The selected file is missing or inaccessible. Verify the actual file before another attempt. |
| `UPLOAD_MODE_CHANGED` | The policy revision changed while the upload was being prepared. Inspect the current setting and original receipt before retrying. |
| `UPLOAD_FILE_CHANGED` | The file changed between preparation and input. Recheck which version should be uploaded and inspect the original receipt. |
| `UPLOAD_SETTINGS_CHANGED` | An owner panel is older than the current setting. Refresh the panel, then choose deliberately. |

Connection failures, stale page observations, and destination refusals retain their existing codes. A successful file-input action is not proof that the website saved the attachment or submitted a reimbursement: observe the resulting attachment and verify the requested website outcome separately. For an uncertain outcome, inspect the original request receipt before repeating input.
