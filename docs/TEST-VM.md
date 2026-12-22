# Test VM on Womp (milestone M10, planned)

A Windows virtual machine on Womp that Sunny can operate as a sandbox. A small **hands** service inside the VM gives Sunny the same view it has of the Surface (buttons, fields, windows), so it does not have to work from Remote Desktop screenshots. The owner watches through Remote Desktop and can roll the VM back to a clean checkpoint at any time.

Status: planned. Nothing here is built yet. Build starts after the current pull requests are merged.

## Shape

| Piece | Where | What it does |
| --- | --- | --- |
| Test VM | Hyper-V on Womp, VLAN 30, fixed IP `192.168.30.20` | Windows 11, standard local account `sunny-hands`, checkpoint "clean" |
| Hands service | Inside the VM, port 8445, HTTPS | Runs Sunny's desktop backend (UI Automation, keyboard, mouse, screenshots, app launch) on request |
| Remote backend | Sunny on the Surface | Sends each desktop action to the hands service; tools appear to Claude as `vm_*` |
| Policy gate | Sunny on the Surface | Checks every `vm_*` action exactly like the Surface's own tools; approvals in Sunny's page |
| Remote Desktop | Legion to VM | For the owner to watch. Not used by Sunny |

## Rules

- **Womp stays production.** Sunny never gets access to Womp, Hyper-V or the VM's settings. Only the owner creates, starts, stops and restores the VM.
- **Womp stays on the home LAN.** Only the VM's virtual network adapter is tagged VLAN 30.
- **Same trust model as Dusk.** The hands service accepts only the Surface (`192.168.30.10`), requires a token, and uses its own certificate that Sunny pins.
- **The emergency stop reaches the VM.** Pressing stop on the Surface denies every action in Sunny's gate and also tells the hands service to refuse input until Sunny is resumed.
- **No secrets in the VM.** No personal accounts, no saved passwords, no banking. The browser block list applies there too.
- **Roll back freely.** The VM restores to the "clean" checkpoint whenever the owner wants.

## Owner setup (when M10 starts; guide to follow)

1. **Flex Mini port 4 (Womp):** keep the native network as the home LAN and allow VLAN 30 (AI-Windows) tagged as well.
2. **Hyper-V on Womp:** an external virtual switch on Womp's network adapter, with "Allow management operating system to share" on and no VLAN for the host. The VM's network adapter gets VLAN ID 30.
3. **UniFi:** Fixed IP `192.168.30.20` for the VM, an IP group `Sunny-TestVM`, and one rule: Legion to `Sunny-TestVM` on TCP and UDP 3389 (Remote Desktop). The existing AI-Windows drop rules already keep the VM away from the home LAN.
4. **Inside the VM:** Windows 11, a standard local account `sunny-hands`, Python, the Sunny code, and the hands service started at sign-in. Then take the "clean" checkpoint.

## Things to test early

- **Womp's own traffic** must stay on the home LAN after port 4 carries VLAN 30: Womp keeps `192.168.1.222`.
- **The VM must get `192.168.30.x`** and must not reach `192.168.1.x` (same tests as `NETWORK.md` F3).
- **Wi-Fi client isolation:** the Surface is on Wi-Fi with client isolation on, and the VM is wired on the same VLAN. Check that the Surface can reach the VM on port 8445. If isolation blocks it, the fix is an exception for that one address, or a cable for the Surface later.

## Build plan

1. `sunny_hands`: an HTTPS service (Starlette and uvicorn) that wraps the existing `WindowsBackend`. It has the same token, client and pinned-certificate checks as the worker, plus a stop endpoint.
2. `RemoteBackend` on the Surface: implements the same desktop interface as `WindowsBackend` over HTTPS, so the existing tools work unchanged under `vm_*` names.
3. The policy gate gets `vm.*` tool specs, and the emergency stop is passed on to the VM.
4. Tests: an end-to-end test against the real hands app with a fake desktop, and pinned-certificate and stop tests. The real desktop is tested in the VM.
5. Guides: `INSTALL-TEST-VM.md` with one-line commands for Hyper-V, UniFi and the VM.
