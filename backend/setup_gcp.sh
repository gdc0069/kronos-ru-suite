#!/usr/bin/env bash
# GCP 永久免费 e2-micro（1GB RAM / 30GB 盘）一键初始化脚本
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
echo "[1/6] 设置系统时区为北京时间 (Asia/Shanghai)..."
sudo timedatectl set-timezone Asia/Shanghai

echo "[2/6] 检查并创建 4GB Swap（防止 1GB 内存 OOM）..."
if ! swapon --show | grep -q "/swapfile"; then
    sudo fallocate -l 4G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    if ! grep -q "/swapfile" /etc/fstab; then
        echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
    fi
    sudo sysctl vm.swappiness=40
    echo "vm.swappiness=40" | sudo tee /etc/sysctl.d/99-swap.conf >/dev/null
else
    echo "Swap 已存在，跳过。"
fi

echo "[3/6] 安装基础依赖 (python3-venv, git)..."
sudo apt-get update -y
sudo apt-get install -y python3-venv python3-pip git

echo "[4/6] 创建 Python 虚拟环境并安装纯 CPU 版 PyTorch..."
python3 -m venv "$APP_DIR/venv"
# shellcheck disable=SC1091
source "$APP_DIR/venv/bin/activate"
pip install --upgrade pip --no-cache-dir
pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
pip install --no-cache-dir -r "$APP_DIR/requirements.txt"

echo "[5/6] 拉取官方 Kronos 代码仓库..."
if [ ! -d "$APP_DIR/Kronos" ]; then
    git clone --depth 1 https://github.com/shiyu-coder/Kronos.git "$APP_DIR/Kronos"
else
    echo "Kronos 仓库已存在，尝试更新..."
    git -C "$APP_DIR/Kronos" pull --ff-only || true
fi

echo "[6/6] 初始化 .env 与执行权限..."
if [ ! -f "$APP_DIR/.env" ]; then
    cp "$APP_DIR/.env.example" "$APP_DIR/.env"
    sed -i "s|KRONOS_REPO_DIR=.*|KRONOS_REPO_DIR=$APP_DIR/Kronos|" "$APP_DIR/.env"
    echo "已生成 $APP_DIR/.env，请编辑填入你的天勤账号和 Supabase 密钥！"
fi
chmod +x "$APP_DIR/run.sh"

echo "=========================================="
echo "初始化完成！下一步："
echo "1. nano $APP_DIR/.env   填入 TQ_USER/TQ_PASS 和 SUPABASE_URL/SUPABASE_SERVICE_KEY"
echo "2. $APP_DIR/run.sh --mode review --force  首次测试（会自动缓存 Kronos-mini 权重）"
echo "3. crontab -e  粘贴 $APP_DIR/crontab.example 中的定时任务"
echo "=========================================="
