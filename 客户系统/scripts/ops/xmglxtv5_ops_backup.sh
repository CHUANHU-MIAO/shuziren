#!/usr/bin/env bash
# xmglxtv5 运维每日备份（xazx 用户 crontab 运行；只新增备份文件，不清理旧备份）
# 备份：业务 SQLite（在线一致性备份）、/opt/xmglxtv5/.env、正式成果目录、Dify PostgreSQL 逻辑备份。
set -euo pipefail

ROOT="/opt/xmglxtv5"
APP="$ROOT/客户系统"
BACKUP_ROOT="/home/xazx/backups/xmglxtv5/auto"
OPS_LOG_DIR="/home/xazx/ops/logs"
STAMP="$(date +%Y%m%d_%H%M%S)"
DEST="$BACKUP_ROOT/$STAMP"
MONTH="$(date +%Y%m)"
LOG="$OPS_LOG_DIR/backup-$MONTH.log"
MARKER="/home/xazx/ops/last_backup_ok"

mkdir -p "$BACKUP_ROOT" "$OPS_LOG_DIR"
# 磁盘不足则放弃本次备份并返回非 0（不删除任何旧备份）
AVAIL_KB="$(df -Pk /home | awk 'NR==2 {print $4}')"
if [ "${AVAIL_KB:-0}" -lt 5242880 ]; then
  echo "$(date '+%F %T') FAIL disk available < 5GB (${AVAIL_KB:-0}KB)" >> "$LOG"
  exit 1
fi
mkdir -p "$DEST"
trap 'echo "$(date "+%F %T") FAIL backup interrupted" >> "$LOG"; exit 1' ERR

"$ROOT/venv/bin/python" - "$APP/instance/system.db" "$DEST/system.db" <<'PY'
import os, sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
if not os.path.isfile(src_path):
    raise SystemExit('source sqlite db missing')
src = sqlite3.connect('file:' + src_path + '?mode=ro', uri=True)
dst = sqlite3.connect(dst_path)
src.backup(dst)
dst.close(); src.close()
print('sqlite_backup_bytes=%d' % os.path.getsize(dst_path))
PY

cp -p "$ROOT/.env" "$DEST/xmglxtv5.env.backup"
chmod 600 "$DEST/xmglxtv5.env.backup"

if [ -d "$APP/instance/deliverables" ]; then
  tar -czf "$DEST/deliverables.tgz" -C "$APP/instance" deliverables
else
  tar -czf "$DEST/deliverables.tgz" -T /dev/null
fi

docker exec docker-db_postgres-1 sh -lc 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner' | gzip > "$DEST/dify_postgres.sql.gz"

(
  cd "$DEST"
  sha256sum system.db xmglxtv5.env.backup deliverables.tgz dify_postgres.sql.gz
) > "$DEST/SHA256SUMS.txt"
chmod 600 "$DEST/SHA256SUMS.txt"
echo "$(date -u '+%FT%TZ')" > "$MARKER"
chmod 600 "$MARKER"
echo "$(date '+%F %T') OK dir=$DEST bytes=$(du -sk "$DEST" | awk '{print $1}')" >> "$LOG"
