# Sunny

Sunny is a personal AI-operated computer. It has two parts:

| Part | Machine | What it does |
| --- | --- | --- |
| Sunny agent | Surface Book 2, Windows 11 Pro, user `sunny-op` | Your main interface. Plans with Claude, operates the Windows desktop, browser and files, asks for approval before risky actions, and delegates coding work. |
| Coding worker | ThinkPad T14, Ubuntu 24.04, user `sunny-worker` | Receives authenticated coding jobs, runs Claude Code in an isolated Git worktree, runs tests and opens pull requests. Never merges or deploys. |

Both parts run Claude through the Claude Agent SDK, using the owner's own Claude subscription login. There is no API key anywhere in Sunny.

Both laptops sit on isolated VLANs. Neither can open a connection to the trusted home LAN, the production workstation (the Legion) or Home Assistant. See [docs/NETWORK.md](docs/NETWORK.md).

## Status

Phase 0 (design) is approved. Milestone M0 (prerequisites) is in progress. No runtime code exists yet.

| Milestone | Scope | State |
| --- | --- | --- |
| M0 | Prerequisites: repo, key rotation, branch protection | In progress |
| M1 | Network isolation on the USG-3P and Flex Mini | Next |
| M2 | Surface baseline (`sunny-op`, Remote Desktop, Claude sign-in) | Planned |
| M3 | Sunny core (agent loop, policy gate, UI, stop) | Planned |
| M4 | Desktop and browser tools | Planned |
| M5 | Coding worker on the T14 | Planned |
| M6 | End-to-end delegation (proof of concept) | Planned |
| M7 | Mira UI testing on the Surface | Planned |
| M8 | Mira-to-Sunny requests | Planned |
| M9 | Security hardening and test report | Planned |

## Documents

- [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md): what Sunny must do, and the confirmed decisions behind it.
- [docs/DECISIONS.md](docs/DECISIONS.md): architecture decisions and their reasons.
- [docs/NETWORK.md](docs/NETWORK.md): UniFi configuration and isolation tests (M1).
- [config.example.toml](config.example.toml): configuration template with placeholders only.

Later milestones add `ARCHITECTURE.md`, `SECURITY.md`, `API.md`, `INSTALL-WINDOWS.md`, `INSTALL-UBUNTU.md`, `TESTING.md` and `OPERATIONS.md`.

## Rules for this repository

- No secrets in Git: no tokens, passwords or keys in code, configs, logs or screenshots.
- All changes after the first commit go through pull requests to `main`.
- Shell commands in documentation are written on one line, ready to paste.
