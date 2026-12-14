# 打卡系統移轉

舊 Pi 與新 Pi 不會同時在線。所有資料經由 Mac 中轉，帳密以 `age` 加密後保存。

## 前置需求（Mac）

```fish
brewa install age
```

## 流程

1. **匯出（舊 Pi）**：`fish scripts/migrate/export-from-old.fish lidar-96`
   - 打包程式、systemd 單元、journal 設定與帳密。
   - 加密存到 `~/Documents/ctw/timecard-migration/`。
   - 舊 Pi 的 timer 會被停用並 mask，然後關機。
   - 只想先備份、舊 Pi 繼續運作：加上 `--backup-only`（`fish scripts/migrate/export-from-old.fish --backup-only lidar-96`）。
2. **匯入（新 Pi）**：`fish scripts/migrate/import-to-new.fish <新Pi> <封存檔>`
   - 解密、上傳、還原、建立 venv、設定 journal 持久化，執行 `check`。
   - timer 不會啟用。
3. **切換**：`fish scripts/migrate/cutover.fish <新Pi>`
   - 確認舊 Pi 離線，再跑一次 `check`，通過後啟用新 Pi 的 timer。

## 注意事項

- 不要在打卡時間窗內切換：09:00–09:03、18:20–18:25。
- `passphrase` 不會存在檔案中，每次加解密都要輸入。
- 封存檔含明文帳密（加密後），請勿上傳到 repo 或任何公開位置。
- 舊 Pi 的 journal 無法搬到新 Pi（machine-id 不同），僅保留 `journal-summary-*.txt` 供存檔。
