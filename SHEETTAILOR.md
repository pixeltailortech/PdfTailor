# SheetTailor 實作規格與交接（HANDOFF）

> 建立：2026-12-01（討論定案，尚未開始寫程式）
> 對象：接手實作的 AI／開發者。**先讀完本檔，再讀 `HANDOFF.md`（PdfTailor 交接）第 0、2 節**。
> 範圍：本檔第 3～4 節的功能 1～9 全部要做；依第 7 節的里程碑順序進行。

---

## 0. 接手第一步與工作慣例

1. 專案正本在使用者電腦 `D:\AI\Project\PdfTailor`（device_bash：`$HOME/mnt/AI/Project/PdfTailor`）。
   SheetTailor **與 PdfTailor 同一個 repo**（remote 在 `github.com/pixeltailortech`）。
2. 修改流程照 `HANDOFF.md` 第 0 節：device_bash 打包要改的資料夾 → `device_stage_files` 拉進容器 → 開發＋跑測試 →
   打包 → `device_commit_files`（**每次用新檔名**，同名覆蓋時裝置端曾拿到舊檔）→ device_bash 解壓覆蓋。
   裝置資料夾預設**不能刪檔**，暫存 zip 請使用者自行刪。
3. 建置由**使用者自己跑 `release.cmd`**（不要操作他的電腦去建置）。公司電腦不能建置，在有網路的電腦建好 publish 再打包。
4. 使用者偏好（必須遵守）：
   - 回覆與 UI 一律**繁體中文**。
   - `.cmd` 批次檔**必須純 ASCII**。
   - git commit **只留作者 Louis，不要加 Claude 的 Co-Authored-By / Claude-Session trailer**。
   - 開發項目要有**小動畫展示**；程式要有「LouisTool 雙髻鯊」簽名游標（見 5.4）。
   - 新功能若想用 GitHub 上的套件／模型：**先列出來給使用者看，同意後才下載**。
   - 新增 skill/plugin 前先用 `D:\AI\skills\claude\skill-vet` 檢查。
5. **`範例\` 資料夾含敏感個資，絕不可推上 GitHub**（已在 .gitignore）。SheetTailor 的測試截圖放 `範例\sheet\`。
6. **不新增任何 pip 套件或 NuGet 套件**（使用者明確在意體積，見 1.3）。`engine/requirements.txt` 不變。

---

## 1. 產品定位與已定案的決策

### 1.1 是什麼
- **SheetTailor**：給**行政部門**用的「表格截圖／PDF 表格 → 可編輯格子 → Excel」工具，完全離線。
- 使用者都是金融業行政人員，最常見來源：系統畫面截圖、Excel 截圖、PDF 公文裡的表格。
- **準確度優先於速度**；數字錯誤的代價遠高於文字錯誤。

### 1.2 為什麼是獨立程式、但共用引擎（方案 C）
- 不做成 PdfTailor 的頁面：PdfTailor 已有編輯、轉 Word、圖片轉文字、遮碼、合併、塗改，再塞 Excel 會失焦。
- 不做成自帶引擎的獨立程式：引擎＋模型約 497MB，再包一份等於每台電腦多裝一份。
- 定案：**同一個 repo、同一個發佈包，兩支 exe（PdfTailor.exe、SheetTailor.exe）共用 `publish\engine\`**。

### 1.3 部署方式（影響設計）
- 行政同仁的用法：把發佈資料夾放在固定位置，對 exe **右鍵 → 傳送到 → 桌面（建立捷徑）**，用捷徑開啟。
  捷徑指回原資料夾，所以 SheetTailor 照現有 `EngineClient.Locate()`（exe 旁邊的 `engine\pdftailor-engine.exe`）就找得到引擎，**不需要另做引擎定位機制**。
- 更新方式：**解壓到同一個固定資料夾覆蓋**（資料夾名稱不能帶版本號，否則捷徑失效）。README 要寫清楚這點。
- 目前 `publish\engine` 約 497MB：PP-OCRv6 medium 模型 133MB、Tesseract 110MB、cv2 82MB、onnxruntime 43MB、rapidocr（含 v6 small 模型）32MB。表格功能**不得再增加體積**（除非使用者同意 1.4 的 RapidTable）。

### 1.4 技術選擇
- OCR：沿用引擎現有 PP-OCRv6（RapidOCR 3.10），Tesseract 備援。不另包 OCR。
- 有框線表格：沿用 `tables.find_grids()` + `docstruct.build_ruled_table()`。
- 無框線表格：沿用 `docstruct.detect_text_tables()`（依文字欄位對齊）。
- **xlsx 用 `zipfile` 手寫 OOXML，不用 openpyxl**（使用者先前就拒絕加 openpyxl；`masking.py` 已有手改 xlsx XML 的前例）。
- 圖表：**只做 Excel 原生圖表寫進 xlsx**（DrawingML chart XML）。不整合 VizTailor、不嵌 WebView2。
- **待定（需使用者同意才能下載）**：若 M1 實測無框線表格準確度不足，評估 RapidAI/RapidTable（Apache-2.0，SLANet-plus 模型約 6.8MB，需 rapidocr>=3.0）。注意其 wheel 只有 43KB，模型需另外放 `vendor\ocr-models` 用本機路徑載入。**不要**用 PaddleX SLANeXt（351MB）／RT-DETR（124MB）／UniTable（約 500MB）。

---

## 2. 架構

```
D:\AI\Project\PdfTailor
├─ SHEETTAILOR.md                 ← 本檔
├─ HANDOFF.md                     PdfTailor 交接
├─ release.cmd (ASCII)            要改：同時建置兩支 exe（見 7, M8）
├─ engine\pdftailor_engine\
│   ├─ sheet\                     ★新增子套件（不動 PDF 相關模組的行為）
│   │   ├─ __init__.py
│   │   ├─ model.py               SheetTable / SheetCell 資料模型 + JSON 轉換
│   │   ├─ scan.py                圖片／PDF 區域 → SheetTable（OCR、框線、無框線、前處理）
│   │   ├─ structure.py           標題列、說明列（部門：…）、表頭列、合計列判斷
│   │   ├─ normalize.py           數字、百分比、日期（民國年）、全半形、遺失格判斷
│   │   ├─ verify.py              合計驗算（v2）
│   │   ├─ merge.py               跨頁接續（v2）
│   │   ├─ batch.py               批次處理（v2）
│   │   ├─ maskcells.py           套用 pii.py 的個資遮碼（v2）
│   │   ├─ chart.py               可否作圖判斷 + DrawingML 圖表 XML（v2）
│   │   ├─ xlsxout.py             zipfile 手寫 xlsx
│   │   └─ textout.py             TSV / CSV / 剪貼簿 HTML
│   ├─ service.py / server.py     加新指令（第 5 節），只新增不改舊指令
│   └─ tests\test_sheet_*.py      新測試 + sheetgen.py 假表格產生器
└─ app\
    ├─ Tailor.Shared\             ★新增 WPF 類別庫（net9.0-windows, UseWPF）
    ├─ PdfTailor\                 改成引用 Tailor.Shared，行為不變
    └─ SheetTailor\               ★新增 WPF exe（single-file, self-contained, win-x64，與 PdfTailor 相同設定）
```

發佈結果：
```
publish\
├─ PdfTailor.exe
├─ SheetTailor.exe
├─ engine\ (pdftailor-engine.exe + _internal + models + tesseract)   ← 共用，不改名
├─ README.md / THIRD_PARTY_NOTICES.md / licenses\
```
- 引擎執行檔**不改名**（避免牽動太多）。`EngineClient` 找不到引擎時的錯誤訊息改成中性文字（不要寫死「PdfTailor」）。
- 兩支程式同時開會各啟一個引擎程序，可接受。

---

## 3. 第一版功能（最小可用版本）

### 功能 1：輸入
- **貼上**：Ctrl+V 貼剪貼簿圖片（截圖）。
- **拖曳**：拖圖片檔（png/jpg/jpeg/bmp/tif/tiff/webp/gif，沿用 `imagetext.load_frames`）或 PDF 進視窗。
- **PDF 框選**：開 PDF → 頁面縮圖 + 跳頁輸入框（大檔不要一頁頁翻）→ 在頁面上拖拉矩形框選表格區域 → 辨識。
  - PDF 頁面**有文字層時優先用文字層**（比 OCR 準），掃描頁才 OCR（沿用 `textlayer` / `scanpage` 的判斷）。
  - 沒框選就按辨識 = 整頁找表格。
- 一張圖找到多個表格：列出清單讓使用者選，預設選面積最大的。
- 不做截圖工具按鈕（PdfTailor 圖片轉文字頁曾被使用者要求拿掉 snip 按鈕，行政用 Win+Shift+S 再貼上即可）。

### 功能 2：自動整理數字欄
每一格保留 **raw（OCR 原文）** 與 **value（整理後）**；UI 預設顯示整理後，可切換看原文。

| 規則 | 例 | 結果 |
|---|---|---|
| 全形轉半形（用 `pii.fold`） | `１２３` | `123` |
| 千分位（逗號必須每 3 位一組，否則不轉、標黃） | `1,234,567` | 1234567 |
| 括號負數（半形／全形括號） | `(1,234)`、`（1,234）` | -1234 |
| 台灣財報負號 | `△1,234`、`▲1,234` | -1234 |
| 一般負號 | `-1,234`、`−1,234` | -1234 |
| 百分比 | `5%` | 0.05（xlsx 用 `0%` 或原小數位格式） |
| 貨幣符號 | `NT$1,200`、`$1,200`、`1,200元` | 1200 |
| 民國年日期（選項：**保留**／**轉西元**，預設保留） | `113/05/07`、`113.5.7`、`民國113年5月7日` | 轉西元 → 2024/05/07（Excel 日期序號 + `yyyy/mm/dd`）；保留 → 文字原樣 |
| 西元日期 | `2019/5/7`、`5/7/2019` | Excel 日期。m/d 與 d/m 依**整欄**判斷（某格前段 >12 即為 d/m）；無法判斷維持 m/d 並標黃 |
| 前導零 | `00123` | **文字**（編號類，整欄有前導零就整欄當文字） |
| 超過 15 位數字 | 帳號、卡號 | **文字**（Excel 只有 15 位精度） |
| 身分證、電話 | | **文字** |
| `2019.1` 這種年月 | 結算月份 | 出現在說明列時一律文字，不轉數字 |

- **欄型別**：扣掉表頭與合計列後，非空格子有 ≥80% 能解析成數字 → 數值欄；日期同理。
- 數值欄中無法解析的格子 → 標黃（可能是 OCR 錯）。
- 遺失格：格子內容是 `#` 重複（Excel 欄寬不足顯示的 `########`）→ 種類 `lost`，**灰底**，提示「原圖資料遺失，請在 Excel 拉寬欄位後重新截圖」，不算低信心、不能用「確認」消掉。

### 功能 3：低信心格標黃
- 條件：OCR 信心 < 80（與 `ocr_image` 的 low 門檻一致）、數值欄內解析失敗、千分位格式異常、日期 m/d 無法判斷。
- 狀態列顯示「待確認 N 格」；**F8 = 跳到下一個待確認格**；**Ctrl+Enter = 確認此格**（不修改，只消黃）；編輯過的格自動消黃。
  - **2026-12-01 使用者改定：不做「確認此格」**（按鈕與 Ctrl+Enter 取消）。黃框只用來提醒辨識有疑慮，改過內容才消黃；
    F8 保留為「跳到下一個疑慮格」，狀態列顯示「辨識有疑慮 N 格」。本文件其他提到「確認／未確認」處，一律當作「疑慮格」。
- 點格子時，左側原圖同步框出該格位置（反之點原圖也選到格子），方便對照。

### 功能 4：輸出
- **一鍵複製到 Excel**（主要按鈕，最大最顯眼）：剪貼簿同時放
  - `CF_UNICODETEXT`：TSV（數字放整理後的值，日期 `yyyy/mm/dd`）；
  - `HTML Format`：`<table>`（含 colspan/rowspan），讓 Excel 貼上時保留合併儲存格。
- **輸出 xlsx**（`xlsxout.py`，zipfile 手寫）：
  - 儲存格型別正確（數字 `t="n"`、文字用 inline string 或 sharedStrings、日期為序號 + 日期格式）。
  - 數字格式：整數 `#,##0`、小數依原小數位、百分比 `0%`/`0.0%`、日期 `yyyy/mm/dd`。
  - 合併儲存格（`<mergeCells>`）、欄寬估算、表頭粗體＋淺底色、標題列與說明列寫在表格上方。
  - 用 Excel 開啟**不可出現「修復」提示**——這是驗收重點。
- **輸出 CSV**：UTF-8 **BOM**、CRLF、含逗號／引號／換行的欄位加引號。
- 檔名預設 `yyyyMMdd_來源檔名.xlsx`（與個資遮碼的命名慣例一致）；剪貼簿來源用 `yyyyMMdd_截圖.xlsx`。
- 完成後跳 `DoneDialog`（沿用 PdfTailor 的完成提示框）。

---

## 4. 第二版功能

### 功能 5：合計驗算
- 合計列判斷：該列任一格（全半形折疊後）符合 `合計|總計|小計|累計|Total|Subtotal|Grand Total`。
- 驗算：每個數值欄，從表頭（或上一個小計列）之後到該列之前的資料列加總，與合計格比對。
  - 有小計列時，「總計」= 各小計相加（或全部資料列相加，兩者任一相符即可）。
  - 容差：整數完全相等；小數 ≤ 0.5 × 10^(-小數位數) × 列數。
  - 合計格空白的欄（例如單價、比例）不驗。
- 不符 → 合計格**標紅**，tooltip「加總 570,001 ≠ 合計 570,000（差 1）」，並把該欄的低信心格加粗外框（最可能的錯處）。
- 狀態列：「驗算 ✓ 5 欄相符」或「驗算 ✗ 1 欄不符」。
- 合計列一律**不畫進圖表**（功能 9）。

### 功能 6：跨頁表格接續
- 「接續模式」：依序加入多張截圖／多個 PDF 頁，合併成一張表。
- 新加入的表若開頭幾列與第一張的表頭相同（正規化後相似度 ≥ 0.85）→ 自動移除重複表頭。
- 移除「承上頁」「續表」「(續)」之類的列；「本頁小計」列可選保留或移除（預設保留並標為小計）。
- 欄數不一致時，跳出欄位對應畫面讓使用者決定，不要自動猜。
- 每列記錄來源（第幾張／檔名頁碼），xlsx 可選加一欄「來源」。

### 功能 7：批次處理
- 選資料夾（**只看最上層**，與圖片轉文字頁一致）或多選檔案；圖片＋PDF（PDF 每頁自動找表格，沒有表格的頁跳過）。
- 兩種模式：
  - **一頁一個工作表**：工作表名 `檔名_p頁`，≤31 字、去掉 `\ / ? * [ ] :`、重名加序號。
  - **附加到同一張總表**：欄位以第一個表為準，對不上的列進「待處理」工作表；加一欄「來源」。
- 額外一張「處理結果」工作表：每個檔案／頁、找到幾個表、待確認格數、驗算結果、錯誤訊息。
- 進度條＋可取消（沿用引擎 `progress` / `cancel` 協定）；單一檔案失敗不中斷整批。

### 功能 8：輸出前套用個資遮碼
- 輸出區有「個資遮碼」開關與類型切換鈕（類型沿用 `pii.DEFAULT_TYPES`）。
- 判斷：表頭欄名用 `pii.column_type()`，內容用 `pii.find()` / `pii.looks_like_value()`；遮法用 `pii.mask_text()`，**全遮**（使用者先前選定全遮，不做部分遮）。
- 開啟後，格子內被遮的部分以紫色底預覽；**只影響輸出**，編輯畫面仍保留原值。
- 自訂姓名清單（沿用個資遮碼頁的 custom list 概念）。
- xlsx 可選附「遮碼紀錄」工作表：只記類型與儲存格位置，**不記原值**。
- 剪貼簿、CSV、xlsx 三種輸出都要套用。

### 功能 9：快速產圖（勾選，xlsx 專用）
- 只有輸出格式是 **xlsx** 時才出現「附圖表」勾選框；**預設不勾**。CSV/TSV/剪貼簿不顯示。
- 勾選框**灰色不可勾**的情況（滑鼠移上去顯示原因）：

| 條件 | 顯示原因 |
|---|---|
| 沒有數值欄 | 沒有可作圖的數字欄 |
| 扣掉表頭／合計列後資料少於 2 列 | 資料列太少 |
| 沒有可當標籤的文字欄或日期欄 | 找不到分類或日期欄 |
| 選用的欄有 `lost` 遺失格 | ○欄有 N 格原圖資料遺失 |
| 多層表頭，或資料區有合併儲存格 | 表格結構太複雜，暫不支援 |

- 選用的數值欄有**低信心未確認格** → **可以勾**，旁邊提示「有 N 格未確認」（使用者定案 (a)）。
- 勾選後：
  - 圖表類型下拉：不適用的類型同樣灰色＋原因。
    - 長條圖：分類 2～30 個。
    - 折線圖：標籤欄是日期，或資料 ≥ 3 列。
    - 圓餅圖：只選 1 個數值欄、2～7 塊、全為正數。
    - 預設：日期標籤 → 折線；其他 → 長條。
  - 標籤欄：預設第一個文字或日期欄，可改。
  - 數值欄：可多選；預設排除百分比欄（例如「提成比例」）。
  - 合計／小計列不畫入。
  - 圖表放在表格下方；**引用儲存格範圍**（使用者在 Excel 改數字，圖表跟著更新）。
- 實作：`xl/charts/chart1.xml`（`c:barChart` / `c:lineChart` / `c:pieChart`）＋ `xl/drawings/drawing1.xml`（twoCellAnchor）＋ 對應 rels 與 `[Content_Types].xml`。Excel 開啟不可出現修復提示。

---

## 5. 引擎協定（新增指令）

沿用 `server.py` 的 JSON Lines 協定（`{"id","cmd","args"}`、progress 事件、cancel）。只新增，不改舊指令。

### 5.1 資料模型（JSON）
```jsonc
SheetTable {
  "id": "t1",
  "source": {"kind": "image|pdf", "path": "...", "page": 3, "rect": [x, y, w, h]},
  "image": "暫存 PNG 路徑（顯示用）", "scale": 1.0,
  "bounds": [x, y, w, h],             // 圖上像素
  "ruled": true,
  "title": "銷售提成結算清單",
  "meta": [{"key": "部門", "value": "行銷一部"}, {"key": "單位", "value": "元"}, {"key": "結算月份", "value": "2019.1"}],
  "rows": 8, "cols": 12,
  "headerRows": 1,
  "rowRoles": ["header", "data", ..., "total"],   // header|data|total|subtotal|ignore
  "columns": [{"index": 0, "kind": "text|number|percent|date|empty", "decimals": 0, "dateOrder": "mdy|dmy|roc"}],
  "cells": [{"r": 0, "c": 0, "rs": 1, "cs": 1,
             "raw": "OCR 原文", "text": "顯示文字", "value": 76500,
             "kind": "text|number|percent|date|empty|lost",
             "conf": 93.1, "flags": ["low", "ambiguous", "lost", "confirmed", "edited"],
             "box": [x, y, w, h],
             "decimals": 0,
             "edit": "使用者輸入"}]  // 選填；外殼改值時寫這裡，優先於 raw（raw 永不改寫）
}
```

### 5.2 指令
| 指令 | args | result |
|---|---|---|
| `tableScan` | `source`（image：`path`；pdf：`path`,`page`,`rect?`）、`quality: auto\|max`、`rocDate: keep\|ad` | `{"tables": [SheetTable], "image": ..., "elapsed": ...}` |
| `tableNormalize` | `table`、`rocDate` | 重新整理後的 `table`（使用者編輯格子、改列角色後呼叫；不做 OCR，要快） |
| `tableVerify`（v2） | `table` | `{"checks": [{"row","col","sum","total","ok"}]}` |
| `tableMerge`（v2） | `tables`、`dropRepeatedHeader`、`keepPageSubtotal` | `{"table": SheetTable, "conflicts": [...]}` |
| `tableChartOptions`（v2） | `table`、`labelCol?`、`valueCols?` | `{"enabled": bool, "reason": "...", "unconfirmed": N, "types": [{"type": "bar","enabled": true,"reason": ""}], "defaults": {...}}` |
| `tableExport` | `tables`、`format: xlsx\|csv\|tsv`、`out?`（tsv 不給 out 就回傳字串）、`mode: sheets\|append`、`rocDate`、`mask?: {types, terms}`、`chart?: {type, labelCol, valueCols}` | xlsx/csv：`{"out": path}`；tsv：`{"tsv": "...", "html": "..."}` |
| `tableBatch`（v2） | `folder?` 或 `paths`、`mode`、`out`、`rocDate`、`mask?` | `{"out": path, "summary": [...]}`（有 progress、可 cancel） |

- PDF 來源要能**不經過 `open`** 直接處理（SheetTailor 不需要 PdfTailor 的編輯 session），但可重用 `PdfDoc` 的 render 與文字層讀取。
- 正規化邏輯**只放在引擎**（`normalize.py`），WPF 不重寫一份。

### 5.3 前處理重點（scan.py）
- 小截圖放大（沿用 `imagetext.prepare`）。
- **深色／彩色底＋淺色字**（例如綠底白字的表頭、合計列）：偵測背景亮度，該區塊反相後再 OCR；框線偵測時不要把色帶當成框線。
- **Excel 淺灰格線**：`tables.find_grids` 的門檻可能抓不到，要測；抓不到時退回文字對齊法。
- 只有橫線、沒有直線（或斑馬紋底色）的表：列用橫線／底色帶切，欄用文字對齊切。
- 框線格數明顯少於文字對齊得到的欄數時，以文字對齊為準。
- 截圖裡表格下方的圖表、圖例、座標軸數字**不屬於表格**，不可被併進最後幾列。

### 5.4 WPF（SheetTailor）
- **Tailor.Shared**：搬入 `EngineClient`、`DotMatrixSharkCursor`、`ScanDemo`、`DoneDialog`、共用樣式（ResourceDictionary）。PdfTailor 改引用後要**完全照舊運作**（先建置＋手動走一遍主要功能再往下做）。
- 版面：
  - 左側可收合側欄：「表格轉換」「接續合併」「批次處理」（v2 頁面先放但可顯示「即將推出」直到完成）。
  - 中央左右分割：左＝原圖（縮放、平移、格子框線疊圖，黃／紅／灰／紫狀態色），右＝可編輯格子。
  - 合併儲存格：值顯示在左上格，被覆蓋的格子淺灰、唯讀，tooltip「合併儲存格」。
  - 右鍵選單：插入／刪除列與欄、把列標為「表頭／合計／小計／忽略」、合併／取消合併。
  - 編輯：雙擊或 F2；Enter 往下一格（同 Excel）；Ctrl+Z / Ctrl+Y；F8 下一個疑慮格（不做確認動作，見功能 3）。
  - 底部輸出區：〔一鍵複製到 Excel〕（主按鈕）〔輸出 xlsx〕〔輸出 CSV〕、民國年 保留／轉西元、附圖表（功能 9）、個資遮碼（功能 8）。
  - 狀態列：待確認 N 格｜驗算結果｜引擎版本。
- 辨識中顯示掃描小動畫（沿用 `ScanDemo` 的風格做表格版，例如掃描線掃過格子）。
- **簽名游標**：「LouisTool 雙髻鯊」＝ `desktop-shark-cursor` skill 的 `DotMatrixSharkCursor`（`Label="LouisTool"`、`Kind="hammerhead"`），左下角有切換回一般游標的按鈕，做法與 PdfTailor 相同。
- 圖示：`app\SheetTailor\Assets\SheetTailor.ico/.png/.svg`。**設計方向使用者尚未選定**（見第 8 節），實作時先問。

### 5.5 配色（2026-12-01 使用者定案；本文件其他提到顏色處以本節為準）

原則：
1. 不同功能的顏色，對比分數（https://www.siegemedia.com/contrast-ratio 顯示的數字）3 以上才使用。
2. 沿用深色主題，不過度設計、避免眼花撩亂：色相只有三種——主題強調色（亮藍）、黃（待確認）、紅（合計不符）；
   其餘一律用中性色（深藍底、白字、灰藍），分不出時用文字、圖示或線型，不新增顏色。

| 用途 | 深色畫面 | 白底原圖 |
|---|---|---|
| 框線、格線（全部同一色） | `#5B6F93`（對深色底 3.18～3.78） | `#5B6F93` 1px（5.07） |
| 一般字／說明字與圖示 | `#F4F7FF`／`#91A0BE` | — |
| 強調：主按鈕、目前頁、選取 | `#28D7FF` | `#0369A1`（5.93） |
| 待確認 | `#FFD23F` 底＋`#0C121D` 字（12.99） | `#B7791F`（3.64） |
| 合計不符 | `#D32F2F` 底＋白字（4.98） | `#6E0B0B`（12.24） |

- 右側格子：一般（`#0C121D` 底）／待確認／合計不符三者兩兩 ≥3（12.99、3.77、3.45）。
  - 選取：`#28D7FF` 2px 外框＋1px `#0C121D` 內線（不加底色）。
  - 資料遺失：`#5B6F93` 灰底＋白色 `########`（取代原本未指定的灰）。
  - 合併覆蓋格：`#172134` 淡底＋合併記號 `#91A0BE`，唯讀、保留 tooltip。
  - 個資遮碼預覽：**不用紫色底**，改在格子角落加鎖頭圖示（`#91A0BE`），取代功能 8 與 5.4 的紫色。
  - 驗算：通過顯示「✓」一般字色（不用綠色）；不符用紅底白字。M5 的「低信心格加粗外框」維持，用線寬表現。
- 左側原圖只畫格線與三種狀態框，框內外加 1px 白邊（色帶上也看得到）：
  待確認＝2px 虛線、合計不符＝2px 實線、選取＝4px 實線。資料遺失與遮碼在原圖上不另畫框。
- 側欄目前頁：左側 `#28D7FF` 直條；下拉已選項目：打勾。滑過效果沿用主題，不另加設計。
- 仍低於 3、靠線寬／形狀區分：原圖格線對各狀態框、選取框對待確認與合計不符；格子選取框對格線／紅底（2.96、2.91）、
  對黃底（1.19）；灰底對紅底；滑過底色與合併覆蓋淡底。
- 實作：色票放 `app/SheetTailor/Themes/Palette.xaml`，**不改 `Tailor.Shared` 的 `Dark.xaml`**（PdfTailor 外觀不變）。
  樣式的 Setter 用 `BasedOn` 覆蓋；寫死在 ControlTemplate 裡的框線色（CheckBox、ComboBox 彈出框、ListViewItem），
  只有 SheetTailor 實際用到時才在自己的專案另定樣式。共用的 `DoneDialog`、`ScanDemo`、游標不改。

---

## 6. 測試計畫

### 6.1 自動測試（容器內 pytest，與現有 81+ 個測試一起跑）
- `tests/sheetgen.py`：用 Pillow＋Noto CJK 產生假表格圖片：
  有框線、無框線、Excel 淺灰格線、綠底白字表頭／合計列、斑馬紋、合併儲存格、
  `(1,234)`、`△1,234`、`5%`、民國年、`########`、前導零、15 位以上帳號。
- `test_sheet_normalize.py`：第 3 節功能 2 表格裡每一條規則都要有測試。
- `test_sheet_scan.py`：假表格的格子結構（列數、欄數、合併）與內容正確率。
- `test_sheet_xlsx.py`：輸出的 xlsx 解壓後 XML 合法、關聯完整；若容器有 LibreOffice，用 headless 轉檔驗證能開啟。
  **不要把 openpyxl 加進 requirements**（真的需要只能裝在開發環境做驗證）。
- `test_sheet_verify.py`、`test_sheet_merge.py`、`test_sheet_chart.py`、`test_sheet_mask.py`（v2）。
- `test_server.py` 加子程序測試涵蓋新指令。

### 6.2 實際樣本驗收：使用者提供的「銷售提成結算清單」截圖
（Excel 匯出畫面截圖，綠底白字表頭，含下方長條圖與圓餅圖。樣本已放在 `範例\sheet\`，請自行辨認是哪一張。）
預期結果：
- 標題 =「銷售提成結算清單」，不進資料。
- 說明列：部門 = 行銷一部、單位 = 元、結算月份 = `2019.1`（**文字**，不可變成數字 2019.1）。
- 表頭 12 欄：姓名、銷售日期、回款日期、客戶、數量、單價、銷售金額、提成比例、提成金額、應扣金額、應付提成、備註。
- 資料 6 列（A～F）；客戶：廣東A、浙江B、上海C、天津D、甘肅E、山東F。
- 銷售日期 A～C 為日期 2019/5/7、5/8、5/9；D～F 的銷售日期與全部回款日期為 `########` → `lost`（灰底）。
- 提成比例：0.05、0.05、0.05、0.06、0.06、0.07（百分比格式）。
- 合計列（白字綠底）：數量 1900、銷售金額 570000、提成金額 32820、應扣金額 1200、應付提成 31620 → **驗算全部相符**。
- 表格下方的兩張圖表與圖例不得被當成表格內容。
- 功能 9：可勾「附圖表」；若選「銷售日期」當標籤欄 → 灰色，原因「銷售日期欄有 3 格原圖資料遺失」；選「客戶」＋「銷售金額」→ 長條圖可用，圓餅圖可用（單一數值欄、6 塊、全正）。
- 附註：原截圖裡的圖表本身標籤是錯的（X 軸日期錯開一格、圓餅 6 塊但圖例只有 5 個日期），SheetTailor 產生的圖表必須正確對應資料。

### 6.3 行政真實樣本
M1 實測（2026-12-01，`範例\sheet\` 共 8 張；容器 2 核心、PP-OCRv6 small＋medium、`quality=auto`）。
格子數只算非空白格；表格結構（列、欄、合併、標題）8 張都正確。

| 檔案 | 類型 | 表格大小 | 正確／非空白格 | 錯在哪裡 | 秒 |
|---|---|---|---|---|---|
| `3.png` | 有框線表單、色帶、合併格、白字藍底大標題、底線填空 | 11×6 | 14／15 | 填空底線個數少讀（未標黃） | 9 |
| `4.png` | 6.2 樣本：淡格線、斑馬紋、綠底標題與合計、下方兩張圖 | 8×12 | 91／91 | 無 | 18 |
| `A1.png` | Excel 畫面（含欄名列號）、淡格線＋黑框兩塊 | 11×3、2×1 | 35／35 | 1 格正確但標黃（非 Big5 字）；右側 2×1 小表沒認出表頭列 | 6 |
| `A2.png` | 彩色底、只有橫線、紅字列 | 11×12 | 126／126 | 其中 10 格原圖是簡體字，輸出轉成繁體 | 51 |
| `…105603.png` | 全框線考勤表 31 欄、兩層表頭、備註列 | 21×31 | 96／97 | 備註列的特殊符號（√、——）誤讀（未標黃） | 18 |
| `…105723.png` | 點狀格線、紫底表頭、¥ 會計格式、右側無框線小表 | 32×9、5×2 | 297／298 | 1 個姓名用字誤讀（已標黃）；2 格「¥ -」正確但標黃 | 75 |
| `…105843.png` | 三個黑框表、NT$ | 2×4、5×2、2×2 | 20／20 | 無 | 5 |
| `…105947.png` | 橘底表頭、直向合併、原圖部分列文字被切掉、下緣截斷 | 16×6 | 39／42 | 3 格原圖文字被切掉（已標黃） | 18 |

- 合計 718／724（99.2%）；簡轉繁的 10 格若算錯為 708／724（97.8%）。沒標黃的錯格 2 個。
- 無框線表格（105723 小表、sheetgen 無框線樣式）全對 → **不需要提 RapidTable**。
- 只有 8 張，且 Excel／範本風格居多；手機翻拍、傾斜掃描尚未用真實樣本驗過。

---

## 7. 開發順序（里程碑與驗收）

| 里程碑 | 內容 | 驗收 |
|---|---|---|
| **M1** 引擎表格辨識 | `sheet/` 的 model、scan、structure、normalize、textout；指令 `tableScan`、`tableNormalize`、`tableExport(tsv/csv)`；sheetgen 與測試 | 全部測試通過（含舊的）；6.2 樣本的結構與數字正確；向使用者回報實測正確率 |
| **M2** 共用元件 | 建 `Tailor.Shared`，PdfTailor 改引用 | 使用者 `release.cmd` 建置成功，PdfTailor 各頁功能照舊 |
| **M3** SheetTailor 骨架 | 貼上／拖曳 → 原圖＋格子 → 黃格、F8、Ctrl+Enter → 一鍵複製到 Excel（TSV+HTML） | 可交給行政試用的最小版本 |
| **M4** 第一版完成 | PDF 框選（縮圖、跳頁、框選）、xlsx 輸出、CSV、民國年選項、DoneDialog、掃描動畫、雙髻鯊游標、圖示（使用者選定後） | 功能 1～4 全部可用；xlsx 用 Excel 開啟無修復提示 |
| **M5** 驗算＋產圖 | 功能 5、功能 9 | 6.2 樣本驗算全相符；圖表在 Excel 正常顯示、改數字會連動 |
| **M6** 接續＋批次 | 功能 6、7 | 多張截圖合併正確去表頭；資料夾批次產出「處理結果」工作表 |
| **M7** 個資遮碼 | 功能 8 | 三種輸出都有遮；編輯畫面保留原值 |
| **M8** 發佈 | `release.cmd`（純 ASCII）同時建置兩支 exe 到 `publish\`；README 加 SheetTailor 使用說明與「解壓到固定資料夾覆蓋、右鍵傳送到桌面建立捷徑」；版本號；更新本檔與 `HANDOFF.md` | 使用者在有網路的電腦建置成功並打包 |

每個里程碑完成就更新本檔的「進度」節（在文末新增），讓下一個討論串能接手。

---

## 8. 未決事項（實作中遇到時要問使用者）

1. **圖示設計方向**（與 PdfTailor 的「針線縫補」同系列，Excel 綠色系）：
   A. 針線縫成的表格（縫線畫出 3×3 格，一根針穿過其中一格）
   B. 捲尺圍成的表格（裁縫捲尺刻度當表格框線）
   C. 剪刀裁出一塊表格
   → 先畫三個選項給使用者挑。
2. **RapidTable** 是否下載（只有 M1 實測無框線表格不夠準時才提）。
3. 樣本不足以涵蓋某類表格時，再向使用者索取。
4. 不在本次範圍、但已討論過的：VizTailor 整合（不做）、「用 VizTailor 開啟」按鈕（不做）、Tesseract／v6 medium 模型拆成選配以縮小體積（另案評估）、固定表單範本、對帳比對、手寫辨識（不承諾）。

---

## 進度
- 2026-12-01：規格定案，尚未開始實作。
- 2026-12-01：**M1 完成（引擎表格辨識），待使用者確認**。新增 `engine/pdftailor_engine/sheet/`、指令 `tableScan`／`tableNormalize`／
  `tableExport(tsv/csv)`、`tests/sheetgen.py` 與兩個測試檔；容器測試 322 passed、14 skipped（無 PP-OCR 模型時），
  接上模型 335 passed、1 failed（`test_rapid.py::test_detection_alone_is_not_enough`，因容器的 rapidocr 套件自帶模型）。
  6.2 樣本逐格正確；實測見 6.3。**下一步：M2（建 `Tailor.Shared`）**。
  - 截圖格線用新的 `sheet/grid.py`（`tables.find_grids` 在 8 張截圖只抓得到 2 張），PdfTailor 原本的偵測沒動。
  - `tableExport` 目前只有 tsv／csv，只輸出表格本身（不含標題與說明列）；`xlsx`、`mask`、`chart` 會回明確錯誤（M4／M5／M7 補）。
  - `ocr/rapid.py` 只新增 `detect`、`read_line`、`two_models`。
  - 容器沒有網路，缺 omegaconf、pyclipper、shapely 等，用測試替身跑 PP-OCR；正式 exe 的辨識結果可能略有差異。
- 2026-12-01：使用者確認 M1。兩項決定：簡體字維持轉成繁體（日常文件本來就是繁體，樣本中的簡體字只是範例）；
  `release.cmd` 從 M3 起就納入 SheetTailor（不等到 M8）。
- 2026-12-01：**M2 完成（建 `app/Tailor.Shared`），待使用者建置並確認 PdfTailor 一切正常，確認前不做 SheetTailor 外殼**。
  深色主題移到 `Themes/Dark.xaml`；`DotMatrixSharkCursor`、`ScanDemo`、`EngineClient`、`DoneDialog` 移入共用函式庫；
  PdfTailor 改為專案參照（`GlobalUsings.cs`）。行為不變，只有兩處文字改為通用寫法：找不到引擎的訊息不再寫 PdfTailor、
  完成框錯誤訊息的標題改取執行中的程式名稱。`release.cmd` 清除選項加上 `Tailor.Shared\bin`、`obj`。
  容器沒有 .NET，C# 未編譯（只做 XAML／參照的腳本檢查）；引擎未改，容器測試 322 passed、14 skipped。
  **下一步：M3（SheetTailor 骨架：貼上／拖曳 → 原圖＋格子 → 黃格、F8、Ctrl+Enter → 複製到 Excel，並加進 `release.cmd`）**。
  - M3 時留意 `tools/notices.py` 只讀 PdfTailor 的 `project.assets.json`。
  - 已知未處理：使用者 Windows 建置紀錄有舊測試失敗（231 passed、27 failed、70 skipped、8 errors，研判與字型檔／權限／模型差異等環境有關，
    未驗證）；`tests/test_sheet_scan.py` 在 Windows 整檔略過（`sheetgen.FONT` 只指到 Linux 的 Noto 路徑）。
- 2026-12-01：SheetTailor 配色定案（5.5 節）：沿用深色主題，只用亮藍、黃、紅三個色相；遮碼預覽改鎖頭圖示、不用紫色。
  尚未實作，M3 起套用；M3 仍待使用者確認 PdfTailor 建置正常才開始。
- 2026-12-01：使用者確認 PdfTailor 建置後一切正常（M2 通過）。
- 2026-12-01：**M3 完成（SheetTailor 骨架），待使用者建置試用**。新增 `app/SheetTailor`：貼上（Ctrl+V）／拖曳／開啟圖片 →
  左原圖框格、右可編輯格子；黃格、F8、Ctrl+Enter、Ctrl+Z／Y；〔一鍵複製到 Excel〕（TSV＋HTML）；5.5 配色。
  `release.cmd` 納入 SheetTailor（選 7 從原始碼啟動）；`tools/notices.py` 標題改為兩支程式。
  修正引擎 `sheet/textout.html`：橫向合併格右側多輸出空格，貼到 Excel 會錯欄（M1 的錯，已補測試）。
  容器測試 325 passed、14 skipped（無 PP-OCR 模型時）；接上模型 338 passed、1 failed（同 M1 那一項，環境因素）。
  容器沒有 .NET，C# 未編譯（只做 XAML／參照的腳本檢查）；引擎以合成表格走過 辨識→修改→確認→匯出。
  **下一步：M4（PDF 框選、xlsx、CSV、民國年選項、DoneDialog、掃描動畫、雙髻鯊游標、圖示——圖示先給使用者選 A／B／C）**。
  - M3 刻意未做、M4 以後補：右鍵插入／刪除列欄與合併、列角色切換、切換看原文（目前原文顯示在格子上方資訊列）。
  - 一次只處理一個檔案（批次處理在 M6）；接續合併、批次處理頁顯示「即將推出」。
- 2026-12-01：使用者建置試用 M3 後回饋「有問題也不能編輯或換行」。**已修正，待使用者重新建置確認（確認前不做 M4）**。
  辨識：較粗的灰色分隔線（試算表凍結線）原本沒被當成列線，上下兩列會併成一列；`sheet/grid.py` 已修，8 張範例截圖結果不變。
  修改：原訂之後才做的功能提前到本版——選格直接打字（或雙擊、F2）、上方編輯列、格內換行（Alt+Enter）、拆成兩列、
  插入／刪除列欄、合併／取消合併、列角色（右鍵選單與〔更多修改〕）。貼到 Excel 時格內換行留在同一格。
  新增引擎指令 `tableEdit`（5.2 節表格未列；參數 `table`、`op`、`r`、`c`、`rs`、`cs`、`role`、`rocDate`，回傳 `table`），
  邏輯在 `sheet/edit.py`；儲存格多一個 `lines`（原圖該格有多行時，供拆列使用）。
  容器測試 386 passed、14 skipped（無 PP-OCR 模型）；接上模型 399 passed、1 failed（同 M1 那一項，環境因素）。C# 仍未編譯。
  - 觀察到、尚未處理：截圖若含試算表欄名列（B C D…）但沒有列號，欄名列不會自動去除、會被當表頭，
    下一列可能因含「Total」字樣被判為合計；可用〔刪除列〕＋右鍵「這一列是：表頭」修正。
- 2026-12-01：使用者試用修正版回饋「確認此格用意不大，辨識不清楚只要用顏色框讓人知道有疑慮就好」。**已改，待使用者重新建置確認（確認前不做 M4）**。
  移除「確認此格」按鈕與 Ctrl+Enter；黃框、F8 保留，用語改為「疑慮格」。
  同時修三個辨識問題（用使用者的 App 截圖裁出原圖重現）：① 表頭有「Total」欄名時整列被判成合計列，造成 6 個誤報黃框
  （現在：合計列須以合計字樣開頭，或同列有數字）；② 截圖切在最後一列下緣、沒有底框線時整列漏掉（`grid.py` 的 `_hanging_ends`，上緣同理）；
  ③ 只截到欄名列 A B C…、沒有列號時被當成表頭（`scan.py` 的 `_drop_letter_row`）。8 張範例截圖結果不變。
  容器測試 417 passed、14 skipped（無 PP-OCR 模型）；接上模型 430 passed、1 failed（同 M1 那一項，環境因素）。C# 未編譯。
  - 未解：網址預覽浮窗蓋住的列辨識仍可能出錯（裁出的圖上 #006、#007 併列；原始截圖尚未取得，未驗證）。
- 2026-12-01：使用者確認 M3（「繼續做M4，並且做好縮圖ICON」），圖示選 **B 捲尺圍成的表格**。
  **M4 進行中，使用者中斷、存斷點（尚未完成，不需建置驗收）**。
  已完成並套用（引擎）：xlsx 輸出（`sheet/xlsxout.py`）、指令 `tablePdfInfo`／`tablePdfRender`、斜掃描頁框選位置校正、
  斜掃描頁格線被讀成「1」的修正（8 張範例結果不變）。容器測試 441 passed、15 skipped（無 PP-OCR 模型）；
  接上模型 455 passed、1 failed（同 M1 那一項，環境因素）。
  未套用（畫面做到一半，`app/` 維持 M3 版本）：`_sync\sheet-m4-checkpoint-20261201a.zip`，其中 `M4-斷點.md` 列出已寫與未寫的項目。
  **下一步：接著做 M4 畫面（主視窗程式、輸出、圖示 B）→ 測試 → 同步 → 使用者建置驗收。**
- 2026-12-01：**M4 畫面完成並套用**（使用者指示 M4～M8 連續開發、回來後一次完整測試，里程碑間不停下）。
  PDF 選頁框選、輸出區（複製、xlsx 全部表格、CSV 目前表格、民國年轉西元、顯示原文）、完成視窗、表格辨識等待小動畫、
  雙髻鯊游標開關、圖示 B。容器測試 441 passed、15 skipped（無 PP-OCR 模型）；接上模型 455 passed、1 failed
  （同 M1 那一項，環境因素）。C# 只做過腳本靜態檢查與人工複查，**未編譯**。**下一步：M5（驗算、圖表）。**
- 2026-12-01：**M5（合計驗算、快速產圖）完成並套用**。新增指令 `tableVerify`、`tableChartOptions`，`tableExport` 支援 `chart`
  （`{table, type, labelCol, valueCols}`）。6.2 樣本 4.png 驗算 5 欄全部相符；標籤欄選「銷售日期」時顯示
  「銷售日期欄有 3 格原圖資料遺失」；客戶＋銷售金額時長條圖、圓餅圖可用。圖表以 LibreOffice 轉圖確認顯示正常
  （**尚未用 Excel 實測**有無「修復」提示與改數字連動）。容器測試 466 passed、15 skipped（無 PP-OCR 模型）；
  接上模型 480 passed、1 failed（同 M1 那一項，環境因素）。C# 未編譯。
  自行決定：百分比欄不驗算（合計列的比例常是平均而非加總）；有資料遺失或無法辨識的數字時標「無法驗算」而非不符；
  圖表只附在目前顯示的表格（一個檔案一張）；「序號／編號」欄不預設為圖表數值欄。**下一步：M6。**
- 2026-12-01：**M6 完成（接續＋批次），C# 未編譯，待使用者建置實測**。引擎 `sheet/merge.py`、`sheet/batch.py`，指令
  `tableMerge`（多收 `maps`、`rocDate`，回傳 `table`、`conflicts`、`notes`）、`tableBatch`；`tableExport` 多收
  `mode: append`、`sourceColumn`；合併表多 `pages`（`label`、`image`）、`rowPages`。外殼：接續合併頁、欄位對應畫面、
  PDF 頁碼範圍、批次處理頁。容器測試 507 passed、15 skipped（無 PP-OCR 模型）；接上模型 521 passed、1 failed（同 M1 那一項，環境因素）。
- 2026-12-01：**M7 完成（個資遮碼），C# 未編譯**。引擎 `sheet/maskcells.py`、指令 `tableMaskPreview`
  （`table, mask, rocDate` → `cells[{r,c,types}], title, meta, count`）；`tableExport`、`tableBatch` 收
  `mask: {types, terms, log}`，只遮輸出的複本。外殼：轉換頁與批次頁的遮碼面板（共用一份設定、不存檔）、格子鎖頭預覽。
  容器測試 551 passed、15 skipped；接上模型 565 passed、1 failed（同上）。
- 2026-12-01：**M8 完成（發佈文件），待使用者跑 `release.cmd` 選 3 建置、打包**。`release.cmd publish` 另把 `README.md`
  複製到 `publish\`；README 加 SheetTailor 安裝／更新／使用說明；版本 0.1.0；`HANDOFF.md` 補 M4～M8 實作位置與指令。
  容器測試 551 passed、15 skipped。**下一步：使用者完整測試，依回報修正**。
  - 使用者外出期間授權連續開發，以下由實作者決定，待使用者確認：
    - M4：xlsx 含全部表格、CSV 只含目前表格；切換民國年會重新整理所有表格（不算已修改）；輸出列只在表格畫面顯示；
      右鍵選單上用一般游標；小尺寸圖示簡化。
    - M5：百分比欄不驗算；遺失／看不清的格子顯示「無法驗算」；每個檔案一個圖表（目前表格）；序號欄與有遺失格的欄不預選為數值欄；
      「附圖表」不能勾時灰色並寫原因；圖表用 Office 預設系列色；可疑格用紅色粗框；按驗算結果跳到第一個不符。
    - M6：合併結果回到表格轉換頁（原圖跟著選取的列切換）；「來源」欄預設不勾；後面段落對不上的表頭列當資料保留並提示；
      欄順序不同也開對應畫面，只有名稱完全相同的欄先選好；PDF 以頁碼範圍加入，每段預設取最大表格（可改）；
      批次的「處理結果」放最後；批次逐檔驗算（跨頁合計會顯示不符）；附加模式保留各檔合計列；圖片命名 `_p1`；取消不產生檔案；
      因「附加到總表」已實作，改了兩個舊測試的預期。
    - M7：遮碼面板放在畫面內（不用彈出視窗）；13 種類型全部列出、預設同 `pii.DEFAULT_TYPES`；「客戶」欄視為姓名欄；
      姓名欄整格遮（括號附註除外）；常見欄位用語（職位、部門…）不當成值；寫進檔案的檔名／工作表名／來源／處理結果也遮，
      畫面清單不遮；遮過的格子變文字；用到被遮數值欄的圖表拒絕並寫原因；什麼類型都沒選時不能輸出；
      遮過的輸出算「已輸出」。
- 2026-12-01：使用者回報建置時的測試太久（半小時只跑了五十幾項）。`engine\build-engine.cmd` 拿掉測試步驟，建置不再跑
  pytest；要測改用 `release.cmd` 選 4。Windows 上為何這麼慢還沒查。
