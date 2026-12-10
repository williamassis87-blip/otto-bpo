#!/usr/bin/env bash
# Backup diário do PostgreSQL (agende no cron: 0 2 * * * /caminho/scripts/backup.sh)
# Guarde cópia FORA do servidor (S3, Google Drive, outro data center).
set -euo pipefail
DESTINO="${BACKUP_DIR:-./backups}"
mkdir -p "$DESTINO"
ARQ="$DESTINO/bpo_importador_$(date +%Y%m%d_%H%M%S).dump"
docker compose exec -T db pg_dump -U bpo -Fc bpo_importador > "$ARQ"
sha256sum "$ARQ" > "$ARQ.sha256"
find "$DESTINO" -name '*.dump*' -mtime +30 -delete
echo "Backup gerado: $ARQ"
