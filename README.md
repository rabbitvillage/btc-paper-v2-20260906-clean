# btc-paper v2 (2026-09-06)

Second version of a bounded **paper-trading** (simulated, no real orders)
experiment on Polymarket's 5-minute "BTC Up or Down" markets. It only reads
public data; there is no authenticated or order-placing HTTP code here.

> Status: retired. See [NOTE-RETIRED.md](NOTE-RETIRED.md).

## Files

- `paper.py` – the runner: public data collection, decision intake, simulated
  fills against real order books, settlement check, hash-chained event ledger.
- `features.py` – frozen, descriptive features (TWAP/spot displacement, momentum,
  15-second volatility, book spread/depth/imbalance), an uncalibrated reference
  probability, and a deterministic `proposal()` gate that decides whether a BUY
  is allowed and how large it may be. No fitted parameters.

## Differences from v1

- Each BUY is re-checked against freshly computed features right before the
  simulated fill; if the gate no longer passes, the entry is rejected.
- Tighter caps: at most 20 USD and 2% of cash per entry; decisions and their
  evidence must be at most 18 s old.
- Take-profit / stop-loss are set relative to the actual average fill price
  (+0.18 / -0.12) instead of the values in the decision file.
- Refuses to restart on an existing non-empty ledger.

## Install

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

No environment variables or secrets are required.

## Run

```bash
python paper.py /path/to/data_dir   # must be a new, empty data directory
```

Arm the run with `<data_dir>/arm.json` containing a future, 5-minute-aligned
`start` epoch. Decision files go into `<data_dir>/inbox/`; in v2 each decision
must also include `evidence.written_at` (the timestamp of the `state.json`
snapshot the decision was based on).

## License

MIT, see [LICENSE](LICENSE).

---

## 繁體中文說明

Polymarket「BTC 五分鐘漲跌」市場**紙上交易（模擬，不會真的下單）**實驗的第二版，只讀公開資料。

- `paper.py`：資料收集、決策接收、用真實訂單簿模擬成交、結算檢查、雜湊鏈事件帳本。
- `features.py`：凍結的描述性特徵與未校準的參考機率，以及決定能否進場、下多少的固定規則 `proposal()`『提案閘門』。
- 和第一版的差別：成交前會用最新特徵再檢查一次；每次最多 20 美元且不超過現金 2%；決策與依據需在 18 秒內；停利停損改依實際平均成交價計算；已有帳本時拒絕重啟。
- 不需要任何環境變數或金鑰。執行：`python paper.py <新的空資料夾>`。此實驗已退役，僅供參考。
