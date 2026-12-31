#!/usr/bin/env bash
# Encrypted copy of .env.production and the encryption key file, separate from the
# database backups:   sudo bash scripts/prod/backup_secrets.sh
# Run it after the first setup and after every change of a password or key.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need age tar sha256sum
[ -r "$ENV_FILE" ] || die "cannot read $ENV_FILE"
key_file="$(env_value DATA_KEYS_FILE)"
{ [ -n "$key_file" ] && [ -r "$key_file" ]; } || die "cannot read the key file. Run this with sudo"

# A different key pair for this file is safer; the backup key is the fallback.
recipient="$(env_value SECRETS_AGE_RECIPIENT)"
recipient="${recipient:-$(env_value BACKUP_AGE_RECIPIENT)}"
[[ "$recipient" =~ ^age1[a-z0-9]{58}$ ]] \
  || die "BACKUP_AGE_RECIPIENT in $ENV_FILE is not an age public key (age1...)"

target="$BACKUP_DIR/secrets"
mkdir -p "$target"
file="$target/sales-agent-secrets-$(date -u +%Y%m%dT%H%M%SZ).tar.age"
tar -C / -cf - "${ENV_FILE#/}" "${key_file#/}" | age -r "$recipient" -o "$file.partial"
mv "$file.partial" "$file"
(cd "$target" && sha256sum "$(basename "$file")" >"$(basename "$file").sha256")
# With sudo the files belong to root; the operator has to be able to download them.
if [ -n "${SUDO_UID:-}" ]; then chown "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$target" "$file" "$file.sha256"; fi
say "Secrets backup ready: $file"
echo "Copy it to your PC and keep it in a different place than the database backups."
echo "Old secrets backups are never deleted automatically."
