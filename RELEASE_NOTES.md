# Extra Release Notes — v0.4.8
**Release Date:** December 31, 2026  
**Release Title:** macOS Patch: App Launch, Accessibility, Keyboard and Focus Fixes  
**Target Systems:** macOS 12.3+ (Apple Silicon / Intel). Windows and Linux receive the shared fixes marked below.

---

## 1. Executive Summary (v0.4.8)

v0.4.8 fixes the macOS defects found in a full QA pass of v0.4.6/v0.4.7. `Extra.app` now opens, `extra_launch`, `extra_snap_layout`, `extra_indicate_status` and `extra_inspect_ui` work, `cmd` shortcuts and clipboard paste work, and Calculator no longer drops digits. It also fixes `extra connect --qr` on fresh installs and makes `extra update` and `extra uninstall` safe for your own files.

## 2. Fixes

### macOS app and drivers
- **`Extra.app` did not open:** importing Extra created `/.extra` on the read-only root volume. The workspace folder is now under your home directory and is created only when used.
- **`extra_launch` always failed** with an unexpected `profile` argument. It now accepts `profile` and passes `--profile-directory` to Chromium browsers only (Chrome, Edge, Brave, Arc, Vivaldi, Opera).
- **`extra_inspect_ui` returned 0 elements** because window positions were read from an opaque AX value. Positions and sizes are now unpacked correctly, traversal is depth-limited, and menu-bar items stay available without walking their menus. `extra doctor` warns when 0 elements are found.
- **`cmd` shortcuts typed letters.** Modifier flags are now set on every key event. Unknown key names no longer send a partial shortcut, and modifiers are always released, even on error.
- **Typing:** Calculator no longer drops digits, emoji no longer crash, newline and tab are sent as Return and Tab, and `\r\n` types one Return.
- **`extra_snap_layout`** is implemented on macOS (halves, thirds, grid, center, maximize) and reports windows it could not find.
- **`extra_focus_window`** reports success only when the app is actually frontmost, falls back to AppleScript by bundle id, and `get_foreground_window()` no longer returns a stale app.
- **`extra_indicate_status`** accepts `play_sound` (macOS, Linux, abstract base). Sounds are off unless requested.
- **Screenshots** fail fast with a clear message when the display is asleep or the screen is locked, and old auto-saved screenshots are pruned (newest 200, `EXTRA_SCREENSHOT_MAX`).

### Cloud connect
- **`extra connect --qr`** failed with `No module named 'segno'`. `segno` and `wakepy` are now in `requirements.txt`, and a test keeps that file in step with `pyproject.toml`. If QR rendering is unavailable the pairing link is printed.
- **Relay disconnects** (`1011 keepalive ping timeout`): one keepalive owner (the WebSocket library, 45 s ping, 30 s timeout) replaces two overlapping ones.

### Install, update and uninstall
- **`extra update` no longer overwrites `~/.gemini/GEMINI.md`.** Extra manages only the block between `<!-- EXTRA:START -->` and `<!-- EXTRA:END -->`. Older installs are migrated without touching sections you added.
- **Fresh installs no longer report the skill as corrupted** (`name:` added to the macOS and Linux rule files).
- **`extra uninstall`:** `--dry-run` no longer prompts. It removes the `~/.local/bin/extra` launcher, the temp model cache, an empty `~/.agents`, and Extra's entries in Cursor, Cline, Roo Code and Claude Code. It no longer removes `~/.local/bin` from your shell profile. Config files are rewritten atomically.
- **Installer:** Claude Desktop and Cursor are configured only when installed. The FastEmbed model cache moved to `~/.extra/models`.

### Shared (all platforms)
- **`extra_click`** with off-screen coordinates no longer crashes.
- **`extra_browser`** returns a structured error instead of an exception.
- **`extra_fs_batch` delete** returns `success: false` with `failed_count` and `blocked` when nothing could be deleted.
- **Emergency stop:** holding the cursor in the top-left corner for 0.3 s cancels running action batches. Disable with `EXTRA_DISABLE_CORNER_FAILSAFE=1`.

## 3. Behavior changes
- `extra_fs_batch` delete reports `success: false` when no item was deleted (it was `true`).
- `extra_indicate_status` is silent unless `play_sound=true` (Linux and macOS; Windows already worked this way).

## 4. Upgrade
`extra update`, or re-run the installer. Restart any running MCP client (for example `agy`) so it loads the new modules.

## 5. Known limitations
- The macOS changes were verified with mocked tests and a separate live macOS report on the v0.4.7 patch. Run the QA checklist on your Mac after upgrading.
- Window snapping on apps with fixed-size windows (Calculator) moves the window but cannot resize it.
- ScreenCaptureKit display handles are not cached yet, so screenshots on macOS are still slower than on Windows.
- **Security:** a relay key shown in a shared log should be rotated at extra.yantraos.com/dashboard.

---
# Extra Release Notes — v0.4.7
**Release Date:** December 25, 2026  
**Release Title:** Cloud Relay Reliability: Clear Reject Reasons, Live Device Status, and Safer Diagnostics  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)

---

## 1. Executive Summary (v0.4.7)

v0.4.7 fixes the Cloud Relay problems users reported to support@yantraos.com in December 2026. Computers that would not connect now say why. The dashboard shows whether each computer is online. The fake "devices" that filled Free accounts are gone and no longer get created. The release also adds `extra doctor --bundle` for support, so users can send diagnostics without leaking secrets. The 45 desktop MCP tools and the 10 Cloud Hub tools are unchanged.

### Key Highlights

1. **The hub says why a computer was rejected (`infra/lambda/handler.py`, `src/extra/relay/client.py`, `app/src/utils/relayReject.ts`):**
   - **Reason codes:** `$connect` rejects now start with `[invalid_key]`, `[fleet_full]`, `[account_inactive]` or `[auth_required]`. The CLI and the app show a plain next step, for example "Device limit full: remove an unused computer at extra.yantraos.com/dashboard".
   - **Rotated keys:** a ChatGPT connection set up with a relay key that was later rotated is told so (`relay_key_rotated`, with reconnect steps) instead of failing silently. The hub keeps hashes of the last 5 rotated keys.

2. **No more phantom devices, and the fleet cap holds (`infra/lambda/handler.py`):**
   - **Sign-in no longer pairs:** the desktop app stopped calling `pair-device` at sign-in, and `pair-device` without a `device_id` now writes nothing. In December this bug had created 129 placeholder devices and locked 100 Free accounts.
   - **Self-heal:** a full fleet frees the slot of a record that never connected. Records from QR or explicit pairing are protected for 1 hour.
   - **Concurrent connects:** two computers connecting at the same instant can no longer both get in on a 1-device plan. The emulated race test went from 36 of 100 rounds over the cap to 0 of 100. Under heavy contention the hub answers `[fleet_busy]` and the client retries.

3. **Live device status on the dashboard (`extra.yantraos.com` dashboard, `/api/auth/me`):**
   - Each computer shows **Online**, **Offline** (with "last seen") or **Never connected**, from a live API Gateway connection check. No table scans are involved.
   - The ChatGPT connector status shows which Extra account is linked.

4. **Elevated apps and remote desktop (`app/run_app.py`, `src/extra/core/platform/`):**
   - **Elevation:** when Extra can't control an app running as Administrator, the app offers "Restart the engine as Administrator" and asks before doing it.
   - **No desktop:** with no interactive desktop (for example a disconnected RDP session), screenshots return a clear `no_interactive_desktop` error instead of a raw BitBlt "access denied".

5. **`extra doctor --bundle` and safer local trust (`src/extra/core/support_bundle.py`, `src/extra/core/engine_identity.py`):**
   - **Support bundle:** writes a zip of diagnostics for support. Config values are allow-listed. Passwords, tokens, API keys (including AWS `AKIA…`), cookies, connection-string and URL credentials, and `--password VALUE` flags are redacted.
   - **Engine identity check:** the CLI and the app send the local engine token only after the engine on 127.0.0.1:8000 proves its identity with a nonce challenge. A program impersonating the engine receives nothing.

6. **Release and install integrity (`scripts/package_cockpit_dist.py`, `.github/workflows/*`):**
   - **Cockpit UI zip:** byte-reproducible, with `extra-cockpit-dist.zip.sha256` published beside it. Installers verify it and fall back to the next source on a mismatch.
   - **Hub deploys:** a `deploy-hub` CI job snapshots the live Lambda, deploys, runs a smoke check against `/api/health` (which now reports the build SHA), and rolls back automatically if that check fails.
   - **CI:** no caches in release jobs, no git credentials left in checkouts, no template expansion inside `run:` scripts. zizmor reports 0 high and 0 medium findings.
   - **Dependency:** `websockets>=14.0`.

---

## 2. Problems, Root Causes and Fixes

| Problem | Root Cause | Fix |
|---|---|---|
| A computer stayed on "Reconnecting…" forever with no reason | The hub rejected `$connect` with a body the client ignored | Reason codes in the reject body, mapped to next steps in CLI and app |
| Free accounts showed a device that was never set up and could not add a real one | App sign-in called `pair-device` without a device id, creating placeholder records | Sign-in no longer pairs; `pair-device` without an id writes nothing; full fleets self-heal over never-connected records |
| Two computers sometimes both got in on a 1-device plan | Read-then-write fleet check; a just-admitted device could be "healed" away by the other connect | Admitted devices are marked; compare-and-swap with fail-closed retries |
| Dashboard showed "connected" for computers that were off | Status came from the pairing record, not the live connection | Live connection check per device |
| ChatGPT stopped working after a relay key rotation with no explanation | Rotated keys were deleted without a trace | Hashes of the last 5 rotated keys kept; ChatGPT gets "Relay Key Rotated" with reconnect steps |
| Clicks did nothing in apps run as Administrator | Windows UIPI blocks input from a non-elevated process | Elevation detection plus an opt-in elevated engine restart |
| Screenshots failed with "access denied" over RDP | No interactive desktop after the RDP session disconnects | Structured `no_interactive_desktop` error; `tscon` guidance in README |
| Support needed logs but users could leak secrets | No redacted diagnostics command | `extra doctor --bundle` with allow-list and redaction |

---

## 3. Upgrade

```powershell
irm https://extra.yantraos.com/install.ps1 | iex      # Windows
curl -sSL https://extra.yantraos.com/install.sh | bash # macOS / Linux
extra update                                           # existing installs
```

No configuration changes are needed. Old desktop clients keep working with the new hub, and new clients work with the old hub. Both directions were tested with v0.3.9, v0.4.5 and v0.4.6.

---

## 4. Verification

- Desktop: 795 pytest passed, 86 skipped (1 failure is a test-isolation issue that also fails on v0.4.6 and passes alone); app Vitest 30/30.
- Hub: 91 pytest (moto DynamoDB). Site: 61 pytest, 13 unit Vitest, 31 Worker tests, 11 Playwright E2E, 37 deploy-workflow guards.
- Emulated end-to-end (real hub code, real WebSocket, real clients v0.3.9 to v0.4.7): 44/44.
- Wheel 0.4.7 installs cleanly; `extra doctor` reports 0 FAIL; the bundle secret scan passes.

---

# Extra Release Notes — v0.4.6

**Release Date:** December 21, 2026  
**Release Title:** Zero-Stall macOS & Windows Installer Overhaul, Self-Healing Cockpit UI Bundle, OAuth 2.1 CSRF & Switch Account, OpenAI Plugin Parity & Cloud Relay Hardening  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)

---

## 1. Executive Summary & Major Milestones (v0.4.6)

Version 0.4.6 resolves the root causes preventing `curl -sSL https://extra.yantraos.com/install.sh | bash` (macOS/Linux) and `irm https://extra.yantraos.com/install.ps1 | iex` (Windows) from completing a full installation, ships self-healing Cockpit frontend packaging (`extra-cockpit-dist.zip`), hardens the OAuth 2.1 authorization and ChatGPT plugin pipeline across Cloudflare Edge (`worker.js`) and AWS Lambda (`handler.py`), and stabilizes Cloud Relay keepalives and high-DPI frame delivery:

1. **Self-Healing Desktop Companion UI Distribution (`scripts/package_cockpit_dist.py`, `src/extra/cli.py`, `app/run_app.py`, `.github/workflows/publish-pypi.yml`):**
   - **Frontend Bundle Hydration (`ensure_cockpit_dist`):** Packages `app/dist/` into `extra-cockpit-dist.zip` on GitHub Releases and `https://extra.yantraos.com/download/extra-cockpit-dist.zip`, with Zip-Slip path traversal validation and local `npm` build fallback so fresh installs and `extra update` always land with a working Desktop Companion UI.
   - **Root Resolution & Native Diagnostics:** Fixed `cmd_update` repository root traversal (`src/extra/cli.py`) to locate `pyproject.toml`, `rules/`, and `app/` reliably, and added `~/.extra/logs/companion.log` + native `MessageBoxW` / `osascript` missing-frontend alerts in `app/run_app.py`.

2. **Windows PowerShell 5.1 Installer Hardening (`install.ps1`):**
   - **Zero-Abort Optional Installs:** Scoped `$ErrorActionPreference = "Continue"` around optional `playwright` and `[memory]` (`sqlite-vec`, `fastembed`, `onnxruntime`) installs so non-fatal `pip` stderr never aborts wrapper creation, `PATH`, shortcuts, or MCP registration.
   - **PowerShell 5.1 Safe Config Merging & Shortcuts:** Fixed the broken Start Menu `Join-Path` syntax, replaced `ConvertFrom-Json -AsHashtable` and BOM-writing `Set-Content -Encoding UTF8` in `Update-McpConfigFile` with PowerShell 5.1-safe `PSCustomObject` mutation + BOM-free UTF-8 output, normalized User `PATH` with `WM_SETTINGCHANGE` broadcast, added staged repo cloning, and deployed AI automation rules unconditionally across all MCP clients.

3. **macOS & Linux Installer, CLI `PATH` & Uninstaller Parity (`install.sh`, `src/extra/core/onboard.py`, `src/extra/core/uninstall.py`):**
   - **Clean macOS Safeguards:** Added `has_working_git()` (`xcode-select -p` + `git --version`) so Apple's `/usr/bin/git` `xcrun` stub does not trigger CLT dialogs or fail under `set -eo pipefail`, guarded `BASH_SOURCE[0]` when piped via `curl ... | bash`, preserved dotfiles via `tar --strip-components=1`, added `--prefer-binary` + optional `[memory]`/`playwright` installs, linked `extra` into `/opt/homebrew/bin` or `/usr/local/bin` when writable, and updated login shell RC files.
   - **`agy mcp add --` & Clean Uninstall:** Added the required `--` flag separator for `agy mcp add` across `install.sh`, `install.ps1`, `src/extra/cli.py`, and `src/extra/core/onboard.py`, and extended `src/extra/core/uninstall.py` to remove `# Extra CLI Path` / `.local/bin` entries, `/opt/homebrew/bin/extra` symlinks, and macOS/Linux `GEMINI.md` protocol blocks.

4. **OAuth 2.1 CSRF / Switch Account, OpenAI Plugin Parity & Cloud MCP Validation (`worker.js`, `infra/lambda/handler.py`, `plugin.json`, `privacy-view.tsx`, `redeem-form.tsx`):**
   - **Edge OAuth Hardening:** Added HttpOnly `extra_oauth_csrf` cookie + CSRF token validation on `/oauth/authorize`, `/oauth/logout` + UI "Switch account" support, and cleaner JSON error surfacing in the consent modal.
   - **Cloud Hub & Plugin Alignment:** Added `/mcp/oauth` plugin manifest parity (`.well-known/ai-plugin.json`, `plugin.json`), strict `_validate_cloud_mcp_tool_args` + `_claims_schema` validation, demo sandbox user provisioning, explicit `extra connect --key` persistence (`cli.py`), and updated Privacy Policy personal-data disclosures (`privacy-view.tsx`).

5. **Cloud Relay Keepalive, High-DPI Screenshot Scaling & Harness Polish (`src/extra/relay/client.py`, `src/extra/core/evolution/harness_generator.py`):**
   - **Decoupled Keepalive & Bandwidth Efficiency:** Separated 45s WebSocket transport keepalive pings from 180s device status sync frames and downscaled >1920px screenshots in `_encode_relay_screenshot_jpeg` while preserving physical dimensions for accurate remote click mapping.

---

## 2. Problem / Root-Cause / Solution Matrix (v0.4.6)

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **Companion Frontend (`app/dist/`)** | Fresh one-liner installs exited immediately on `extra station` / `Extra.app` / `Extra.lnk` with missing frontend errors. | `app/dist/` is gitignored and neither `install.sh` nor `install.ps1` downloaded or built it. | Added `package_cockpit_dist.py`, CI release asset `extra-cockpit-dist.zip`, CDN mirror, and shared `ensure_cockpit_dist()` hydration + native GUI error reporting. |
| **Windows Installer (`install.ps1`)** | Aborted mid-install on optional `pip` stderr, failed creating Start Menu shortcut, and wiped existing MCP configs with BOM JSON. | `2>$null` under `ErrorActionPreference = "Stop"`, missing parens on `Join-Path`, and PS6-only `ConvertFrom-Json -AsHashtable`. | Scoped `Continue` on optional pip steps, fixed `Join-Path (...)`, rewrote `Update-McpConfigFile` using `PSCustomObject` + no-BOM UTF-8, and decoupled rules deployment. |
| **macOS/Linux Installer (`install.sh`, `uninstall.py`)** | Failed on clean Macs without CLT, misdetected `$(pwd)` when piped, dropped dotfiles in `tar`, failed `agy mcp add`, and missed PATH. | Unchecked `/usr/bin/git` `xcrun` stub, unguarded `BASH_SOURCE[0]`, `mv *` tar extraction, missing `--` on `agy`, and `.local/bin` omission from macOS `PATH`. | Added `has_working_git()`, `BASH_SOURCE[0]` + `__init__.py` guard, `tar --strip-components=1`, `/opt/homebrew/bin` symlink, `agy --`, and `uninstall.py` parity. |
| **OAuth & Cloud MCP (`worker.js`, `handler.py`)** | OAuth consent lacked CSRF binding and account-switch flow, while Cloud MCP tool inputs/plugin metadata needed stricter alignment. | No CSRF cookie on `/oauth/authorize` or `/oauth/logout`, and incomplete schema/claims validation for `extra_verify_state` and sandbox accounts. | Added `extra_oauth_csrf` + `/oauth/logout`, strict `_validate_cloud_mcp_tool_args`, demo sandbox provisioning, and full `.well-known/ai-plugin.json` parity. |

---

# Extra Release Notes — v0.4.5

**Release Date:** December 10, 2026  
**Release Title:** Hybrid SQLite Memory, Encrypted S3 Vault & Delta Sync, Record-Once $0 Workflows & Cron, Telegram/ntfy Bridge & 3-Tier Alignment  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)

---

## 1. Executive Summary & Major Milestones (v0.4.5)

Version 0.4.5 delivers local-first deterministic workflows, hybrid vector/BM25 SQLite memory, zero-knowledge Cloud Vault backup and cross-device delta sync, unified Telegram/ntfy HITL approvals, and complete 3-tier packaging alignment across the desktop runtime, Cockpit, Cloudflare edge worker, AWS Lambda hub, and website:

1. **Hybrid SQLite + `sqlite-vec` & FTS5 Memory (`src/extra/core/memory/sqlite_store.py`, `src/extra/cli.py`):**
   - **Concurrent Hybrid Recall:** Replaces single-process graph locking with WAL-mode SQLite combining `sqlite-vec` vector similarity (with NumPy cosine fallback) and FTS5 BM25 ranking via Reciprocal Rank Fusion (RRF), plus idempotent legacy Kuzu migration (`extra memory`).
   - **Dashboard Visibility:** Exposes memory migration, backend telemetry, and task session state cleanly inside the Desktop Cockpit (`app/src/services/extraDataService.ts`).

2. **Encrypted S3 Vault & Cross-Device Brain Delta Sync (`src/extra/core/sync/`, `infra/lambda/handler.py`, `src/utils/vault.ts`):**
   - **Client-Side AES-256-GCM E2EE:** Encrypts secrets, workflows, and deliverables before upload (`extra vault unlock` / `extra vault put|get`), keeping cloud storage zero-knowledge.
   - **Tiered Cloud Sync Integrity:** Enforces `100 MB` Cloud Free single-machine backup (`vault/`, `skills/`) vs. `5 GB` Pro Operator cross-device delta replication (`sync/`), with `_SYNC_NOW_LOCK` thread safety, atomic `pushed_hashes.json` writes, non-advancing sequence guards (`sync_upload_failed`), and structured Cockpit error surfacing.

3. **Record-Once `$0` Deterministic Workflows & Persistent Cron (`src/extra/core/workflows/`, `tests/unit/test_workflow_compiler_and_cron.py`):**
   - **Secret-Safe Trace Compilation:** Captures workflows with automatic password-window suppression and PII scrubbing into portable `SKILL.md` + `flow.json` definitions, offline anchor healing, and workspace rollback protection.
   - **Local Cron Execution:** Schedules recurring `$0`-token desktop automation reliably across sleep/DST boundaries with WAL crash recovery.

4. **Unified Telegram & Self-Hosted `ntfy` HITL Bridge + OAuth/Edge Hardening (`infra/lambda/handler.py`, `worker.js`):**
   - **Scoped Out-of-Band Approvals & `/run <slug>`:** Secures mobile HITL approvals and CAPTCHA/2FA handoffs with single-use HMAC callbacks and private ephemeral S3 previews, SSRF-hardened pinned-DNS `ntfy` delivery, Pro-only `/run <workflow-slug>` triggers (with Pro->Free downgrade clamping), and fail-closed BYOK runner gating.
   - **PKCE S256 & Token Scope Isolation:** Enforces RFC 7636 PKCE S256 and blocks OAuth `extra_tok_` escalation onto `/api/vault/*` and `/api/bridge/*` at both Cloudflare Edge (`worker.js`) and AWS Lambda (`handler.py`), while removing legacy PiP (`extra_pip_control`) across active tools and docs.

5. **3-Tier Alignment, Accessibility, SEO/GEO & Full Verification Parity (`src/components/home/pricing.tsx`, `app/src/components/dashboard/`, `scripts/verify_manifests.py`):**
   - **Local Core (`$0 MIT`) · Cloud Free (`$0`) · Pro Operator (`$12/mo` annual / `$19/mo` monthly):** Unified tier boundaries, comparison tables, FAQs + `FAQPage` JSON-LD, cookie consent gating, WCAG AA button/text contrast, and semantic HTML tables.
   - **Cross-Repo Pre-Flight Gate:** Validated across 25 manifest parity checks, 8 distribution asset pairs, full non-E2E Python test suite (`627` passed, `85` skipped platform/live, `0` deselected benchmarks), E2E suite (`3` passed, `1` headless Notepad skip; live GUI verified via Extra MCP), Cockpit (`15/15` Vitest + Vite build), Cloudflare Worker (`28/28` Miniflare + `4/4` unit tests), Moto AWS Lambda/security (`75/75`), and Playwright static-site E2E (`11/11`).

## 2. Problem / Root-Cause / Solution Matrix (v0.4.5)

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **Memory Persistence (`sqlite_store.py`)** | Legacy embedded graph files suffered single-process lock conflicts and lacked native vector + keyword fusion. | Embedded graph DB locking under concurrent Cockpit/daemon reads. | Implemented WAL-mode Hybrid SQLite (`sqlite-vec` + `FTS5` BM25 with RRF) plus idempotent migration (`extra memory`). |
| **Cross-Device Sync (`cloud_sync.py`)** | Workflows and vault objects lacked zero-knowledge E2EE cloud sync, concurrency locking, and tier quota enforcement. | No client-side E2EE envelope or incremental delta cursor, plus race-prone hash cache writes. | Added AES-256-GCM E2EE Vault (`100 MB` Free / `5 GB` Pro), Pro-only `sync/` delta replication, `_SYNC_NOW_LOCK`, atomic hash cache, and sequence non-advance guards. |
| **Deterministic Workflows & Cron (`workflows/`)** | Repetitive multi-app routines burned LLM tokens per turn and lacked remote mobile execution triggers. | Missing secret-scrubbed recorder, portable workflow compiler, and cron/bridge trigger loop. | Shipped Record-Once `$0` workflow capture/replay, offline anchor healing, local cron scheduler, and Pro Telegram `/run <slug>` triggers. |
| **HITL Bridge & Tier Boundaries (`handler.py`, `worker.js`)** | Bridge preferences, downgrade clamping, OAuth scopes, and Cockpit sync error parsing had edge-case drift. | Unlinked BYOK resets returned 404, Pro downgrades left `ntfy`/triggers active, and Cockpit `parseSafeJson` ignored `errors[]`. | Enforced fail-closed BYOK/downgrade clamping, single-use HMAC approvals, `extra_tok_` isolation, and clean `parseSafeJson` / UI tier parity. |

---

# Extra Release Notes — v0.4.4

**Release Date:** December 4, 2026  
**Release Title:** On-Device 3-Tier Privacy Shield, 13-Tool MCP Progressive Disclosure, Action Firewall, Wake Guard, SHA-256 Execution Receipts & QR Connect  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)

---

## 1. Executive Summary & Major Milestones (v0.4.4)

Version 0.4.4 ships a comprehensive security, privacy, token-efficiency, and operator-experience upgrade across Extra Desktop, the local MCP server, the Cockpit dashboard, and the Cloud Relay connector:

- **Zero-Trust Privacy & Ephemeral Media Pipeline (`P0.1`, `P0.3`):** Every screen capture and `distilled_ui` payload runs through an on-device **3-Tier Privacy Shield** (pattern/entropy secret redaction, localized UIA password-mask blur across Win32/macOS/Linux, and configurable sensitive-app blocklists) before cloud LLM exposure, while cloud relay frames move to private ephemeral AWS S3 presigned URLs.
- **13-Tool MCP Progressive Disclosure (`P0.2`):** Added 5 composable profiles (`core`, `browser`, `creative`, `automation`, `verification`). Default `--profile core` binds 13 essential tools (`11` core primitives + `extra_tool_search` and `extra_call_tool`) out of 45 native desktop tools, cutting baseline MCP schema tokens by ~70%.
- **Action Firewall, Snapshot Rollback & SHA-256 Receipts (`P1.1`, `P1.2`):** Screens high-impact operations with a local Action Firewall, captures workspace snapshots restorable via `extra rollback`, and records tamper-evident SHA-256 hash-chained execution receipts.
- **Unattended Wake Guard & 10-Second QR Connect (`P1.3`, `P1.4`):** Keeps sessions awake cleanly during unattended workflows across Windows, macOS, and Linux, and pairs devices in ~10s via `extra connect --qr` with 4-digit Dashboard verification.

---

## 2. Key Highlights & Enhancements

### 1. On-Device 3-Tier Privacy Shield & Private Ephemeral S3 Frames (`P0.1`, `P0.3`)
- **3-Tier Pre-LLM Redaction:** Redacts API keys, tokens, and high-entropy credentials from UIA/text output, masks on-screen password fields before image encoding, and blocks capture inside user-configured sensitive apps with Cockpit Privacy Matrix controls.
- **Private Ephemeral S3 Media Pipeline:** Cloud relay frame uploads use private presigned S3 objects with automatic lifecycle expiration instead of public links.

### 2. Progressive MCP Tool Disclosure (`P0.2` — `src/extra/mcp/tool_profiles.py`)
- **13-Tool Default `--profile core`:** Keeps initial LLM tool-definition overhead lean (`11` core primitives + `extra_tool_search` / `extra_call_tool`) while keeping all 45 tools dynamically discoverable and invocable on demand.

### 3. Action Firewall, 1-Click Rollback, Wake Guard & SHA-256 Receipts (`P1.1–P1.3`)
- **Safety & Auditability:** Gates risky operations with Policy Action Firewall rules, supports 1-click workspace snapshot restore (`extra rollback`), writes SHA-256 chained audit receipts, and exposes Wake Guard + killswitch (`Ctrl+Alt+Esc`) state live in the Cockpit.

### 4. RFC 8628 QR Device Connect (`P1.4` — `extra connect --qr`)
- **Zero-Friction Pairing:** Renders an ANSI QR code in terminal (`extra connect --qr`) linked to a 4-digit Dashboard approval challenge.

---

## 3. Problem / Root-Cause / Solution Matrix

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **MCP Schema Context (`tool_profiles.py`)** | Loading 40+ native tool schemas up front inflated baseline system-prompt token cost. | Monolithic server registration bound every tool regardless of workflow profile. | Added `--profile core` (13 default tools with `extra_tool_search` and `extra_call_tool`) plus 4 specialist profiles. |
| **Screen & UIA Privacy (`privacy_shield`)** | Raw accessibility trees and screenshots could inadvertently expose passwords or secrets to cloud LLMs. | Pipelines transmitted raw pixels and UIA strings without local redaction or app exclusion. | Built the on-device 3-Tier Privacy Shield, masked UIA bounds, blocked-app list, and Cockpit Privacy Matrix UI. |
| **Destructive Actions & Audit Trail** | Unattended workflows lacked pre-mutation recovery snapshots and verifiable audit logs. | Direct execution without workspace checkpointing or chained receipt hashing. | Added Action Firewall policy checks, workspace snapshot rollback (`extra rollback`), and SHA-256 chained JSONL receipts. |
| **Relay Media & Device Onboarding** | Public frame links lacked strict ephemeral access, and headless pairing relied on manual token copy-paste. | Static media exposure and manual credential entry in CLI. | Switched to private ephemeral S3 presigned objects and implemented `extra connect --qr` with 4-digit Dashboard match. |

---

# Extra Release Notes — v0.4.3

**Release Date:** December 2, 2026  
**Release Title:** Cloud Relay Lifecycle Hardening, Cockpit Persistence, CLI-Hub Safety & OAuth 2.1 Compatibility  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)

---

## 1. Executive Summary & Major Milestones (v0.4.3)

Version 0.4.3 strengthens the reliability, security, and state synchronization of the Extra desktop engine, companion cockpit, and remote relay client. It resolves race conditions during relay shutdown and token updates, ensures offline/air-gapped preferences persist accurately across restarts and UI controls, moves blocking tool execution and screenshot uploads off the relay event loop, locks CLI-Hub installations to canonical package names, and tightens OAuth 2.1 / PKCE S256 compatibility for remote ChatGPT and Claude connectors.

---

## 2. Key Highlights & Enhancements

### 1. Relay Lifecycle & Non-Blocking Execution (`src/extra/relay/manager.py`, `src/extra/relay/client.py`)
- **Clean Shutdown & Token Continuity:** Fixed `RelayManager.start()` so updated passkeys and device names are applied cleanly after waiting for an active `stopping` worker to exit, and removed unsafe `loop.stop()` calls during event-loop teardown.
- **Non-Blocking Tool & Media Pipeline:** Offloaded synchronous tool calls, thumbnail generation, and screenshot uploads in `execute_local_tool()` via `asyncio.to_thread`, keeping the WebSocket heartbeat and cancellation listener responsive during long desktop actions.
- **Socket Continuity & Atomic Config Saves:** Routed delayed task responses through the currently active WebSocket connection across reconnects, prevented concurrent temp-file collisions in `save_extra_config()`, and sanitized action IDs on media uploads.

### 2. Sovereign Offline Persistence & Cockpit State Sync (`src/extra/mcp/server.py`, `app/`)
- **Accurate Offline & Shutdown Telemetry:** `_config_sync_endpoint`, `/api/relay/start`, `/api/relay/stop`, and `app/run_app.py` now surface exact `session_stopped`, `persisted`, and transitional relay states (`stopping`, `connecting`, `reconnecting`, `disabled`) instead of masking failed shutdowns or disk write errors.
- **Dashboard & Auth Store Alignment:** Updated `extraDataService.ts`, `useAuthStore.ts`, `DashboardTopBar.tsx`, `IntegrationsView.tsx`, and `SettingsView.tsx` to roll back optimistic offline switches if persistence fails and display accurate transitional relay badges.

### 3. Supply-Chain Hardening in CLI-Hub Installer (`src/extra/fastpath/cli_hub.py`)
- **Strict Package Allowlisting:** Replaced flag-prefix denylisting in `build_safe_install_cmd()` with strict canonical package validation (`^[A-Za-z0-9][A-Za-z0-9._-]*(?:==[A-Za-z0-9._-]+)?$`), blocking untrusted PEP 508 direct URL specs (`@ https://...`), local path injections, and arbitrary pip flags.

### 4. Remote Connector & Installer Parity (`install.sh`, `install.ps1`, `.github/workflows/ci.yml`)
- **OAuth 2.1 S256 & Connection Reliability:** Improved edge connector reliability with strict PKCE `S256` compatibility, duplicate in-flight action protection, and pre-execution cancellation support (`extra_cancel`).
- **Automated Verification & Manifest Sync:** Expanded security, relay lifecycle, and cockpit test coverage (`tests/unit/test_sanitizers_security.py`, `tests/test_relay_and_autostart.py`) alongside automated manifest parity checks (`scripts/verify_manifests.py`) and safe CI diff linting.

---

## 3. Problem / Root-Cause / Solution Matrix

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **Relay Lifecycle (`manager.py`)** | Starting the relay with a new token while a prior worker was stopping dropped the new token; teardown could raise event-loop stop errors. | Token parsing lived inside the `else:` branch when `status == "stopping"`, and `_stop_locked()` called `loop.stop()` mid-await. | Awaited worker join cleanly before parsing tokens/config, eliminated `loop.stop()`, and shortened idle wait loops for sub-second shutdown. |
| **Relay Client (`client.py`)** | Synchronous desktop actions or screenshot uploads stalled heartbeats and cancel frames; concurrent config saves shared a single `.tmp` path. | Sync executors and HTTP uploads ran directly on the async event loop, and `save_extra_config()` wrote to fixed `.tmp` filenames. | Wrapped sync execution and uploads in `asyncio.to_thread()`, tracked the active WebSocket across reconnects, and used unique per-PID atomic temp paths. |
| **Offline Mode & UI (`server.py`, `run_app.py`, `app/`)** | Toggling offline mode could display disconnected UI even when config persistence or worker shutdown returned `202`/`500`. | Local HTTP wrappers and frontend helpers collapsed partial shutdowns and write failures into boolean `true`. | Propagated structured `session_stopped`/`persisted` responses and rolled back UI offline state whenever persistence fails. |
| **CLI-Hub (`cli_hub.py`)** | Untrusted registry `install_cmd` metadata could slip PEP 508 `@ URL` specs or unhandled pip flags past prefix denylisting. | Denylist filtering stripped known flags rather than validating package identifiers. | Switched to a strict canonical package regex allowlist with safe fallback to `cli-anything-<name>`. |

---

# Extra Release Notes — v0.4.2

**Release Date:** November 29, 2026  
**Release Title:** ChatGPT OAuth 2.0 Integration, Headless Relay Daemon, Universal Screen Perception Engine & CLI Key Pairing  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)  

---

## 1. Executive Summary & Major Milestones (v0.4.2)

Version 0.4.2 is a major release bridging Extra directly with the OpenAI ChatGPT ecosystem via standardized OAuth 2.0 authentication and streamable HTTP MCP transport. It eliminates the need for manual API key copying in chat, provides a 100% headless background daemon experience on Windows without intrusive command-prompt windows, overhauls the screen perception pipeline (`distill_screen`) with layout-aware element budgeting and universal canvas detection, and introduces CLI pairing tools (`extra key`, `extra token`) with self-contained Win32 DPAPI decryption.

---

## 2. Key Highlights & Architectural Enhancements

### 1. OpenAI ChatGPT OAuth 2.0 Integration & Streamable HTTP (`manifest.json`, `worker.js`, `extra.yantraos.com`)
- **Native OAuth 2.0 PKCE Flow:** Conforms to RFC 7636 and RFC 8414 OAuth 2.0 Authorization Server Metadata standards. ChatGPT users can link their desktop station with a single click via `https://extra.yantraos.com/oauth/authorize`.
- **`desktop:control` Scope Registration:** Advertises the granular `desktop:control` permission scope for remote computer-use agents, clearly defining execution boundaries for enterprise compliance.
- **Streamable HTTP MCP Transport:** Implements streamable HTTP transport for OpenAI Plugins/Actions, allowing real-time bidirectional desktop automation directly inside ChatGPT conversations.
- **Hardened Edge Onboarding & XSS Protection:** Added light-mode responsive authorization consent UI with strict regex filtering (`/^\/aip\/[a-zA-Z0-9_\-\.]+\/oauth\/callback$/`) and client-side character escaping (`esc()`) to prevent open redirects and DOM-based XSS attacks.

### 2. Fully Headless Windows Relay & Background Daemon (`src/extra/relay/manager.py`, `app/src/utils/appMeta.ts`)
- **Terminal Window Elimination:** Resolved the longstanding Windows issue where connecting to the cloud relay spawned an empty black command prompt (`cmd.exe`/`python.exe`).
- **`pythonw.exe` & Win32 Process Flags:** The daemon manager automatically selects `pythonw.exe` on Windows and launches child worker processes with `CREATE_NO_WINDOW (0x08000000)` and `SW_HIDE (0)`.
- **Persistent Background Operation:** When closing cockpit or launcher windows, the relay continues running safely in the system background without halting active AI automation workflows.

### 3. Universal Screen Perception Engine Overhaul (`src/extra/core/perception/screen_reader.py`, `src/extra/mcp/server.py`)
- **Layout-Aware Rail Budgeting:** Prevents static UI sidebars, navigation bars, and title bars from exhausting the element tree quota. Extra guarantees up to 60% of the interactive budget is allocated to the primary workspace, active document, or canvas.
- **Universal Canvas Gate:** Automatically detects opaque or custom-rendered canvases across graphic software (MS Paint, Canva, Figma) and IDE editors (VS Code Monaco, terminal viewports), stamping normalized coordinate boundaries into distilled UI responses so models never hallucinate missing controls.
- **Unicode PUA & Icon Glyph Filtering:** Strips non-printable Private Use Area (PUA) characters, Nerd Font icons, and UI symbol glyphs (e.g., `\ue000`–`\uf8ff`) that previously corrupted LLM attention and wasted token contexts.
- **Fast Profile Budget Tuning:** Explicitly capped `_fast_click` to 25 interactive elements to guarantee sub-600ms latency SLAs, while preserving 60 elements for standard clicks/typing and 80 for full-screen analysis.

### 4. CLI Key Pairing & Local Credential Discovery (`src/extra/cli.py`)
- **Instant Pairing Commands:** Added `extra key` (with `--json` and `--reveal` flags) and `extra token` commands to let users quickly inspect active keys or pair terminals with remote agents without manual config digging.
- **Inlined Win32 DPAPI Decryption:** Implemented standalone `_dpapi_decrypt()` using `ctypes` and Win32 `CryptUnprotectData`, completely removing dependencies on desktop GUI modules and preventing `ModuleNotFoundError` during headless CLI execution.

### 5. Python Runtime Isolation & Dependency Guard (`app/src-tauri/src/main.rs`, `src/extra/cli.py`)
- **Virtual Environment Prioritization:** The desktop launcher validates the integrity of `%USERPROFILE%\.extra\venv` before spawning daemon workers, verifying PIL and UIA modules to prevent headless crashes when an incompatible global Python interpreter is active.

---

## 3. Problem / Root-Cause / Solution Matrix

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **ChatGPT Pairing** | Manual API token entry in chat was error-prone and flagged as security violation by OpenAI. | Lack of OAuth 2.0 PKCE authorization code flow and RFC 8414 metadata discovery. | Implemented RFC 8414 OAuth 2.0 server with `desktop:control` scope, PKCE S256, and streamable HTTP MCP transport. |
| **Windows Console Window** | Starting cloud relay from desktop app opened an empty black terminal window; closing it killed the relay. | Subprocess spawned standard `python.exe` without headless creation flags on Windows. | Switched process launcher to `pythonw.exe` with Win32 `CREATE_NO_WINDOW (0x08000000)` and `SW_HIDE (0)`. |
| **Screen Reading in Canvas Apps** | Models failed to perceive active canvas or content in apps like Paint, Canva, or complex dashboards. | Linear BFS in accessibility tree filled budget with top toolbar buttons before reaching canvas. | Implemented layout-aware rail budgeting and Universal Canvas Gate in `distill_screen()`. |
| **Garbled Icon Glyphs** | Distilled screen text contained unrenderable symbols and glyphs causing LLM hallucinations. | Icon fonts and custom PUA characters in modern WinUI/Electron apps returned as raw text. | Added regex filter stripping Unicode Private Use Area (`\ue000`–`\uf8ff`, `\U000f0000`–`\U0010ffff`) characters. |
| **`extra key` CLI Crash** | Running `extra key` crashed with `ModuleNotFoundError: No module named 'extra.app'`. | CLI script attempted to import `dpapi_decrypt` from desktop app subpackage not bundled in CLI wheels. | Inlined self-contained `_dpapi_decrypt()` using Win32 `CryptUnprotectData` ctypes wrapper. |
| **OAuth Consent XSS Risk** | OAuth consent page vulnerable to potential DOM-based XSS from malicious query parameters. | Query parameters were rendered directly into DOM `.innerHTML` without character sanitization. | Added `esc()` HTML escaping helper in edge worker and sanitized all dynamic DOM interpolations. |

---

## 4. Test & Verification Metrics

- **Full Ecosystem Regression Suite:** **2,263 passed, 85 skipped, 0 failed** in 71.42s across `extra/tests`.
- **Fast-Click Budget Suite:** 6/6 passed (`test_click_budget.py`).
- **Doctor Diagnostics:** Average screen capture latency 23.8ms, UIA plane responsive (52.1ms), 100% healthy.
- **OAuth 2.0 Compliance:** RFC 8414 metadata endpoint (`/.well-known/oauth-authorization-server`), PKCE S256 code challenge verification, and token exchange verified.

---

# Extra Release Notes — v0.4.1

**Release Date:** November 27, 2026  
**Release Title:** Online License Verification, Fleet Seat Synchronization, POSIX Credential Hardening & Multi-Tier Cloud Watchdog  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)  

---

## 1. Executive Summary & Major Milestones (v0.4.1)

Version 0.4.1 is a core security, fleet management, and cloud infrastructure release. It introduces online server-side license verification with deterministic hardware-bound machine IDs, adds atomic concurrency control and inventory validation to voucher redemption, enforces fleet pairing boundaries with live seat deallocation on unpair, integrates a multi-tier client and server watchdog auto-recovery system, hardens local credential storage permissions on POSIX hosts, and aligns feature documentation with the open-source MIT engine.

---

## 2. Key Highlights & Architectural Enhancements

### 1. Online Server-Verified License Engine (`src/extra/cli.py`, `src/extra/relay/client.py`)
- **Online Cryptographic Attestation:** Deprecated offline format-only validation checks. Every invocation of `extra --license <KEY>` or `extra license <KEY>` validates against `POST https://extra.yantraos.com/api/license/verify` backed by persistent partner redemption registries.
- **Strict Key Rejection:** Unissued or forged license keys are rejected with HTTP 404 (`exit code 1`).
- **Deterministic Station Identifiers:** Generates stable hardware-bound station identifiers (`dev_<sha256>`) based on platform hardware UUID and system hostname, preventing duplicate seat consumption across CLI sessions.

### 2. Voucher Inventory Validation & Atomic Concurrency Control (`worker.js`, `handler.py`)
- **Pre-Proxy Whitelist Enforcement:** Cloudflare Edge Worker (`worker.js`) and AWS Lambda origin enforce pre-proxy code validation against authoritative voucher inventory and promotional codes.
- **Atomic Concurrency Control:** Added DynamoDB `ConditionExpression="attribute_not_exists(code)"` to eliminate race conditions and prevent double-redemptions during concurrent requests.
- **$O(1)$ Partition Key Lookups:** Replaced unbounded table scans with high-speed key-pointer lookups (`KEY#<license_key>`), preventing denial-of-service degradation.
- **Edge Burst Rate Limiting:** Implemented in-memory rate limiting (20 requests/minute per client IP) on redemption and verification routes.

### 3. Fleet Pairing Enforcement & Device Seat Synchronization (`handler.py`, `src/extra/relay/client.py`)
- **Enforced Fleet Boundaries:** Free accounts are capped at 1 paired desktop station; Pro accounts support up to 5 concurrent stations across WebSocket `$connect`, `/api/auth/pair-device`, and `/api/license/verify`.
- **Dynamic Seat Release on Unpair:** Decommissioning or unpairing a machine via `POST /api/auth/unpair-device` immediately decrements active seat allocation in the license registry, allowing seamless station decommissioning and migration.

### 4. Cloud Relay Quota & Remote Bridge Gating (`handler.py`, `worker.js`)
- **Cloud Relay Action Quota:** Enforces 100 free cloud relay actions per month for standard accounts and unlimited (999,999) actions for Pro accounts.
- **Remote Bridge Paywall:** Gated `/api/action/*` REST endpoints and ChatGPT OAuth MCP connections behind `plan == "pro"`.

### 5. Multi-Tier Watchdog & Auto-Recovery Architecture (`stall_breaker.py`, `client.py`, `handler.py`)
- **Local Client Watchdog:** Perceptual hash diffing (`StallBreaker`) with 2-strike runaway actuation detection, 20s WebSocket heartbeat pings, and daemon supervisor (`RelayManager`), inspectable via `extra watchdog`.
- **Server-Side Pro Auto-Recovery:** Heartbeat telemetry tracks live station state (`watchdog_armed`, `last_seen`). When dispatching tools to Pro accounts, the server prunes stale sockets and executes a 5-second automatic reconnect recovery hold to seamlessly survive transient network drops and machine sleep/wake events.

### 6. Local Credential Hardening & PII Protection (`src/extra/relay/client.py`, `handler.py`)
- **POSIX Permission Hardening:** Local credentials in `~/.extra/config.json` are written with strict `0o600` permissions (`0o700` on `~/.extra/` directory) on Linux and macOS hosts.
- **Email Masking:** Sensitive email addresses returned by license verification endpoints are automatically masked (`b***3@gmail.com`).

### 7. Feature Matrix & Documentation Alignment (`pricing.tsx`, `billing-tab.tsx`)
- Clarified that Zero-Stall Visual Fastpaths (`src/extra/fastpath/`) are available in the open-source MIT core for all users (Free + Pro).
- Updated pricing callouts and billing tabs to accurately reflect Cloud Watchdog auto-recovery and 5-machine fleet pairing.

---

## 3. Problem / Root-Cause / Solution Matrix

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **CLI License Validation** | `extra --license` accepted arbitrary forged keys offline without server checks. | Client only checked format length and prefix, saving `plan: "pro"` locally. | Enforced online verification against `POST /api/license/verify`; rejects invalid keys with exit code 1. |
| **Voucher Redemption** | Arbitrary voucher codes could be accepted; concurrent requests risked double-minting. | Missing voucher inventory whitelist and missing DynamoDB conditional check expressions. | Added inventory whitelist at Edge + Lambda; enforced `attribute_not_exists(code)` on write. |
| **Fleet Seat Allocation** | Fleet limits were unenforced; unpairing a device did not decrement license seat count. | Missing seat count bounds on WebSocket connection and missing unpair synchronization logic. | Gated fleet at 1 (Free) / 5 (Pro); synchronized `/api/auth/unpair-device` with license registry. |
| **Table Scan Scalability** | `/api/license/verify` performed full DynamoDB table scans on invalid keys. | Secondary index lacked partition key mapping for arbitrary verification lookups. | Generated `KEY#<license_key>` pointer records enabling instant $O(1)$ lookups without scanning. |
| **Local Config Security** | `~/.extra/config.json` was created with default `0644` file permissions on POSIX hosts. | Standard `json.dump` writes without explicit file mode flags. | Implemented `save_extra_config()` enforcing `0o600` permissions on config files and `0o700` on directories. |
| **Website Feature Matrix** | Website listed Fastpaths as Pro-only, causing discrepancy with open MIT repository. | Marketing copy conflated cloud relay fastpaths with local open-source computer-use modules. | Aligned matrix to show Zero-Stall Fastpaths as Free + Pro, clarifying Cloud Watchdog as Pro. |

---

## 4. Test & Verification Metrics

- **Live Production End-to-End Suite:** 100% passed across Cloudflare Edge and AWS Lambda origin.
- **Comprehensive Unit & License Test Suite:** 6/6 passed (`test_license_and_watchdog.py`).
- **Full Ecosystem Regression Suite:** **2,272 passed, 85 skipped, 0 failed** in 66.50s across `extra/tests`.
- **System Doctor Diagnostics:** Screen capture latency 24.9ms, UIA plane responsive (114.2ms), KùzuDB graph connected, SAC compliant.
- **Security Audit Coverage:** 6/6 security findings fully remediated and verified.

---

# Extra Release Notes — v0.4.0

**Release Date:** November 26, 2026  
**Release Title:** Win32 UIPI Barrier Guard, Administrator UAC Elevation, Relay Tool Allowlist Restoration & Cryptographic Installer Attestation  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)  

---

## 1. Executive Summary & Major Milestones (v0.4.0)

Version 0.4.0 is a major reliability, security, and operator experience release. It directly addresses real-world user feedback regarding Windows User Interface Privilege Isolation (UIPI) barriers, restores essential desktop control tools over remote ChatGPT relays, introduces official cryptographic installer hash attestation for Microsoft Defender SmartScreen compliance, and hardens the local REST control plane and Cloudflare edge gateway against unauthorized access.

---

## 2. Key Highlights & Architectural Enhancements

### 1. Win32 UIPI Barrier Guard & Token Elevation Detection (`src/extra/core/platform/windows/uipi.py`, `server.py`)
- **Proactive Integrity Inspection:** Extra now detects when target application windows are running with elevated Administrator privileges (High Integrity) while Extra is running as a standard user (Medium Integrity).
- **64-bit ctypes Safety:** Implements explicit 64-bit Win32 prototypes (`kernel32.GetCurrentProcess.restype = wintypes.HANDLE`), preventing integer conversion overflows on 64-bit Windows architectures.
- **Actionable Operator Feedback:** Intercepts silent click and keystroke drops caused by Windows UIPI when interacting with elevated applications (such as Task Manager, ERPs, or `EMP.exe`). Instead of burning LLM token loops on failed actuation retries, Extra returns a clear diagnostic advisory:
  > *"Target window is elevated (Administrator / UIPI). Launch Extra with `extra elevate connect` or run your terminal as Administrator."*

### 2. Native Windows UAC Elevation CLI (`src/extra/cli.py`)
- **First-Class Elevation Commands:** Added `extra elevate [command]` and `extra --elevate` commands to cleanly spawn an elevated Administrator console via Win32 `ShellExecuteW("runas")`.
- **Hardened Parameter Escaping:** Formats command line arguments using standard `subprocess.list2cmdline` escaping to guarantee parameters with spaces, quotation marks, or flags are preserved without splitting.

### 3. Restored Essential Tools in Default Cloud Relay (`src/extra/relay/client.py`)
- **Application Launching (`extra_launch`):** Restored to `DEFAULT_ALLOWED_RELAY_TOOLS`, allowing ChatGPT and remote AI models to launch requested desktop apps visibly on glass.
- **Universal Modal Confirmation (`extra_confirm_modal`):** Restored to default allowlist, enabling AI agents to confirm dialog popups, dismissal gates, and file saves cleanly.
- **Hardened Remote Perimeter:** Maintained strict permanent blocking of dangerous tools (`extra_execute_bridge`, `extra_harness_run`), ensuring arbitrary shell execution cannot be dispatched over remote relays.

### 4. Official SHA-256 Installer Attestation (`extra.yantraos.com/src/components/install-modal.tsx`)
- **SmartScreen Verification Guide:** Directly addresses user inquiries regarding unsigned binary warnings from Microsoft Defender SmartScreen on `ExtraApp-Setup.exe`.
- **One-Click Cryptographic Verification:** Displays the authoritative SHA-256 checksum directly below the Windows installer download link with copy-to-clipboard and PowerShell `Get-FileHash` instructions.

### 5. Loopback REST Control Plane & Edge Gateway Hardening (`run_app.py`, `worker.js`)
- **Authorized Client Verification:** Gated `GET /api/extra/config`, `POST /api/extra/config`, and `POST /api/clients/configure` behind `_is_authorized_client()`, requiring local session tokens or bearer authorization.
- **Query Parameter Secret Scrubbing:** Rewrites relay keys into `Authorization: Bearer` and `x-relay-key` HTTP headers, preventing token exposure in upstream AWS API Gateway URL access logs.

---

## 3. Problem / Root-Cause / Solution Matrix

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **Win32 UIPI Actuation** | ChatGPT clicks had no effect in elevated apps (e.g. `EMP.exe` with Elevated: Yes). | Windows UIPI silently drops hardware input messages sent from Medium to High integrity processes. | Implemented `TokenElevation` inspection in `uipi.py`; intercepts silent click drops and provides explicit elevation guidance. |
| **Cloud Relay Execution** | ChatGPT reported: *"Remote tool execution rejected: 'extra_launch' is not in ALLOWED_RELAY_TOOLS"*. | `extra_launch` and `extra_confirm_modal` were over-conservatively removed from the default relay list. | Restored both tools to `DEFAULT_ALLOWED_RELAY_TOOLS` in `client.py` while keeping dangerous bridge/harness tools strictly barred. |
| **Windows SmartScreen** | Windows Defender SmartScreen blocked `ExtraApp-Setup.exe` with `NotSigned` status. | Installer executable is not yet Authenticode signed with an EV certificate. | Added authoritative SHA-256 checksum display and PowerShell `Get-FileHash` guide directly in the website install modal. |
| **Local Config API** | `POST /api/extra/config` allowed loopback callers to overwrite `config.json` without credentials. | Route handler lacked `_is_authorized_client()` verification call present on other sensitive endpoints. | Enforced `self._is_authorized_client()` check on both GET and POST config routes, returning 401 Unauthorized if missing. |
| **UAC Elevation Quoting** | Arguments with spaces were split into separate tokens when elevated via UAC. | `relaunch_elevated` used unescaped `" ".join(sys.argv[1:])`. | Updated to `subprocess.list2cmdline(params_list)` for robust Win32 argument escaping. |
| **Edge Relay Proxy** | Upstream AWS Lambda relay query strings contained long-lived authentication keys. | `worker.js` set `targetUrl.searchParams.set("key", token)`. | Promoted keys to `Authorization: Bearer` and `x-relay-key` headers; deleted query parameters before forwarding. |

---

## 4. Test & Verification Metrics

- **Comprehensive Security & UIPI Test Suite:** 62 passed in 2.43s (`test_security_hardening.py`, `test_security_phase1.py`, `test_security_phase2.py`, `test_security_phase3.py`, `test_windows_uipi.py`, `test_windows_shell_args.py`, `test_security_phase4.py`, `test_security_web_gateway_phase2.py`, `test_security_payment_phase1.py`).
- **Full Ecosystem Regression Suite:** 2,253 passed, 85 skipped, 0 failed in 65.41s across `extra/tests`.
- **System Doctor Diagnostics:** Screen capture latency 22.9ms, UIA plane responsive (51.2ms), KùzuDB graph connected, SAC compliant.
- **Pre-Release Security Audit:** Run 5 completed with 29 coverage units valid and all 3 code findings patched and verified.

---

# Extra Release Notes — v0.3.9

**Release Date:** November 25, 2026  
**Release Title:** Pro Lifetime Partner Activation, Native CLI License Engine & Edge Gateway Synchronization  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)  

---

## 1. Executive Summary & Major Milestones (v0.3.9)

Version 0.3.9 introduces official Pro Lifetime Partner tier redemption and entitlements across the entire Extra ecosystem. This release delivers cryptographic license key generation, idempotent voucher redemption with single-use abuse protection, native terminal-based license activation (`extra --license` and `extra license`), full edge routing synchronization across Cloudflare Workers and AWS Lambda, and an integrated lifetime entitlement card within the operator billing cockpit.

---

## 2. Key Highlights & Architectural Enhancements

### 1. Pro Lifetime Partner Voucher Engine (`extra.yantraos.com`)
- **Authoritative Voucher Inventory:** Pre-seeded with 1,000 unique cryptographic partner voucher codes with instant format validation.
- **Strict Single-Use Enforcement:** Enforces atomic database locking (`extra_voucher_redemptions`) to guarantee that each voucher code can only be activated by a single account.
- **Idempotent Purchaser Recovery:** Allows purchasers to retrieve their existing active license key at any time by re-entering their code and email, preventing lost keys without burning new inventory.
- **Automated Transactional Dispatch:** Sends comprehensive onboarding documentation, activation scripts, and license credentials via Amazon SES upon successful redemption.

### 2. Native CLI License Activation Architecture (`src/extra/cli.py`)
- **First-Class License Flags:** Added top-level `--license <KEY>` flag and dedicated `extra license <KEY>` subcommands to the Extra CLI engine.
- **Entitlement Inspection:** Added `extra license --status` for real-time local station auditing:
  - Plan: `Pro Lifetime (Unmetered Autonomous Actions)`
  - Status: `ACTIVE & VERIFIED`
  - Limits: `UNMETERED / UNLIMITED`
- **Zero-Stall Local Storage:** Persists license key cryptographic state to `~/.extra/config.json`, instantly unlocking unmetered autonomous computer-use actions, fast-paths, and MCP tools locally.

### 3. Operator Billing Cockpit & Lifetime Cards (`src/components/dashboard/tabs/billing-tab.tsx`)
- **Dedicated Lifetime Badge:** Automatically detects Pro Lifetime entitlements and elevates the operator status from standard monthly subscriptions to permanent unmetered lifetime status.
- **Interactive License Hub:** One-click copy for both raw license keys and terminal activation commands (`extra --license <KEY>`).
- **Seamless Redemption Access:** Embedded partner voucher claiming banner for free-tier users to easily upgrade.

### 4. Edge Proxy Alignment & Reliability
- **Gateway Proxy Optimization:** Synchronized Cloudflare Worker edge routes (`worker.js`) with AWS API Gateway Lambda backend (`extra-mcp-hub`).
- **Normalized Error Handling:** Prevented preflight CORS drops and client-side `Failed to fetch` exceptions during network handshakes.

---

## 3. Problem / Root-Cause / Solution Matrix

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **Voucher Redemption** | Duplicate redemption allowed the same voucher code to activate multiple accounts. | Initial redemption logic lacked atomic single-use locking in the persistent datastore. | Added atomic single-use locking in DynamoDB and KV; enforces email mismatch rejection with 400 Bad Request. |
| **CLI License Management** | Running `extra --license <KEY>` failed with `invalid choice: '<KEY>'`. | CLI ArgumentParser was missing top-level `--license` argument definition and `license` subcommands. | Added `--license` flag and `license` subcommands in `src/extra/cli.py`, with support for `--status` inspection. |
| **Edge Gateway Routing** | Redemption form occasionally threw client-side `Failed to fetch`. | Redundant conflicting route declarations in Cloudflare Worker and API Gateway preflight handling. | Aligned Cloudflare Worker edge proxy routing directly to AWS Lambda with universal CORS preflight headers. |
| **Billing Cockpit** | Redeemed lifetime operators still saw standard monthly upgrade cards. | Dashboard lacked dedicated lifetime license state modeling in billing tab. | Implemented interactive Lifetime License card in `billing-tab.tsx` with instant copy shortcuts. |

---

## 4. Test & Verification Metrics

- **Unit & Integration Suite:** 2,237 passed, 85 skipped, 0 failed (77.66s).
- **System Doctor Diagnostics:** 35.6ms screen capture latency, Win32 UIA plane operational, SAC compliant.
- **Empirical Hardware Reproduction:** 100% verified across Win32, Wayland/X11, and macOS Apple Silicon actuators.

---

# Extra Release Notes — v0.3.8

**Release Date:** November 24, 2026  
**Release Title:** Supply-Chain Security Hardening, Zero Code Scanning Baseline & Glama Ecosystem Integration  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)  

---

## 1. Executive Summary & Major Milestones (v0.3.8)

Version 0.3.8 establishes a pristine security and supply-chain baseline for the entire Extra ecosystem. This release achieves a flawless **0 open security alerts** across GitHub Code Scanning, enforces OpenSSF Scorecard least-privilege token permissions and immutable commit-SHA dependency pinning across all automated workflows, standardizes repository packaging manifests, resolves Apple Silicon macOS CI runner queue contention, and integrates official Glama MCP registry verification.

---

## 2. Key Highlights & Architectural Enhancements

### 1. OpenSSF Scorecard & Supply-Chain Security Hardening (`.github/workflows/`)
- **Top-Level Least-Privilege Permissions:** Enforced global `permissions: contents: read` declarations across all GitHub Actions workflows, eliminating unconstrained token defaults.
- **Immutable Commit-SHA Action Pinning:** Pinned all GitHub Actions (including `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1`) to full 40-character commit hashes to neutralize supply-chain tag mutation attacks.
- **Job-Level Token Scope Minimization:** Removed unnecessary `actions: write` permissions from packaging workflows (`publish-pypi.yml`), relying on automated artifact retention policies (`retention-days: 1`) rather than elevated API credentials.
- **Zero Open Code Scanning Alerts:** Formally closed and verified all historical CodeQL SAST and OpenSSF Scorecard alerts on GitHub Code Scanning (0 open alerts).

### 2. Clean Repository Packaging & Build Hygiene
- **Distribution Manifest Cleanup:** Pruned extraneous local development configs and non-client packaging files from root distribution manifests, ensuring lightweight and focused package releases.
- **Strict Repository Hygiene:** Enforced Section 12 Repository Hygiene boundaries in `.gitignore` to prevent transient build artifacts or local configs from being tracked.

### 3. Apple Silicon macOS CI Runner Optimization (`.github/workflows/ci.yml`)
- **Serialized Runner Concurrency:** Configured `max-parallel: 1` on macOS test matrices to eliminate hosted Apple Silicon runner queue starvation and 15-minute queue timeout cancellations.
- **Deterministic Green CI:** Verified 100% passing test suite across Python 3.12 and 3.13 on `macos-latest` M1/arm64 runners.

### 4. Glama MCP Registry & Ecosystem Verification (`server.json`, `README.md`)
- **Official Glama Badge:** Integrated live quality score and verification badges into `README.md` linked to the canonical Glama MCP server listing.
- **Standardized MCP Identifier:** Established `io.github.AIYantra/extra` as the official canonical registry name across ecosystem manifests.

---

## 3. Problem / Root-Cause / Solution Matrix

| Component | Problem | Root Cause | Permanent Solution |
| :--- | :--- | :--- | :--- |
| **GitHub Actions Security** | Scorecard reported 4 high-severity Code Scanning alerts for token permissions and unpinned actions. | Missing top-level permission blocks and unpinned `@v4` tags in `macos-e2e.yml` and `publish-pypi.yml`. | Added `permissions: contents: read`, pinned all actions to immutable commit SHAs, and eliminated `actions: write`. |
| **macOS CI Reliability** | macOS Python 3.12/3.13 test runs timed out after 15 minutes and were cancelled. | GitHub Actions limits concurrent Apple Silicon hosted runners; parallel execution exhausted available queue slots. | Added `max-parallel: 1` to sequence macOS jobs safely, yielding sub-2.5m run times and zero queue starvation. |
| **Repository Packaging** | Non-client development configuration files were present in the root working tree. | Legacy development configuration manifests were retained in the repository root. | Cleaned root directory structure and enforced distribution ignore rules in `.gitignore`. |
| **Registry Discoverability** | MCP community directories required backlink verification for prioritization. | Missing canonical Glama score badge in repository documentation. | Added official Glama score badge to `README.md` and updated upstream directory listings. |

---

## 4. Test & Verification Metrics

- **Unit & Integration Suite:** 2,235 passed, 85 skipped, 0 failed (75.27s).
- **Extra Doctor Hardware Diagnostics:** Screen capture verified at 32.4ms (< 35ms), UIA accessibility plane responsive (14 elements in 53ms), 72 skills operational.
- **Supply-Chain Security:** OpenSSF Scorecard: PASSED (36s) | CodeQL SAST: PASSED (1m 21s) | Code Scanning Alerts: **0 Open**.

---

# Extra Release Notes — v0.3.7

**Release Date:** November 20, 2026  
**Release Title:** Multi-Phase Control-Plane Security Hardening, Strict Cloud Relay Air-Gap Isolation, Workspace Filesystem Containment & RFC 7636 PKCE Edge Defense  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)  

---

## 1. Executive Summary & Major Milestones (v0.3.7)

Version 0.3.7 delivers an enterprise-grade security audit and architectural hardening release across the entire Extra ecosystem. This milestone enforces strict authentication on local daemon control planes, implements uncompromising network air-gap isolation on the cloud relay, guarantees directory workspace containment and dotfile protection against unintended destruction, enforces RFC 7636 PKCE on Edge OAuth endpoints, and restores 100% green status across all cross-platform CI matrix platforms.

### Key Highlights:

1. **Local Control-Plane & Authentication Hardening (`src/extra/cli.py`, `src/extra/mcp/server.py`):**
   - **Mandatory Bearer Authentication Middleware:** Local HTTP endpoints (`/api/*`, `/healthz`, `/doctor`, `/version`, `/metrics`) now enforce cryptographic Bearer token validation matching the daemon session secret (`--auth-token`).
   - **Strict DNS Rebinding Defense:** Enforced strict Host header validation across loopback interfaces (`127.0.0.1:*`, `localhost:*`, `[::1]:*`), neutralizing cross-origin DNS rebinding attacks from web browsers.
   - **Cryptographic Anti-CSRF State Tokens:** WebSocket control handshakes and IPC connections mandate single-use, URL-safe entropy tokens (`secrets.token_urlsafe(32)`), thwarting unauthorized cross-site command injection.
   - **Browser Process Launch Argument Injection Defense:** Enforced `--` parameter termination and strict scheme checking (`http://`, `https://`) on browser process launches across Edge, Chrome, and Chromium, preventing command-line argument hijacking (e.g., `--disable-web-security`, `--remote-debugging-port`).

2. **Cloud Relay Isolation & Air-Gap Defense (`src/extra/relay/`, companion station):**
   - **Dangerous Execution Tool Exclusion:** Permanently banned arbitrary local code execution tools (`extra_execute_bridge`, `extra_harness_run`) from cloud relay dispatch. Even with valid relay credentials, remote actuation cannot execute arbitrary local scripts.
   - **Deterministic Air-Gap Loop Interruption:** Toggling offline actively signals a thread-safe `stop_event`, breaking lingering retry loops and immediately severing all active WebSocket connections. Empty or cleared passkeys immediately drop connection attempts without background retries.
   - **Offline-to-Online Toggle Race Condition Elimination:** Resolved a race condition in `telemetryClient.ts` and `extraDataService.ts` that caused companion UI toggles to become trapped in "Cloud Relay is reconnecting in background...".

3. **Workspace Filesystem Containment & Command Safety (`src/extra/fastpath/fs.py`, `src/extra/core/geometry.py`):**
   - **Drive Root & Home Directory Containment:** Explicitly blocked batch operations (`extra_fs_batch`) from targeting bare drive roots (`C:\`, `/`) and user home directory roots, preventing accidental disk-wide modifications.
   - **Sensitive Dotfile Guard:** Hardened `create_tree` and `batch_rename` to prohibit creating, moving, or overwriting critical system and configuration dotfiles (`.git`, `.ssh`, `.bashrc`, `.env`).
   - **Gated Raw Shell Bridge:** The raw PowerShell / bash execution bridge is strictly gated behind the explicit environment variable `EXTRA_ENABLE_RAW_SHELL_BRIDGE=1`.
   - **CLI Harness Whitelist:** Restricted CLI harness execution strictly to pre-registered, vetted tools (`ALLOWED_HARNESSES`).
   - **Session 0 Desktop Isolation Guard:** Added active session verification in `geometry.py`, preventing capture crashes when Extra runs under non-interactive Windows services.

4. **Edge Worker & OAuth Pipeline Hardening (`worker.js`, `extra.yantraos.com`):**
   - **HTTPS S3 REST Origin Fallback:** Replaced plain HTTP S3 bucket fallbacks with secure, encrypted HTTPS REST endpoints for static asset delivery.
   - **Purged Backdoor Review Tokens:** Completely removed legacy reviewer bypass tokens (`auth_chatgpt_reviewer`).
   - **RFC 7636 PKCE Enforcement:** Mandated `code_challenge` (S256) and `code_verifier` across all `/oauth/authorize` and `/oauth/token` transactions.
   - **RFC 7009 Token Revocation:** Implemented the standard `/oauth/revoke` endpoint for immediate credential invalidation.
   - **Context-Aware HTML Escaping:** Sanitized all server-rendered OAuth consent and login templates with `escapeHtml()` and `sanitizeHref()`, eliminating reflected XSS attack vectors.
   - **S3 Signed URL Credential Stripping:** Stripped query string authorization tokens from telemetry and redirect logs.

5. **Cross-Platform Hermetic CI & Full Test Suite Parity:**
   - **2,274 Unit & Integration Tests Passing:** Executed full local and CI test suites with zero failures.
   - **Cross-Platform Import Isolation:** Gated Windows-specific autostart modules behind `sys.platform == 'win32'` checks, eliminating Win32 C-extension import crashes on Linux and macOS runners.
   - **100% Green Matrix CI:** All 9 cross-platform matrix runners on GitHub Actions (Ubuntu, macOS, Windows across Python 3.11, 3.12, and 3.13) passed alongside CodeQL SAST and OpenSSF Scorecard supply-chain security scans.

---

# Extra Release Notes — v0.3.6

**Release Date:** November 12, 2026  
**Release Title:** Dynamic In-App Auto-Update Pipeline, Windows 11 Smart App Control (SAC) Signed Runtime, macOS Gatekeeper Quarantine Stripping & MCP Streamable HTTP Transport Security Hardening  
**Target Systems:** Windows 10/11 (x64 / ARM64), macOS 12.3+ (Apple Silicon / Intel), Linux (KDE Plasma, GNOME, wlroots, X11)  

---

## 1. Executive Summary & Major Milestones (v0.3.6)

Version 0.3.6 addresses critical operating system trust and runtime lifecycle barriers, permanently resolving Windows 11 Smart App Control (SAC) blocks on consumer and enterprise editions, stripping macOS Gatekeeper quarantine flags, introducing a dynamic bidirectional version synchronization bus, and enabling seamless 1-click in-app self-updating directly from the Extra Desktop companion station.

### Key Highlights:

1. **Universal Windows 11 Smart App Control (SAC) Signed Runtime Architecture (`app/run_app.py`, `install.ps1`):**
   - **Deprecated Unsigned Binary Compilation:** Completely eliminated ad-hoc local compilation of `Extra.exe` via `csc.exe`, which triggered aggressive Microsoft Smart App Control (SAC) blocks on Windows 11 22H2+ systems.
   - **Signed Python Runtime Execution:** Start Menu and Desktop shortcuts now route directly through `pythonw.exe`—digitally signed by the Python Software Foundation and Microsoft Authenticode—launching `run_app.py` directly with zero terminal flicker, zero console windows, and full native tray/window icon styling.
   - **Automated Legacy Binary Purging:** `run_app.py`, `install.ps1`, and `cli.py` automatically detect, kill, and delete legacy unsigned `Extra.exe` binaries and repair orphaned `.lnk` shortcuts across Start Menu and Desktop folders on startup.

2. **Dynamic In-App Self-Updating Pipeline (`app/src/`, `app/run_app.py`):**
   - **Bidirectional Version Synchronization:** Replaced static version constants with live runtime discovery (`/api/extra/version` and `/api/extra/update`). The desktop frontend and dashboard sidebar dynamically reflect the true installed engine version in real-time.
   - **1-Click In-App Update Engine:** Added the "Update Now" button in About › Updates. Triggering an update dispatches the official signed installer in the background (`/api/extra/update/perform`), polls for installation completion, and automatically reloads the companion station with zero user friction.
   - **Edge Manifest Synchronization (`api/version.json`):** Synchronized the Cloudflare edge version manifest and bypassed local cache latency when explicitly requesting update checks.

3. **macOS Gatekeeper Quarantine Stripping & Privacy Diagnostics (`install.sh`, `cli.py`):**
   - **Automated Quarantine Attribute Stripping:** `install.sh` automatically strips `com.apple.quarantine` extended attributes from `$HOME/.extra` and `$HOME/Applications/Extra.app`, preventing Gatekeeper "unverified developer" warning modals.
   - **Comprehensive Permission Diagnostics:** `extra doctor` verifies and guides setup for macOS Accessibility (`AXIsProcessTrustedWithOptions`) and Screen Recording (`CGPreflightScreenCaptureAccess`) with direct URI launch shortcuts.

4. **MCP Streamable HTTP Transport Security Hardening (`src/extra/mcp/server.py`, `tests/`):**
   - **DNS Rebinding Protection Parity:** Hardened MCP SDK `TransportSecurityMiddleware` by ensuring `testserver`, `localhost`, `127.0.0.1`, `[::1]`, and wildcard port patterns (`:*`) are universally populated across `allowed_hosts` in both `create_unified_mcp_app` and `run_sse_server`.
   - **Full Matrix CI Green:** Resolved Starlette `TestClient` HTTP 421 ("Invalid Host header: testserver") mismatch, restoring 100% passing tests across Windows, macOS, and Linux runners on Python 3.11, 3.12, and 3.13.

---

# Extra Release Notes — v0.3.5

**Release Date:** November 7, 2026  
**Release Title:** Cloudflare Worker MCP Stream Optimization (RFC 9728), OpenAI DestructiveHint Compliance, Zero-Setup Reviewer Sandbox & Full Ecosystem Version Parity  
**Target Systems:** Linux (KDE Plasma, GNOME, wlroots, X11), Windows 10/11 (x64 / ARM64), macOS (Apple Silicon / Intel)  

---

## 1. Executive Summary & Major Milestones (v0.3.5)

Version 0.3.5 delivers key cloud infrastructure reliability, OpenAI Custom Actions compliance, and synchronized installer telemetry across the entire Extra ecosystem.

### Key Highlights:

1. **Cloudflare Worker MCP Body Stream Fix & RFC 9728 Auth Header (`worker.js`):**
   - Eliminated Cloudflare 1101 Worker exceptions by cloning request bodies prior to dual-pass JSON inspection.
   - Added standard RFC 9728 compliant `WWW-Authenticate: Bearer` challenge headers on unauthorized MCP endpoints.

2. **OpenAI ChatGPT Custom Actions Compliance (`mcp/server.py`):**
   - Configured explicit `destructiveHint: true` metadata on actuation and hardware injection tools to satisfy OpenAI GPT store submission security guidelines.

3. **Dynamic Reviewer Sandbox & Zero-Setup Evaluation (`extra.yantraos.com`):**
   - Integrated zero-setup cloud reviewer sandbox for rapid validation of remote desktop automation capabilities without hardware provisioning.

4. **Synchronized Multi-Platform Installer Telemetry & Parity:**
   - Unified installer beacons across `install.ps1` (Windows) and `install.sh` (macOS/Linux).
   - Reconciled package manifests across PyPI (`extra-desktop`), npm (`@yantraos/extra-desktop`), Homebrew Formula, Glama, Smithery, and Model Context Protocol registries.

5. **Live-Browser Form-Fill Speed (EXTRA_FORM_FILL_SPEED_RFC):**
   - New `extra_form_fill(fields, submit=False)` 1-turn tool: CDP attach to the user's running Edge/Chrome with native input/change events (no-submit default; guided relaunch error when no endpoint answers, never blind clicks).
   - `extra_browser(..., target="sandbox"|"live")`: live-tab DOM actions (navigate/content/click/fill/eval/screenshot/settle) over the same attach path; sandbox default preserves existing behavior.
   - Fast click profile (`profile="fast"` on `extra_click` + batch `click`): cursor jump + 10ms dwell, zeroed reaction delays, single-capture verify, capped fast distill (`interactive_only`, fetch cap 60, no vision/work-surface parsing).
   - Subtask compiler routes `fill form ...` intents to one attach+fill batch (`browser_fill` action in `extra_batch_actions`).
   - Optional `playwright` dependency (`pip install "extra-desktop[livebrowser]"`); guarded import keeps the core lean when absent.

---

# Extra Release Notes — v0.3.4

**Release Date:** October 25, 2026  
**Release Title:** Full Native S3 Screenshot Dual-Plane Streaming, Universal Console & Terminal Buffer Synthesis, Sub-30s Autonomous Speedruns & Communications Fast-Path  
**Target Systems:** Linux (KDE Plasma, GNOME, wlroots, X11), Windows 10/11 (x64 / ARM64), macOS (Apple Silicon / Intel)  

---

## 1. Executive Summary & Major Milestones (v0.3.4)

Version 0.3.4 brings comprehensive perception, stability, and speed enhancements to Project Extra, resolving cloud vision resolution limits and terminal buffer truncation while establishing sub-30s autonomous execution milestones.

### Key Highlights:

1. **Dual-Plane S3 Full Native-Resolution Screenshot Pipeline (`relay/client.py`, `lambda/handler.py`):**
   - **Zero-Downscaling High-Fidelity Capture:** Captures native `1366x768` (and `1920x1080`+) desktop screenshots at full resolution (`Quality = 82`), uploading directly to S3 bucket `extra.yantraos.com` via persistent HTTP streaming session.
   - **WebSocket Frame Limit Compliance:** Decouples heavy binary payloads from AWS API Gateway WebSocket frames (~1.5 KB metadata), eliminating 1009 "Message too big" disconnections while delivering crystal-clear images to ChatGPT.
   - **Explicit Canvas Metadata Injection:** Injects `Physical Desktop Canvas: 1366 x 768 (Native Resolution)` directly into perception headers to prevent LLM tile-size resolution hallucinations.

2. **Universal Console & Terminal Buffer Synthesis (`core/platform/windows/uia_plane.py`, `core/distiller.py`):**
   - **End-to-End Terminal Observability:** Replaced 400-char truncated TextPattern extraction with a 16,384-char dynamic buffer extraction covering 120+ lines.
   - **Column Padding Stripping & Viewport Merging:** Strips virtualized terminal whitespace padding and unifies `GetVisibleRanges()` with scrollback history into a structured `TERMINAL_BUFFER:` tag, allowing remote LLMs to read startup commands, ASCII banners, and live action logs.

3. **Autonomous Communications & Modal Confirmation Fast-Paths (`fastpath/comms.py`, `mcp/server.py`):**
   - **Direct CF_HDROP File Sharing:** Native Windows shell data transfer via clipboard drop files, enabling instant automated file transfers to messengers (Telegram, Discord, Slack) without slow file-picker navigation.
   - **`extra_confirm_modal` Actuation:** Sub-50ms automated modal detection and confirmation gate for secure transactional flows.

4. **Intent Compiler & Speedrun Acceleration (`core/subtask/compiler.py`):**
   - Expanded intent compilation for financial market research (Nifty 50), duration-aware clock macros, and multi-stage compound pipelines running under 8.5 seconds.

---

# Extra Release Notes — v0.3.3

**Release Date:** October 22, 2026  
**Release Title:** Official Cloud MCP Relay & ChatGPT Integration, Universal Hybrid Canvas Vision, Lossless Atomic Input Engine & Enterprise UI Perception  
**Target Systems:** Linux (KDE Plasma, GNOME, wlroots, X11), Windows 10/11 (x64 / ARM64), macOS (Apple Silicon / Intel)  

---

## 1. Executive Summary & Major Milestones (v0.3.3)

Version 0.3.3 is a major milestone delivering **Cloud MCP Relay support** to Project Extra, allowing cloud-hosted AI assistants (ChatGPT Custom Actions, Claude on web, and remote agentic frameworks) to pilot physical workstations securely through an encrypted WebSocket cloud tunnel (`extra connect`). In addition, this release delivers fundamental architectural hardening across desktop perception (Universal Hybrid Canvas Vision), input fidelity (lossless atomic keystroke batching), shell window lifecycle management (Progman filtering), and console buffer inspection (UIA TextPattern).

### Key Highlights:

1. **Official Cloud MCP Relay & ChatGPT Custom Action Bridge (`extra/relay/`, `extra-mcp-hub`):**
   - **Encrypted WebSocket Device Tunnel:** Users can pair any physical machine (Windows, macOS, Linux) to the cloud relay in 1 second using `extra connect --key <setup_key>`.
   - **RFC 8414 & OpenID Connect Discovery:** Live auto-discovery endpoints published at `/.well-known/oauth-authorization-server` and `/.well-known/openid-configuration`, enabling zero-configuration ChatGPT Custom Action and plugin setup.
   - **Multi-Tenant Session Isolation & Quota Metering:** DynamoDB-backed connection registry (`ap-south-1`) with strict tenant isolation, preventing cross-device hijacking and providing real-time action quota tracking for Free (100 actions/mo) and Pro (unlimited) tiers.
   - **Zero-Config MCP Direct Link:** Direct secure endpoint `https://extra.yantraos.com/mcp?key=...` allowing immediate access for any MCP-compliant client without OAuth overhead.

2. **Universal Hybrid Canvas Vision (`core/distiller.py`, `core/soul/vision_parser.py`):**
   - **Actuator vs. Perception Canvas Resolution:** Eliminates the classic failure mode where custom-rendered GUI surfaces (Qt widgets in Telegram Desktop, WebGL viewports, Figma artboards, CAD canvases) render as opaque `CANVAS` blocks without accessible child elements.
   - **Automated Sub-Surface Edge Vision Parsing:** Detects work surfaces spanning $\ge 160\times 160$ px with sparse accessibility nodes ($\le 2$), and automatically triggers localized high-speed Edge Vision OCR on that bounding box, extracting contact names, chat entries, and actionable canvas nodes into `distilled_ui`.
   - **Strict Zero App-Specific Rule Adherence:** Solves opaque viewport perception universally across all applications without hardcoded application branches.

3. **Lossless Atomic Keystroke Delivery (`core/platform/windows/input_engine.py`, `mcp/server.py`):**
   - **Atomic KeyDown/KeyUp Batching:** Injects Win32 `KEYEVENTF_UNICODE` (`VK_PACKET`) KeyDown and KeyUp pairs within a single atomic `SendInput` batch, eliminating the 15.6 ms Windows timer quantization gap that previously dropped keystrokes in WinUI 3 (Notepad).
   - **Hardware Enter Keystroke Translation:** Translates `\n` to physical `VK_RETURN` keystrokes to ensure 100% newline fidelity across native Windows text editors.
   - **Automatic High-Fidelity Clipboard Routing:** `extra_type` automatically routes multi-line strings or text blocks $> 80$ characters through `atomic_clipboard_paste`, guaranteeing zero-latency, 100% lossless delivery of code blocks, audit reports, and rich text without character drops.

4. **Universal System Shell Window Filter (`core/platform/windows/shell.py`):**
   - **Progman & Taskbar Window Collision Elimination:** When launching or focusing applications (such as `explorer.exe`), Extra automatically filters out system desktop backdrops (`Program Manager`, class `Progman` / `WorkerW`) and taskbar hosts (`Shell_TrayWnd`), guaranteeing that window activations always lock onto true application windows (`CabinetWClass`).

5. **Console & Terminal Buffer Perception (`core/platform/windows/uia_plane.py`):**
   - **UIA TextPattern Terminal Extraction:** Added native inspection of `IUIAutomationTextPattern` (`DocumentRange.GetText`) for `Document` and `Text` control types, allowing the assistant to read live stdout/stderr streams from PowerShell, Windows Terminal, and CMD directly through `extra_inspect_ui`.
   - **ValuePattern Fallback:** Auto-inspects `IUIAutomationValuePattern` for edit fields and search boxes with empty `CurrentName`.

6. **Universal Package Ecosystem Alignment (`0.3.3`):**
   - Synchronized version metadata across PyPI (`extra-desktop==0.3.3`), npm (`@yantraos/extra-desktop@0.3.3`), Homebrew (`Formula/extra.rb`), MCP Registry (`server.json`), Smithery (`smithery.yaml`), Glama (`glama.json`), and Cursor Plugin (`plugin.json`).

---

# Extra Release Notes — v0.3.2



**Release Date:** October 18, 2026  

**Release Title:** Official Linux Native Desktop Automation Engine (Wayland & X11), AT-SPI2 Semantic Actuation, Universal Electron Accessibility & Tri-Platform CI/CD  

**Target Systems:** Linux (KDE Plasma, GNOME, wlroots, X11), Windows 10/11 (x64 / ARM64), macOS (Apple Silicon / Intel)  



---



## 1. Executive Summary & Major Milestones (v0.3.2)



Version 0.3.2 is a landmark milestone delivering **official native Linux desktop automation** to Extra, establishing full tri-platform parity across **Linux, Windows, and macOS**. In addition, this release integrates universal Electron accessibility injection, expands the continuous integration matrix to Ubuntu Linux, and hardens background isolated execution foundations.



### Key Highlights:



1. **Official Linux Desktop Platform Engine (`core/platform/linux/`):**

   - **Wayland & X11 Dual Compatibility:** First-class support for Wayland compositors (KDE Plasma KWin, GNOME Mutter, wlroots) and traditional X11 window managers.

   - **Pure-Python AT-SPI2 Accessibility Plane (`atspi_plane.py`):** Direct Session D-Bus (`org.a11y.Bus`) introspection of the Linux desktop accessibility hierarchy without external subprocesses, enabling sub-millisecond semantic actuation via `DoAction(0)` with physical click fallback.

   - **Kernel-Level Hardware Input (`input_engine.py`):** Direct hardware event injection via `/dev/uinput` (`evdev`) delivering sub-millisecond keystroke dispatch with intelligent terminal-aware clipboard pasting (`Ctrl + Shift + V` for terminal emulators vs `Ctrl + V` for GUI windows).

   - **Multi-Tier Wayland Screen Capture (`capture.py`):** Sub-3ms screen vision prioritizing KDE Spectacle D-Bus and wlroots Grim, with XShm / MSS fallback.

   - **KWin Scripting Window Snapping (`focus.py`, `geometry.py`):** Sub-15ms programmatic window arrangement and focus activation via KWin D-Bus runner on Wayland and EWMH (`_NET_ACTIVE_WINDOW`) on X11.

   - **Ambient Pulse Indicators (`indicators.py`):** Native Wayland overlay indicator rendering with emerald green border pulse and synthesized harmonic acoustic chimes.



2. **Universal Electron & Chromium Perception Hardening (`core/platform/windows/shell.py`, `distiller.py`, `uia_plane.py`):**

   - **Universal `--force-renderer-accessibility` Injection:** When launching Electron or Chromium applications (Canva, Slack, VS Code, Discord), Extra automatically injects `--force-renderer-accessibility` so the accessibility tree immediately exposes inner webview DOM nodes without requiring a screen reader.

   - **Distiller Headroom & Opacity Detection:** Expanded candidate element scan buffers and added caption-only opacity detection, eliminating accessibility tree truncation in dense webview apps.

   - **Zero-Stall Canva Declarative Skill (`skills/extra-canva/`):** Introduced official automation playbook leveraging native single-key accelerators (`T`, `R`, `C`, `Alt + /`).



3. **Tri-Platform CI/CD Matrix (`.github/workflows/ci.yml`, `publish-pypi.yml`):**

   - Expanded GitHub Actions automated test matrix to `[windows-latest, macos-latest, ubuntu-latest]` across Python 3.11, 3.12, and 3.13.

   - Configured headless virtual display testing via `xvfb-run` and AT-SPI2 core libraries on Ubuntu Linux runners.



4. **Multi-Instance Picture-in-Picture (PiP) Foundation (`core/platform/windows/child_session.py`, `pip_window.py`):**

   - Integrated production foundation for isolated child session desktop automation, enabling background agent execution without cursor interception on the user's primary display.



5. **Universal Package Ecosystem Alignment (`0.3.2`):**

   - Synchronized version metadata across PyPI (`extra-desktop==0.3.2`), npm (`@yantraos/extra-desktop@0.3.2`), Homebrew (`Formula/extra.rb`), MCP Registry (`server.json`), Smithery (`smithery.yaml`), and Glama (`glama.json`).



---



# Extra Release Notes — v0.3.1



**Release Date:** September 26, 2026  

**Release Title:** Windows 11 Inking Stability, Zombie Process Elimination, Visual Grounding Hardening & Perception Calibration  

**Target Systems:** Windows 10/11 (x64 / ARM64) & macOS (Apple Silicon / Intel)  



---



## 1. Executive Summary & Major Milestones (v0.3.1)



Version 0.3.1 is a targeted stability and hardening release for **Windows and macOS**, resolving critical edge cases in Windows 11 hardware inking, headless zombie process lifecycles, and visual grounding precision.



### Key Highlights:

1. **Windows 11 InkPresenter & DirectManipulation Inking Stabilization:**

   - **Root Cause Eliminated:** Continuous vector drawing in Windows 11 previously suffered from dropped lines and interrupted strokes in creative applications (MS Paint, Canva, browser whiteboards, Figma) due to intermediate `SetCursorPos` calls resetting the OS gesture recognizer and `DirectManipulation` inking context.

   - **Native `SendInput` Event Streaming:** Re-engineered `mouse_drag` and `mouse_stroke` in `core/platform/windows/input_engine.py` to stream continuous relative/absolute mouse movement strictly via `SendInput` (`MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_MOVE`) without calling `SetCursorPos` mid-trajectory.

   - **Hardware Dwell Time Synchronization:** Added a calibrated 60ms hardware dwell delay after `mouse_down` prior to trajectory dispatch, ensuring the OS touch/pen/mouse routing arbiter firmly locks the inking surface before stroke points stream.



2. **Autonomous Headless Zombie Process Clearance (`core/platform/windows/shell.py`):**

   - **Headless Singleton Cleanup:** Modern Chromium and Electron apps frequently maintain orphaned background singleton processes from previous runs that hold no visible UI windows. When launched, new processes hand off arguments to the zombie process and exit immediately, leaving the agent waiting on an invisible window.

   - **Universal Windowed Process Verification:** `launch_app` now inspects running instances via `EnumWindows`; processes with zero top-level windows are automatically cleaned up prior to launch.

   - **Host Shell Protection:** Shell and console hosts (`powershell`, `cmd`, `pwsh`, `wsl`) are strictly protected from zombie clearance.

   - **Startup Flag Hardening:** Added Chromium startup flags (`--disable-features=msStartupBoost`, `--disable-background-mode`) to prevent silent background residency.

   - **Strict Window Settlement Contract:** If `wait_for_window=True` and no window manifests within the timeout, `launch_app` now returns `success=False` with diagnostic telemetry rather than falsely reporting success.



3. **SOUL-Eyes Visual Grounding Precision & Center-Screen Fallback Elimination (`core/soul/eyes.py`):**

   - **Zero Spurious Center Clicks:** Previously, ungrounded UI targets (e.g. unfound buttons or inputs) fell back to clicking the center of the screen `(500, 500)`. SOUL-Eyes now strictly gates center-canvas fallback to explicit canvas/whiteboard targets (`"canvas"`, `"board"`, `"drawing"`).

   - **Strict Grounding Contract:** All ungrounded controls strictly return `matched=False` (`None`), cleanly informing the agent that visual grounding did not succeed so it can re-inspect the UI accessibility tree or adjust viewport coordinates.

   - **Enhanced Semantic Resolution:** Added dedicated heuristics for creative controls, modal action triggers (`"+"`, `"Create"`, `"New design"`), and dimension input rails.



4. **StallBreaker Perception Calibration & Subpixel Noise Filtering (`core/stall_breaker.py`):**

   - **Noise Filtering:** Visual delta detection now requires `pixel_diff >= 3.0` when perceptual hash distance is zero (`phash_diff == 0`), successfully filtering out false-positive visual changes caused by blinking text carets, subpixel font anti-aliasing, and system clock updates.

   - **Global Visual Threshold:** Calibrated global visual change threshold to `2.0%` for reliable stall detection without false alarms during long-running tasks.



5. **Thread Desktop Attachment Optimization (`core/platform/windows/geometry.py`):**

   - Added desktop handle verification (`if hDesk and hDesk != curDesk:`) in `attach_input_desktop()`, eliminating redundant desktop context switches on Windows threads already attached to the active input desktop.



6. **macOS Subsystem Hardening (`core/platform/macos/shell.py`):**

   - Hardened bundle identifier resolution, application launch environment isolation, and window settling detection across Apple Silicon and Intel Macs.



7. **Universal Engine Invariant Preservation:**

   - All improvements strictly comply with the Universal Engine Invariant: zero hardcoded application names in `extra/core/`, `extra/mcp/`, or `extra/fastpath/`. All mechanisms generalize across Win32, WPF, Cocoa, Electron, and Chromium application architectures.



8. **Upcoming Linux Milestone Preview:**

   - Complete Linux platform support (Wayland KWin/GNOME/wlroots + X11, pure-Python AT-SPI2 Session D-Bus, `/dev/uinput` zero-latency hardware injection, Spectacle/Grim/MSS capture, and KWin Scripting snap layout) is implemented and verified (68/68 unit tests passing) and scheduled for public release in the upcoming v0.3.2 / v0.4.0 milestone following v0.3.1.



---



# Extra Release Notes — v0.3.0



**Release Date:** September 24, 2026  

**Release Title:** Project SOUL, Autonomous Live Desktop Pilot, and Sovereign Reflex Engine  

**Target Systems:** Windows 10/11 (x64 / ARM64) & macOS (Apple Silicon / Intel)  



---



## 1. Executive Summary & Major Milestones (v0.3.0)



Version 0.3.0 is a milestone release delivering the **Cognitive Trinity** architecture for sovereign desktop computer use:

- **Mind (System Two):** Frontier LLM for strategic planning, long-horizon tool selection, and complex reasoning.

- **Soul (System One):** Local Reflex AI (Project SOUL) delivering **< 70 µs** reflexive micro-decisions, dynamic modal branching, and sub-15ms edge visual grounding without cloud round-trip latency.

- **Body (Hardware Execution):** Native Platform Abstraction Layer (PAL) with zero-latency `SendInput`, ScreenCaptureKit / DXGI desktop vision, and human-like Bezier cursor flight paths.



### Key Architectural Highlights:

1. **The Live Desktop Pilot Mandate:**

   - Strict prohibition on background Python scripting and exploratory shell scripts for desktop automation.

   - All interactions execute live on the glass via native MCP tools (`extra_launch`, `extra_focus_window`, `extra_click`, `extra_stroke`, `extra_type`, `extra_batch_actions`).

   - Human-observable cursor flight paths (`human_like=True` by default) with realistic Bezier trajectories and ambient indicator halos.

   - Zero clipboard "cheats": creative and drawing tasks are rendered with genuine vector strokes and tool selections on the canvas.

2. **Project SOUL (System One Ultra-fast Layer):**

   - Sub-millisecond on-device reflex decider (`eval`, `assert`, `wait_for_state`) inside `extra_batch_actions`.

   - `extra_click` upgraded with semantic target grounding (`target="..."`) via SOUL-Eyes.

   - Dynamic batch action reflex evaluation achieved median latency of **0.062 ms (62 µs)** across benchmark tests.

3. **Anti-Poisoning Trajectory Evaluation & Strict Golden-Path Hardening:**

   - **Full Parameter Decoding:** Fixed telemetry blindspot where batch action arguments were stripped before trajectory analysis. The analyzer now decodes nested actions, detecting undos (`Ctrl+Z`), repeated clicking, and coordinate hunting.

   - **Strict Golden-Path Gating:** Trajectories with undos (`undo_count > 0`), stalls (`stall_count > 0`), or friction are strictly disqualified from golden paths (`is_golden_path = False`).

   - **Zero Hallucinated Fast-Paths:** Eliminated contradictory logic that synthesized noisy recovery steps into "fast paths". Evolution prompts now explicitly restrict noisy runs to recording anti-stall guardrails only.

4. **Active Window Perception Telemetry & Multi-Webview Invariants:**

   - `extra_screenshot` now returns `active_window_title` and `active_window_hwnd` alongside capture metadata, enabling agents to verify the active foreground window directly without guessing.

   - Established the **Electron Multi-Webview Accessibility Invariant**: documented how Chromium-based apps retain background webview nodes in the OS UI Automation tree, preventing agents from falling into infinite tab-switching loops.

   - Added drawing tool verification warnings to `extra_task_complete` to ensure low-level mouse stroke dispatch is not conflated with on-screen visual inking.

5. **Ground-Truth Inking Verification & Anti-Hallucination Guardrails:**

   - **Programmatic Ink Verification in `extra_stroke` & `extra_batch_actions`:** Real-time pre/post screen difference capture computing exact pixel deltas (`pixels_changed`). If hardware mouse strokes produce 0 visual change (e.g. pen tool not engaged or canvas unfocused), `extra_stroke` immediately fails with `GHOST STROKE DETECTED`, halting runaway blind actions.

   - **Strict Inking Enforcement in `extra_task_complete`:** If stroke actions were executed during a session, `extra_task_complete` verifies cumulative `pixels_changed > 0`. If 0 visual pixels were deposited, completion is **unconditionally rejected** (`success: false, error: TASK COMPLETION REJECTED`), preventing AI agents from hallucinating or falsely asserting visual drawing completion.

   - **StallBreaker 2-Strike Click Loop Breaker:** Updated `extra_click` to evaluate consecutive zero-change attempts against generalized action classes. When 2 consecutive clicks produce zero visible change anywhere on screen, `extra_click` immediately returns `success: false` with `STALL DETECTED`, forcing the agent to adapt rather than looping blindly.

6. **Self-Healing Skill Library Curator & Automated Migration Engine:**

   - **Automated Startup Migration:** Upon upgrading to v0.3.0, Extra runs a one-time migration (`ensure_startup_migration`) that purges legacy unhardened evolved lines and mock test skills across user directories.

   - **MCP Tool `extra_curate_skills`:** Exposes on-demand skill library audits and sanitization over stdio transport.

   - **CLI Tool `extra curate [--sanitize]`:** Provides command-line inspection and healing of discovered skill playbooks.

   - **Universal Dynamic Path Discovery:** Replaced hardcoded host paths with dynamic cross-platform discovery (`get_default_skill_directories()`) covering project, workspace, and global user configs across macOS, Windows, and Linux.

7. **Episodic Graph Memory (KùzuDB + FastEmbed):**

   - On-device knowledge graph persisting past task workflows, artifacts, and known application quirks.

   - Sub-2ms graph retrieval with in-memory caching for zero-contention reflex execution.

8. **Scout & Web-to-API Self-Evolution:**

   - Autonomous Chrome/Edge DevTools Protocol (CDP) network sniffer and session vaulting for automated reverse-engineering of slow web flows into permanent, instant API fast-paths.

9. **Native Complete Uninstaller Subsystem (`extra uninstall`):**

   - Native OS confirmation modal dialog with warning disclaimer and strict default button on **NO / Cancel** to prevent accidental uninstallation.

   - Comprehensive clean-up: deregisters Extra from Claude Desktop, Antigravity (`agy`), Cursor, and Windsurf MCP configurations.

   - Restores user environment: cleanly removes `~/.extra/bin` from User PATH (`HKCU\Environment\Path` on Windows / shell profiles on macOS).

   - Detached self-purging: completely deletes the `~/.extra` directory (runtime, venv, KùzuDB memory databases, blueprints, checkpoints, and workspaces) after process termination.

10. **100% Test Suite Pass Rate:**

   - 1,948 tests executed with 1,941 passes, 7 platform-specific skips, 0 failures, and 0 errors.



---





# Extra Release Notes — v0.2.5



**Release Date:** September 18, 2026  

**Release Title:** Computer-Use Acceleration Suite (Atomic Input Batching, Settle Normalization, Browser Crash Recovery Auto-Suppression, and Anti-Blind Completion Protocol)  

**Target Systems:** Windows 10/11 (x64 / ARM64) & macOS (Apple Silicon / Intel)  



---



## 1. Executive Summary & Problem Resolution (v0.2.5)



In live end-to-end benchmark testing across real desktop automation workflows (file management, web research, document editing, and multi-tab browser workflows), critical performance and robustness breakthroughs were achieved, reducing compound task durations from **365 seconds down to 26 seconds (93% speedup)**:



### 1. Multi-Format Sleep Parameter Normalization (`extra_batch_actions`)

- **Problem:** When language models generate compound hardware action batches, sleep steps frequently pass varied parameter names (`"duration_ms"`, `"duration"`, `"seconds"`, `"delay_ms"`). The engine previously strictly expected `"ms"` or `"delay"`, causing batch sleep actions to fall back to a default 100ms. In browser workflows, this caused hotkey and typing actions to fire before web pages or bookmark dialogs had mounted.

- **Fix:** Both Windows and macOS input engines now seamlessly parse and normalize `ms`, `duration_ms`, `seconds` (multiplied to ms), `delay_ms`, and `duration`.



### 2. Browser Crash Recovery Modal Auto-Suppression

- **Problem:** If a previous automation task terminated a browser process forcefully (e.g. `Stop-Process msedge -Force`), Chromium-based browsers (Edge, Chrome) record an unclean shutdown and display the blocking modal prompt: *"Microsoft Edge closed unexpectedly. Restore pages?"*. This prompt hijacked keyboard focus and blocked tab-wide shortcuts like `Ctrl+Shift+D`.

- **Fix:** The application launcher (`extra/core/platform/windows/shell.py`) now automatically injects `--hide-crash-restore-bubble` and `--no-first-run` into all Edge and Chrome launches. Browsers launch clean, isolated, and immediately receptive to keyboard input.



### 3. Anti-Blind Completion & Anti-Stall Guardrails

- **Problem:** Models frequently called `extra_screenshot` and `extra_task_complete` in the exact same tool-calling turn, declaring completion blindly without ever receiving or inspecting the verification visual state. Additionally, large accessibility dumps (`extra_inspect_ui`) triggered multiple paged `view_file` calls that burned 40+ seconds of context latency.

- **Fix:** Enforced the **Strict Anti-Blind Completion Mandate** (Turn N captures/inspects; Turn N+1 verifies and completes). Added strict prohibitions against accessibility dump paging and PowerShell HWND hunting loops.



---



# Extra Release Notes — v0.2.4



**Release Date:** September 17, 2026  

**Release Title:** macOS Integration Test Resilience, High-DPI Retina Stall Recovery Fallback, and Multi-Path CLI Diagnostic Suite  

**Target Systems:** Windows 10/11 (x64 / ARM64) & macOS (Apple Silicon / Intel)  



---



## 1. Executive Summary & Problem Resolution (v0.2.4)



In multi-platform testing across macOS Sonoma/Sequoia systems (e.g. MacBook Air Retina displays) and fresh package installations, two key issues were identified and resolved:



### 1. macOS StallBreaker False-Stall on Pending Accessibility Permissions

- **Problem:** When running `extra test` on a macOS machine where Accessibility permissions have not yet been granted to Terminal, `inspect_window()` returns 0 interactive UI elements. Because 0 elements were present, `SetOfMarkAnnotator` generated an annotated image (`ann_img`) 100% identical to the raw screen capture (`cap.image`). In Phase 6, the test verifies that a visual change successfully resets stall strikes back to 0. Passing `cap.image` and `ann_img` into `StallBreaker` registered zero perceptual hash and zero pixel difference, causing the supervisor to interpret the recovery step as a 3rd stall strike and throwing an unhandled `AssertionError`.

- **Root Cause & Retina Display Dynamics:** On high-resolution Retina displays (such as MacBook Air 2880×1800), even small local fallback bounding boxes (e.g. 50×50 px) occupy less than 0.05% of the total pixel area, which averages out to less than `pixel_threshold = 0.5` and downsamples to zero in standard 8×8 pHash.

- **Fix:** In `test_core_engine.py` (Phase 6), when `len(elements) == 0`, the test applies a global visual invert fallback (`ImageOps.invert(cap.image.convert("RGB"))`). This ensures a 100% perceptual hash difference and high pixel delta across all display scales (from 720p to 5K/8K Retina), reliably verifying the stall recovery logic even when Accessibility permissions are pending.



### 2. Multi-Path Test Suite Resolution in CLI (`extra test`)

- **Problem:** Running `extra test` (`python -m extra.cli test`) imported from `extra.test_core_engine`, which failed with `ModuleNotFoundError` if tests were distributed inside `tests/` or in custom project directories.

- **Fix:** `cmd_test()` in `extra/cli.py` now resolves test suites through a resilient fallback cascade (`extra.tests.test_core_engine` -> `extra.test_core_engine` -> `test_core_engine` -> local `Artifacts/extra` path). Added `tests/test_core_engine.py` as an official part of the package test distribution.



### 3. Test Progress Indexing & Universal Platform Symmetry

- **Problem:** The integration test suite had inconsistent progress counters (`[1/6]` through `[6/6]`, followed by `[7/7]`), and printed `"Testing Win32 Input Engine Mechanics..."` on macOS systems.

- **Fix:** Progress counters are normalized to `[1/7]` through `[7/7]`, and logging is standardized to platform-neutral `"Testing Input Engine Mechanics..."`.



---



# Extra Release Notes — v0.2.3



**Release Date:** September 16, 2026  

**Release Title:** Desktop Automation Bottlenecks Resolution (Screenshot Persistence, StallBreaker Viewport Fallback, Window Focus Polling, and Microsoft Store/UWP App Resolution)  

**Target Systems:** Windows 10/11 (x64) & macOS (Apple Silicon / Intel)  

**Special Thanks & Attribution:** Special credit to [@harshbuttru3](https://github.com/harshbuttru3) for identifying and reporting these real-world automation bottlenecks in [Issue #4](https://github.com/AIYantra/extra/issues/4) during complex 3D modeling workflows in Blender 3.6 on Windows 11.



---



## 1. Executive Summary & Problem Resolution (v0.2.3)



In real-world desktop automation sessions driving complex CAD and 3D modeling workflows (e.g., Blender 3.6 on Windows 11 with Antigravity / Gemini), four operational friction points were identified and resolved:



### 1. `extra_screenshot` Payload Truncation Fix

- **Problem:** Returning full-resolution screenshots as raw base64 strings in `result["screenshot_base64"]` generated 200 KB – 400 KB payloads, exceeding LLM tool output buffers (40 KB–50 KB). Client harnesses (Antigravity, Cursor, Claude Code) dumped output to disk `.txt` files, interrupting agent flows.

- **Fix:** `extra_screenshot` now defaults to saving captures into the CFA-safe scratch workspace (`~/.extra/workspace/screenshots/screenshot_<timestamp>.png`) and returning `file_path`. The raw base64 string is omitted by default (`include_base64: bool = False`), keeping tool responses under 1 KB while providing immediate clickable file links.



### 2. StallBreaker 200×200 ROI False-Stall Elimination

- **Problem:** `StallBreaker` evaluated visual diffs over a localized 200×200 ROI around the clicked coordinate. In applications like Blender, CAD software, and IDEs, clicking a header icon or toolbar toggle updates a distant 3D viewport canvas or preview area while the local 200×200 ROI registers zero delta, causing premature `STALL DETECTED` aborts.

- **Fix:** `extra_click` and `StallBreaker` now feature a zero-latency global fallback diff. If the local ROI shows zero change, `StallBreaker` downsamples the full monitor frame (sub-2ms via Nearest Neighbor downsampling + numpy mean diff). If remote screen areas changed, strikes are reset to 0 and the action succeeds with `remote visual change` status.



### 3. `extra_focus_window` Retry Polling

- **Problem:** `extra_focus_window` was an instantaneous single-shot check. When an application was launched asynchronously, calling `extra_focus_window` immediately failed with `Window not found`.

- **Fix:** Added a `timeout: float = 3.0` parameter to `extra_focus_window` and `find_window_by_title` with an active 100ms polling loop, allowing asynchronously initializing windows to be focused reliably without artificial sleep scripts.



### 4. Microsoft Store / MSIX / UWP App Resolution

- **Problem:** Applications installed from the Microsoft Store or winget (Blender, Windows Terminal, Python) install execution aliases in `%LOCALAPPDATA%\Microsoft\WindowsApps`. `resolve_executable` previously failed to search this directory or common Program Files locations, causing launch resolution failures and `FileNotFoundError`.

- **Fix:** `resolve_executable` now searches `%LOCALAPPDATA%\Microsoft\WindowsApps`, standard Program Files locations, and explicit Blender Foundation installation paths. Added `"blender"` to `APP_REGISTRY`.



---



# Extra Release Notes — v0.2.2



**Release Date:** September 16, 2026  

**Release Title:** Developer Binary Auto-Whitelisting & Controlled Folder Access (CFA) Workspace Diagnostics  

**Target Systems:** Windows 10/11 (x64) & macOS (Apple Silicon / Intel)



---



## 1. Executive Summary & Root Cause Analysis (v0.2.2)



Following the successful release of v0.2.1 (which achieved **zero AMSI/Trojan malware detections** on Windows Defender), follow-up testing on host `SURYA` uncovered a subtle, recurring friction point in user environments:



### Incident C: The 5 Post-Update Controlled Folder Access (CFA) Blocks

In `defenderhistory (2).md` recorded on **16-Sep-2026 at 12:47 IST**, 5 additional Controlled Folder Access (Event ID 1123) blocks were registered:

```

16-09-2026 12:47:58 | Access blocked: C:\Users\Surya\Documents\work\.agents\rules  | Process: agy.exe

16-09-2026 12:47:58 | Access blocked: C:\Users\Surya\Documents\work\.agents\skills | Process: agy.exe

16-09-2026 12:47:58 | Access blocked: C:\Users\Surya\Documents\work\.extra         | Process: agy.exe

16-09-2026 12:47:58 | Access blocked: C:\Users\Surya\Documents\work                | Process: python.exe

16-09-2026 12:47:58 | Access blocked: C:\Users\Surya\Documents\work                | Process: powershell.exe

```



### Forensic Diagnosis:

1. **The Culprit: Working Inside Windows Protected Libraries**

   - The user initialized or cloned their project directory inside `C:\Users\Surya\Documents\work`.

   - Windows Defender Controlled Folder Access monitors `Documents`, `Pictures`, `Desktop`, `Videos`, and `Music` indiscriminately.

   - When `agy` launched to supervise coding tasks, `agy.exe`, Python, and PowerShell attempted to read/write project metadata (`.agents/skills`, `.extra`, git worktrees).

   - Because `agy.exe` and user/venv Python instances were not explicitly in the Defender CFA allowlist, Defender blocked each write attempt, triggering toast alerts.



2. **The Dual Solution in v0.2.2:**

   - **Automated Binary Whitelisting:** `install.ps1` now proactively registers `agy.exe`, the active Python interpreter, the `.extra` virtualenv Python, and `powershell.exe` in Defender's `ControlledFolderAccessAllowedApplications`.

   - **Workspace Location Diagnostics:** `extra doctor` now inspects the current directory. If the user runs `extra doctor` inside a protected folder (e.g. `Documents`), it emits an actionable warning and offers a one-click elevated fix via `extra doctor --fix-cfa`.



---



## 2. What Was Added in v0.2.2



### 1. Developer Binary Whitelisting in `install.ps1`

Step 6 of `install.ps1` automatically detects active developer toolchains and whitelists them:

```powershell

Add-MpPreference -ControlledFolderAccessAllowedApplications `

    "$agyPath", "$sysPython", "$venvPython", "$psPath"

```

Even if a developer chooses to place their workspace inside `Documents\my-project`, Defender recognizes `agy.exe` and Python as trusted tools and allows operations without alerts.



### 2. Workspace Proximity Guard in `extra doctor`

Running `extra doctor` now checks if `Get-Location` is inside `Documents`, `Desktop`, `Pictures`, `Videos`, or `Music`:

```text

[!] WARNING: Current workspace is inside a Windows Protected Folder:

    C:\Users\Surya\Documents\work

    Windows Defender Controlled Folder Access (CFA) may block write operations.

    Recommended: Move project to C:\work or run 'extra doctor --fix-cfa' to allowlist.

```



### 3. One-Click UAC Elevation Repair: `extra doctor --fix-cfa`

Users or automated agents can trigger instant, clean Windows UAC elevation to allowlist developer tools:

```powershell

extra doctor --fix-cfa

```

This triggers a native Windows UAC prompt (`Start-Process powershell -Verb RunAs`) to execute `Add-MpPreference` for all discovered developer binaries without requiring manual PowerShell administration.



---



# Extra Release Notes — v0.2.1



**Release Date:** September 16, 2026  

**Release Title:** Windows Defender Zero-Alarm Architecture & Controlled Folder Access (CFA) Compliance  

**Target Systems:** Windows 10/11 (x64) & macOS (Apple Silicon / Intel)



---



## 1. Executive Summary & Forensic Disclosure



In the spirit of complete transparency, Extra v0.2.1 addresses real-world security log discoveries from production Windows 11 deployments between **September 13, 2026 and September 16, 2026**.



During real-hardware automated computer-use sessions on a Windows 11 host (`SURYA`), Microsoft Defender registered **31 security events** across two separate protection subsystems:



```

┌─────────────────────────────────────────────────────────────────────────────────────────────┐

│                              DEFENDER LOG FORENSIC BREAKDOWN                                │

├─────────────────────────┬───────┬──────────┬───────────────────────┬────────────────────────┤

│ Protection Subsystem    │ Count │ Severity │ Trigger Resource      │ Underlying Cause       │

├─────────────────────────┼───────┼──────────┼───────────────────────┼────────────────────────┤

│ AMSI Cloud ML Engine    │ 5     │ Severe   │ powershell.exe        │ irm ... | iex in-memory│

│ (Trojan:Win32/          │       │ (Level 5)│ irm .../install.ps1   │ download cradle flagged│

│ Commando.A!ml)          │       │          │ | iex                 │ as stager dropper      │

├─────────────────────────┼───────┼──────────┼───────────────────────┼────────────────────────┤

│ Controlled Folder Access│ 26    │ Low /    │ python.exe, cmd.exe,  │ Unwhitelisted processes│

│ (Ransomware Protection  │       │ Info     │ powershell.exe        │ writing to Documents & │

│ Event ID 1123)          │       │          │ -> \Documents, \Pictures Pictures libraries     │

└─────────────────────────┴───────┴──────────┴───────────────────────┴────────────────────────┘

```



For any normal user, these notifications are alarming:

1. **"Severe Threat Detected: Trojan:Win32/Commando.A!ml"** during installation makes users believe they just ran a destructive Trojan or remote-access exploit.

2. **"Protected Folder Access Blocked: Ransomware Protection"** popping up 26 times whenever the AI creates audit reports, spreadsheets, or charts makes users believe the AI is attempting to encrypt or hijack their personal files.



**Extra v0.2.1 permanently eliminates both classes of false positives and execution blockades directly at the architectural level.**



---



## 2. Root Cause Analysis



### Incident A: The `Commando.A!ml` Installer False Positive

* **What Happened:** On 13-Sep-2026 at 19:42:59 and 19:43:08 IST, running `irm https://extra.yantraos.com/install.ps1 | iex` was immediately intercepted and remediated (`Action: Remove`) by Microsoft Defender.

* **Why Defender Intercepted It:**

  1. **In-Memory Download Cradle:** Piping remote HTTP payloads directly into `iex` (Invoke-Expression) without writing to disk is the signature pattern of malware loaders, memory-only droppers, and offensive penetration tools (hence Defender ML classifying it under the `Commando` family).

  2. **System Environment Modifications in Memory:** The installer modified machine/user environment variables, downloaded GitHub archives, created CLI wrappers, and registered MCP configurations while running in a memory buffer.

  3. **Installer Telemetry Callback:** The raw HTTP POST to a telemetry endpoint at the end of the script resembled a post-exploitation beacon to Defender's cloud ML heuristics.



### Incident B: The 26 Controlled Folder Access (CFA) Blocks

* **What Happened:** Between 13-Sep-2026 and 16-Sep-2026, Defender recorded 26 blocks (Event ID 1123) against `python.exe` (Python 3.12), `cmd.exe`, `powershell.exe`, and even `Photos.exe`:

  * `16-Sep 11:19:56`: `cmd.exe` blocked writing to `%userprofile%\Documents\GST_Audit_Final_Report`

  * `16-Sep 11:19:48`: `python.exe` blocked writing to `%userprofile%\Documents\GST_Audit_Source_Data`

  * `13-Sep 19:13–19:15`: `powershell.exe` and `cmd.exe` blocked in `%userprofile%\Pictures\`

  * `13-Sep 18:27–18:34`: `python.exe` and `cmd.exe` blocked in `%userprofile%\Documents\Astra6_Win11_AI_Laptop_Research`

* **Why Defender Blocked It:**

  Windows Defender Controlled Folder Access (Ransomware Protection) strictly locks down default Windows shell user libraries:

  * `%USERPROFILE%\Documents`

  * `%USERPROFILE%\Pictures`

  * `%USERPROFILE%\Desktop`

  * `%USERPROFILE%\Videos`

  * `%USERPROFILE%\Music`

  

  When an AI agent executed fast-path instructions (e.g., generating text files for Notepad or PNG charts for MS Paint), the agent intuitively chose `%userprofile%\Documents` or `%userprofile%\Pictures` as the destination. Because Python and CMD are not in the Defender CFA allowlist by default, Defender blocked every single write operation with `Access is denied` / `PermissionError: [Errno 13]`, triggering repeated ransomware warnings.



---



## 3. What Was Fixed in v0.2.1



### 1. Staged, Two-Step Installation Pipeline (Erasing `Commando.A!ml`)

* **Eliminated `irm | iex` Memory Cradle:** The recommended installation method is now a clean, staged on-disk download:

  ```powershell

  iwr -useb https://extra.yantraos.com/install.ps1 -OutFile "$env:TEMP\install_extra.ps1"; & "$env:TEMP\install_extra.ps1"

  ```

  By saving the script to disk before execution, Defender inspects the script statically as a legitimate developer installer rather than treating it as an in-memory remote execution exploit.

* **Stripped Raw Telemetry from Installer:** Removed the external `Invoke-RestMethod` telemetry call from `install.ps1` to keep the setup script 100% local, audited, and telemetry-free.



### 2. Isolated Safe Scratch Workspace (`~/.extra/workspace`)

* **Architectural Exemption from CFA:** Windows Defender Controlled Folder Access **only** monitors default user libraries. It **never** monitors custom directories such as `C:\Users\<user>\.extra\workspace\`.

* **Zero Permission Errors:** `install.ps1` now automatically creates and provisions `%USERPROFILE%\.extra\workspace\` and exports the `EXTRA_WORKSPACE` environment variable.

* All AI fast-path scratch files (Notepad briefs, Paint PNG charts, temporary CSVs, research folders) are directed here by default.



### 3. Proactive CFA Detection & Auto-Whitelisting in `install.ps1`

* `install.ps1` now interrogates Windows Defender via `Get-MpPreference`.

* If Controlled Folder Access is active and the installer is executed in an elevated session, it silently registers Extra's virtual environment (`.extra\venv\Scripts\python.exe`) with `Add-MpPreference -ControlledFolderAccessAllowedApplications`.

* If non-elevated, it transparently configures the safe workspace path without requiring administrator intervention or causing user panic.



### 4. Native Windows Defender Diagnostics in `extra doctor`

* `extra doctor` in `extra/cli.py` now includes a dedicated **Windows Defender & Controlled Folder Access (CFA)** health check matching our existing macOS TCC privacy checks.

* It verifies whether CFA is Enabled, in Audit Mode, or Disabled, and verifies that `%USERPROFILE%\.extra\workspace\` is writable with zero Defender alerts.



### 5. Updated Agent Directives (`extra_automation.md` & `STARTER_PROMPT.md`)

* The high-speed automation protocol has been upgraded with a strict **Directory Boundary Guardrail**:

  * **Rule:** NEVER write directly to `%USERPROFILE%\Documents`, `Pictures`, or `Desktop`.

  * **Rule:** ALWAYS route fast-path outputs to `%USERPROFILE%\.extra\workspace\<filename>` or the active workspace.

  * Windows applications (Notepad, MS Paint, File Explorer) are launched pointing to these unblocked safe paths, maintaining instant visual presentation with zero friction.



---



## 4. How This Makes Your AI Work Flawlessly



1. **Zero Silent Crashes:** Python scripts and terminal commands will never fail with `PermissionError: [Errno 13] Access is denied` or `File not found` errors caused by Defender intercepting write calls.

2. **Zero False Alarms for Users:** The user's screen stays clean—no scary "Trojan" or "Ransomware Blocked" toast notifications.

3. **Pristine Visual Automation:** The user still sees Notepad open with their report, MS Paint open with their data chart, and File Explorer open with their organized files—completely unaware of the underlying sandboxing that kept their system calm and secure.

4. **Enterprise Compliant:** Organizations that enforce Windows Defender Controlled Folder Access and strict AMSI policies can now run Extra seamlessly without disabling security controls.



---



*AIYantra Engineering Team — Sovereignty, Speed, and Complete Transparency.*

