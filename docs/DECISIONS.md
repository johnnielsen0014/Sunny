# Sunny architecture decisions

Each decision records what was chosen and why. Dates are when the owner confirmed it.

## ADR-001: Sunny is a separate agent with its own repository (2026-12-21)
**Decision:** Sunny lives in its own private repository and imports no Mira code. Mira's repository (`mira-agent`) is only a target the coding worker may change through pull requests.
**Reason:** Sunny must be deployable independently of production Mira, and must never depend on Mira's Home Assistant, robotics or local-model services.

## ADR-002: Claude only, through the owner's subscription (2026-12-21)
**Decision:** Both machines run Claude through the Claude Agent SDK (Python), which runs the unmodified Claude Code binary signed in with the owner's own Claude account through Anthropic's login flow. No API key is used. Sunny never reads, copies or sends the login token, removes API-key variables from child processes, and refuses to start if Claude Code reports an API-key login.
**Reason:** The owner requires subscription-only use.
**Accepted risk:** Anthropic's documentation asks developers building products on the SDK to use API keys; this is personal use of the owner's own login, which the terms allow. Anthropic announced and then paused (June 2026) changes to SDK use on plans. Authentication is a configuration setting so a switch would need no code change. Usage limits are shared with the owner's other Claude use.

## ADR-003: Computer use through Sunny's own tools (2026-12-21)
**Decision:** Sunny gives Claude its own screenshot, click, type, key and scroll tools through the SDK, plus structured tools (UI Automation, Playwright, file system). All Claude Code built-in tools are removed on the Surface.
**Reason:** The Messages API computer-use tool needs an API key (ADR-002). Own tools also let every action pass Sunny's policy gate and be verified.

## ADR-004: Structured control first, vision second
**Decision:** Prefer UI Automation (pywinauto) for Windows apps and Playwright for web pages; use screenshots and coordinate input only when structure is missing. Every action is followed by an observation that checks it worked.
**Reason:** Coordinate-only automation is unreliable, and screenshots use more of the plan's limits.

## ADR-005: Approvals enforced in code
**Decision:** A policy gate in Sunny's code runs before every tool action. Approval is always required for installers and newly downloaded programs, anything that raises an administrator prompt, sending email or messages, purchases, deleting more than 20 files or anything outside the workspace, firewall or security changes, protected Git branches, merges and deployments. Banking is never allowed.
**Reason:** Prompt instructions alone cannot be trusted against prompt injection.

## ADR-006: Models (2026-12-21)
**Decision:** Sonnet 5.5 by default for both parts, Haiku 5.5 for summaries, Opus 5.5 for coding tasks marked hard. Model IDs live in configuration.

## ADR-007: No usage caps by default (2026-12-21)
**Decision:** Step, turn, time and daily-job caps exist as settings but are off by default. When the plan's usage limit is reached, work pauses until the owner says continue. Two protections stay on: a loop detector (the same action five times with no change on screen pauses the task) and the emergency stop.

## ADR-008: REST between machines, polled by the Surface
**Decision:** The T14 worker exposes an authenticated HTTPS REST API on port 8443. The Surface submits jobs with an idempotency key and polls for status. MCP may wrap it later.
**Reason:** Simplest protocol to secure, test and firewall; polling keeps the T14 from ever connecting to the Surface.

## ADR-009: Remote Desktop from the Legion only (2026-12-21)
**Decision:** The Legion (`192.168.1.222`) may open Remote Desktop to the Surface, signed in as `sunny-op`. Clipboard, drive and printer sharing are off. A scheduled task returns the session to the console on disconnect. The local screen locks while Remote Desktop is connected, which the owner accepts.

## ADR-010: Mira may send requests to Sunny (2026-12-21)
**Decision:** A Legion-only listener on port 8444 of the Surface, with its own token, accepts requests from production Mira. They are tagged as coming from Mira and get the same approvals, shown in Sunny's UI. Mira treats Sunny's replies as untrusted and never acts on Home Assistant because of them without its usual confirmation.

## ADR-011: Mira UI testing on the Surface (2026-12-21)
**Decision:** Mira gains a scripted test backend (no model needed). Sunny can run a Mira branch's web UI on the Surface with voice, Home Assistant and robot features off, test it with Playwright and return results to the coding job.

## ADR-012: Network isolation on the gateway (2026-12-21)
**Decision:** VLAN 30 (AI-Windows, `192.168.30.0/24`) for the Surface and VLAN 40 (AI-Linux, `192.168.40.0/24`) for the T14, isolated with the USG-3P's legacy LAN In and LAN Local rules. See `NETWORK.md`.
**Reason:** The USG-3P does not offer the zone-based firewall. It is end-of-life, so a gateway upgrade belongs on the roadmap.

## ADR-013: Branch protection (2026-12-21)
**Decision:** GitHub Pro, with a ruleset on `main` in each repository: pull requests required, force pushes and deletion blocked, tests required. The worker uses a fine-grained token limited to the repositories it may change.

## ADR-014: Test VM with a hands service instead of screenshots over Remote Desktop (2026-12-22)
**Decision:** A Windows test VM on Womp (Hyper-V, VLAN 30) runs a small Sunny "hands" service. It exposes the same desktop tools the Surface has (UI Automation, keyboard, mouse, screenshots) to Sunny on the Surface over HTTPS with a pinned certificate and token, like the worker on Dusk. Every action still passes Sunny's policy gate on the Surface. Remote Desktop to the VM is for the owner to watch.
**Reason:** Inside a Remote Desktop window Sunny can see only pixels, not buttons and fields, which is slower and uses more of the plan. A service inside the VM gives Sunny real structure. The VM can be rolled back to a checkpoint, so it is a safe place to try risky changes.
**Constraint:** Womp is production. Sunny gets no control of Womp or Hyper-V; only the owner creates, starts and restores the VM. Womp itself stays on the home LAN.

## ADR-015: Desktop backend without pywin32 (2026-12-22)
**Decision:** The Windows desktop backend uses plain Windows calls through ctypes (SendInput, EnumWindows), mss for screenshots and the `uiautomation` package (comtypes) for UI Automation. pywinauto and pywin32 are no longer used. A preflight (`python -m sunny_agent.doctor`) runs at startup, a failed desktop backend gives a clear error on desktop tools only, and logs go to `C:\AI-Workspace\logs\sunny.log` with credentials removed.
**Reason:** On the Surface (Windows build 26300), pywinauto failed to load pywin32's `win32ui` DLL, which broke `desktop_screenshot` and `window_list`.

## ADR-016: Live Dusk status in the header (2026-12-22)
**Decision:** One background check in Sunny calls the worker's authenticated `GET /health` every 10 seconds (3 second timeout, the pinned certificate, the token from Credential Manager). The page reads only a fixed status word from `/api/dusk`, behind the page token. The browser never contacts Dusk or sees the token. A result older than 35 seconds is shown as "Status unknown", never as a stale green.
**Reason:** John wants to see at a glance whether coding jobs can run. Online means the worker service answered an authenticated check. It does not cover Claude usage limits or GitHub access.

## ADR-017: Sunny tracks Dusk jobs itself (2026-12-22)
**Decision:** Every coding job Sunny submits is recorded in Sunny's SQLite database and followed by a background loop using the worker API, not by Claude. Finish notices are written once (a `notified` flag survives restarts). Cancellation is reported only when Dusk confirms it, and `coding.cancel_task` is the one tool allowed during an emergency stop. Losing contact never marks a job failed or resubmits it. See `DUSK-INTEGRATION.md`.

## ADR-018: Night console page with a tabbed viewer (2026-12-22)
**Decision:** John chose the dark "Night console" design. The page has the task list, a viewer with tabs (All, Dawn, Dusk), and a column for approvals and Dusk's jobs that stays visible on every tab. Events are shown as plain-language steps; the full recorded events are one click away under **Technical details**. An approval always shows every argument, with invisible characters spelled out.
**Dawn's picture** is the newest screenshot Sunny took for its own work, read from `C:\AI-Workspace\screenshots` through `/api/views/dawn` behind the page token. The page never triggers a capture, because it is usually open on Dawn itself and would mostly photograph the page. **Dusk's view** is the job log, not Dusk's desktop.
**Next:** a test VM tab once the hands service exists (ADR-014), then cameras. Each camera needs its own narrow, view-only firewall exception.

## ADR-019: Chat mode for talking ideas through (2026-12-22)
**Decision:** The page has a Task | Chat switch above the message box. A chat uses the same Claude subscription login (checked on every reply; an API-key login is refused) but has **no tools at all**: no built-in tools, no MCP servers, no settings files or skills, and every tool request is refused by a PreToolUse hook and the permission callback. A chat cannot start a task, a Dusk job or an approval; **Start a task from this** only copies the latest reply into the task box for John to edit and send. Chats and their messages are kept in Sunny's SQLite database (tables `chats`, `chat_messages`) and continue the same Claude session. The emergency stop ends any reply in progress and blocks new messages until resume.
**Reason:** John wants to bounce around ideas for new apps or improvements without invoking a task.

## ADR-020: Make a chat into a task (2026-12-22)
**Decision:** **Make this a task** asks Claude, in the same tool-free chat session, to write a self-contained task brief. The brief appears in the chat as an editable card. Nothing runs until John presses **Start task**. That starts a normal task (origin: owner, tools and the usual approvals), with the brief followed by the chat transcript as background (capped at 30,000 characters). A brief can start only one task, and the chat links to it. While a chat is open, the chat sits under a smaller Dawn/Dusk picture instead of replacing it.
**Reason:** John wants to move from an idea to a task without copying and pasting between modes, and the chat should not take over the screen.

## ADR-021: Chat and task modes know about each other (2026-12-22)
**Decision:** Sunny's own code builds one read-only status snapshot (`awareness.py`) and adds it to the system prompt of every chat reply and every task. It covers the task tools and when they need approval, the emergency stop, Dawn's desktop check at startup, Dusk's status and repositories, recent tasks, waiting approvals, recent Dusk jobs and recent chats. Tasks also get one read-only tool, `chat_read`, to read a chat in full. Chat mode still has no tools. The snapshot never holds credentials, file contents or logs, and is marked as data, not instructions, because titles come from the owner, earlier sessions or Dusk. If the snapshot fails, the reply or task goes ahead without it.
**Reason:** John wants Sunny's modes to be aware of each other, so chat can discuss what Sunny is doing and tasks can use what was talked through in chat.

## ADR-022: Memory (2026-12-22)
**Decision:** Sunny keeps short notes in its SQLite database on Dawn (table `memories`). John adds, edits and deletes them in the page's Memory panel, or saves one from a chat message with **Remember**. A task can search notes (`memory_search`, read only). A task can also save one (`memory_save`), without asking for approval (John asked for this; a task requested by Mira still needs approval like any write). The credential refusal and the rule against saving content that came only from web pages, files, Dusk or tool output still apply. Every chat reply and task gets the newest notes, up to 8,000 characters, in its status snapshot (ADR-021). Text that looks like a password, token or key is refused everywhere. There is no RAG or embedding search: notes are short, they go into the prompt directly, and keyword search finds older ones.
**Reason:** John wants Sunny to be able to store important information. Saves from tasks need approval because a note steers every later chat and task, and a web page or file must never be able to plant one.

## ADR-023: Memory across chats (2026-12-22)
**Decision:** After each chat reply, Sunny summarises the chat in the background. It uses the configured `summary_model` (Haiku) in a fresh session with no tools and the same login checks. Each summary builds on the previous one and covers only new messages. Every chat and task sees the summaries of the five most recent chats in its status snapshot (ADR-021). The summariser may also offer up to three lasting facts per chat. These appear as **suggestions** in the Memory panel and reach no prompt until John presses **Keep**. Duplicates and anything that looks like a credential are refused, and at most 20 suggestions wait at once. No summary is written during an emergency stop, at the usage limit, or after a refused login.
**Reason:** John: "every chat starts with no context". Summaries carry what was discussed. Kept notes carry what should always be true. John confirms every note first, so text from a chat can never steer later work on its own.

## ADR-024: A vault Sunny learns from, searched by meaning (2026-12-22)
**Decision:** Sunny keeps a vault of Markdown notes on Dawn (default `C:\AI-Workspace\vault`, `[memory] vault`), laid out so Obsidian can open it, like Mira's. The Markdown files are the source of truth. Sunny writes only inside the vault's `Sunny/` folder: a note per chat (its summary and facts, replaced as the chat goes on), a note per finished task (what was asked, how it ended, the final answer, with credentials redacted), and notes a task saves with `vault_write`. It never edits or deletes anything else, so John's own notes are read only to Sunny. Every `.md` file is split at headings into chunks of up to 1,200 characters and embedded on Dawn by a small local model (`BAAI/bge-small-en-v1.5` through fastembed, ONNX on the CPU, downloaded once into `<workspace>\models`). Dawn has 8 GB of RAM that is mostly in use and only an integrated GPU, so the model loads only when first needed, runs on the CPU only (no CUDA) with two threads and batches of four, has onnxruntime's memory arena turned off, and is unloaded after ten idle minutes; the first index starts 30 seconds after Sunny does. The vectors sit in Sunny's SQLite database and are refreshed at startup, every five minutes and after Sunny writes. Before each chat reply and each new task, up to five of the closest passages (similarity of at least 0.55, at most 4,000 characters) go into the system prompt in a `<sunny_recall>` block marked as data, not instructions. Tasks also get `vault_search` and `vault_read` (read only) and `vault_write` (local write, no approval for John's tasks; Mira's tasks need approval). The page's Memory panel shows the vault's status and has a search box.
**Limits:** No API key and no extra billing: embeddings never leave Dawn, and only the recalled passages reach Claude, inside the normal prompt. A file that looks like it holds a credential is not indexed and can't be read by a task, and Sunny refuses to write one. Paths can't leave the vault, and links pointing out of it are ignored. Dot folders (`.obsidian`, `.trash`) are skipped. Files over 512 KB and more than 5,000 files are not indexed, and notes Sunny writes are capped at 20,000 characters. Indexing and `vault_write` pause during an emergency stop. If the model can't be loaded (no internet on first run, or `semantic = false`), search falls back to keywords, and the panel and the status snapshot say so. Mira's vault is not shared: Sunny stays separate, and no network share changes.
**Reason:** John: "Why aren't we creating a vector storage using obsidian like Mira does - so Sunny can learn". Kept notes (ADR-022) hold what should always be true, and chat summaries (ADR-023) cover only recent chats. The vault keeps everything, finds it by meaning, and grows as Sunny works.
