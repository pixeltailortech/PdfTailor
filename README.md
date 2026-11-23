# PdfTailor

離線的掃描 PDF 文字編輯器：辨識文字（含 ■□●「」『』 等符號）、保留字型 / 字級 / 粗斜體 / 顏色，
修改後先預覽，確認才輸出新 PDF。圖片、圖表與版面一律不動；未修改的頁面與影像串流逐位元組相同。

- **引擎**：Python（pypdfium2、pikepdf、reportlab、fontTools、OpenCV、Tesseract），以 JSON Lines 經 stdin/stdout 溝通。
- **外殼**：WPF（.NET 9），雙髻鯊簽名游標（LouisTool）、掃描示意動畫。
- 授權堆疊皆為寬鬆授權（未使用 PyMuPDF / AGPL）。

## 建置與執行（Windows）

需要：.NET SDK 9、Python 3.11 以上（勾選 Add to PATH）、Tesseract-OCR（UB Mannheim 版，安裝時勾選 Chinese Traditional）。

```
release.cmd            ← 互動選單
release.cmd publish    ← 引擎 + 單檔 PdfTailor.exe → publish\
release.cmd run        ← 從原始碼啟動（開發用）
release.cmd test       ← 跑引擎測試
```

輸出結構：

```
publish\PdfTailor.exe
publish\engine\pdftailor-engine.exe   (+ _internal\)
publish\engine\tesseract\             (若本機已安裝 Tesseract，會自動複製)
```

## 使用

1. 開啟或拖入 PDF。有文字層的頁面直接讀字；掃描頁自動 OCR（Esc 可取消）。
2. 點文字框編輯；右側可改字型、字級、粗體 / 斜體、顏色、對齊、舊字背景處理方式；符號列可插入 ■□「」等。
   Tab / Shift+Tab 切換上下行，Ctrl+B / Ctrl+I 粗斜體，PageUp / PageDown 換頁。
3. 「預覽並輸出」→ 預覽視窗（原始 / 修改後並排，與實際輸出同一流程產生）→「確定輸出」→ 存檔 → 完成提示。

### 修改紀錄與原檔保留

輸出時預設會在新檔旁邊產生 `<檔名>.audit.json`（正本）與 `<檔名>.audit.csv`（Excel 可直接開，UTF-8 含 BOM）：
原檔與新檔的 SHA-256、操作者（Windows 帳號與電腦名稱）、時間，以及每一處修改。
預覽視窗可取消「同時產生修改紀錄」，或取消「紀錄包含文字內容」（只留字數）。**原始檔永遠不會被覆蓋。**
紀錄沒有簽章，無法證明紀錄本身未被改過。

### PDF 合併

左側「PDF 合併」：加入多份 PDF、拖曳或上下移排序後合併成一份。選取清單中的檔案可整份旋轉（⟲ 90°、⟳ 90°、↕ 180°，適合掃描時放反的檔案），旋轉只寫進合併後的新檔，原始檔不會更動。
只有部分頁面需要轉正時，先用「整理頁面」處理那份檔案再合併。

### 整理頁面

左側「整理頁面」：縮圖清單可多選、拖曳重排、向左／右轉 90°、刪除，再輸出成新 PDF；
也可依「每 N 頁」「頁碼分組（例 1-3; 4-6; 7-）」「每頁一份」拆成多份（同名自動加 _2，不覆蓋，Esc 可取消）。
刪除的頁面內容（文字、影像）不會留在輸出檔內；未動的頁面逐位元組不變。每份輸出同樣附修改紀錄。
此功能依原始 PDF 整理，不含尚未輸出的文字修改；要兩者並用，請先輸出編輯後的 PDF 再開啟整理。

### 圖片轉文字

左側「圖片轉文字」：用 PP-OCR 辨識圖片裡的文字（PNG、JPG、BMP、TIFF 多頁、WebP、GIF），全程離線。
- 加入方式：拖入圖片或資料夾、Ctrl+V 貼上（複製的圖片、Win+Shift+S 截圖、在檔案總管複製的檔案）、
  「加入圖片…」、「選擇資料夾…」（只讀該層，依檔名自然排序）。圖片以縮圖排列，逐張排隊辨識。
- **檢視視窗**（雙擊縮圖或 Enter；只加入一張圖時自動開啟）：原圖上每一行都有文字框，
  點一下就複製那一行，拖曳框選多行、Ctrl+點選加選；搜尋框把符合的文字標成黃色（Enter 跳下一筆）。
  Ctrl+滾輪縮放，PageUp／PageDown 換圖，視窗開著時 Ctrl+V 可直接貼上新截圖。
- 需要整張的文字時按「全文」：可修改、合併段落（折行接成整段）或保留原換行，複製或存成 .txt。
- 主畫面右側：複製全文、存成 .txt、複製全部、全部存成 .txt（每張圖存一個同名 .txt 在圖檔旁，UTF-8 含 BOM；
  貼上的圖片會先詢問存放資料夾）。小字截圖會先放大、深色模式會反白再辨識。

### 個資遮碼

左側「個資遮碼」：找出 PDF（含掃描檔）、Word（.docx／.doc）、Excel（.xlsx／.xls）裡的個人資料並整段遮蓋。
- **單獨檔案**（可多選）：遮碼版存在原檔旁，檔名「日期_原檔名」，另附「日期_原檔名_遮碼紀錄.csv」。
- **整個資料夾**（可含子資料夾）：在旁邊新建「日期_資料夾名_個資遮碼」，放每個文件的遮碼版與一份「遮碼紀錄.csv」
  （每個文件遮了哪些個資、第幾頁／哪一格、前後文；不支援的檔案也列出）。原始檔一律不更動。
- 個資類型可點選切換：姓名、身分證／居留證（驗檢查碼）、手機、市話、Email、地址、出生日期、信用卡（Luhn 檢查）、
  銀行帳號、護照號碼、健保卡號，另有統一編號、車牌（預設關閉）；「自訂關鍵字」每行一個，出現就遮。
  姓名以「姓名：」「立約人」等欄位、「○○先生／小姐」與表格「姓名」欄判斷，認不出的請加進自訂關鍵字。
- PDF：個資文字逐字從檔案移除（同一行其他文字保留），掃描頁的影像像素直接塗黑，並重新讀取輸出檔確認已無法擷取；
  表單欄位值、註解與文件摘要資訊也會遮。Word／Excel：個資字元換成 ＊，含頁首頁尾、註腳、註解、追蹤修訂刪除的文字、
  mailto 連結；Excel 另含公式結果、圖表與樞紐分析快取。
- .doc／.xls 透過本機安裝的 Microsoft Word／Excel 轉換，沒有安裝 Office 時會在紀錄中註明失敗。
- CSV 預設不記錄原始個資（勾選「紀錄檔包含原始個資內容」才會寫入，請妥善保管）。

## 部署到有防火牆限制的電腦（例如公司電腦）

`publish\` 資料夾本身**不需要網路就能執行**：`PdfTailor.exe` 是 .NET
self-contained 單檔，`pdftailor-engine.exe` 是 PyInstaller 打包檔，都已經
包含執行所需的執行環境，公司電腦不需要裝 .NET SDK、不需要裝 Python。唯一
的前提是 `publish\engine\tesseract\` 裡要有完整的 Tesseract（含
`chi_tra.traineddata`）—— 這是**建置時**才需要網路去抓的東西，執行時不需要。

會用到網路、可能被防火牆擋下來的，都只發生在「建置」這一步：
- `dotnet publish`（self-contained）第一次要連 nuget.org 下載 .NET runtime pack。
- 引擎建置要連 PyPI 裝 `requirements.txt` 套件 + PyInstaller。
- Tesseract-OCR 安裝檔要連 UB Mannheim / GitHub 下載。

建議作法（最省事，完全避開公司電腦的防火牆）：

1. 在一台能上網的電腦（自己的筆電即可）跑完 `release.cmd publish`，產生完整的
   `publish\` 資料夾。
2. 把 `publish\` 整個壓縮成 zip，上傳到 GitHub（放成 Release 附件最乾淨，
   不會讓 repo 肥大；或直接 commit 進 repo 裡的一個資料夾也行）。
3. 公司電腦只要能開 `github.com` 下載這個 zip、解壓，就能直接執行
   `PdfTailor.exe`，不需要再下載任何東西。

如果你希望公司電腦也能自己重新建置引擎（而不是只執行現成的 exe），可以把
Tesseract 的可攜版預先放進 `vendor\tesseract\`（連同原始碼一起 commit 到
GitHub），`build-engine.cmd` 會優先用這份而不去網路抓 —— 作法見
`vendor/README.md`。但 `.NET` 那邊的 NuGet runtime pack 沒有對應的簡單
離線方案，所以公司電腦要重新建置整個外殼仍需要能連 nuget.org；若連不到，
還是用上面「整包 publish\ 丟 GitHub」的做法最實際。

## 引擎測試（開發）

```
cd engine
python -m pytest tests -q
```

開發狀態與完整設計說明：見 `HANDOFF.md`。

## 版權與第三方授權

Copyright © 2026 LouisWu（吳秉儒）. All rights reserved.

程式內含的開源元件與其授權列在 `THIRD_PARTY_NOTICES.md`。`release.cmd publish`
會依實際打包內容重新產生這份清單，連同各元件授權原文（`licenses\` 資料夾）一起放進
`publish\`，散布給同事時請整個 `publish\` 資料夾一起提供，不要只拿 exe。
產生器是 `tools/notices.py`，通用授權原文放在 `tools/license-texts/`。
