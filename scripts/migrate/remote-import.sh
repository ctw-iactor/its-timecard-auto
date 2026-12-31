#!/usr/bin/env bash
# 在「新 Pi」上以 root 執行（由 import-to-new.fish 透過 sudo 呼叫）。
# 還原程式與設定、建立 venv、設定 journal 持久化，最後執行 check（不打卡）。
# 注意：不會啟用 timer，啟用由 cutover.fish 負責。
set -euo pipefail

BUNDLE=${1:?用法: remote-import.sh <bundle.tar.gz>}

# 1. 建立服務使用者（若不存在）
if ! id -u its-timecard >/dev/null 2>&1; then
  useradd --system --home /opt/its-timecard-auto --shell /usr/sbin/nologin its-timecard
fi

# 2. 安裝依賴：venv 需要 python3-venv，git 方便之後更新
apt-get update -q
apt-get install -y -q python3-venv git

# 3. 還原程式、systemd 單元與設定
#    --no-same-owner：避免舊 Pi 的 UID 套用到新 Pi
tar --no-same-owner -C / -xzf "$BUNDLE"

# 4. 權限
chown -R its-timecard:its-timecard /opt/its-timecard-auto
chmod 755 /etc/its-timecard-auto
chown root:its-timecard /etc/its-timecard-auto/env
chmod 640 /etc/its-timecard-auto/env

# 5. venv 與依賴
rm -rf /opt/its-timecard-auto/venv
python3 -m venv /opt/its-timecard-auto/venv
/opt/its-timecard-auto/venv/bin/pip install -q -r /opt/its-timecard-auto/requirements.txt
chown -R its-timecard:its-timecard /opt/its-timecard-auto/venv

# 6. journal 持久化（與 setup-journal-persistent 相同邏輯）
install -d -m 0755 /etc/systemd/journald.conf.d
install -d -m 2755 /var/log/journal
systemd-tmpfiles --create --prefix /var/log/journal
MID=$(cat /etc/machine-id)
install -d -o root -g systemd-journal -m 2755 "/var/log/journal/$MID"
systemctl restart systemd-journald
journalctl --flush

# 7. 重新載入 systemd（單元已還原，但不啟用）
systemctl daemon-reload

# 7b. 憑證必須存在（ITC_CA_BUNDLE 指向它），否則 check 會失敗
test -f /etc/its-timecard-auto/itc-site.pem || { echo '缺少 /etc/its-timecard-auto/itc-site.pem，中止'; exit 1; }
test -f /etc/its-timecard-auto/holidays.txt || { echo '缺少 /etc/its-timecard-auto/holidays.txt，中止'; exit 1; }

# 8. 健康檢查：登入、讀取狀態、登出，不打卡
runuser -u its-timecard -- bash -c \
  'set -a; . /etc/its-timecard-auto/env; set +a; /opt/its-timecard-auto/venv/bin/python /opt/its-timecard-auto/punch.py check'

echo "匯入與檢查完成。timer 尚未啟用，確認後執行 cutover.fish。"
