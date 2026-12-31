# Backup and restore (production)

You need **two** things to get everything back. They are never in the same file.

| Backup | Command | Content |
|---|---|---|
| Data | `bash scripts/prod/backup.sh` | both databases, database roles, realm settings |
| Secrets | `sudo bash scripts/prod/backup_secrets.sh` | `.env.production` and the encryption key file |

Both are encrypted with [age](https://github.com/FiloSottile/age) for the public key in
`BACKUP_AGE_RECIPIENT`. The server cannot open its own backups; only the private key on your PC
can (`backup-key.txt`, runbook step 7).

**Without the encryption key file, saved names, emails, phone numbers and messages stay
unreadable, even with a perfect data backup.** That is how the encryption is meant to work.

One private key opens both files. For more safety make a second pair and add
`SECRETS_AGE_RECIPIENT=age1...` to the env file; then the secrets need their own key.

## What the backup script guarantees

- The dumps are encrypted while they are written. No readable dump is stored on the disk.
- An empty or unencrypted part stops the script and nothing is kept.
- Checksums inside and outside the file.
- 7 daily and 4 weekly files in `/var/backups/sales-agent`; older ones are removed only after
  a new backup is complete. Secrets backups are never removed.
- Users and passwords of the login server are in the Keycloak database dump. `realm.json` is
  only a readable reference of the settings; Keycloak hides secrets in it.

## Download to Windows

```powershell
scp -i "$HOME\.ssh\lightsail.pem" "ubuntu@IP:/var/backups/sales-agent/daily/*" D:\Backups\sales-agent\daily\
cd D:\Backups\sales-agent\daily
Get-ChildItem *.tar | ForEach-Object { if ((Get-FileHash $_).Hash -eq (Get-Content "$_.sha256").Split()[0]) { "ok      $($_.Name)" } else { "DAMAGED $($_.Name)" } }
```

## Restore drill

Do it once after the first backup, then every month. It restores into a throwaway database
without network, checks the contents and the encryption key, and removes the database.
Production is not touched.

The private key is needed on the server for a few minutes. `/dev/shm` is memory, not disk:

```powershell
scp -i "$HOME\.ssh\lightsail.pem" D:\Backups\sales-agent\backup-key.txt ubuntu@IP:/dev/shm/key.txt
```

```bash
chmod 600 /dev/shm/key.txt
bash scripts/prod/restore.sh drill /var/backups/sales-agent/daily/sales-agent-....tar --identity /dev/shm/key.txt
rm /dev/shm/key.txt
```

**Expect:** the number of tenants, conversations and leads, `status: ok` and `Drill passed`.
Only a quick look at the file: use `check` in place of `drill`.

## Restore onto a new server

The script refuses if a production service is running or a database holds any table. There is no
option to overwrite. So this is for a **new, empty** server.

1. Runbook steps 1 to 6 on the new server, `git clone`, and check out the commit shown by
   `restore.sh check` (`git checkout ...`). Do **not** run `init_secrets.py`.
2. Copy the secrets backup, the data backup and the private key (into `/dev/shm`) to the server.
3. Put the env file and the key file back in their old places, with their old owners:

   ```bash
   age -d -i /dev/shm/key.txt sales-agent-secrets-....tar.age | sudo tar -C / --same-owner -xpf -
   python3 scripts/prod/check_env.py
   ```

   The env file returns to the folder it had before. Clone the repository into the same place.
4. Restore, then start:

   ```bash
   bash scripts/prod/restore.sh apply sales-agent-....tar --identity /dev/shm/key.txt
   SKIP_BACKUP=1 bash scripts/prod/deploy.sh
   rm /dev/shm/key.txt
   ```

5. Check that the key fits the data (`status: ok`):

   ```bash
   bash scripts/prod/compose.sh run --rm -T -v /etc/sales-agent/data-keys.json:/run/keys/data-keys.json:ro -e DATA_KEYS_FILE=/run/keys/data-keys.json db-bootstrap python -m app.crypto.check_keys --verify
   ```

6. Point the hostname to the new server and log in.

If you must bring back an old state on the *same* server, do it on a new server first and switch
the hostname. That way the current data is never at risk.

## Development

The Windows development stack keeps its own procedure: [DEVOPS.md](../DEVOPS.md).
