# Sunny requirements

This is the agreed scope for the first build. "Confirmed" means the owner approved it during Phase 0 (20 to 21 December 2026).

## Hardware and environment

| Machine | Role | Facts |
| --- | --- | --- |
| Surface Book 2 | Sunny agent | i7-8650U, 8 GB RAM, Windows 11 Pro, single `C:` drive, Wi-Fi on its own SSID tied to VLAN 30 (no Ethernet adapter yet), lid usually closed |
| ThinkPad T14 ("Dusk") | Coding worker | 16 GB RAM, Ubuntu 24.04, Wi-Fi on its own SSID tied to VLAN 40 |
| Legion ("Womp") | Production, not part of Sunny | `192.168.1.222`, runs production Mira, admin device for Sunny |

No local LLM or GPU inference on either Sunny machine.

## Functional requirements

| ID | Requirement | Status |
| --- | --- | --- |
| FR-001 | Local web UI on `127.0.0.1`: chat, live tool steps, task list, approvals, errors, cancel, history | Confirmed |
| FR-002 | Claude only, via the Agent SDK and the owner's subscription; models configurable | Confirmed |
| FR-003 | Windows desktop control: observe, screenshot, find controls, launch any installed app, click, type, keys, scroll, file dialogs, verify every action | Confirmed |
| FR-004 | Browser automation with Playwright; web content treated as untrusted | Confirmed |
| FR-005 | Workspace at `C:\AI-Workspace` (`input`, `output`, `working`, `tasks`, `logs`, `screenshots`, `builds`); outside it needs approval. SMB share deferred | Confirmed |
| FR-006 | Coding tools: `coding.submit_task`, `get_status`, `get_result`, `get_logs`, `cancel_task`, `list_tasks`; non-blocking | Confirmed |
| FR-007 | Worker: validate, isolated worktree, Claude Code, tests, logs, structured result, cleanup; one job at a time | Confirmed |
| FR-008 | Task state persists across restarts; states queued, running, awaiting approval, usage limit reached, completed, failed, cancelled | Confirmed |
| FR-009 | Own SQLite memory: conversation, tasks, tool history, preferences. No production Mira memory copied in | Confirmed |
| FR-010 | No voice in this build | Confirmed |
| FR-011 | Completion shown as a Windows notification and a chat line | Confirmed |
| FR-012 | Mira UI testing on the Surface with a scripted test backend | Confirmed |
| FR-013 | Mira (on the Legion) can send requests to Sunny; approvals in Sunny's UI | Confirmed |

## Security requirements

| ID | Requirement | Status |
| --- | --- | --- |
| SEC-001 | Gateway-enforced isolation: Sunny VLANs cannot open connections to the trusted LAN; only listed ports cross (see `NETWORK.md`) | Confirmed |
| SEC-002 | Agent runs as standard user `sunny-op`; elevation only by the owner typing an admin password | Confirmed |
| SEC-003 | Worker limited to allowlisted repos (`sunny`, `mira-agent`, a test repo), worktrees, allowlisted commands; no production credentials | Confirmed |
| SEC-004 | No secrets in code, logs or screenshots; Windows Credential Manager and systemd credentials; Claude login stays in Claude Code's own store | Confirmed |
| SEC-005 | Approvals enforced in code (see DECISIONS ADR-005); banking never | Confirmed |
| SEC-006 | Websites, documents, repo files, issues, tool output and screen content are untrusted data | Confirmed |
| SEC-007 | Audit log of tasks, origin, tools, approvals, errors; logs kept 30 days, screenshots 7 days | Confirmed |
| SEC-008 | Emergency stop `Ctrl+Alt+Shift+Esc` plus a UI button, independent of the model | Confirmed |
| SEC-009 | Remote Desktop only from the Legion, as `sunny-op`, no clipboard or drive sharing | Confirmed |

## Operations

- Sunny starts at `sunny-op` login through Task Scheduler; the worker runs as a `systemd` service.
- Nightly SQLite backup to the workspace.
- Updates are pulled from GitHub by the owner, never automatically.
- Usage caps are optional settings, off by default; at the plan limit work pauses until the owner says continue.

## Acceptance

The build is accepted when every test in section 12 of the original specification passes, plus the M7 and M8 tests in the Phase 0 design document, and the section 14 proof of concept runs end to end.
