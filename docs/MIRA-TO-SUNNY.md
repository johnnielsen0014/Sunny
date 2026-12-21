# Mira to Sunny (milestone M8)

Production Mira on the Legion can ask Sunny to do things on the Surface. Sunny treats these requests as coming from Mira: reading is allowed, but any action that changes something waits for your approval in Sunny's page. Mira can only see the tasks it sent.

## On the Surface (as an administrator, then as sunny-op)

Allow the Legion to reach the listener (Administrator PowerShell):

```powershell
New-NetFirewallRule -DisplayName "Sunny Mira listener" -Direction Inbound -Protocol TCP -LocalPort 8444 -RemoteAddress 192.168.1.222 -Action Allow -Profile Any
```

As sunny-op, make the listener's certificate and a token:

```powershell
cd $HOME\sunny; .\.venv\Scripts\python -m sunny_agent.make_cert --ip 192.168.30.10 --out C:\ProgramData\Sunny\tls
```

```powershell
cd $HOME\sunny; .\.venv\Scripts\python -c "import secrets, keyring; t = secrets.token_hex(32); keyring.set_password('sunny', 'mira-listener-token', t); print(t)"
```

Copy the printed token into your password manager; you will give it to Mira. Then restart Sunny: it prints `Mira listener on https://192.168.30.10:8444/`.

## On the Legion (for Mira)

Copy `C:\ProgramData\Sunny\tls\listener.crt` from the Surface to the Legion (it is public). Mira must trust only that certificate and send the token. A minimal Python client:

```python
import httpx, ssl, time

ctx = ssl.create_default_context(cafile="/path/to/listener.crt")
headers = {"Authorization": "Bearer " + SUNNY_TOKEN}  # load the token from Mira's own secret store
with httpx.Client(base_url="https://192.168.30.10:8444", verify=ctx, headers=headers, timeout=20) as c:
    task_id = c.post("/mira/tasks", json={"prompt": "Open Notepad and type hello"}).json()["id"]
    while (s := c.get(f"/mira/tasks/{task_id}").json())["state"] not in ("completed", "failed", "cancelled"):
        time.sleep(5)
    print(s["state"], s["answer"])
```

API:

| Method | Path | Result |
| --- | --- | --- |
| `POST` | `/mira/tasks` with `{"prompt": "..."}` (up to 4,000 characters) | `202 {"id": ...}`; `429` if 3 Mira tasks are already waiting or 20 were sent in the last hour |
| `GET` | `/mira/tasks/{id}` | `{"id", "state", "detail", "answer"}`; `answer` is Sunny's final reply once completed |
| `GET` | `/health` | `{"ok": true}` |

States: `queued`, `running`, `awaiting_approval`, `usage_limit_reached`, `completed`, `failed`, `cancelled`.

Wiring this client into the mira-agent code is a worker job for later, once mira-agent's exposed keys are rotated and it is back on the worker's repo list.

## Test from the Legion

Expected: `{"ok":true}`. Replace TOKEN with the token:

```powershell
curl.exe --cacert listener.crt -H "Authorization: Bearer TOKEN" https://192.168.30.10:8444/health
```
