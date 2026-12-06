# dsh-fusion360-bridge

Drive **Autodesk Fusion 360** from [DeepSeek Harness](https://github.com/deepseek-ai) — let an
agent sketch, extrude, fillet, build surfaces, inspect geometry and export STEP files directly
in a running Fusion session.

The bundle ships the `DSHBridge` Fusion add-in, installs it into Fusion's user AddIns folder on
first use, and registers a set of `f360_*` tools. Commands reach Fusion through a small
file-based queue that the add-in polls, so **no Python installation, extra port or second server
is needed** — Fusion's own embedded Python does the work.

---

## ⚠️ Read this before installing: what this plugin can do

This plugin lets an AI agent run Python **inside your Fusion 360 session, with your Fusion
account, your open documents and your cloud access**. That is the point, but it is also the risk.

| Behaviour | Default | Controlled by |
| --- | --- | --- |
| Run arbitrary Fusion Python in the active document | **on** | `f360_exec` (this is the product) |
| Read/write **cloud** documents on your signed-in hub | **off** | `allowCloudDocuments` |
| **Close** documents (discarding unsaved changes) | **off** | `allowCloseDocuments` |
| **Overwrite** an existing export file | **off** | `allowOverwriteExport` |
| **Launch** Fusion in the background | **on** | `allowLaunchFusion` |

- With the conservative defaults, `f360_exec` refuses to touch a cloud document and refuses a
  command that closes an open document. Both checks are **best-effort guards, not a sandbox**:
  a script that goes through `adsk.core.Application.get()` can bypass them. Treat any code you
  run as fully trusted code running as you.
- **Model in a document you can afford to lose.** Fusion has no undo across API boundaries and
  no "dry run".
- The plugin itself makes **no network requests** and collects **no telemetry**. All command and
  result files stay under `queueDir/f360-bridge/`. The code you run inside Fusion *can* reach the
  network (and can be steered by content it reads — classic prompt injection); if that matters,
  keep Fusion offline while the agent works.
- Installed Harness Host bundles run **in-process, outside the workspace sandbox** — that is what
  allows provisioning into `%APPDATA%`. Harness asks for your approval when you install one.

If any of the above is not acceptable, do not install the plugin.

## Requirements

| Requirement | Notes |
| --- | --- |
| Windows | Fusion 360 and this bridge are Windows-only. |
| Autodesk Fusion 360 | Any recent version with the Python API (Fusion 2705+ tested). |
| DeepSeek Harness `>= 0.2.2-rc.5 < 0.3.0` | Enforced by `engines.dsh`. |
| Fusion add-ins allowed | The add-in must be enabled/run once in **Utilities > Add-Ins**; Fusion has no supported way to enable it from outside. |

Python is *not* required on the host: the code runs inside Fusion's embedded interpreter
(Python 3.14 for the tested build).

## Install

### 1. Install the Harness bundle

From npm, once published:

```bash
dsh plugin --profile <profile> add dsh-fusion360-bridge
```

From a GitHub checkout / local directory (development or pre-release):

```bash
git clone https://github.com/shito666/dsh-fusion360-bridge.git
npm pack        # or install the directory directly
```

Then install the tarball or the package directory through the Harness **Plugins** page (or ask
the agent to install a bundle whose target is the absolute package directory). Installing a
Host bundle executes its code in-process, so Harness will ask for your confirmation.

### 2. Make the Fusion add-in run

The first time, the bundle copies the add-in into Fusion's user AddIns folder. The add-in is
installed with `"runOnStartup": false` on purpose: **Fusion will not auto-run it behind your
back**. Start it manually:

**Utilities > Add-Ins** (or `Shift+S`) → **Add-Ins** tab → select **DSHBridge** → **Run**.

| OS | User AddIns folder |
| --- | --- |
| Windows | `%appdata%\Autodesk\Autodesk Fusion 360\API\AddIns` |
| macOS | `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns` |
| Linux | not supported |

You can also copy the add-in folder by hand — it is a directory containing the same-named
`DSHBridge.py` and `DSHBridge.manifest`, so the whole folder can be dropped into the AddIns
directory and picked up by **Utilities > Add-Ins**.

Restart Fusion after the add-in has been provisioned or updated, then run it again from the
Add-Ins dialog.

**Do this once and never think about it again:** in the same Add-Ins dialog, tick
**Run on Startup** for `DSHBridge`. Fusion remembers the setting, so the bridge loads with every
Fusion start and no manual step is needed afterwards. (The manifest still ships
`runOnStartup: false`, so an install never starts the add-in behind your back; the tick is your
explicit opt-in. A Fusion update can reset it — re-tick if the bridge stops answering after an
upgrade.)

## Quick start

1. Open or create a document in Fusion 360.
2. Ask the agent to call `f360_state` — it reports whether the add-in answers and where the
   queue lives.
3. Run `f360_ping` to confirm the active document.
4. Execute code with `f360_exec`, export with `f360_export`.

Example prompt: *"Use f360_exec to sketch a 40×40 mm rounded rectangle on the XY plane, extrude
it 12 mm, fillet the four vertical edges at R4, then export the design to `C:\work\plate.step`.
Assert the bounding box and volume afterwards and report them as JSON."*

## Tools

| Tool | Purpose |
| --- | --- |
| `f360_state` | Bridge health, queue paths, pending/in-flight counts, add-in version, Fusion executable. |
| `f360_ping` | Confirm the add-in answers; optional `document` name check. |
| `f360_documents` | List open documents, marking the active one. |
| `f360_exec` | Run Python inside Fusion (`code` or `file`); optional `document` to target a specific open document. |
| `f360_export` | Export the active document or a named body to a **new** file (never overwrites by default). |
| `f360_provision_addin` | Copy/refresh the bundled add-in in Fusion's AddIns folder. |
| `f360_launch_fusion` | Launch Fusion in the background and wait for the bridge. |

Commands are executed **serially on Fusion's main thread**. The optional `document` argument
makes a command fail closed when that document is not open instead of quietly acting on whatever
document happens to be active — use it whenever more than one document is open.

## Configuration

The bundle accepts an optional config object on its `cordis.patch.yml` row:

```yaml
- insert:
    - id: f360-bridge
      name: dsh-fusion360-bridge
      config:
        queueDir: "C:\\Users\\me\\Documents\\deepseek-harness\\default-workspace"
        fusionExe: "C:\\Users\\me\\AppData\\Local\\Autodesk\\webdeploy\\production\\<hash>\\Fusion360.exe"
        timeoutMs: 60000
        autoProvision: true
        allowCloudDocuments: false    # opt in: touch documents on your signed-in hub
        allowCloseDocuments: false    # opt in: let commands close documents
        allowOverwriteExport: false   # opt in: allow f360_export to replace a file
        allowLaunchFusion: true       # let f360_launch_fusion start Fusion
```

| Key | Default | Meaning |
| --- | --- | --- |
| `queueDir` | `~/Documents/deepseek-harness/default-workspace` | Workspace that holds the `f360-bridge/` queue. |
| `fusionExe` | auto-detected | Override the newest `Fusion360.exe` under `%LOCALAPPDATA%\Autodesk\webdeploy\production`. |
| `timeoutMs` | `60000` | Default per-command timeout. |
| `autoProvision` | `true` | Set `false` to stop the bundle from copying the add-in. |
| `allowCloudDocuments` | `false` | Allow `f360_exec` to act on a document backed by a cloud data file. |
| `allowCloseDocuments` | `false` | Allow commands that close open documents (unsaved changes may be dropped). |
| `allowOverwriteExport` | `false` | Allow `f360_export` to replace an existing file. |
| `allowLaunchFusion` | `true` | Allow `f360_launch_fusion` to start Fusion. |

Capabilities that can destroy data or reach the cloud are **off until you turn them on**. Turning
one on is an explicit decision recorded in your profile config, not something a prompt can do.

## How it works

```
agent tool call ──► lib/fusion.js ──► <queueDir>/f360-bridge/inbox/<id>.cmd.json
                                              │  (polled every 2 s)
                                              ▼
                                   DSHBridge add-in (inside Fusion)
                                              │
                                              ▼
                          <queueDir>/f360-bridge/outbox/<id>.result.json
```

- The add-in claims commands atomically, answers each one, archives it under `processed/`, and on
  startup recovers orphaned commands into `_stuck/` with an error result instead of re-running
  them (a command is never silently lost or replayed).
- Results are small JSON files; use `dsh_emit(key=value, ...)` inside Fusion code to return
  structured data instead of printing large coordinate tables.
- Installed add-in sources: `addin/DSHBridge.py`, `addin/DSHBridge.manifest`, `addin/bridge_core.py`
  (copied to `%APPDATA%\Autodesk\Autodesk Fusion 360\API\AddIns\DSHBridge`).

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `did not answer` / timeout | Ensure Fusion is running and **Utilities > Add-Ins > DSHBridge** was run (the add-in does not auto-start). Cold start can take 30–60 s. |
| `target document ... is not open` | Call `f360_documents`, open the document, or omit `document`. |
| `cloud documents are disabled` | The active document is on your hub; work on a local document or set `allowCloudDocuments: true` deliberately. |
| `closing is disabled` | A command tried to close a document; set `allowCloseDocuments: true` if that is intended. |
| `in-flight: 1` and no result | A command is still running inside Fusion; wait, then check `f360_state`. |
| Add-in not installed | Run `f360_provision_addin`, restart Fusion, run the add-in once. |
| `Permission denied` writing AddIns | Harness needs access outside the workspace for provisioning; install the bundle with approval or copy the three `addin/` files manually. |
| `SyntaxError: invalid non-printable character U+FEFF` | The `.py` you passed to `f360_exec` was saved as UTF-8 **with BOM** (common from PowerShell `Out-File -Encoding utf8`). Rewrite it as UTF-8 without BOM / ASCII. |

## Feedback, bugs and ideas

- **Bugs / crashes / environment problems** → open the **Bug report** issue form. It requires
  Fusion version, OS build, Harness version, repro steps and the last part of
  `f360-bridge/bridge.log`; without those the report is not actionable and the form will not
  submit.
- **Usage feedback, rough edges, feature ideas** → open the **Feedback / feature idea** issue
  form. "I installed it, tried X, got stuck at Y" is exactly the kind of note that improves the
  setup instructions, so don't hold back.
- **Open-ended discussion / show your work** → GitHub Discussions.
- **Security issues** → please **do not** open a public issue; see [SECURITY.md](SECURITY.md).
- Before reporting, run `f360_state` and attach its output — it covers most "does not connect"
  cases. Reports are triaged as *machine/environment issue*, *version mismatch*, or *code defect*
  so the right part gets fixed.

## Distribution / publishing (maintainers)

- **GitHub**: put `package.json`, `cordis.patch.yml`, `index.js`, `lib/`, `addin/`, `locale/`,
  `docs/`, `LICENSE` and this README at the repository root. The add-in folder is plain Fusion
  add-in format, so a manual copy works for people who do not use Harness.
- **npm**: `npm publish --access public` (version bump first). Users then install with
  `dsh plugin --profile <p> add dsh-fusion360-bridge`.
- **Autodesk App Store**: optional, adds reach but adds review friction; not required for the
  GitHub/npm route above.
- Before every release: bump `package.json` `version`, run the local tests, check `npm pack
  --dry-run` file list, and re-verify the Fusion/API notes against Autodesk's current
  documentation (Fusion changes its API between releases).
- **Getting listed in a plugin marketplace**: publishing to npm does not list the plugin anywhere.
  The community list behind dshmarket / awesome-dsh-plugin.com is
  [awesome-dsh-plugin/awesome-dsh-plugin](https://github.com/awesome-dsh-plugin/awesome-dsh-plugin) —
  add one entry in a pull request; merged entries usually appear within a day and are also served to
  Harness' Discover tab through `https://cdn.jsdelivr.net/npm/dsh-plugin-catalog/index.json` when
  that index source is enabled.

A step-by-step first-time walkthrough (in Chinese) — GitHub account, push, tags, `npm publish`,
marketplace listing and common pitfalls — is in [docs/GITHUB.md](docs/GITHUB.md).

## Development

```bash
node --input-type=module -e "await import('./lib/fusion.js')"   # syntax smoke test
node --check index.js
npm pack                                                         # inspect shipped files
```

The bundle has no build step and no runtime dependencies beyond Harness itself.

## License & disclaimer

MIT — see [LICENSE](LICENSE). The add-in imports Autodesk's `adsk` modules at runtime only; no
Autodesk SDK code is vendored.

**Disclaimer:** this plugin executes code through your own Fusion 360 account and documents. It
is provided as-is, without warranty of any kind. You are responsible for the documents, data and
cloud content it touches; model in documents you can lose, and keep backups. Autodesk, Fusion 360
and related marks belong to Autodesk, Inc.; this project is not affiliated with or endorsed by
Autodesk.
