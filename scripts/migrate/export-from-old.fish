#!/usr/bin/env fish
# 從舊 Pi 匯出打卡系統，用 age 加密後存到 Mac，停用舊 Pi 的排程，最後關機。
#
# 用法：fish scripts/migrate/export-from-old.fish [--backup-only] [ssh-host]
#   預設 ssh-host 為 lidar-96
#   --backup-only：只備份，不停用排程、不關機（舊 Pi 繼續運作）
# 需要：age（brewa install age）
# 產出：~/Documents/ctw/timecard-migration/
#         bundle-<時間>.tar.gz.age     加密封存（含帳密）
#         bundle-<時間>.sha256         校驗碼（不含敏感內容）
#         journal-summary-<時間>.txt   journal 摘要（僅供存檔）

set -l old_host lidar-96
set -l backup_only 0
for arg in $argv
    switch $arg
        case --backup-only
            set backup_only 1
        case '*'
            set old_host $arg
    end
end

if not command -q age
    echo "找不到 age，請先執行：brewa install age"
    exit 1
end

set -l here (cd (dirname (status filename)); and pwd)
set -l stamp (date +%Y%m%d-%H%M%S)
set -l bundle_dir $HOME/Documents/ctw/timecard-migration
set -l remote_dir /tmp/timecard-export-$stamp
set -l work (mktemp -d)

mkdir -m 700 -p $bundle_dir

echo "== 1/6 檢查 SSH 連線到 $old_host"
if not ssh -o ConnectTimeout=10 $old_host 'hostname'
    echo "無法連到 $old_host，中止。"
    rm -rf $work
    exit 1
end

echo "== 2/6 在舊 Pi 打包（會要求輸入 sudo 密碼）"
scp -q $here/remote-export.sh $old_host:/tmp/remote-export.sh
or begin; echo "上傳打包腳本失敗"; rm -rf $work; exit 1; end
ssh -t $old_host "sudo bash /tmp/remote-export.sh $remote_dir; sudo rm -f /tmp/remote-export.sh"
or begin; echo "舊 Pi 打包失敗，舊 Pi 的排程未變更。"; rm -rf $work; exit 1; end

echo "== 3/6 下載到 Mac"
scp -q $old_host:$remote_dir/bundle.tar.gz $old_host:$remote_dir/journal-summary.txt $old_host:$remote_dir/timers.txt $work/
or begin; echo "下載失敗，舊 Pi 的排程未變更。"; rm -rf $work; exit 1; end

echo "== 4/6 計算校驗碼並加密（會要求設定 passphrase，請記住它）"
set -l sealed $bundle_dir/bundle-$stamp.tar.gz.age
shasum -a 256 $work/bundle.tar.gz > $bundle_dir/bundle-$stamp.sha256
age -p -o $sealed $work/bundle.tar.gz
or begin; echo "加密失敗，保留暫存檔於 $work 以便處理。"; exit 1; end
if not test -s $sealed
    echo "加密檔不存在，中止。"
    exit 1
end
cp $work/journal-summary.txt $bundle_dir/journal-summary-$stamp.txt
rm -rf $work
echo "已加密：$sealed"

if test $backup_only -eq 1
    echo "== 備份模式：清除舊 Pi 上的暫存，排程與電源不變"
    ssh -t $old_host "sudo rm -rf $remote_dir"
    echo "完成。封存檔：$sealed（舊 Pi 仍在運作）"
    exit 0
end

echo "== 5/6 停用並 mask 舊 Pi 的排程，清除舊 Pi 上的暫存"
ssh -t $old_host "sudo systemctl disable --now timecard-in.timer timecard-out.timer; sudo systemctl mask timecard-in.timer timecard-out.timer; sudo rm -rf $remote_dir"
ssh $old_host 'systemctl is-enabled timecard-in.timer timecard-out.timer 2>/dev/null; true'

echo "== 6/6 關機"
read -P "確認要關閉 $old_host？輸入 yes 才會關機：" ans
if test "$ans" = yes
    ssh -t $old_host 'sudo systemctl poweroff'
    echo "已送出關機指令。確認 Pi 已斷電後，再進行匯入。"
else
    echo "未關機。請確認舊 Pi 不會在打卡時間窗內上線。"
end

echo "完成。封存檔：$sealed"
