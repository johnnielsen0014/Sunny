# T14 coding worker (milestone M5)

These steps set up the worker on the ThinkPad T14, named Dusk (Ubuntu 24.04). Every command is one line. Run them in a terminal on your own admin account unless a step says "as sunny-worker". Paste any error back into the thread.

Before you start: Dusk is on its own Wi-Fi network (the SSID tied to VLAN 40) with fixed IP `192.168.40.10`, and the `NETWORK.md` Part F tests pass.

## 1. Service account and folders

```bash
sudo adduser --disabled-password --gecos "Sunny worker" sunny-worker && sudo mkdir -p /srv/sunny-worker/tls /etc/sunny-worker/credentials && sudo chown -R sunny-worker:sunny-worker /srv/sunny-worker && sudo chmod 700 /etc/sunny-worker/credentials
```

## 2. Only the Sunny Wi-Fi, keep running with the lid closed

Delete every saved Wi-Fi network except Dusk's own, keep its real MAC address (so the Fixed IP sticks) and turn off Wi-Fi power saving. Replace `DUSK-SSID` with the SSID's exact name (keep the quotes):

```bash
KEEP='DUSK-SSID'; nmcli -t -f NAME,TYPE connection show | awk -F: '$2=="802-11-wireless"{print $1}' | grep -vxF "$KEEP" | while read -r c; do sudo nmcli connection delete "$c"; done; sudo nmcli connection modify "$KEEP" 802-11-wireless.cloned-mac-address permanent 802-11-wireless.powersave 2 connection.autoconnect yes && sudo nmcli connection up "$KEEP"
```

Check (expected: only Dusk's SSID, and `192.168.40.10`):

```bash
nmcli -t -f NAME,TYPE connection show | grep wireless; ip -4 -brief addr | grep 192.168.40
```

Keep working when the lid is closed and never suspend:

```bash
sudo mkdir -p /etc/systemd/logind.conf.d && printf '[Login]\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\nHandleLidSwitchDocked=ignore\n' | sudo tee /etc/systemd/logind.conf.d/sunny.conf > /dev/null && sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target && sudo systemctl restart systemd-logind
```

## 3. Tools

```bash
sudo apt update && sudo apt install -y git python3.12-venv openssl ufw
```

Install Claude Code for the service account and sign in with your Claude subscription. Pick the Claude.ai account option, **not** an API key ([official setup page](https://code.claude.com/docs/en/setup)):

```bash
sudo -iu sunny-worker bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
```

```bash
sudo -iu sunny-worker /home/sunny-worker/.local/bin/claude
```

Type `/login` if it does not ask, finish the browser sign-in, then `/exit`.

## 4. Install the worker code

```bash
sudo -u sunny-worker git clone https://github.com/johnnielsen0014/sunny.git /srv/sunny-worker/app && sudo -u sunny-worker python3.12 -m venv /srv/sunny-worker/venv && sudo -u sunny-worker /srv/sunny-worker/venv/bin/pip install -e "/srv/sunny-worker/app[test]"
```

Copy the config and edit it if needed (the `[worker_service]` section is what the worker reads):

```bash
sudo cp /srv/sunny-worker/app/config.example.toml /etc/sunny-worker/config.toml && sudo chmod 644 /etc/sunny-worker/config.toml
```

## 5. TLS certificate

The worker makes its own certificate. Sunny on the Surface trusts only this exact certificate, so no certificate authority is involved.

```bash
sudo -u sunny-worker openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1825 -subj "/CN=sunny-worker" -addext "subjectAltName=IP:192.168.40.10" -keyout /srv/sunny-worker/tls/worker.key -out /srv/sunny-worker/tls/worker.crt && sudo chmod 600 /srv/sunny-worker/tls/worker.key
```

Show the certificate so you can copy it to the Surface (it is public, not a secret). Select everything from `-----BEGIN CERTIFICATE-----` to `-----END CERTIFICATE-----`:

```bash
cat /srv/sunny-worker/tls/worker.crt
```

On the Surface, save it as `C:\ProgramData\Sunny\worker.crt` (section 9 of `INSTALL-WINDOWS.md`).

## 6. Secrets

**Worker token** (shared with Sunny). This makes a random token and stores it where only the service can read it. Section 9 of `INSTALL-WINDOWS.md` stores the same token on the Surface:

```bash
openssl rand -hex 32 | sudo tee /etc/sunny-worker/credentials/worker-token > /dev/null && sudo chmod 600 /etc/sunny-worker/credentials/worker-token
```

**GitHub token.** Create a fine-grained personal access token at github.com → Settings → Developer settings → Fine-grained tokens:
- Resource owner: you. Repository access: **Only select repositories**: `sunny` (add `mira-agent` only after its keys are rotated).
- Permissions: Contents **Read and write**, Pull requests **Read and write**, Metadata Read. Nothing else.
- Expiry: 90 days.

Then store it without it appearing in your shell history (paste it when asked, then press Enter):

```bash
read -rs -p "GitHub token: " T && echo "$T" | sudo tee /etc/sunny-worker/credentials/github-token > /dev/null && unset T && sudo chmod 600 /etc/sunny-worker/credentials/github-token && echo
```

The `protect-main` ruleset on GitHub stops anything, including this token, from pushing to `main`. The worker only pushes `sunny/<job>` branches and opens draft PRs.

## 7. Firewall: only the Surface may connect

```bash
sudo ufw default deny incoming && sudo ufw allow from 192.168.30.10 to any port 8443 proto tcp && sudo ufw allow from 192.168.1.222 to any port 22 proto tcp && sudo ufw enable
```

(The SSH rule lets you manage the T14 from the Legion. Drop it if you don't use SSH.)

## 8. Start the service

```bash
sudo cp /srv/sunny-worker/app/deploy/sunny-worker.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now sunny-worker && systemctl status sunny-worker --no-pager
```

## 9. What to paste back

```bash
systemctl is-active sunny-worker; sudo ufw status numbered; nmcli -t -f NAME,TYPE connection show | grep wireless; sudo -u sunny-worker /home/sunny-worker/.local/bin/claude --version; curl -sk -o /dev/null -w "%{http_code}\n" https://192.168.40.10:8443/health
```

To show the token when you set up the Surface: `sudo cat /etc/sunny-worker/credentials/worker-token`

The last line should print `403`: the worker is up and refuses every machine except the Surface.

## Troubleshooting

The worker runs as the systemd unit `sunny-worker` (`sunny-worker.service`).

Check whether it is running:

```bash
systemctl status sunny-worker --no-pager
```

View its logs from the journal:

```bash
sudo journalctl -u sunny-worker --no-pager -n 100   # last 100 lines
sudo journalctl -u sunny-worker -f                  # follow live
sudo journalctl -u sunny-worker --since "1 hour ago"
sudo journalctl -u sunny-worker --since "2026-01-01 09:00" --until "2026-01-01 10:00"
```
