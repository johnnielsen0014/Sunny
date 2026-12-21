# Sunny

Sunny is a personal AI-operated computer. It has two parts:

| Part | Machine | What it does |
| --- | --- | --- |
| Sunny agent | Surface Book 2, Windows 11 Pro, user `sunny-op` | Your main interface. Plans with Claude, operates the Windows desktop, browser and files, asks for approval before risky actions, and delegates coding work. |
| Coding worker | ThinkPad T14, Ubuntu 24.04, user `sunny-worker` | Receives authenticated coding jobs, runs Claude Code in an isolated Git worktree, runs tests and opens pull requests. Never merges or deploys. |

Both parts run Claude through the Claude Agent SDK, using the owner's own Claude subscription login. There is no API key anywhere in Sunny.

Both laptops sit on isolated VLANs. Neither can open a connection to the trusted home LAN, the production workstation (the Legion) or Home Assistant. See [docs/NETWORK.md](docs/NETWORK.md).

## Status

Phase 0 (design) is approved. The core code is built and tested in CI; it has not yet run on the real laptops.

| Milestone | Scope | State |
| --- | --- | --- |
| M0 | Prerequisites: repo, key rotation, branch protection | Repo done; mira-agent key rotation and rulesets still to do |
| M1 | Network isolation on the USG-3P and Flex Mini | Guide written; waiting on test results |
| M2 | Surface baseline (`sunny-op`, Remote Desktop, Claude sign-in) | Guide written; waiting on the Surface |
| M3 | Sunny core (agent loop, policy gate, UI, stop) | Built |
| M4 | Desktop and browser tools | Built (browser in review) |
| M5 | Coding worker on the T14 (Dusk) | Built; waiting on Dusk |
| M6 | End-to-end delegation (proof of concept) | Waiting on both laptops |
| M7 | Mira UI testing on the Surface | Waiting on mira-agent key rotation |
| M8 | Mira-to-Sunny requests | Built (in review) |
| M9 | Security hardening and test report | Planned |
| M10 | Test VM on Womp with a Sunny "hands" service | Planned, see [docs/TEST-VM.md](docs/TEST-VM.md) |

## Documents

- [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md): what Sunny must do, and the confirmed decisions behind it.
- [docs/DECISIONS.md](docs/DECISIONS.md): architecture decisions and their reasons.
- [docs/NETWORK.md](docs/NETWORK.md): UniFi configuration and isolation tests (M1).
- [docs/TEST-VM.md](docs/TEST-VM.md): plan for the test VM and its hands service (M10).
- [config.example.toml](config.example.toml): configuration template with placeholders only.

Later milestones add `ARCHITECTURE.md`, `SECURITY.md`, `API.md`, `INSTALL-WINDOWS.md`, `INSTALL-UBUNTU.md`, `TESTING.md` and `OPERATIONS.md`.

## Rules for this repository

- No secrets in Git: no tokens, passwords or keys in code, configs, logs or screenshots.
- All changes after the first commit go through pull requests to `main`.
- Shell commands in documentation are written on one line, ready to paste.
