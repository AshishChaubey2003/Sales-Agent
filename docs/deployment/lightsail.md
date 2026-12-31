# Runbook: Sales-Agent on one AWS Lightsail server

For a beginner with Windows PowerShell at home and Ubuntu 24.04 on the server.
Do one step, compare with **Expect**, then go on. Nothing here is automatic: no
script creates, changes or deletes anything in AWS.

- **PC** = PowerShell on Windows. **SERVER** = the Ubuntu prompt after `ssh`.
- `NAME` = your public hostname, `IP` = the server's static IP address.
- Use invented demo data only. AWS says Free Plan accounts are not for sensitive data.
- Never run `docker compose down -v` or `docker volume rm`: the volumes are the data.

What runs: Caddy (HTTPS, the only public service), the API, PostgreSQL, Redis, Keycloak
with its own PostgreSQL, and the retention worker as a dry run. See
[configuration.md](configuration.md) for settings and
[backup-restore.md](backup-restore.md) for backups.

| Address | Content |
|---|---|
| `https://NAME/` | Customer chat |
| `https://NAME/admin/` | Admin dashboard |
| `https://NAME/widget.js` | Widget for other websites |
| `https://NAME/api/...` | API, only the parts the browser apps use |
| `https://NAME/kc/...` | Login pages, not the Keycloak administration |

## 1. The server

In the Lightsail console (you, not a script): Ubuntu 24.04 LTS, 4 GB plan ($24 a month),
Mumbai, automatic snapshots off. Then:

- **Networking > Attach static IP.** Free while attached; it costs money if you keep it
  without a server.
- **IPv4 Firewall:** SSH 22 (best: restricted to your own IP address), HTTP 80, HTTPS 443.
  Remove everything else.
- **IPv6 Firewall:** remove 80 and 443. The stack answers on IPv4 only, so that every
  visitor's address is known to the rate limits.
- **Account > SSH keys:** download the default key (`.pem`).

A stopped Lightsail server still costs the full price. Only deleting it stops the cost.

**PC**

```powershell
mkdir $HOME\.ssh -Force
Move-Item "$HOME\Downloads\LightsailDefaultKey-ap-south-1.pem" "$HOME\.ssh\lightsail.pem"
icacls "$HOME\.ssh\lightsail.pem" /inheritance:r /grant:r "$($env:USERNAME):(R)"
ssh -i "$HOME\.ssh\lightsail.pem" ubuntu@IP
```

**Expect:** the prompt `ubuntu@ip-...:~$`. "Permission denied": the key file is wrong or
other Windows users can read it. "Timed out": check the firewall and the IP.

**SERVER**

```bash
lsb_release -d && free -h && df -h /
sudo apt update && sudo apt upgrade -y
sudo apt install -y git age unattended-upgrades
[ -f /var/run/reboot-required ] && sudo reboot
```

**Expect:** Ubuntu 24.04, about 3.8 GB memory, about 77 GB disk.

## 2. SSH

`ubuntu` is already a normal user with `sudo`; use it for everything. Switch off
passwords and root logins:

```bash
printf 'PasswordAuthentication no\nPermitRootLogin no\nKbdInteractiveAuthentication no\n' | sudo tee /etc/ssh/sshd_config.d/01-hardening.conf
sudo sshd -t && sudo systemctl reload ssh
sudo sshd -T | grep -E '^(passwordauthentication|permitrootlogin)'
```

**Expect:** both `no`. Keep this window open and test a second login from the PC before
you close it.

## 3. Firewall on the server

```bash
sudo ufw allow 22/tcp && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp
sudo ufw --force enable && sudo ufw status
```

**Expect:** `Status: active` with 22, 80 and 443. Important: Docker's published ports go
around ufw. The real protection is that `compose.prod.yaml` publishes only 80 and 443, plus
the Lightsail firewall from step 1.

## 4. Docker

Docker's own packages, from <https://docs.docker.com/engine/install/ubuntu/>:

```bash
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt update && sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker ubuntu
exit
```

Log in again, then `docker run --rm hello-world && docker compose version`.
**Expect:** "Hello from Docker!" and version 2 or newer. Whoever is in the `docker` group is
as powerful as root; add nobody else.

## 5. Swap

A safety net for image builds, not a replacement for memory.

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-swap.conf && sudo sysctl --system > /dev/null
free -h
```

**Expect:** `Swap: 2.0Gi`.

## 6. Hostname

You create this account yourself. A free dynamic-DNS name (for example DuckDNS) is enough.
Point it to the server's static **IPv4** address and create no IPv6 (AAAA) entry.

**PC:** `Resolve-DnsName NAME` **Expect:** one line with your IP.

Choose the name carefully: it is built into the frontends, the login server and every user
record. See "Changing the hostname" in [configuration.md](configuration.md).

## 7. Backup key and production secrets

**PC:** make the key pair that opens your backups. The private part never leaves your PC.

```powershell
winget install FiloSottile.age
mkdir D:\Backups\sales-agent -Force
age-keygen -o D:\Backups\sales-agent\backup-key.txt
```

**Expect:** `Public key: age1...`. Copy that public line. Store a second copy of
`backup-key.txt` somewhere safe: without it, no backup can be opened.

**SERVER**

```bash
git clone https://github.com/AshishChaubey2003/Sales-Agent.git
cd Sales-Agent
sudo python3 scripts/prod/init_secrets.py --host NAME --groq-model MODEL --backup-recipient age1...
```

`MODEL` is a model id from your Groq console. The Groq key is asked at a hidden prompt.
**Expect:** two `created` lines and no secret on the screen. "already exists" means: it was
done before and nothing was changed.

## 8. The encryption key

Step 7 also created `/etc/sales-agent/data-keys.json`. It encrypts names, emails, phone
numbers and messages in the database.

> **If this file is lost, that data can never be read again, not even from a backup.**

Make the encrypted copy now, and copy it to your PC:

```bash
sudo mkdir -p /var/backups/sales-agent && sudo chown ubuntu:ubuntu /var/backups/sales-agent && chmod 700 /var/backups/sales-agent
sudo bash scripts/prod/backup_secrets.sh
```

**PC**

```powershell
scp -i "$HOME\.ssh\lightsail.pem" "ubuntu@IP:/var/backups/sales-agent/secrets/*" D:\Backups\sales-agent\secrets\
```

(Create the folder first.) Keep it apart from the database backups.

## 9-11. Database, migrations and login server

One script does steps 9, 10, 11, 13 and 14 in the right order:

```bash
bash scripts/prod/deploy.sh
```

| It does | Meaning |
|---|---|
| checks the settings | stops on a missing, weak or example value |
| builds three images | API, Keycloak, web (5 to 15 minutes the first time) |
| `db-bootstrap` | database roles, passwords, migrations up to 0012 |
| `migrate` | the other migrations, as the limited `app_owner` |
| starts Keycloak | imports the `sales-agent` realm, only if it does not exist |
| starts API, worker, web | Caddy gets the HTTPS certificate |

**Expect:** `Done.` and every service `healthy`. Two warnings about `CHAT_...` are normal now.
Safe to repeat: it never deletes data.

### Keycloak administration through SSH

The admin console is not on the internet. When you need it:

```bash
bash scripts/prod/keycloak_console.sh
```

It starts a second, private Keycloak and shows the command for the tunnel. **PC**, new window:

```powershell
ssh -i "$HOME\.ssh\lightsail.pem" -N -L 8081:172.30.10.31:8080 ubuntu@IP
```

Open `http://localhost:8081/kc/admin/`. The user is `admin`; read the password on the server
with `grep KEYCLOAK_ADMIN_PASSWORD .env.production`. Press Enter in the first window when you
are finished. Logins pause for about a minute while Keycloak restarts.

**Changing the realm later:** `realm-export.json` is read only once, for an empty database. A
new version of the file never overwrites users or settings, so make later changes by hand in
this console (and in the file, for new installations).

## 12. First company and owner

```bash
bash scripts/prod/compose.sh run --rm first-owner --slug demo --name "Demo Shop" --email YOU@EXAMPLE.ORG
```

Type a password of at least 12 characters twice (it is not shown).
**Expect:** `owner access: granted` and the `tenant id`. Copy the tenant id. Running it again
changes nothing. There is no page for adding team members yet; this command with
`--additional-owner` is the only way to add another owner.

## 13. Chat page

The chat needs the company's public key, which exists only now.

1. Log in at `https://NAME/admin/` (step 17) and enter the tenant id.
2. **Widget settings > Create widget key.** Add `https://NAME` to the allowed origins and
   press **Save origins**. Copy the key.
3. On the server, put both public values into the env file and rebuild the web image:

```bash
nano .env.production      # CHAT_TENANT_ID=...   CHAT_PUBLIC_KEY=...
bash scripts/prod/compose.sh build web && bash scripts/prod/compose.sh up -d --wait web
```

## 14. Starting and stopping

```bash
bash scripts/prod/compose.sh ps            # state
bash scripts/prod/compose.sh stop          # stop, keep everything
bash scripts/prod/compose.sh up -d --wait  # start
```

After a reboot everything starts by itself.

## 15. HTTPS

**PC:** `curl.exe -I https://NAME/` **Expect:** `HTTP/1.1 200 OK` without a certificate error.

If not: `bash scripts/prod/compose.sh logs --tail=50 web`. Usual reasons: the name does not
point to this IP yet, or port 80 is closed in Lightsail. Let's Encrypt limits failed tries;
while you search, set `ACME_CA=https://acme-staging-v02.api.letsencrypt.org/directory` and
remove it again when it works.

## 16. Health checks

```bash
curl -s https://NAME/api/health
bash scripts/prod/compose.sh exec api python -c "import urllib.request as u; [print(p, u.urlopen('http://127.0.0.1:8000/health'+p).read().decode()) for p in ('/db','/redis','/keys')]"
bash scripts/prod_route_smoke.sh NAME
```

**Expect:** `healthy`, `up`, `up`, `configured: true`, and `route smoke test passed`: the
last one tries about 100 addresses, including many that must stay closed.

## 17. Admin login

Open `https://NAME/admin/`, press **Sign in**. The first time you scan a QR code with an
authenticator app and enter your name. **Expect:** the Overview page. "Forbidden" means a
wrong tenant id. After five wrong passwords Keycloak blocks the user for a while.

## 18. Customer chat

Open `https://NAME/`. **Expect:** "Online". "Unavailable" means the Groq key or model is
missing; after changing them run `bash scripts/prod/compose.sh up -d --wait api`.

## 19. Widget on another website

In **Widget settings**, add the other site's exact address (for example
`https://www.my-shop.org`) and copy the snippet into that page. **Expect:** the round button in
the corner. A site that is not in the list gets "not available".

## 20. Groq

Ask the chat a question about a product you created. **Expect:** an answer within seconds.
If answers fail: `bash scripts/prod/compose.sh logs --tail=50 api`. Status 429 means the free
limit is used up; wait, or lower `RATE_LIMIT_VISITOR_TENANT_MESSAGES`. The app has no daily
limit, so many visitors can use up a free daily allowance.

## 21. Backups

```bash
bash scripts/prod/backup.sh
crontab -e
```

Add this line for a backup every night (20:17 UTC is 01:47 in India):

```
17 20 * * * cd /home/ubuntu/Sales-Agent && bash scripts/prod/backup.sh >> /var/backups/sales-agent/backup.log 2>&1
```

Download at least weekly and do one restore drill before you trust it:
[backup-restore.md](backup-restore.md).

## 22. Update and rollback

```bash
cd ~/Sales-Agent && git fetch && git log --oneline HEAD..origin/main
git pull --ff-only && bash scripts/prod/deploy.sh
```

A backup is made before the migrations. To go back, note the old commit first:

```bash
git checkout OLD_COMMIT && bash scripts/prod/deploy.sh
```

This works only if the update had **no new migration** (compare
`ls backend/migrations/versions`): the scripts never downgrade a database. Otherwise repair
forward, or restore the backup from before the update on a new server.
Return with `git checkout main`.

Old images use disk space: `docker image ls 'sales-agent-*'`, then
`docker image rm sales-agent-api:OLDTAG` for each tag you no longer need.

## 23. Watching memory, disk and credit

```bash
free -h; df -h /; docker stats --no-stream
```

**Expect:** about 1.5 GB of 4 GB used. A container that keeps restarting is often at its
memory limit: `docker inspect -f '{{.State.OOMKilled}}' sales-agent-prod-keycloak-1`.

Credit: the 4 GB server uses about $0.79 a day, so $100 lasts about 126 days. Look at Billing >
Credits every week, and act at $50, $25 and $10. A budget alert only sends a message; it stops
nothing. Never press "Upgrade plan". When the credit or the plan ends, AWS closes the account.

## 24. Shutting down for good

1. `bash scripts/prod/backup.sh` and `sudo bash scripts/prod/backup_secrets.sh`.
2. Download both and run a restore drill. Do not go on before it passes.
3. `bash scripts/prod/compose.sh stop`.
4. In the Lightsail console, you delete the instance, then release the static IP, and check
   that no snapshot or disk is left. This cannot be undone.
5. Remove the hostname at your DNS provider and the key in the Groq console.
