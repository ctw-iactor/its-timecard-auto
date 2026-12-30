#!/usr/bin/env fish
# 在 Mac 上解密封存檔，上傳到新 Pi 並還原。不啟用 timer。
#
# 用法：fish scripts/migrate/import-to-new.fish <新Pi-ssh-host> <bundle-*.tar.gz.age>
# 需要：age、新 Pi 可 SSH 連線、新 Pi 的 sudo 密碼

if test (count $argv) -ne 2
    echo "用法：fish scripts/migrate/import-to-new.fish <新Pi-ssh-host> <bundle-*.tar.gz.age>"
    exit 1
end

set -l new_host $argv[1]
set -l sealed $argv[2]

if not test -s $sealed
    echo "找不到封存檔：$sealed"
    exit 1
end

set -l here (cd (dirname (status filename)); and pwd)
set -l stamp (date +%Y%m%d-%H%M%S)
set -l remote_dir /tmp/timecard-import-$stamp
set -l work (mktemp -d)

echo "== 1/4 確認新 Pi 連線：$new_host"
if not ssh -o ConnectTimeout=10 $new_host 'hostname'
    echo "無法連到 $new_host，中止。"
    rm -rf $work
    exit 1
end

echo "== 2/4 解密並驗證（會要求輸入 passphrase）"
age -d -o $work/bundle.tar.gz $sealed
or begin; echo "解密失敗。"; rm -rf $work; exit 1; end
tar -tzf $work/bundle.tar.gz >/dev/null
or begin; echo "bundle 損毀，中止。"; rm -rf $work; exit 1; end

echo "== 3/4 上傳到新 Pi 並執行還原（會要求 sudo 密碼）"
ssh $new_host "mkdir -p $remote_dir"
scp -q $work/bundle.tar.gz $here/remote-import.sh $new_host:$remote_dir/
or begin; echo "上傳失敗。"; rm -rf $work; exit 1; end
rm -rf $work

ssh -t $new_host "sudo bash $remote_dir/remote-import.sh $remote_dir/bundle.tar.gz; rc=\$?; sudo rm -rf $remote_dir; exit \$rc"
or begin; echo "新 Pi 還原或檢查失敗。timer 未啟用，可以安全重試。"; exit 1; end

echo "== 4/4 完成。請確認上方 check 輸出為 login ok / logout ok，再執行 cutover.fish。"
