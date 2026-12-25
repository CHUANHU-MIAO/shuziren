#!/usr/bin/env bash
# xmglxtv5 运维健康检查（xazx 用户 crontab 每 10 分钟运行；只追加日志，不改业务数据）
# 检查 web 本地 8000、Dify 控制台、xmglxtv5/xmglxtv5-ai-worker 服务、磁盘余量、备份新鲜度。
set -u

OPS_LOG_DIR="/home/xazx/ops/logs"
LOG="$OPS_LOG_DIR/health-$(date +%Y%m).log"
MARKER="/home/xazx/ops/last_backup_ok"
FAILS=()

mkdir -p "$OPS_LOG_DIR"

WEB_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 http://127.0.0.1:8000/ || true)"
[ "$WEB_CODE" = "200" ] || FAILS+=("web8000=$WEB_CODE")

DIFY_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 http://127.0.0.1:8080/console/api/setup || true)"
[ "$DIFY_CODE" = "200" ] || FAILS+=("dify_setup=$DIFY_CODE")

for svc in xmglxtv5 xmglxtv5-ai-worker; do
  state="$(systemctl is-active "$svc" 2>/dev/null || true)"
  [ "$state" = "active" ] || FAILS+=("$svc=$state")
done

USAGE="$(df -P / | awk 'NR==2 {gsub(/%/,"",$5); print $5}')"
if [ -z "${USAGE:-}" ]; then FAILS+=("disk_usage=unknown"); elif [ "$USAGE" -ge 90 ]; then FAILS+=("disk_usage=${USAGE}%"); fi

# 备份新鲜度：只在已有成功备份标记后检查（首次部署由人工跑一次 backup）
if [ -f "$MARKER" ]; then
  MARK_EPOCH="$(stat -c %Y "$MARKER" 2>/dev/null || echo 0)"
  NOW_EPOCH="$(date +%s)"
  AGE_HOURS=$(( (NOW_EPOCH - MARK_EPOCH) / 3600 ))
  if [ "$AGE_HOURS" -ge 36 ]; then FAILS+=("backup_age=${AGE_HOURS}h"); fi
fi

if [ "${#FAILS[@]}" -eq 0 ]; then
  echo "$(date '+%F %T') OK web=200 dify=200 services=active disk=${USAGE}% age_hours=${AGE_HOURS:-n/a}" >> "$LOG"
  exit 0
fi
echo "$(date '+%F %T') FAIL ${FAILS[*]}" >> "$LOG"
exit 1
