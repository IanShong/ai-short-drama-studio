# 檔案功能清單

## h3_batch.py（主程式，約 7,400 行）

命令列功能表與所有核心流程。依程式裡的區塊順序：

| 區塊 | 負責 |
|---|---|
| 設定區 | 從 `config.json` 讀路徑；生成、審片、休息降溫、重做次數等參數 |
| 雲端同步 | 用服務帳號下載雲端分鏡表、改過的格子只上傳那幾格；中斷時先存 `_待上傳雲端.json`，下次補傳 |
| skill 同步與規則衝突 | 下載雲端 SKILL 規則文件，比對程式規則，有衝突就寫進「規則衝突回報」 |
| 分鏡表 | 讀 xlsx、解析每鏡的秒數、台詞、檔案欄、承接方式 |
| 素材 | 依檔名找角色圖、場景圖、木偶人鏡位圖、動作／表情參考、人聲檔，對應 `<Picture N>`、`<Audio N>` |
| 工作流 / 導演台 | 組 ComfyUI 工作流；導演台模式直接組 API 格式，支援首幀接續 |
| ComfyUI | 送出工作、等待結果、爆顯存或沒回應時自動重開 ComfyUI |
| Claude 撰寫 prompt | prompt 欄空白時，呼叫 Claude Code（只開 Read）照 SKILL 寫 |
| 程式檢查 prompt | 生成前檢查 limit 行、時間軸、標籤，自動補上「不要有人聲」等限制 |
| 聲音檢查 | faster-whisper 辨識台詞，跟分鏡表比對相似度 |
| Codex 審片 | 縮圖總表加 OpenCV 異常片段交給 Codex（唯讀）判斷通過與否、問題類型 |
| Codex 改寫提示詞 | 依審片結果改寫 prompt，先備份再寫回分鏡表 |
| 生成 | 生成 → 審片 → 重做的主迴圈，含顯卡休息與降溫等待 |
| 人聲範例 | Qwen3-TTS VoiceDesign 產生候選，讓使用者試聽挑選、輸入提示重產 |
| 2K 放大 | FlashVSR+ 放大剪好的片 |
| 參考圖問題 | 判斷是不是參考圖本身造成的錯，提醒換圖 |
| 修正經驗 | 記錄每次改了什麼、下一版有沒有解決，統計哪種寫法最有效 |

### 功能表（30 項）

| # | 功能 | # | 功能 |
|---|---|---|---|
| 1 | 檢查素材 | 16 | 全部生成到定稿為止 |
| 2 | 查看每鏡狀態 | 17 | 列出重複出現的問題 |
| 3 | 生成全部未完成鏡次 | 18 | 修正經驗統計 |
| 4 | 生成指定鏡次 | 19 | 列出還沒定稿的鏡次 |
| 5 | 重做指定鏡次 | 20 | 試片（只生成不審片） |
| 6 | 依審片結果改寫提示詞 | 21 | 所有專案一起跑 |
| 7 | 補登已生成影片並審片 | 22 | 補做畫外音 |
| 8 | 重新審片 | 23 | 退回 |
| 9 | 定稿（移到待剪接） | 24 | 提示詞瘦身 |
| 10 | 測試轉換不生成 | 25 | 匯出 CapCut |
| 11 | 切換專案 | 26 | 2K 放大 |
| 12 | 製作人聲範例候選 | 27 | Claude 照最新規則重寫 prompt |
| 13 | 試聽並挑選人聲 | 28 | OS 全部生成 |
| 14 | 檢查 skill 與程式規則衝突 | 29 | OS 指定鏡次重新生成 |
| 15 | 清除指定鏡次的生成紀錄 | 30 | 成片字幕 SRT |

## h3_web.py + h3_web/index.html（網頁功能表）

把 h3_batch.py 的功能表做成網頁，電腦與手機（同一個 Wi-Fi，帶通行碼）都能用。只用 Python 內建模組。

- 三個分頁：鏡次、功能、執行
- 工作排隊，同一時間只跑一個
- 直接在網頁上改分鏡表：先存本機，再只上傳改到的格子
- 導演台設定：在網頁上改、存檔、從 ComfyUI 匯入
- ComfyUI 開關、看影片、換圖、便利貼備註、找新專案

主要 API：`/api/projects`、`/api/sheet`、`/api/run`、`/api/queue`、`/api/status`、`/api/videos`、`/api/images`、`/api/director`、`/api/comfy`、`/api/post`、`/api/memo`、`/api/translate`

## postprod.py（後製）

| 函式 | 負責 |
|---|---|
| `analyze_post` | 讀成片（可加 FCPXML），用 ffmpeg、Whisper、縮圖總表加 AI 分析聲音問題與配樂分段 |
| `chat_post_plan` | 在網頁上用文字跟 AI 討論，微調補配音與配樂時間軸 |
| `generate_dub_item` | 補配音（Qwen3-TTS，加空間殘響、對齊語速）或乾淨的室內底噪 |
| `generate_bgm_item` | ACE-Step 生成純配樂（強制加 `[inst]` 防人聲） |
| `export_post` | 最終混音：原片區段靜音、補配音、Auto-Ducking 配樂、-14 LUFS，輸出新版 FCPXML |
| `export_fcpxml_only` | 只產出 CapCut 對位用的 FCPXML |
| `detect_cat_sounds` | 用 PANNs 偵測貓叫（選用） |

另外用 MMAudio 依畫面生成音效。

## h3_drive.py（素材上傳）

```
python h3_drive.py new 專案名                    建立雲端專案資料夾
python h3_drive.py list 專案名                   列出雲端專案裡的檔案
python h3_drive.py upload 專案名 角色 老王設定搞.jpg
```

每次上傳都要在畫面上輸入 y 確認。

## h3_config.py

讀 `config.json`（沒有就讀 `config.example.json`），把相對路徑轉成以程式資料夾為基準的絕對路徑。
