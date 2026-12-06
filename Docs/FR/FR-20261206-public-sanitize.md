# FR-20261206：公開版去敏感化（btc-paper-v2-20260906）

## 1. 這次改了什麼
- `NOTE-RETIRED.md`：改寫成通用的退役說明，移除主機商名稱、主機上的安裝路徑與雲端備份路徑。
- 新增 `README.md`（英文為主加繁體中文段落）、`LICENSE`（MIT）、`requirements.txt`（`websocket-client`，原本未列出但程式有用到）。
- `.gitignore`：補上 `.env.*`、虛擬環境、快取、執行資料（`*.jsonl`、`state.json`、`arm.json`、`inbox/`）、日誌、資料庫。
- 程式碼（`paper.py`、`features.py`）**沒有修改**。

## 2. 為什麼要改
準備以全新歷史公開成新 repo，需移除主機與備份位置等維運資訊，並補齊公開專案需要的說明與授權。

## 3. 修改前行為
程式行為：紙上交易模擬，只讀公開資料。

## 4. 修改後行為
程式行為完全相同；只有文件、忽略清單、相依清單與授權檔變更。

## 5. 影響檔案
`NOTE-RETIRED.md`、`README.md`、`LICENSE`、`requirements.txt`、`.gitignore`、`Docs/FR/FR-20261206-public-sanitize.md`

## 6. 是否影響交易、下單、風控或資料判斷
沒有。程式碼未修改；本專案本來就只有模擬成交，沒有任何真實下單路徑。
