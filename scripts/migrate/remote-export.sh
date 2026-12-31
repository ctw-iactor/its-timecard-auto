#!/usr/bin/env bash
# 在「舊 Pi」上以 root 執行（由 export-from-old.fish 透過 sudo 呼叫）。
# 把程式、systemd 單元、journal 設定、帳密檔與 journal 摘要打包到輸出目錄。
# 注意：不會停用 timer，停用由 export-from-old.fish 負責。
set -euo pipefail

OUT_DIR=${1:?用法: remote-export.sh <輸出目錄>}
mkdir -p "$OUT_DIR"
cd /

tar -czf "$OUT_DIR/bundle.tar.gz" \
  --exclude='opt/its-timecard-auto/venv' \
  --exclude='__pycache__' \
  opt/its-timecard-auto \
  etc/systemd/system/timecard-in.service \
  etc/systemd/system/timecard-in.timer \
  etc/systemd/system/timecard-out.service \
  etc/systemd/system/timecard-out.timer \
  etc/systemd/journald.conf.d/persistent.conf \
  etc/its-timecard-auto/env \
  etc/its-timecard-auto/itc-site.pem \
  etc/its-timecard-auto/holidays.txt

journalctl -u timecard-in -u timecard-out --no-pager > "$OUT_DIR/journal-summary.txt" || true
systemctl list-timers --all | grep timecard > "$OUT_DIR/timers.txt" || true

# 讓非 root 的 SSH 使用者（SUDO_USER）可以 scp 下載
chown "${SUDO_USER:-root}" "$OUT_DIR"/*
chmod 600 "$OUT_DIR/bundle.tar.gz"
chmod 644 "$OUT_DIR/journal-summary.txt" "$OUT_DIR/timers.txt"
