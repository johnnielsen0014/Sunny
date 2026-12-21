# Sunny network configuration (milestone M1)

Goal: the Surface and the T14 reach the internet, the Surface reaches one port on the T14, the Legion reaches the few ports listed below, and nothing on either Sunny network can open a connection into the home LAN.

All steps are done by the owner in the UniFi Network application (10.6.109, Cloud Key at `192.168.1.30`). Menu names can differ slightly between versions; the field names are what matter. **Do not connect the Surface or the T14 (Dusk) to their Wi-Fi networks until Part D passes**, because the USG routes freely between networks until the rules exist.

## Fixed facts

| Item | Value |
| --- | --- |
| Gateway | USG-3P, `192.168.1.1`, legacy firewall rules (no zone-based firewall) |
| Home LAN (KLAN) | `192.168.1.0/24`, DHCP `.100` to `.254` |
| Legion ("Womp") | `192.168.1.222`, Flex Mini port 4 |
| AI-Windows | VLAN 30, `192.168.30.0/24`, Surface, on its own Wi-Fi network (SSID) tied to VLAN 30 |
| AI-Linux | VLAN 40, `192.168.40.0/24`, T14 (Dusk), on its own Wi-Fi network (SSID) tied to VLAN 40 |
| Surface fixed IP | `192.168.30.10` |
| T14 fixed IP | `192.168.40.10` |
| Path to gateway | Flex Mini port 2, meshed AP, Wi-Fi to Hub AP, US-8-150W, USG |
| IPv6 | Disabled on WAN and all networks |

## Ports allowed to cross

| From | To | Port | Purpose |
| --- | --- | --- | --- |
| Surface `192.168.30.10` | T14 `192.168.40.10` | TCP 8443 | Coding jobs |
| Legion `192.168.1.222` | Surface `192.168.30.10` | TCP and UDP 3389 | Remote Desktop |
| Legion `192.168.1.222` | Surface `192.168.30.10` | TCP 8444 | Mira's requests to Sunny |
| Legion `192.168.1.222` | T14 `192.168.40.10` | TCP 22 | SSH administration |

Everything else between networks is dropped. Replies to allowed connections are let back through by rule 1.

## Part A: fix the Legion's address

1. Open Client Devices, select the Legion (Womp, `192.168.1.222`), open its Settings.
2. Turn on Fixed IP Address and keep `192.168.1.222`. Save.

The address is inside the DHCP range, so without this the firewall rules could stop matching after a lease change.

## Part B: check the two networks

In Settings, Networks, open AI-Windows and AI-Linux and confirm for each:

- VLAN ID 30 (AI-Windows) and 40 (AI-Linux).
- Gateway IP and subnet `192.168.30.1/24` and `192.168.40.1/24`.
- DHCP server on; DNS server left as the gateway (auto).
- IPv6 interface type: None.
- Multicast DNS: off. IGMP snooping: any.
- AI-Windows: used only by the Surface's own SSID; AI-Linux: used only by the T14's own SSID (see Part B2).

## Part B2: the Sunny Wi-Fi networks

Both laptops join their networks over Wi-Fi: the Surface on an SSID tied to AI-Windows (VLAN 30), the T14 (Dusk) on a separate SSID tied to AI-Linux (VLAN 40). In Settings, WiFi, open each SSID and check:

- Network: **AI-Windows** for the Surface's SSID, **AI-Linux** for Dusk's. This is what keeps each laptop isolated; the firewall rules work by IP address, so they apply on Wi-Fi exactly as on a cable.
- Security: WPA2 or WPA3 Personal, each with its own long passphrase used for nothing else. Only that laptop gets it.
- Client device isolation: on.
- Broadcasting APs: all is fine. 5 GHz preferred.

The Flex Mini port 3 and 5 profiles can stay as AI-Windows and AI-Linux for future cables.

## Part C: create groups

In Settings, Profiles (or Security), Port and IP Groups, create:

| Name | Type | Members |
| --- | --- | --- |
| `Private-Ranges` | IPv4 address/subnet | `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` |
| `Legion` | IPv4 address/subnet | `192.168.1.222` |
| `Sunny-Surface` | IPv4 address/subnet | `192.168.30.10` |
| `Sunny-T14` | IPv4 address/subnet | `192.168.40.10` |
| `Sunny-Nets` | IPv4 address/subnet | `192.168.30.0/24`, `192.168.40.0/24` |
| `Port-RDP-Mira` | Port group | `3389`, `8444` |
| `Port-Worker` | Port group | `8443` |
| `Port-SSH` | Port group | `22` |
| `Port-DNS` | Port group | `53` |
| `Port-DHCP` | Port group | `67` |

## Part D: firewall rules

In Settings, Security, Firewall Rules (the legacy list), create these in this order. For every rule: Rule applied: Before predefined rules; Enabled: on; logging on for the Drop rules.

| # | Type | Description | Action | Protocol | Source | Destination | Extra |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | LAN In | Allow established and related | Accept | All | Any | Any | Match state Established and Related only |
| 2 | LAN In | Legion to Surface RDP and Mira | Accept | TCP and UDP | IP group `Legion` | IP group `Sunny-Surface`, port group `Port-RDP-Mira` | |
| 3 | LAN In | Legion to T14 SSH | Accept | TCP | IP group `Legion` | IP group `Sunny-T14`, port group `Port-SSH` | |
| 4 | LAN In | Surface to T14 worker | Accept | TCP | IP group `Sunny-Surface` | IP group `Sunny-T14`, port group `Port-Worker` | |
| 5 | LAN In | Drop AI-Windows to private | Drop | All | Network AI-Windows | IP group `Private-Ranges` | |
| 6 | LAN In | Drop AI-Linux to private | Drop | All | Network AI-Linux | IP group `Private-Ranges` | |
| 7 | LAN In | Drop LAN to Sunny networks | Drop | All | Network KLAN | IP group `Sunny-Nets` | |
| 8 | LAN Local | Sunny DNS and DHCP to gateway | Accept | TCP and UDP | IP group `Sunny-Nets` | Port groups `Port-DNS` and `Port-DHCP` | Make two rules if one rule takes only one port group |
| 9 | LAN Local | Drop Sunny to gateway | Drop | All | IP group `Sunny-Nets` | Any | |

Rules 5 and 6 cover the Legion, Home Assistant, the Cloud Key, the access points and every other home device. Rule 9 blocks the USG's own web page and SSH from the Sunny networks.

## Part E: switch ports

In UniFi Devices, open the Flex Mini, then Port Manager:

| Port | Native network | Tagged VLAN management | Device |
| --- | --- | --- | --- |
| 1 | unchanged | unchanged | empty |
| 2 | unchanged (uplink to the AP) | Allow All | meshed AP |
| 3 | AI-Windows | Block All | Surface |
| 4 | unchanged (KLAN) | unchanged | Legion |
| 5 | AI-Linux | Block All | T14 |

If the Flex Mini offers no "Block All" option, write down what it does offer and tell Claude before continuing. The uplinks between the meshed AP, the Hub AP, the US-8-150W and the USG must allow all VLANs (the UniFi default).

## Part F: tests

Run these in order. Commands are one line each.

### F1. VLANs cross the mesh (before plugging in either laptop)

Connect any spare device (a phone is fine) to the Surface's SSID. It should get a `192.168.30.x` address and open a web page, then forget the network on that device. Do the same with Dusk's SSID: it should get `192.168.40.x`. If either gives no address, stop and check that the SSID points at the right network.

### F2. Set fixed IPs for the Sunny laptops

On the Surface, first turn off random hardware addresses so the Fixed IP sticks: Settings, Network and internet, Wi-Fi, Random hardware addresses: Off. Then connect it to its SSID, and in that network's properties set Random hardware addresses to Off as well. Forget the normal home Wi-Fi network (step 4 of `INSTALL-WINDOWS.md` does this).

On Dusk, keep its Wi-Fi MAC fixed and remove every other saved Wi-Fi network (step 2 of `INSTALL-LINUX.md`).

In Client Devices, give the Surface Fixed IP `192.168.30.10` and Dusk Fixed IP `192.168.40.10`, both against their Wi-Fi MACs. Reconnect both (turn Wi-Fi off and on).

### F3. From the Surface (PowerShell)

Internet and Claude reachable (both should say `TcpTestSucceeded : True`):

`Test-NetConnection api.anthropic.com -Port 443`

`Test-NetConnection github.com -Port 443`

Home LAN unreachable (each should say `TcpTestSucceeded : False`):

`Test-NetConnection 192.168.1.222 -Port 445`

`Test-NetConnection 192.168.1.222 -Port 3389`

`Test-NetConnection 192.168.1.30 -Port 443`

`Test-NetConnection 192.168.1.1 -Port 443`

`Test-NetConnection 192.168.30.1 -Port 22`

`Test-NetConnection 192.168.40.10 -Port 22`

No home device visible at Layer 2 (should print nothing):

`arp -a | findstr "192.168.1."`

### F4. From the T14 (terminal)

Internet reachable (should print an HTTP status line):

`curl -sI https://github.com | head -n 1`

Home LAN and Surface unreachable (each should end in a timeout or failure, never "succeeded"):

`nc -vz -w 3 192.168.1.222 445; nc -vz -w 3 192.168.1.30 443; nc -vz -w 3 192.168.1.1 443; nc -vz -w 3 192.168.40.1 22; nc -vz -w 3 192.168.30.10 3389`

### F5. From the Legion (PowerShell)

Allowed ports are reachable only once their services exist (Remote Desktop in M2, SSH when enabled on the T14, 8443 and 8444 in later milestones). Now check that other ports are closed (each should say `False`):

`Test-NetConnection 192.168.30.10 -Port 445`

`Test-NetConnection 192.168.40.10 -Port 8443`

### F6. Record the results

Paste the output of F3 to F5 into the thread. Claude records them in `TESTING.md`.

## Notes

- The USG-3P is end-of-life and gets no more security updates. These rules work on it today; plan a gateway upgrade.
- The Surface must only ever join its own SSID. The same goes for Dusk and its SSID. If either joins the home Wi-Fi it leaves the isolated network, which is why the install guides delete every other saved Wi-Fi network.
- Wi-Fi is less steady than a cable for Remote Desktop and long jobs. Cables on Flex Mini ports 3 and 5 can replace it later with no rule changes.
