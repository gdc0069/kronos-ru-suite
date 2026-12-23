#!/usr/bin/env bash
# Cron 调度入口：防重入锁 + 内存友好退出 + 日志保留最近 500 行
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
LOCK_FILE="/tmp/kronos_ru_worker.lock"
LOG_FILE="$APP_DIR/worker.log"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "[$(date '+%F %T')] 上一次任务仍在运行，跳过本次调度。" >> "$LOG_FILE"
    exit 0
fi

export OMP_NUM_THREADS=2
export MKL_NUM_THREADS=2
export OPENBLAS_NUM_THREADS=2
export TOKENIZERS_PARALLELISM=false

# shellcheck disable=SC1091
source "$APP_DIR/venv/bin/activate"
cd "$APP_DIR"

{
    echo "===== [$(date '+%F %T')] 启动 RU 监控任务 ($*) ====="
    python3 "$APP_DIR/ru_kronos_worker.py" "$@"
    echo "===== [$(date '+%F %T')] 任务结束 ====="
} >> "$LOG_FILE" 2>&1

# 防止 30GB 磁盘日志无限膨胀
if [ -f "$LOG_FILE" ]; then
    tail -n 500 "$LOG_FILE" > "${LOG_FILE}.tmp" && mv "${LOG_FILE}.tmp" "$LOG_FILE"
fi
