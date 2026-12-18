# AI Short Drama Studio

用一張分鏡表，自動把短劇一鏡一鏡生成出來、自動審片、自動修 prompt，再一路做到配音、配樂、字幕和剪輯檔。

An end-to-end pipeline that turns a Google Sheets storyboard into AI-generated short-drama shots with ComfyUI (MiniMax H3), auto-reviews every clip, rewrites failing prompts, and finishes with TTS dubbing, music, subtitles and a CapCut-ready timeline.

> 這是個人工作流程的開源版：程式完整，但 ComfyUI 工作流、模型與金鑰都不在 repo 裡，需要自己準備。

---

## 它在做什麼

| 階段 | 做的事 |
|---|---|
| 分鏡 | 故事、分鏡表、prompt 寫在 Google 試算表；程式每次執行先從雲端同步，改過的格子再寫回去 |
| 素材 | 依檔名規則自動找角色設定圖、場景圖、木偶人鏡位圖、人聲範例，缺什麼先列出來 |
| 生成 | 組出 ComfyUI 的 MiniMax H3 導演台工作流並送出，一次一鏡；可接續上一鏡最後一格（首幀接續） |
| 審片 | faster-whisper 聽台詞、OpenCV 抓畫面異常片段，再交給 Codex 或 Antigravity 看畫面判斷 |
| 修正 | 沒過的鏡頭由 AI 依審片結果改寫 prompt 後重做；改了什麼、有沒有解決都會記錄成「修正經驗」 |
| 聲音 | Qwen3-TTS 設計角色聲音、生成旁白／OS、補配音；ACE-Step 生成配樂；MMAudio 生成音效 |
| 後製 | 混音（Auto-Ducking、-14 LUFS）、匯出 CapCut 用的 FCPXML、成片 SRT 字幕、FlashVSR+ 放大到 2K |
| 操作 | 命令列功能表（30 項功能）或網頁功能表，電腦和同一個 Wi-Fi 下的手機都能操作 |

## 架構

```mermaid
flowchart LR
    A[Google 試算表<br/>完整分鏡表] -->|同步| B[h3_batch.py]
    S[SKILL 規則文件<br/>Google 文件] -->|同步| B
    B --> C{素材檢查<br/>角色 / 場景 / 鏡位圖 / 人聲}
    C --> D[prompt 空白<br/>Claude 補寫]
    C --> E[ComfyUI<br/>MiniMax H3 導演台]
    D --> E
    E --> F[自動審片<br/>Whisper + OpenCV + Codex / Antigravity]
    F -->|通過| G[待剪接]
    F -->|不通過| H[AI 改寫 prompt]
    H --> E
    G --> I[postprod.py<br/>配音 / 配樂 / 音效 / 混音]
    I --> J[CapCut FCPXML<br/>SRT 字幕 / 2K 放大]
    W[h3_web.py<br/>網頁功能表] -.操作.-> B
    W -.操作.-> I
```

投影片用的圖：[docs/architecture.svg](docs/architecture.svg)　各檔案說明：[docs/file-overview.md](docs/file-overview.md)

## 檔案

| 檔案 | 內容 |
|---|---|
| `h3_batch.py` | 主程式：雲端同步、素材比對、組工作流、生成、審片、改寫 prompt、人聲、匯出 |
| `h3_web.py` + `h3_web/index.html` | 網頁功能表（只用 Python 內建模組） |
| `postprod.py` | 後製：補配音、配樂、音效、混音、FCPXML |
| `h3_drive.py` | 把素材上傳到雲端專案資料夾 |
| `h3_config.py` | 讀 `config.json` |
| `templates/director_api_template.json` | MiniMax H3 導演台的 ComfyUI API 範本（模型、步數等設定） |
| `review_standard.txt`、`rewrite_standard.txt` | 給 AI 的審片標準與改寫原則，一行一條，可自行增修 |
| `projects/global_limit.txt` | 所有專案共用的 limit 清單 |

## 需要準備

- Windows、NVIDIA 顯示卡、Python 3.10 以上
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) 與 MiniMax H3 導演台節點、模型
- 選用：Qwen3-TTS（人聲）、ACE-Step（配樂）、MMAudio（音效）、FlashVSR+（2K 放大）的 ComfyUI 節點與模型
- 審片與改寫用的命令列工具：Codex CLI、Claude Code、Antigravity（`agy`），有哪個用哪個
- 雲端同步：Google Cloud 服務帳號（讀寫試算表、文件），上傳素材用 OAuth 用戶端

## 安裝

```bat
pip install -r requirements.txt
playwright install chromium
copy config.example.json config.json
```

打開 `config.json` 填入 ComfyUI 路徑、雲端資料夾 ID、金鑰檔位置。**金鑰檔請放在 repo 外面**。

## 使用

- 命令列功能表：雙擊 `h3_menu.bat`
- 網頁功能表：雙擊 `h3_web_menu.bat`，電腦開 `http://localhost:8765`；手機用啟動時顯示的網址（含通行碼）
- 也可以直接下指令，例如 `python h3_batch.py --check`、`python h3_batch.py --only 鏡02`

## 專案資料夾規則

每部短劇一個資料夾，放在 `projects_root` 底下：

```
projects/
└─ 專案名/
   ├─ 專案名_完整分鏡表.xlsx     ← 從雲端同步下來
   ├─ 專案名_風格設定.txt         ← 一行英文畫風，自動加在每鏡 prompt 前面
   ├─ 人物設定/  角色名設定搞.jpg、角色名_人聲.wav
   ├─ 場景設定/  檔名含「場景」的場景圖
   ├─ 參考分鏡/  專案名_鏡02.png（木偶人鏡位圖）
   ├─ 審片/      每支影片的縮圖總表與審片結果
   ├─ 待剪接/    審片通過的影片
   └─ 後製/      配音、配樂、字幕、匯出
```

分鏡表欄位：故事｜主題｜鏡次｜參考圖已完成｜定稿狀態｜秒數｜鏡位｜劇情｜動作說明｜對話台詞｜旁白／OS｜需要用到的檔案｜prompt｜手動測試｜鏡頭主角｜承接方式

## 安全

- 程式裡沒有任何金鑰；路徑、雲端 ID、金鑰位置都在 `config.json`，已列入 `.gitignore`
- 網頁功能表第一次啟動會產生 `_web_token.txt` 當手機通行碼，也不會被上傳
- 審片與改寫會呼叫本機的 AI 命令列工具：Codex 用唯讀模式（`-s read-only`），Claude Code 只開放 `Read` 工具；Antigravity 呼叫時帶 `--dangerously-skip-permissions`，使用前請自行評估（見 `run_agy`）

## 授權

程式碼採用 [Apache License 2.0](LICENSE)。ComfyUI、MiniMax H3、Qwen3-TTS、ACE-Step、MMAudio、FlashVSR 等模型與節點不包含在本 repo，請依各自的授權使用。
