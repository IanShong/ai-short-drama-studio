## Demo

[![Watch the demo](https://img.youtube.com/vi/s_lWOCuANFk/maxresdefault.jpg)](https://www.youtube.com/watch?v=s_lWOCuANFk))

# AI Short Drama Studio

An end-to-end pipeline that turns a Google Sheets storyboard into an AI-generated short drama. It generates each shot with ComfyUI (MiniMax H3), reviews every clip automatically, rewrites prompts that fail, and finishes with TTS dubbing, music, subtitles and a CapCut-ready timeline.

> This is the open-source version of a personal workflow. The code is complete, but ComfyUI workflows, models and credentials are not included. You need to provide your own.

> The UI, code comments and project folder names are in Traditional Chinese.

---

## What it does

| Stage | What happens |
|---|---|
| Storyboard | Story, shot list and prompts live in a Google Sheet. Each run syncs from the cloud first and writes back only the cells that changed |
| Assets | Finds character sheets, scene images, mannequin blocking images and voice samples by file name, and lists anything missing |
| Generation | Builds a MiniMax H3 Director workflow for ComfyUI and renders one shot at a time. A shot can continue from the last frame of the previous one |
| Review | faster-whisper checks the dialogue, OpenCV finds unusual segments, then Codex or Antigravity judges the frames |
| Fix | Failed shots get their prompt rewritten by AI from the review notes and are rendered again. Every fix and its result is logged as "fix experience" |
| Audio | Qwen3-TTS designs character voices and generates narration and dubbing. ACE-Step generates music. MMAudio generates sound effects |
| Post | Mixing (auto-ducking, -14 LUFS), FCPXML export for CapCut, SRT subtitles for the final cut, and 2K upscaling with FlashVSR+ |
| Control | A command-line menu with 30 functions, or a web menu that works on desktop and on a phone on the same Wi-Fi |

## Architecture

```mermaid
flowchart LR
    A[Google Sheet<br/>storyboard] -->|sync| B[h3_batch.py]
    S[SKILL rule docs<br/>Google Docs] -->|sync| B
    B --> C{Asset check<br/>characters / scenes / blocking / voices}
    C --> D[Empty prompt<br/>written by Claude]
    C --> E[ComfyUI<br/>MiniMax H3 Director]
    D --> E
    E --> F[Auto review<br/>Whisper + OpenCV + Codex / Antigravity]
    F -->|pass| G[Approved clips]
    F -->|fail| H[AI rewrites prompt]
    H --> E
    G --> I[postprod.py<br/>dubbing / music / SFX / mixing]
    I --> J[CapCut FCPXML<br/>SRT / 2K upscale]
    W[h3_web.py<br/>web menu] -.controls.-> B
    W -.controls.-> I
```

Diagram for slides: [docs/architecture.svg](docs/architecture.svg) · File overview (Chinese): [docs/file-overview.md](docs/file-overview.md)

## Files

| File | Purpose |
|---|---|
| `h3_batch.py` | Main program: cloud sync, asset matching, workflow building, generation, review, prompt rewriting, voices, export |
| `h3_web.py` + `h3_web/index.html` | Web menu (Python standard library only) |
| `postprod.py` | Post-production: dubbing, music, sound effects, mixing, FCPXML |
| `h3_drive.py` | Uploads assets to the cloud project folder |
| `h3_config.py` | Reads `config.json` |
| `templates/director_api_template.json` | ComfyUI API template for the MiniMax H3 Director (model, steps and other settings) |
| `review_standard.txt`, `rewrite_standard.txt` | Review standards and rewrite rules for the AI, one rule per line, editable |
| `projects/global_limit.txt` | Shared `limit` list applied to every project |
| `h3_menu.bat`, `h3_web_menu.bat` | Double-click launchers for Windows |

## Requirements

- Windows, an NVIDIA GPU, Python 3.10 or later
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) with the MiniMax H3 Director nodes and models
- Optional: ComfyUI nodes and models for Qwen3-TTS (voices), ACE-Step (music), MMAudio (sound effects) and FlashVSR+ (2K upscaling)
- AI command-line tools for review and rewriting: Codex CLI, Claude Code, Antigravity (`agy`). Use whichever you have
- Cloud sync: a Google Cloud service account (read/write Sheets and Docs). Uploading assets uses an OAuth client

## Setup

```bat
pip install -r requirements.txt
playwright install chromium
copy config.example.json config.json
```

Open `config.json` and fill in your ComfyUI path, cloud folder ID and credential file locations. **Keep credential files outside the repo.**

## Usage

- Command-line menu: double-click `h3_menu.bat`
- Web menu: double-click `h3_web_menu.bat`, then open `http://localhost:8765`. On a phone, use the address shown at startup (it includes an access code)
- Or run commands directly, for example `python h3_batch.py --check` or `python h3_batch.py --only 鏡02`

## Project folder layout

One folder per drama, placed under `projects_root`. Folder and file names are in Chinese because the program looks for them by name:

```
projects/
└─ <project>/
   ├─ <project>_完整分鏡表.xlsx     storyboard, synced from the cloud
   ├─ <project>_風格設定.txt        one-line visual style, prepended to every prompt
   ├─ 人物設定/   characters: <name>設定搞.jpg, <name>_人聲.wav
   ├─ 場景設定/   scenes: image names contain 場景
   ├─ 參考分鏡/   mannequin blocking: <project>_鏡02.png
   ├─ 審片/       review contact sheets and results
   ├─ 待剪接/     approved clips
   └─ 後製/       dubbing, music, subtitles, exports
```

Storyboard columns: 故事 (story) | 主題 (theme) | 鏡次 (shot) | 參考圖已完成 (refs ready) | 定稿狀態 (status) | 秒數 (seconds) | 鏡位 (camera) | 劇情 (plot) | 動作說明 (action) | 對話台詞 (dialogue) | 旁白／OS (voice-over) | 需要用到的檔案 (files) | prompt | 手動測試 (manual test) | 鏡頭主角 (focus) | 承接方式 (continuity)

## Security

- No credentials are stored in the code. Paths, cloud IDs and credential locations live in `config.json`, which is in `.gitignore`
- The web menu creates `_web_token.txt` on first run as the phone access code. It is not committed either
- Review and rewriting call local AI command-line tools. Codex runs in read-only mode (`-s read-only`) and Claude Code is limited to the `Read` tool. Antigravity is called with `--dangerously-skip-permissions`; review `run_agy` before using it

## License

The code is licensed under the [Apache License 2.0](LICENSE). ComfyUI, MiniMax H3, Qwen3-TTS, ACE-Step, MMAudio, FlashVSR and other models and nodes are not included. Use them under their own licenses.
