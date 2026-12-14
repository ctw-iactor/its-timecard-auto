#!/usr/bin/env fish
# 切換：確認舊 Pi 離線後，在新 Pi 執行 check，通過後啟用排程。
#
# 用法：fish scripts/migrate/cutover.fish <新Pi-ssh-host> [舊Pi-ssh-host]
# 預設舊 Pi 為 lidar-96
# 注意：不要在 09:00–09:03 或 18:20–18:25 切換。

if test (count $argv) -lt 1
    echo "用法：fish scripts/migrate/cutover.fish <新Pi-ssh-host> [舊Pi-ssh-host]"
    exit 1
end

set -l new_host $argv[1]
set -l old_host lidar-96
if test (count $argv) -ge 2
    set old_host $argv[2]
end

echo "== 1/3 確認舊 Pi 已離線"
if ssh -o ConnectTimeout=5 -o BatchMode=yes $old_host true 2>/dev/null
    echo "舊 Pi 仍在線，請先關機。中止。"
    exit 1
end
echo "舊 Pi 離線，OK"

echo "== 2/3 在新 Pi 再跑一次 check（不打卡）"
ssh $new_host 'runuser -u its-timecard -- bash -c "set -a; . /etc/its-timecard-auto/env; set +a; /opt/its-timecard-auto/venv/bin/python /opt/its-timecard-auto/punch.py check"'
or begin; echo "check 失敗，中止，timer 不會啟用。"; exit 1; end

echo "== 3/3 啟用新 Pi 排程（會要求 sudo 密碼）"
ssh -t $new_host 'sudo systemctl enable --now timecard-in.timer timecard-out.timer'
or begin; echo "啟用失敗，請檢查 systemctl status。"; exit 1; end

ssh $new_host 'systemctl is-enabled timecard-in.timer timecard-out.timer; systemctl list-timers | grep timecard'
echo "切換完成。下一個工作日 09:00 與 18:20 會由新 Pi 執行。"
