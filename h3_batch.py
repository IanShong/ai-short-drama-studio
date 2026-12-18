# -*- coding: utf-8 -*-
"""
H3 分鏡批次生成影片（通用版）

路徑與帳號設定放在 config.json（複製 config.example.json 改名後填寫）。

第一次使用前，在 cmd 執行一次：
    pip install openpyxl playwright
    playwright install chromium

執行前先開好 ComfyUI（http://127.0.0.1:8188）。

最簡單的用法：雙擊同資料夾的「h3_menu.bat」，或在 cmd 執行 python h3_batch.py，會出現功能表。

指令（在 cmd 裡，先 cd 到這支 py 所在的資料夾）：
    python h3_batch.py --check              只檢查素材，不生成
    python h3_batch.py --all                生成所有還沒完成的鏡次
    python h3_batch.py --adopt 鏡00         把 output 裡已生成但沒記錄的影片補登並審片
    python h3_batch.py --only 鏡02_1 鏡03    只生成指定鏡次
    python h3_batch.py --redo 鏡02_1        換 seed 重新生成一版
    python h3_batch.py --approve 鏡02_1     最新版本移到「待剪接」
    python h3_batch.py --approve 鏡02_1:v2  指定版本移到「待剪接」
    python h3_batch.py --dry-run --only 鏡00 只組出工作流，不送出（測試用）
    python h3_batch.py --status             看每鏡目前狀態
    python h3_batch.py --review 鏡02_1      對已生成的最新版本重新審片
    python h3_batch.py --no-review          這次只生成、不自動審片
    python h3_batch.py --fix 鏡4-1          依最新審片結果，請 Codex 改寫該鏡提示詞（寫回分鏡表前會先備份）

自動審片：每支影片生成後，聲音由 faster-whisper 辨識、畫面交給 Codex（唯讀模式）判斷，
通過就移到「待剪接」，不通過就換 seed 重做，最多 MAX_REDO 次。
第一次使用前另外安裝：pip install faster-whisper
"""

# ==================== 設定區 ====================
# 路徑、雲端 ID、金鑰位置都在 config.json（複製 config.example.json 改名後填寫），這裡只讀出來
import h3_config as _cfg
PROJECTS_ROOT = _cfg.get_path("projects_root", "projects")        # 所有專案資料夾放在這裡面
PROJECT_DIR = str(__import__("pathlib").Path(PROJECTS_ROOT) / _cfg.get("default_project", "範例專案"))     # 預設專案（功能表可切換）

COMFY_DIR = _cfg.get_path("comfy_dir")
COMFY_URL = _cfg.get("comfy_url", "http://127.0.0.1:8188")
COMFY_START_BAT = _cfg.get_path("comfy_start_bat")
AUTO_RESTART_COMFY = True          # 爆顯存或 ComfyUI 沒回應時，自動重開 ComfyUI
RESTART_SETTLE_MINUTES = 5         # 重開後先等幾分鐘再動作（節點更新可能卡顯存）
WORKFLOW_FILE = _cfg.get_path("workflow_file") or (COMFY_DIR + r"\user\default\workflows\H3_8秒_影片參考_4070_v4_單框提示詞.json")   # v3＝六個框的舊版
DIRECTOR_MODE = True               # True：用 MiniMax H3 導演台生成（直接 720P、一次一支就審）；False：舊的 v4 工作流（480P 試片→720P）
DIRECTOR_TEMPLATE = _cfg.get_path("director_template", "templates/director_api_template.json")   # 導演台的設定（模型、步數、SelfLift…），網頁功能表可以改
DIRECTOR_BUDGET_720 = 6            # 導演台模式：同一套做法最多生成幾支（每支都是 720P）
FULL_PROMPT_TITLE = "整段提示詞"      # 工作流裡有這個標題的文字框，就把整段 prompt 寫進去（單框版）
OUTPUT_SUBFOLDER = "H3"            # 影片會出現在 ComfyUI\output\H3
APPROVED_FOLDER = "待剪接"          # 專案資料夾底下
REVIEW_FOLDER = "審片"              # 每支影片的縮圖總表放這裡，給 Claude 檢視
REST_AFTER_480_MIN = 1             # 480P 生成完，顯卡休息幾分鐘再做下一支（審片時間也算休息）
REST_AFTER_720_MIN = 1             # 720P 生成完，顯卡休息幾分鐘
LONG_RUN_LIMIT_MIN = 120           # 顯卡累計生成超過幾分鐘沒有長休息 → 強制長休息
LONG_REST_MIN = 10                 # 長休息幾分鐘（閒置達到這個長度，累計時間就歸零）
GPU_TEMP_RESUME_C = 60             # 休息完溫度要降到幾度以下才繼續（讀不到溫度就略過）；0＝不檢查
GPU_TEMP_MAX_WAIT_MIN = 30         # 等降溫最多等幾分鐘，超過就照樣繼續並提示
FAILED_720_DIR = _cfg.get_path("failed_720_dir") or (COMFY_DIR + r"\output\H3\720p")   # 720P 審片沒過的影片移到這裡
USER_STANDARD_FILE = "review_standard.txt"          # 使用者的審片標準（優先級最高）
USER_VERDICT_FILE = "審片判斷紀錄.json"     # 使用者推翻審片判斷的紀錄（最近 10 筆給審片參考）
MIN_SECONDS, MAX_SECONDS = 1, 13  # 秒數提醒門檻（2026-12-15：不設上限，超過 13 秒只提醒超出幾秒、網頁鏡次卡片亮紅框，不擋生成）
STORYBOARD_KEYWORD = "完整分鏡表"
CHARACTER_KEYWORDS = ["設定搞", "設定稿", "設定檔"]   # 角色圖檔名含其中一個即可，例如 老王設定搞.jpg
SCENE_KEYWORDS = ["風格圖", "場景"]   # Picture 1：先找分鏡表寫的檔名，找不到再找檔名含這些字的圖
# 找素材時會搜尋專案資料夾的所有子資料夾，但跳過這些資料夾（任何一層同名都跳過）
EXCLUDE_FOLDERS = ["鏡", "審片", "待剪接", "_測試工作流", "_雲端同步舊檔", "舊版", "_舊人聲", "人聲候選", "_備份", "_to_delete", "結尾對照", "建模檢查"]

# ---- 雲端分鏡表（Google 試算表） ----
CLOUD_SYNC = True                  # True：每次執行先從雲端下載分鏡表，改寫的提示詞也寫回雲端
DRIVE_FOLDER_ID = _cfg.get("drive_folder_id")   # 雲端「短劇」資料夾
KEY_FILES = [_cfg.path(k) for k in _cfg.get("service_account_key_files", [])]   # 服務帳號金鑰，依序尋找（金鑰檔請放在 repo 外面）
# 雲端試算表檔名要同時含「專案資料夾名稱」和「完整分鏡表」，例如 老王麻將桌_完整分鏡表

# ---- 自動審片 ----
AUTO_REVIEW = True                 # False：只生成不審片
REVIEWER = "codex"                 # 目前支援 "codex"
CODEX_MODEL = ""                   # 空白＝用 Codex 預設模型
# ---- 兩段式：先 480P 試片，通過才出 720P ----
PREVIEW_TRIES = 3                  # （舊設定，已改用 PREVIEW_BATCH）
PREVIEW_BATCH = 2                  # 480P 一次生成幾支候選（不同 seed），合併成一次審片、挑最好的一支去跑 720P（2026-12-01 由 3 改 2）
PREVIEW_MEGAPIXELS = 0.41          # 480P（16:9 約 854x480）
FINAL_MEGAPIXELS = 0.92            # 720P（16:9 約 1280x720）
FINAL_TRIES = 2                    # 720P 最多生成幾次：只有「隨機瑕疵」才換 seed 再跑；提示詞問題就改提示詞、跳到下一鏡（下次從 480P 開始）
BG_CHECK = True                   # 720P 審片時，用 OpenCV 找出畫面變動最異常的兩段，做成連續影格圖一起給 Codex 看（需要 pip install opencv-python）
POSE_REF_SUFFIX = "動作參考"         # 人物設定裡有「角色名動作參考.png」就自動多掛一張（例如 老王動作參考.png）
REF_SUFFIXES = [POSE_REF_SUFFIX, "表情參考"]   # 動作參考、表情參考都會自動掛（例如 老王表情參考.png）
TILE_REF_FILE = "麻將桌牌長相.png"   # 麻將牌面樣式參考圖（放在專案資料夾任何地方，例如 場景設定\）
TILE_REF_SCENE_KEY = "麻將桌"         # 場景圖（Picture 1）檔名含這個字才自動帶入；改成 "" 就每一鏡都帶
SCENE_CAPTURE = True              # 每鏡第一次審片時，人物位置都對就截一張背景最完整的畫面，存成「原場景名_01.png」並換成這鏡的場景圖（Picture 1）
CAPTURE_720 = False               # 720P 沒通過時，從可用片段截圖換成這鏡的場景圖（Picture 1）；先關掉（2026-12-11）
LONG_SHOT_WARN_SEC = 8            # 場景圖檔名含下列關鍵字的鏡頭，實際生成秒數超過這個值就提醒你考慮拆鏡（越長越容易走樣）
LONG_SHOT_KEYWORDS = ["麻將"]
UNTIL_ROUNDS = 3                   # 功能表 16：最多跑幾輪
# ---- prompt 空白時由 Claude 撰寫（Claude Code 命令列版 claude -p） ----
PROMPT_WRITER = "claude"           # prompt 欄空白時由誰寫："claude"；改成 "" 就不自動寫（該鏡會被略過）
CLAUDE_EXE = _cfg.get_path("claude_exe")   # 空白或找不到就用 PATH 上的 claude
CLAUDE_MODEL = ""                  # 空白＝Claude Code 預設模型
CLAUDE_REVIEW = False              # 480P 第 2 次試片改由 Claude 審（並由 Claude 改提示詞）；False＝480P 全部由 Codex 審
PROMPT_WRITE_TIMEOUT_SEC = 900
REVIEW_LEVEL = "一般"               # 審片等級：嚴格 / 一般 / 寬鬆
REVIEW_IGNORE = []                 # 只記錄、不影響通過與否的項目，可填："道具文字"、"聲音"、"分鏡動作"、"表情"
MAX_REDO = 3                       # 審片不通過最多重做幾次，超過就停下來給你看
REVIEW_TIMEOUT_SEC = 900
WHISPER_MODEL = "medium"           # faster-whisper 模型：tiny / base / small / medium
PROMPT_FIX_WHEN = "prompt_only"        # always＝審片不通過就改寫提示詞；prompt_only＝只有判定是提示詞問題才改
WHISPER_TERMS = "老王、三萬、白板、紅中、發財、胡了、一炮三響"   # 語音辨識的專有名詞提示（只在這鏡有台詞時加上）
FIX_BY = "agy"                     # 改寫提示詞由誰做：agy 或 codex（agy 失敗時自動改用 Codex）
REVIEW_480_BY = "codex"            # 480P 合併審片由誰審：agy 或 codex（失敗時自動改用另一個）
FINAL_REVIEWER = "codex"           # 720P 成片由誰審：agy＝Antigravity 直接看 mp4、聽原音；codex＝原本的縮圖審片（agy 失敗時自動改用 Codex）
AGY_EXE = _cfg.get_path("agy_exe")   # 空白或找不到就用 PATH 上的 agy
AGY_MODEL = "gemini-4-hydrogen-medium"
PROMPT_LANGUAGE = "英文"           # 提示詞描述的語言（2026-12-12 改英文；只有台詞 <d>[中文]…</d> 用中文，標籤、limit 行維持英文）
PROMPT_FIX = "auto"                # 問題出在提示詞時：auto＝Codex 改寫並寫回分鏡表（先備份）；suggest＝只存建議檔；off＝不改
SKILL_FILE = _cfg.get_path("skill_file", "shortstory_maker.md")  # Codex 改寫提示詞時照這份規則（每次執行會從雲端更新）
SKILL_CLOUD_KEYWORD = "shortstory"  # 雲端「短劇」資料夾裡檔名含這個字的 skill（Google 文件或 .md）
CONFLICT_DOC_NAME = "規則衝突回報"   # 雲端「短劇」資料夾裡的 Google 文件（py 只更新內容）
CONFLICT_LOCAL = _cfg.get_path("conflict_report_file", "規則衝突回報.txt")
DIALOGUE_MIN_SIMILARITY = 0.45     # 台詞相似度低於這個值才標示有問題（放寬，避免誤判）
# =========================================================================

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
from copy import deepcopy
from pathlib import Path

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

PROJECT = Path(PROJECT_DIR)
COMFY = Path(COMFY_DIR)
STATE_FILE = PROJECT / "生成紀錄.json"
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
VID_EXT = {".mkv", ".mp4", ".mov", ".webm"}
AUD_EXT = {".wav", ".mp3", ".flac", ".m4a", ".ogg"}
VOICE_SUFFIX = "_人聲"               # 人聲範例檔名：角色名_人聲，例如 湘涵_人聲.wav
AUDIO_TOTAL_MAX = 15.0             # H3 規格：音訊參考每段 2～15 秒、總長不超過 15 秒
AUDIO_MIN = 2.0

# ---- 人聲範例製作（Qwen3-TTS VoiceDesign，產生候選後由你挑選） ----
VOICE_WORKFLOW = _cfg.get_path("voice_workflow")
SFX_DIR = _cfg.get_path("sfx_dir", "音效庫")       # 共用音效庫（postprod 使用）
VOICE_DESC_FILE = "角色聲音設定.txt"        # 專案資料夾裡，一行一個角色：「角色名: 聲音描述」
VOICE_SAMPLE_TEXT = "大家好，今天天氣真不錯，我們約好晚上一起打麻將，輸的人要請大家吃宵夜喔。"
VOICE_CANDIDATES = 4               # 每個角色產生幾個候選
VOICE_MIN_SEC, VOICE_MAX_SEC = 5.0, 15.0   # 候選長度不在這範圍會自動重產（最多再試 2 次）；H3 單段人聲上限 15 秒
VOICE_CANDIDATE_FOLDER = "人聲候選"
VOICE_FINAL_FOLDER = "人物設定"     # 選定的範例存成 人物設定\角色名_人聲.wav

# 分鏡表 prompt 欄的段落標題 → 工作流文字節點標題裡的關鍵字
PROMPT_SECTIONS = {
    "subject_definitions": "Subject definitions",
    "summary": "Summary",
    "retention_analysis": "Retention",
    "detailed_description": "Detailed Description",
    "overall_soundscape": "Soundscape",
    "non_diegetic_music": "Non-diegetic music",
    "dynamic_prompts_variables": "Dynamic prompts",
}


# ---------------------------------------------------------------- 工具
HIDE_MARK = "(隱藏)"                 # 分鏡表「鏡次」欄前面加這個＝隱藏鏡：網頁變灰色、還能看能改，生成時自動略過、不匯出 CapCut
_HIDE_RE = re.compile(r"^[(（]隱藏[)）]")



def backup_path(path, name=None):
    """備份檔一律放進同一層的 _備份\\<分類>\\（codex 根目錄的設定檔→設定；分鏡表→分鏡表；生成紀錄→生成紀錄；其他→其他）"""
    path = Path(path)
    if path.parent.resolve() == Path(PROJECTS_ROOT).resolve():
        cat = "設定"
    elif STORYBOARD_KEYWORD in path.name:
        cat = "分鏡表"
    elif path.name.startswith("生成紀錄"):
        cat = "生成紀錄"
    else:
        cat = "其他"
    d = path.parent / "_備份" / cat
    d.mkdir(parents=True, exist_ok=True)
    return d / (name or f"{path.stem}_備份_{time.strftime('%Y%m%d_%H%M%S')}{path.suffix}")

def norm_shot(s):
    """'鏡 02_1' → '鏡02_1'；'(隱藏)鏡12_1' → '鏡12_1'"""
    return _HIDE_RE.sub("", re.sub(r"\s+", "", str(s or "")))


def is_hidden_cell(v):
    return bool(_HIDE_RE.match(re.sub(r"\s+", "", str(v or ""))))


class _State(dict):
    """生成紀錄：多記一份「讀進來時的樣子」，存檔時才分得出哪幾鏡是自己改的"""
    _base = None


def _state_lock(path, timeout=20):
    """跨程式的簡單檔案鎖（網頁同時跑生成與其他功能時，避免兩邊同時寫生成紀錄）"""
    lk = Path(str(path) + ".lock")
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(lk), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return lk
        except FileExistsError:
            try:
                if time.time() - lk.stat().st_mtime > 60:      # 上次沒正常解鎖
                    lk.unlink()
                    continue
            except Exception:
                pass
            if time.time() - t0 > timeout:
                return None
            time.sleep(0.1)


def _read_state_file(path):
    for _ in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except json.JSONDecodeError:
            time.sleep(0.2)                    # 另一個程式正在寫，稍等再讀
    return json.loads(path.read_text(encoding="utf-8"))


def _fix_stuck_review(st):
    """最後一版已經審片打回（redo），狀態卻還停在「待審」（例如上次執行被中斷）→ 當成「需重生成」"""
    for sid, r in st.items():
        vs = r.get("versions") or []
        if r.get("status") == "待審" and vs and (vs[-1].get("review") or {}).get("verdict") == "redo" \
                and not vs[-1].get("manual_test"):
            r["status"] = "需重生成"


def load_state():
    st = _State(_read_state_file(STATE_FILE))
    _fix_stuck_review(st)
    st._base = json.loads(json.dumps(st))
    return st


def save_state(st):
    """只寫回這個程式改過的鏡次；別的程式（例如網頁同時加鏡、改狀態）改過的其他鏡次保留檔案裡最新的內容"""
    base = getattr(st, "_base", None)
    if base is None:                                     # 不是 load_state 讀出來的 → 全部當成自己改的
        base = {}
    lk = _state_lock(STATE_FILE)
    try:
        cur = _read_state_file(STATE_FILE)
        merged = dict(cur)
        for sid, r in st.items():
            if sid not in base or base[sid] != r:       # 自己改的（或新加的）鏡次
                cur_r = cur.get(sid) or {}
                if cur_r.get("status") == "定稿" and (base.get(sid) or {}).get("status") != "定稿":
                    # 別的程式（例如網頁剛手動定稿）在跑批途中把這鏡定稿了：保留定稿狀態與版本，不讓背景生成蓋掉
                    kept = dict(cur_r)
                    known_vers = {x.get("ver") for x in (kept.get("versions") or [])}
                    extra_vers = [x for x in (r.get("versions") or []) if x.get("ver") not in known_vers]
                    if extra_vers:
                        kept["versions"] = list(kept.get("versions") or []) + extra_vers
                    merged[sid] = kept
                else:
                    merged[sid] = r
        for sid in list(merged):
            if sid in base and sid not in st:           # 自己刪掉的鏡次（清除紀錄）
                merged.pop(sid, None)
        tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
    finally:
        if lk:
            try:
                lk.unlink()
            except Exception:
                pass
    for sid, r in merged.items():                       # 呼叫端手上的資料也更新成最新的
        if st.get(sid) is not r and st.get(sid) != r:   # 內容一樣就不換物件：換掉的話，呼叫端手上的 r 會變成孤兒，之後改的狀態不會被存
            st[sid] = r
    if isinstance(st, _State):
        st._base = json.loads(json.dumps(merged))


def project_files():
    out = []
    for p in PROJECT.rglob("*"):
        rel = p.relative_to(PROJECT).parts
        if any(x in EXCLUDE_FOLDERS for x in rel[:-1]) or not p.is_file():
            continue
        if p.name.startswith("~$") or p.name.endswith(".下載中"):
            continue
        out.append(p)
    return out


# ---------------------------------------------------------------- 雲端同步
_cloud = {"sheet_id": None, "title": None, "drive": None, "sheets": None}


def cloud_services():
    if _cloud["drive"]:
        return _cloud["drive"], _cloud["sheets"]
    key = next((k for k in KEY_FILES if Path(k).exists()), None)
    if not key:
        raise RuntimeError("找不到服務帳號金鑰：" + "、".join(KEY_FILES))
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    cred = service_account.Credentials.from_service_account_file(
        key, scopes=["https://www.googleapis.com/auth/drive",
                     "https://www.googleapis.com/auth/spreadsheets"])
    _cloud["drive"] = build("drive", "v3", credentials=cred, cache_discovery=False)
    _cloud["sheets"] = build("sheets", "v4", credentials=cred, cache_discovery=False)
    return _cloud["drive"], _cloud["sheets"]


FOLDER_MIME = "application/vnd.google-apps.folder"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
DOC_MIME = "application/vnd.google-apps.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def drive_list(q, fields="files(id,name,mimeType,md5Checksum,modifiedTime,size)"):
    drive, _ = cloud_services()
    out, token = [], None
    while True:
        r = drive.files().list(q=q, fields="nextPageToken," + fields, pageSize=200, pageToken=token,
                               orderBy="modifiedTime desc").execute()
        out += r.get("files", [])
        token = r.get("nextPageToken")
        if not token:
            return out


def _sync_cloud_docs(docs):
    """雲端專案資料夾最外層的 Google 文件（故事劇本、空間圖與木偶人分鏡指引…）存成 專案資料夾\<文件名>.txt，給 Codex 等本機 AI 讀"""
    if not docs:
        return
    drive, _ = cloud_services()
    n = 0
    for f in docs:
        try:
            data = drive.files().export(fileId=f["id"], mimeType="text/plain").execute()
            text = data.decode("utf-8-sig") if isinstance(data, bytes) else str(data)
            dst = PROJECT / f"{f['name']}.txt"
            if dst.exists() and dst.read_text(encoding="utf-8") == text:
                continue
            if dst.exists():
                shutil.copy2(dst, backup_path(dst))
            dst.write_text(text, encoding="utf-8")
            n += 1
            print(f"  雲端文件 → {dst.name}", flush=True)
        except Exception as e:
            print(f"  （雲端文件「{f['name']}」下載失敗：{str(e)[:100]}）")
    print(f"雲端文件同步：新增或更新 {n} 個，共 {len(docs)} 個")


def cloud_project_folders():
    return drive_list(f"'{DRIVE_FOLDER_ID}' in parents and trashed = false and mimeType = '{FOLDER_MIME}'",
                      fields="files(id,name,modifiedTime)")


def _save_sheet(f):
    push_pending()                     # 先把上次沒傳完的修改補上傳，再從雲端下載，避免被舊的雲端內容蓋掉
    drive, _ = cloud_services()
    data = drive.files().export(fileId=f["id"], mimeType=XLSX_MIME).execute()
    dst = PROJECT / f"{f['name']}.xlsx"
    if dst.exists():
        if xlsx_values(dst.read_bytes()) == xlsx_values(data):
            print(f"雲端分鏡表與本機相同：{f['name']}")
        else:
            bak = backup_path(dst)
            shutil.copy2(dst, bak)
            dst.write_bytes(data)
            print(f"已從雲端更新分鏡表：{f['name']}（舊檔備份：{bak.name}）")
    else:
        dst.write_bytes(data)
        print(f"已從雲端下載分鏡表：{f['name']}")
    _cloud["sheet_id"], _cloud["title"] = f["id"], f["name"]
    return dst


def _md5(path):
    import hashlib
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(fid, dst):
    from googleapiclient.http import MediaIoBaseDownload
    drive, _ = cloud_services()
    tmp = dst.with_name(dst.name + ".下載中")
    with open(tmp, "wb") as fh:
        dl = MediaIoBaseDownload(fh, drive.files().get_media(fileId=fid), chunksize=16 << 20)
        done = False
        while not done:
            _, done = dl.next_chunk()
    tmp.replace(dst)


def cloud_find_sheet():
    """只找出這個專案的雲端分鏡表（不下載），回傳 {"id","name"} 或 None；找法同 cloud_download"""
    folder = next((f for f in cloud_project_folders() if f["name"] == PROJECT.name), None)
    if folder:
        fs = drive_list(f"'{folder['id']}' in parents and trashed = false and "
                        f"mimeType = '{SHEET_MIME}' and name contains '{STORYBOARD_KEYWORD}'")
        if fs:
            return fs[0]
    files = drive_list(f"'{DRIVE_FOLDER_ID}' in parents and trashed = false and "
                       f"mimeType = '{SHEET_MIME}' and name contains '{STORYBOARD_KEYWORD}'")
    mine = [f for f in files if PROJECT.name in f["name"]]
    return mine[0] if mine else None


def cloud_sync_folder(folder):
    """雲端 短劇/<專案>/ 整個資料夾（含所有子資料夾）同步到本機專案資料夾，保留資料夾結構"""
    PROJECT.mkdir(parents=True, exist_ok=True)
    sheets, files, docs = [], [], []

    def walk(fid, rel):
        for f in drive_list(f"'{fid}' in parents and trashed = false"):
            if f["mimeType"] == FOLDER_MIME:
                if f["name"] not in EXCLUDE_FOLDERS:
                    walk(f["id"], rel + (f["name"],))
            elif f["mimeType"] == SHEET_MIME:
                if not rel and STORYBOARD_KEYWORD in f["name"]:
                    sheets.append(f)
            elif f["mimeType"] == DOC_MIME:
                if not rel:
                    docs.append(f)
            elif not f["mimeType"].startswith("application/vnd.google-apps"):
                files.append((rel, f))

    walk(folder["id"], ())
    got, same = [], 0
    for rel, f in files:
        dst = PROJECT.joinpath(*rel, f["name"])
        if dst.exists() and f.get("md5Checksum") and _md5(dst) == f["md5Checksum"]:
            same += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            old = PROJECT / "_雲端同步舊檔"
            old.mkdir(exist_ok=True)
            shutil.move(str(dst), str(old / f"{dst.stem}_{time.strftime('%Y%m%d_%H%M%S')}{dst.suffix}"))
        size = int(f.get("size", 0)) // 1024 // 1024
        print(f"  下載 {'/'.join(rel + (f['name'],))}" + (f"（{size} MB）" if size else ""), flush=True)
        _download(f["id"], dst)
        got.append(f["name"])
    print(f"雲端素材同步：新增或更新 {len(got)} 個，未變動 {same} 個")
    _sync_cloud_docs(docs)
    if not sheets:
        return None                    # 資料夾裡沒有分鏡表：由 cloud_download 改到「短劇」最外層找
    return _save_sheet(sheets[0])


# ---------------------------------------------------------------- skill 同步與規則衝突
PY_RULES = f"""h3_batch.py 依賴的規則（Gemini 的分鏡表與 skill 必須配合）：
1. 雲端「短劇」資料夾裡，每個專案一份 Google 試算表，檔名「專案名_完整分鏡表」，專案名要等於本機專案資料夾名稱。
2. 第一個工作表的欄位名稱要包含：鏡次、秒數、prompt；其他欄位用「包含」比對：含「動作說明」（舊分鏡表是 劇情與動作說明；另外可以有一欄叫「劇情」放這一鏡的故事，只當背景參考）、含「對話」或「台詞」（例如 對話台詞）、含「需要用到的檔案」（圖片 <Picture N>、影片 <Video N>、聲音 <Audio N> 可合併寫在這一欄，也可分成 需要用到的圖片／分鏡模型／需要用到的聲音 三欄）。
3. 鏡次寫「鏡02_1」或「鏡 02_1」都可以（空白會被忽略）；秒數寫「5」或「5秒」都可以，至少 {MIN_SECONDS} 秒、不設上限（超過 {MAX_SECONDS} 秒只提醒），以分鏡表填的秒數為準。
4. prompt 欄用六個小寫英文標題分段，標題後加冒號：subject_definitions、summary、retention_analysis、detailed_description、overall_soundscape、non_diegetic_music；描述一律用英文，只有台詞 <d>[中文]…</d> 裡用中文（段落標題、<Subject N>／<Picture N>／<Video N>／<Audio N> 標籤、時間軸「0-1s:」格式、limit 行與色塊對應照舊）；畫面上必須出現的文字用引號標出。
5. 「需要用到的圖片」每行一筆「<Picture N> 名稱（說明）」；Picture 1 是場景圖，檔名照實際檔案填寫即可（例如 麻將桌_中盤.png，程式會在專案資料夾裡找同名檔案，不限定要含「風格圖」或「場景」）；角色圖檔名「角色名設定搞／設定檔／設定稿」；鏡位圖用 <Picture N> 並在說明寫「鏡xx.png」或「鏡位」。工作流最多 9 個圖片槽。
6. 鏡位圖與木偶人影片的實際檔名一律「專案資料夾名_鏡xx.png／.mkv」；只有分鏡表寫了 <Video 1> 才使用 .mkv（v2v），只用鏡位圖 <Picture N>（i2v）時，就算資料夾裡有 .mkv 也不使用。prompt 裡的角色用 <Subject N> 定義，並對應到檔案欄的 <Picture N>。
7. 「需要用到的聲音」每行一筆「<Audio N> 角色名_人聲.WAV」，最多 3 段，總長超過 15 秒時程式會自動裁切。
8. 想避免的畫面瑕疵優先用正面描述寫進正文（例如「牌身尺寸與桌上其他麻將一致」「其他人全程閉唇」「折耳全程貼頭」），寫出想要的樣子。只有這幾種情況可以在 limit 行加防錯詞（英文、簡短、只列不要的東西，照技能第四章）：飛劍、光波等特效或懸浮道具的鏡頭加 extra arm, three hands, duplicate limbs, kitchen knife, hand holding blade；有木偶人鏡位圖的鏡頭加 3D mannequin, extra people, extra background person, background silhouettes；容易重複或變大的小道具（蛋、粉包、蔥花等）加對應防錯詞（例如 extra eggs, giant scallion）；85mm 局部特寫加 extra people, extra faces。其他畫面瑕疵不新增 limit 項目；原有的 limit 行保持原樣，不寫中文「限制：」；防串色只寫色塊對應（例如 purple → <Subject 2>，放在 limit 行的上一行），不寫限制句。
9. 台詞格式照 H3 官方：<Subject X> (SX) says＋語氣: <d>[中文]台詞</d>.（</d>. 後面同一段不接任何字，後面的字會被唸出來；說完後的表情寫在下一個時間段）（說話者編號 SX 跟 Subject 編號相同，整部片固定；不出聲的角色不給編號），台詞句尾要有表達情緒的標點，</d> 後面再加一個英文句點「.」（程式生成時也會自動補上，舊的 <sd> 也會自動改成 <d>）。不是畫面裡的人開口說的話（內心話、畫外音、電話、廣播、旁白）寫在分鏡表「旁白／OS」欄，不寫進 prompt。
10. 角色聲音描述放在雲端「短劇」資料夾的「角色設定」試算表：A 角色名稱、F 聲音描述、G TTS 聲音提示詞（英文）、H 聲音範例試聽台詞。
11. 所有動物角色（老王和之後出現的每一隻貓）都一定要擬人化：外型保持真實的貓（真實毛色、貓臉、折耳貼頭、不穿衣服），表情和肢體擬人而且可以誇張——表情如得意的嘴角微翹、壞笑、瞇眼斜睨、翻白眼、無奈、心虛偷瞄、驚呆張嘴；肢體如用前掌托下巴、雙掌抱胸、攤開前掌、拍桌、搖頭嘆氣、用掌摀臉、比讚；有人對牠說話就轉頭看向對方並做出擬人反應。只限制兩件事：嘴巴是貓嘴，不畫人類的嘴唇和牙齒；折耳貓的耳朵一直貼頭，不寫耳朵動作。不要寫 Do not anthropomorphize 或 non-anthropomorphic。
12. 台詞時間：第一句台詞最早從第 1 秒開始，最後一句台詞要在影片結束前 1 秒說完；放不下時程式會自動把影片加長，不用壓縮台詞。
13. 每件事只寫在一個欄位，不要在不同欄位重複：台詞、誰說話、說話時間與語氣只寫在 detailed_description；overall_soundscape 只寫場景音與音效，不寫台詞、說話者、台詞時間或「把台詞說清楚」這類要求；外觀不另外用文字描述，一律嚴格照參考圖；畫面瑕疵寫在 retention_analysis 的 limit 行；角色的聲音參考只寫在 subject_definitions。沒有台詞的鏡頭，「不要有人聲」由程式自動列進 limit 行（human voices, speech, vocal sounds），其他欄位不寫。
14. 各區塊分工：subject_definitions 每個角色一行，只寫「<Subject N>（名字,參考：<Picture N>,外型嚴格遵循參考圖）」，有人聲參考的角色再加「,音色：<Audio N>」，例如「<Subject 1>（艾莉亞,參考：<Picture 2>,外型嚴格遵循參考圖,音色：<Audio 1>）」；不寫身分、外觀、持物、代表色（外觀一律嚴格照參考圖，色塊對應只放在 retention_analysis 最後），不寫動作與限制；summary 先用 1～2 句寫分鏡表的「劇情與動作說明」（誰、做什麼、情緒與結果），接著光線 1 句、景深 1 句，不寫景別、構圖、鏡位圖、人物在畫面哪一邊、秒數、參考圖用法、限制；retention_analysis 寫景別構圖與參考圖怎麼用（構圖以分鏡表「鏡位」欄為準；有 <Video 1> 的 v2v 鏡頭，木偶人影片只管人物走位與動作（影片裡攝影機固定），寫一句「人物走位依照 <Video 1>,鏡頭為<鏡位欄的景別與運鏡>.」，運鏡照鏡位欄用文字寫，不另外描述人物位置；有鏡位圖的鏡頭寫開場畫面的場景、構圖、人物在畫面的位置（鏡位圖只是開場構圖與站位參考，不寫固定構圖、固定機位、固定鏡頭、static shot，運鏡依「鏡位」欄，鏡位欄沒寫運鏡就交給模型），直接寫實際用哪一張，不寫「若有…若無…」二選一）與整段要保持不變的東西，最後放色塊對應與 limit 行，不寫動作過程；detailed_description 用時間軸逐段寫動作、表情、台詞、反應，時間軸剛好涵蓋影片秒數（不超過、不漏段）；overall_soundscape 只寫環境音與物品音效（例如牌碰撞、椅子聲），不寫角色發出的聲音（笑聲、呼吸、驚呼等交給模型判斷）；non_diegetic_music 預設 None。標籤只用 <Picture N>，不用 <Image N>。給模型留空間，不要過度描述。每件事只寫在一個段落：誰、參考圖、音色只在 subject_definitions；劇情 1～2 句、光線、景深只在 summary；站位、構圖、保留程度、色塊對應、limit 只在 retention_analysis；動作、持物、表情、台詞、時間只在 detailed_description。同一件事換了說法寫在別的段落也算重複，寫完要自己逐段檢查並刪掉，只留在規定的段落。時間軸第一段的長度依動作需要決定，不要把進場、拔槍這類動作硬塞在 0-1s 裡，每個主要動作至少給 2.5 秒。入鏡角色以檔案欄與鏡位圖為準：檔案欄沒有某角色的設定圖、鏡位圖也沒有他的色塊，他就不在這個畫面裡——即使台詞提到他、對他說話，也不要讓他入鏡、不要寫他的位置或反應（動物角色「被搭話就轉頭反應」只適用於有入鏡的時候）。不在畫面上的角色不用 <Subject N> 標籤稱呼，直接寫名字（例如「調侃老王請吃宵夜」），也不要在 subject_definitions 定義他。結尾停留：這一鏡的結尾是表情或反應（例如忍笑、故作嚴肅、驚訝、得意）時，讓表情停留 1～2 秒（秒數由分鏡表決定，不要自己改秒數）。寫法：說台詞的那段秒數剛好夠說完就好（一句短台詞約 2 秒）；台詞以「</d>.」結尾，同一段 </d>. 後面不接任何字（後面的字會被唸出來）；說完後的反應（閉唇淺笑、瞥向某人、抬下巴）寫在下一個時間段；沒有台詞的秒數要寫滿畫面裡的動作與表情，不留空檔，否則模型會自己補話；不寫否定句（「還沒有人說話」「沒有人開口」「不再說話」、nobody speaks 都不寫），改寫狀態（lips sealed、silent、holds still）；有台詞而且畫面上有兩個以上的人時：同一個時間段裡先寫聽的人（只寫他在做什麼，句尾一次 lips sealed），再寫說話者，說話者用畫面位置加一個最明顯的外觀特徵標明，接「(SN) says＋語氣: <d>[中文]台詞</d>.」，例如「1.0-3.5s: <Subject 2>, back to camera, stays still with lips sealed. The silver-haired <Subject 1> on the left (S1) says coldly: <d>[中文]站住,東西留下!</d>.」；不要用「兩人」「所有人」（both, everyone）把說話者和聽的人寫在同一句；非說話者盡量安排背對鏡頭、側臉偏開、在前景虛焦或畫面很小；非說話者盡量安排側臉、低頭或背對鏡頭；有出牌、拿牌動作的鏡次：明寫除了正在打出的那一張牌之外，所有牌牆與既有棄牌的位置、排列與形狀全程靜止不動；打出的牌用正面描述（與桌上其他麻將同尺寸、四角方正的長方體，背面朝下、牌面朝上）；落點選空的絨布，避開桌心印花與其他牌；手從牌牆上方經過、平放後收手，不寫拋出、滑出；limit 不寫形狀的相反詞（例如圓形、圓盤），limit 和正文在同一個框裡，寫了反而容易被畫出來；所有動物角色（老王和之後出現的每一隻貓）都一定要擬人化：外型保持真實的貓（真實毛色、貓臉、折耳貼頭、不穿衣服），表情和肢體擬人而且可以誇張——表情如得意的嘴角微翹、壞笑、瞇眼斜睨、翻白眼、無奈、心虛偷瞄、驚呆張嘴；肢體如用前掌托下巴、雙掌抱胸、攤開前掌、拍桌、搖頭嘆氣、用掌摀臉、比讚；有人對牠說話就轉頭看向對方並做出擬人反應。只限制兩件事：嘴巴是貓嘴，不畫人類的嘴唇和牙齒；折耳貓的耳朵一直貼頭，不寫耳朵動作。不要寫 Do not anthropomorphize 或 non-anthropomorphic。
15. 光線與景深寫在 summary：summary 依序寫劇情動作 1～2 句、光線 1 句、景深 1 句（例如「右側窗外透入傍晚 18:30 琥珀色夕陽,室內已開燈.」「焦點在 <Subject 1> 與熱菜上,後方廚房走道柔和虛化.」）。光線方向、顏色與時段要跟 <Picture 1> 和劇情時間一致，景深依景別決定；光線來自場景圖，不沿用木偶人或白膜的灰色打光。retention_analysis 不寫光線與景深。鏡頭中途光線有變化（開燈、手機螢幕亮起照亮臉）時，才另外寫進 detailed_description 對應的時間段。風格設定檔只放畫風，不寫光線與景深。
16. 標點與排版：prompt 的敘述用英文（台詞 <d> 裡用中文），標點只用英文半形 , . ? ! &（列舉用 &，例如「銀白短髮&細金邊老花眼鏡」；句子之間用 .）。全形與半形分號都不可以用；不用「-」項目符號，一行寫一件事；同一件事只寫一次，不要用分號或逗號把不同的事接在同一句後面。例外（維持原樣）：段落標題與時間軸的冒號（summary:、0-1s:）、<Subject N> 等標籤、色塊對應的 →、subject_definitions 的括號（老翰,…,參考：<Picture 2>）、<d>[中文]台詞</d> 裡台詞本身的中文標點與「…」「...」、畫面上必須出現的文字用的引號。
17. 多物件拼貼參考圖：參考圖是拼了多個物件的拼貼圖（例如 餐廳物件外觀.png）時，在 retention_analysis 用「圖中位置＋名稱＋外觀特徵」逐一點名這鏡畫面裡會出現的物件，並加一行「<Picture N> 只參考物件外觀,不把它的排版&文字說明&白色背景畫進畫面.」；物件顏色以參考圖為準，不另外指定；連續鏡的物件數量與擺放位置要一致。
18. H3 官方格式：summary 開頭的任務標籤 [reference generation]（有人聲參考時加 + audio reference）由程式自動加上，不用寫。retention_analysis 裡角色那幾行照官方格式標出保留程度，例如「<Subject 1>: fully_preserved - 外觀嚴格照 <Picture 2>.」；標記只用 fully_preserved（完整保留）、partially_preserved（部分保留）、attribute_transfer（只轉移顏色或材質等屬性）、weak_reference（只輕度參考）；人聲參考只寫在 subject_definitions 的「音色：<Audio N>」，retention_analysis 不再寫。其他行（構圖依據、桌面擺放、色塊對應、limit）維持原本寫法。
19. 時間軸不要切太細：detailed_description 每段至少 1.5～2 秒、只放一個主要動作；5 秒的鏡頭最多 3 段，8 秒最多 4 段；同一鏡轉頭（視線換對象）不超過 2 次。動作太多就合併或刪掉次要的，不要每秒塞一個新動作。
20. 格局圖：檔案欄有房子的平面格局圖（例如 老翰家格局.jpg）時，retention_analysis 要寫一句這一鏡在格局圖的哪個空間（例如「這一鏡在 <Picture 9> 格局圖上方中央的餐廳」），人物會換房間就寫從哪個房間到哪個房間；分鏡表「鏡位」欄有「位置：」就照它寫。用格局圖上的方位（上方、左上方…）描述，不用畫面左右。有 <Video 1> 的 v2v 鏡頭只寫在哪個房間（或從哪個房間到哪個房間），不寫鏡頭怎麼移動、怎麼構圖，運鏡照鏡位欄用文字寫，人物走位寫「人物走位依照 <Video 1>,鏡頭為<鏡位欄的景別與運鏡>.」那一句。
21. 接續上一鏡：「需要用到的檔案」寫一行「<首幀> 鏡12」，程式會抽鏡12 定稿影片的最後一格當這一鏡的開場參考圖（自動放進空的圖片格，prompt 自動加一句「第一格要跟它完全一致」），場景圖與角色圖照常給；鏡12 還沒定稿時這一鏡不會生成。
"""

CONFLICT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["conflicts"],
    "properties": {"conflicts": {"type": "array", "items": {"type": "string"}}},
}


def _prompt_hash(shot):
    return _hash(json.dumps(shot.get("prompt", {}), ensure_ascii=False, sort_keys=True))


def _hash(t):
    import hashlib
    return hashlib.md5(t.encode("utf-8")).hexdigest()


def sync_skill():
    """從雲端下載最新 skill 到 SKILL_FILE，回傳內容是否有變"""
    try:
        files = [f for f in drive_list(f"'{DRIVE_FOLDER_ID}' in parents and trashed = false and "
                                       f"name contains '{SKILL_CLOUD_KEYWORD}'")
                 if f["mimeType"] != FOLDER_MIME]
    except Exception as e:
        print(f"（讀不到雲端 skill：{str(e)[:100]}）")
        return False
    if not files:
        return False
    drive, _ = cloud_services()
    parts = []
    for i, f in enumerate(files):                 # 已依修改時間由新到舊排序
        if f["mimeType"] == "application/vnd.google-apps.document":
            data = drive.files().export(fileId=f["id"], mimeType="text/plain").execute()
        else:
            data = drive.files().get_media(fileId=f["id"]).execute()
        body = data.decode("utf-8-sig", errors="replace") if isinstance(data, bytes) else str(data)
        if len(files) > 1:
            tag = ("【最新規範（優先）】" if i == 0 else "【較舊的技能內容：與上面較新的規範衝突時，一律以較新的為準】")
            body = f"{tag} {f['name']}（{f.get('modifiedTime', '')[:10]}）\n{body}"
        parts.append(body.strip())
    text = "\n\n==========\n\n".join(parts)
    old = Path(SKILL_FILE).read_text(encoding="utf-8", errors="replace") if Path(SKILL_FILE).exists() else ""
    if text.strip() == old.strip():
        return False
    Path(SKILL_FILE).write_text(text, encoding="utf-8")
    print("已從雲端更新 skill：" + "、".join(f["name"] for f in files) + ("（新的優先）" if len(files) > 1 else ""))
    return True


def _conflict_state_file():
    return Path(PROJECTS_ROOT) / "_規則檢查.json"


def check_rule_conflicts(force=False):
    """skill 或 py 規則有變時，請 Codex 比對兩份規則，整份重寫衝突回報（已解決的自然消失）"""
    if not Path(SKILL_FILE).exists():
        return
    skill = Path(SKILL_FILE).read_text(encoding="utf-8", errors="replace")
    sig = _hash(skill + PY_RULES)
    sf = _conflict_state_file()
    st = json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {}
    if not force and st.get("sig") == sig:
        return
    print("skill 或程式規則有變，請 Codex 檢查規則衝突…")
    prompt = f"""你是規則審核員，不要執行任何指令、不要修改任何檔案。
請比對下面兩份規則，找出「互相矛盾、照其中一份做就會違反另一份」的地方。只列真正的衝突，不要列只是寫法不同但意思一致的地方。
每一項用繁體中文寫成一句：「衝突點：skill 寫…；程式要求…；可能造成…」。沒有衝突就回傳空陣列。

【skill（Gemini 的 shortstory-maker；如果分成「最新規範」和「較舊的技能內容」，兩者衝突時以最新規範為準，舊內容被新規範取代的部分不算衝突）】
{skill}

【程式規則（h3_batch.py）】
{PY_RULES}"""
    res, err = run_codex("rule_check", prompt, [], CONFLICT_SCHEMA)
    if res is None:
        print(f"  規則衝突檢查失敗：{err[:200]}")
        return
    st.update({"sig": sig, "checked": time.strftime("%Y-%m-%d %H:%M"), "static": res.get("conflicts", [])})
    sf.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    write_conflict_report(st)


def report_conflicts(runtime, source):
    sf = _conflict_state_file()
    st = json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {}
    items = st.setdefault("runtime", [])
    have = {x["text"] for x in items}
    for t in runtime:
        if t not in have:
            items.append({"text": t, "source": source, "time": time.strftime("%Y-%m-%d %H:%M")})
    st["runtime"] = items[-30:]          # 只留最近 30 筆，避免檔案越來越大
    sf.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    write_conflict_report(st)


def write_conflict_report(st):
    static, runtime = st.get("static", []), st.get("runtime", [])
    lines = ["規則衝突回報（由 h3_batch.py 自動更新；已解決的項目會被刪除）", ""]
    if not static and not runtime:
        lines.append("目前沒有衝突。")
    if static:
        lines.append(f"【skill 與程式規則比對】（檢查時間 {st.get('checked', '')}）")
        lines += [f"{i}. {t}" for i, t in enumerate(static, 1)]
        lines.append("")
    if runtime:
        lines.append("【改寫提示詞時 Codex 發現的衝突】")
        lines += [f"R{i}. [{x['time']} {x['source']}] {x['text']}" for i, x in enumerate(runtime, 1)]
    text = "\n".join(lines) + "\n"
    Path(CONFLICT_LOCAL).write_text(text, encoding="utf-8")
    n = len(static) + len(runtime)
    if n:
        print(f"⚠ 發現 {n} 項規則衝突，請看雲端「短劇」裡的「{CONFLICT_DOC_NAME}」（本機副本：{CONFLICT_LOCAL}）")
    try:
        from googleapiclient.http import MediaInMemoryUpload
        docs = drive_list(f"'{DRIVE_FOLDER_ID}' in parents and trashed = false and name = '{CONFLICT_DOC_NAME}'",
                          fields="files(id,name,mimeType)")
        if docs:
            drive, _ = cloud_services()
            drive.files().update(fileId=docs[0]["id"],
                                 media_body=MediaInMemoryUpload(text.encode("utf-8"), mimetype="text/plain")).execute()
        else:
            print(f"  （雲端「短劇」裡找不到「{CONFLICT_DOC_NAME}」文件，只存在本機）")
    except Exception as e:
        print(f"  （衝突回報寫回雲端失敗，只存在本機：{str(e)[:120]}）")


def cloud_sync_all():
    cloud_download()
    try:
        sync_skill()
        check_rule_conflicts()
    except Exception as e:
        print(f"（skill 同步或規則檢查失敗：{str(e)[:150]}）")


def cloud_download():
    """優先找雲端 短劇/<專案資料夾名稱>/；找不到就用舊放法（分鏡表直接放在 短劇 底下）"""
    folder = next((f for f in cloud_project_folders() if f["name"] == PROJECT.name), None)
    if folder:
        got = cloud_sync_folder(folder)   # 資料夾裡的素材照樣同步
        if got:
            return got
        print(f"雲端資料夾「{folder['name']}」裡沒有分鏡表 → 改到「短劇」最外層找")
    files = drive_list(f"'{DRIVE_FOLDER_ID}' in parents and trashed = false and "
                       f"mimeType = '{SHEET_MIME}' and name contains '{STORYBOARD_KEYWORD}'")
    mine = [f for f in files if PROJECT.name in f["name"]]
    if not mine:
        names = "、".join(f["name"] for f in files) or "（沒有）"
        raise RuntimeError(f"雲端找不到「{PROJECT.name}」資料夾，也沒有檔名含「{PROJECT.name}」的分鏡表。"
                           f"目前看到的分鏡表：{names}。")
    return _save_sheet(mine[0])


def xlsx_values(raw):
    """只比對儲存格內容（Google 每次匯出的檔案位元組都不同）"""
    import io
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
        return [[tuple(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets]
    except Exception:
        return raw


def project_label():
    """輸出檔名前綴：用 Gemini 分鏡表檔名「完整分鏡表」前面那段，例如 老王麻將桌"""
    title = _cloud["title"]
    if not title:
        try:
            title = find_storyboard().stem
        except SystemExit:
            title = PROJECT.name
    lab = title.split(STORYBOARD_KEYWORD)[0].rstrip("_- ")
    return re.sub(r'[\\/:*?"<>|]', "_", lab or PROJECT.name)


def col_letter(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


PENDING_FILE_NAME = "_待上傳雲端.json"   # py 改了分鏡表、還沒成功寫到雲端的格子（中斷也不會漏，下次啟動先補上傳）


def _pending_path():
    return PROJECT / PENDING_FILE_NAME


def _pending_load():
    try:
        return json.loads(_pending_path().read_text(encoding="utf-8"))
    except Exception:
        return []


def _pending_save(lst):
    if lst:
        _pending_path().write_text(json.dumps(lst, ensure_ascii=False, indent=1), encoding="utf-8")
    elif _pending_path().exists():
        _pending_path().unlink()


REF_DONE_HEADER = "參考圖已完成"      # 分鏡表的勾選欄：審片判定要換參考圖時，py 會把這鏡取消勾選


def _shot_col(head):
    """「鏡次」欄：優先找名稱完全相同的欄，避免抓到「鏡次已完成」這類欄"""
    ex = [i for i, h in enumerate(head) if str(h).strip() == "鏡次"]
    return ex[0] if ex else next(i for i, h in enumerate(head) if "鏡次" in str(h))


def _storyboard_set_approved(shot_id, val="定稿"):
    """把這鏡的「定稿狀態」欄改成 定稿 / 未定稿（先改本機分鏡表，再上傳雲端；沒有這欄就不動）"""
    try:
        import openpyxl
        path = find_storyboard()
        wb = openpyxl.load_workbook(path)
        ws = wb.worksheets[0]
        head = [str(c.value or "").strip() for c in ws[1]]
        col_name = next((n for n in ("定稿狀態", "是否定稿") if n in head), None)
        if not col_name:
            return
        c_app, c_shot = head.index(col_name), _shot_col(head)
        for row in ws.iter_rows(min_row=2):
            if norm_shot(row[c_shot].value) == shot_id:
                row[c_app].value = val
                wb.save(path)
                break
        cloud_queue_push(shot_id, f"header:{col_name}", val)
    except Exception:
        pass


def _storyboard_set_refdone(shot_id, val=False):
    """把這鏡的「參考圖已完成」勾選框改成 val：先改本機分鏡表，再上傳雲端；分鏡表沒有這欄就不動"""
    try:
        import openpyxl
        path = find_storyboard()
        wb = openpyxl.load_workbook(path)
        ws = wb.worksheets[0]
        head = [str(c.value or "").strip() for c in ws[1]]
        if REF_DONE_HEADER not in head:
            return
        c_ref, c_shot = head.index(REF_DONE_HEADER), _shot_col(head)
        for row in ws.iter_rows(min_row=2):
            if norm_shot(row[c_shot].value) == shot_id:
                row[c_ref].value = bool(val)
                wb.save(path)
                break
        cloud_queue_push(shot_id, "refdone", bool(val))
        print(f"  已把 {shot_id} 的「{REF_DONE_HEADER}」{'打勾' if val else '取消勾選'}")
    except Exception as e:
        print(f"  （改「{REF_DONE_HEADER}」失敗：{str(e)[:120]}）")


def cloud_set_cell(sheet_id, shot_id, col_kind, value):
    """把雲端分鏡表某一鏡的某一格（prompt、需要用到的檔案、參考圖已完成）改成 value；只動這一格"""
    _, sheets = cloud_services()
    meta = sheets.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties.title").execute()
    tab = meta["sheets"][0]["properties"]["title"]
    rows = sheets.spreadsheets().values().get(spreadsheetId=sheet_id, range=f"'{tab}'!A1:Z1000").execute().get("values", [])
    head = [str(h).strip() for h in rows[0]]
    c_shot = _shot_col(head)
    if col_kind == "refdone":
        if REF_DONE_HEADER not in head:
            return True
        c_col = head.index(REF_DONE_HEADER)
    elif col_kind.startswith("header:"):          # 網頁功能表：照欄名改任一欄
        name = col_kind[len("header:"):]
        if name not in head:
            return False
        c_col = head.index(name)
    else:
        c_col = next(i for i, h in enumerate(head) if ("prompt" in h if col_kind == "prompt" else ("需要用到的檔案" in h or "需要用到的圖片" in h)))
    for n, row in enumerate(rows[1:], start=2):
        if len(row) > c_shot and norm_shot(row[c_shot]) == shot_id:
            sheets.spreadsheets().values().update(spreadsheetId=sheet_id, range=f"'{tab}'!{col_letter(c_col)}{n}",
                                                  valueInputOption="RAW", body={"values": [[value]]}).execute()
            return True
    return False


def cloud_insert_row(sheet_id, after, name, values):
    """雲端分鏡表：在 after 那一鏡下面插一列（沿用上一列的格式、勾選框），填入 values {欄名: 值}。
    已經有 name 就當作成功；找不到 after 回傳 False"""
    _, sheets = cloud_services()
    meta = sheets.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties(sheetId,title)").execute()
    p0 = meta["sheets"][0]["properties"]
    tab, gid = p0["title"], p0["sheetId"]
    rows = sheets.spreadsheets().values().get(spreadsheetId=sheet_id, range=f"'{tab}'!A1:Z1000").execute().get("values", [])
    head = [str(h).strip() for h in rows[0]]
    c_shot = _shot_col(head)
    ids = [norm_shot(r[c_shot]) if len(r) > c_shot else "" for r in rows[1:]]
    if name in ids:
        return True
    if after not in ids:
        return False
    pos = ids.index(after) + 2                      # after 所在的列（1 起算）；新列在它下面
    sheets.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": [{"insertDimension": {
        "range": {"sheetId": gid, "dimension": "ROWS", "startIndex": pos, "endIndex": pos + 1}, "inheritFromBefore": True}}]}).execute()
    data = [{"range": f"'{tab}'!{col_letter(head.index(k))}{pos + 1}", "values": [[v]]}
            for k, v in values.items() if k in head and v not in (None, "")]
    if data:
        sheets.spreadsheets().values().batchUpdate(spreadsheetId=sheet_id, body={"valueInputOption": "RAW", "data": data}).execute()
    return True


def cloud_delete_row(sheet_id, name):
    """雲端分鏡表：刪掉 name 那一列；本來就沒有也算成功"""
    _, sheets = cloud_services()
    meta = sheets.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties(sheetId,title)").execute()
    p0 = meta["sheets"][0]["properties"]
    tab, gid = p0["title"], p0["sheetId"]
    rows = sheets.spreadsheets().values().get(spreadsheetId=sheet_id, range=f"'{tab}'!A1:Z1000").execute().get("values", [])
    head = [str(h).strip() for h in rows[0]]
    c_shot = _shot_col(head)
    ids = [norm_shot(r[c_shot]) if len(r) > c_shot else "" for r in rows[1:]]
    if name not in ids:
        return True
    pos = ids.index(name) + 1                       # 0 起算的列號（第 0 列是標題）
    sheets.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": [{"deleteDimension": {
        "range": {"sheetId": gid, "dimension": "ROWS", "startIndex": pos, "endIndex": pos + 1}}}]}).execute()
    return True


def cloud_queue_delete(name):
    """本機已刪掉這一鏡之後呼叫：這鏡還沒傳上去的修改不用傳了，記一筆刪除再立刻做"""
    if not CLOUD_SYNC or not _cloud.get("sheet_id"):
        return
    lst = [x for x in _pending_load() if x.get("shot") != name]
    lst.append({"op": "delete", "sheet_id": _cloud["sheet_id"], "shot": name, "time": time.strftime("%Y-%m-%d %H:%M")})
    _pending_save(lst)
    push_pending()


def cloud_queue_insert(after, name, values):
    """本機已插好新的一鏡之後呼叫：先記進待上傳清單（下次同步前會先補做，避免被雲端舊表蓋掉），再立刻插到雲端"""
    if not CLOUD_SYNC or not _cloud.get("sheet_id"):
        return
    lst = _pending_load()
    lst.append({"op": "insert", "sheet_id": _cloud["sheet_id"], "after": after, "shot": name, "values": values,
                "time": time.strftime("%Y-%m-%d %H:%M")})
    _pending_save(lst)
    push_pending()


def push_pending():
    """把還沒上傳的格子寫到雲端；成功的從清單移除"""
    lst = _pending_load()
    if not lst or not CLOUD_SYNC:
        return
    left = []
    for x in lst:
        if x.get("op") == "delete":
            try:
                if cloud_delete_row(x["sheet_id"], x["shot"]):
                    print(f"  已在雲端分鏡表刪掉 {x['shot']}（{x['time']} 的修改）")
                    continue
            except Exception as e:
                print(f"  雲端刪鏡失敗（先保留，下次再試）：{str(e)[:120]}")
            left.append(x)
            continue
        if x.get("op") == "insert":
            try:
                if cloud_insert_row(x["sheet_id"], x["after"], x["shot"], x["values"]):
                    print(f"  已在雲端分鏡表 {x['after']} 下面加上 {x['shot']}（{x['time']} 的修改）")
                    continue
                print(f"  雲端分鏡表找不到 {x['after']}，{x['shot']} 先保留在待上傳清單")
            except Exception as e:
                print(f"  雲端加鏡失敗（先保留，下次再試）：{str(e)[:120]}")
            left.append(x)
            continue
        try:
            if cloud_set_cell(x["sheet_id"], x["shot"], x["col"], x["value"]):
                lab = x["col"][len("header:"):] if x["col"].startswith("header:") else \
                    {'prompt': '提示詞', 'refdone': REF_DONE_HEADER}.get(x['col'], '檔案欄')
                print(f"  已上傳雲端分鏡表：{x['shot']} 的{lab}（{x['time']} 的修改）")
                continue
            print(f"  雲端分鏡表找不到 {x['shot']}，先保留在待上傳清單")
        except Exception as e:
            print(f"  上傳雲端失敗（先保留，下次再試）：{str(e)[:120]}")
        left.append(x)
    _pending_save(left)


def cloud_queue_push(shot_id, col_kind, value):
    """本機分鏡表改好之後呼叫：先記進待上傳清單，再立刻上傳"""
    if not CLOUD_SYNC or not _cloud.get("sheet_id"):
        return
    lst = [x for x in _pending_load() if not (x["shot"] == shot_id and x.get("col") == col_kind)]
    lst.append({"sheet_id": _cloud["sheet_id"], "shot": shot_id, "col": col_kind, "value": value,
                "time": time.strftime("%Y-%m-%d %H:%M")})
    _pending_save(lst)
    push_pending()


def cloud_write_prompt(shot_id, text):
    if not _cloud["sheet_id"]:
        return False
    _, sheets = cloud_services()
    meta = sheets.spreadsheets().get(spreadsheetId=_cloud["sheet_id"], fields="sheets.properties.title").execute()
    tab = meta["sheets"][0]["properties"]["title"]
    rows = sheets.spreadsheets().values().get(spreadsheetId=_cloud["sheet_id"],
                                              range=f"'{tab}'!A1:Z1000").execute().get("values", [])
    head = [str(h).strip() for h in rows[0]]
    c_shot = _shot_col(head)
    c_prompt = next(i for i, h in enumerate(head) if "prompt" in h)
    for n, row in enumerate(rows[1:], start=2):
        if len(row) > c_shot and norm_shot(row[c_shot]) == shot_id:
            sheets.spreadsheets().values().update(
                spreadsheetId=_cloud["sheet_id"], range=f"'{tab}'!{col_letter(c_prompt)}{n}",
                valueInputOption="RAW", body={"values": [[text]]}).execute()
            print(f"  已寫回雲端分鏡表：{_cloud['title']} 第 {n} 列")
            return True
    print(f"  雲端分鏡表找不到 {shot_id}")
    return False


# ---------------------------------------------------------------- 分鏡表
def find_storyboard():
    c = [p for p in PROJECT.glob("*.xlsx")
         if STORYBOARD_KEYWORD in p.name and not p.name.startswith("~$") and "_備份_" not in p.name]
    if _cloud["title"]:
        c = [p for p in c if p.stem == _cloud["title"]] or c
    if not c:
        sys.exit(f"找不到分鏡表：{PROJECT} 裡沒有檔名含「{STORYBOARD_KEYWORD}」的 xlsx")
    return max(c, key=lambda p: p.stat().st_mtime)


_DLG = re.compile(r"<s?d>")          # 台詞標籤：官方是 <d>…</d>（H3 tokenizer 的特殊符號）；舊分鏡表的 <sd> 也認得


def norm_dialogue(t):
    """<sd>…</sd> 改成官方的 <d>…</d>；「<Subject N>：<d>」補上說話者編號 (SN)"""
    if not isinstance(t, str) or not t:
        return t
    t = t.replace("<sd>", "<d>").replace("</sd>", "</d>")
    return re.sub(r"<Subject\s*(\d+)>\s*(?!\(S)([：:])\s*(?=<d>)", r"<Subject \1> (S\1)\2", t)


def parse_prompt(text):
    out = {k: "" for k in PROMPT_SECTIONS}
    cur = None
    buf = {}
    for line in str(text or "").splitlines():
        m = re.match(r"^\s*([a-z_]+)\s*[:：]\s*(.*)$", line)
        if m and m.group(1) in PROMPT_SECTIONS:
            cur = m.group(1)
            buf[cur] = [m.group(2)] if m.group(2).strip() else []
            continue
        if cur:
            buf[cur].append(line)
    for k, lines in buf.items():
        v = "\n".join(lines).strip()
        out[k] = "" if v in ("無", "none", "None") else v
    return out


_LAST_SHOTS = {}
CONT_WAIT_PREV = True     # 承接方式「切機位末態」：上一鏡（分鏡表順序）定稿後才生成，避免後面一連串接錯


def wait_prev(shot, st=None):
    """切機位末態的鏡頭要等上一鏡定稿；回傳要等的原因（不用等回傳空字串）"""
    if not CONT_WAIT_PREV or "切機位末態" not in (shot.get("continuity") or ""):
        return ""
    ids = [k for k, v in _LAST_SHOTS.items() if not v.get("hidden")]
    if shot["id"] not in ids or ids.index(shot["id"]) == 0:
        return ""
    prev = ids[ids.index(shot["id"]) - 1]
    if ((st if st is not None else load_state()).get(prev) or {}).get("status") == "定稿":
        return ""
    return f"等待{prev}定稿（切機位末態要接上一鏡的結尾）"


def story_line(shot):
    """分鏡表有「劇情」欄時，給 AI 的背景說明（要演的動作以動作說明為準）"""
    st = (shot or {}).get("story") or ""
    if st.strip() == ((shot or {}).get("action") or "").strip():
        return ""                              # 劇情跟動作說明還一樣（還沒改寫）就不重複給
    return f"\n這一鏡的劇情（背景參考；要演出的動作以動作說明為準）：{st}" if st else ""


def read_shots():
    import openpyxl
    path = find_storyboard()
    ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    head = [str(h or "").strip() for h in rows[0]]

    def col(*names):
        for n in names:
            for i, h in enumerate(head):
                if n in h:
                    return i
        return None

    c_shot, c_sec = _shot_col(head), col("秒數")
    c_pics, c_model = col("需要用到的圖片"), col("分鏡模型")
    c_prompt = col("prompt")
    c_dialog = col("對話", "台詞")
    # 新格式：「劇情」（這一鏡的故事，背景參考）＋「動作說明」（寫 prompt 的主要依據）；舊格式只有「劇情與動作說明」
    c_action = col("動作說明", "劇情與動作", "劇情")
    c_story = next((i for i, h in enumerate(head) if h.strip() == "劇情" and i != c_action), None)
    c_theme = col("主題")
    c_cam = next((i for i, h in enumerate(head) if h.strip() == "鏡位"), None)   # 分鏡表的「鏡位」欄（景別、角度、人物位置）
    c_audio = col("聲音")
    c_files = col("需要用到的檔案", "檔案")     # 新版分鏡表：圖片、影片、聲音合併在同一欄
    c_lead = col("鏡頭主角", "主角")
    c_cont = col("承接方式", "承接")
    c_os = next((i for i, h in enumerate(head) if "旁白" in h or re.search(r"\bOS\b", h)), None)   # 「旁白／OS」欄：不是畫面裡的人開口說的話
    if None in (c_shot, c_sec, c_prompt):
        sys.exit(f"分鏡表欄位不足，需要「鏡次」「秒數」「prompt」：{head}")
    shots = []
    for r in rows[1:]:
        sid = norm_shot(r[c_shot])
        if not sid:
            continue
        m = re.search(r"\d+(\.\d+)?", str(r[c_sec] or ""))
        secs = float(m.group()) if m else None
        ftxt = str(r[c_files] or "") if c_files is not None else ""
        mf = re.search(r"<首幀>\s*(鏡[^\s<（(]+)", ftxt)
        cont_raw = str(r[c_cont] or "").strip() if c_cont is not None else ""
        if not cont_raw:
            cont_raw = "首幀接續" if mf else "獨立鏡"
        shots.append({
            "id": sid,
            "seconds": int(round(secs)) if secs else None,
            "pics_text": str(r[c_pics] or "") if c_pics is not None else "",
            "model_text": str(r[c_model] or "") if c_model is not None else "",
            "prompt": {k: norm_dialogue(v) for k, v in parse_prompt(r[c_prompt]).items()},
            "dialogue_raw": norm_dialogue(str(r[c_dialog] or "")) if c_dialog is not None else "",
            "os_raw": str(r[c_os] or "").strip() if c_os is not None and str(r[c_os] or "").strip() not in ("無", "None") else "",
            "action": str(r[c_action] or "") if c_action is not None else "",
            "story": str(r[c_story] or "").strip() if c_story is not None else "",
            "audio_text": str(r[c_audio] or "") if c_audio is not None else "",
            "files_text": ftxt,
            "theme": str(r[c_theme] or "") if c_theme is not None else "",
            "camera": str(r[c_cam] or "") if c_cam is not None else "",
            "lead": str(r[c_lead] or "").strip() if c_lead is not None else "",
            "continuity": cont_raw,
            "first_frame": mf.group(1) if mf else "",
            "hidden": is_hidden_cell(r[c_shot]),
        })
    for s in shots:
        if s.get("files_text"):
            s["pics_text"] = (s["pics_text"] + "\n" + s["files_text"]).strip()
            s["audio_text"] = (s["audio_text"] + "\n" + s["files_text"]).strip()
    _LAST_SHOTS.clear()
    _LAST_SHOTS.update({x["id"]: x for x in shots})
    return path, shots


# ---------------------------------------------------------------- 素材
_dup_warned = set()


def shot_file_names(sid):
    """鏡位圖／木偶人影片的檔名只接受：資料夾名_鏡編號（例如 老王麻將桌_鏡02_1）"""
    return [f"{PROJECT.name}_{sid}"]


def find_shot_file(sid, exts):
    for name in shot_file_names(sid):
        f = find_file(lambda p, nm=name: p.stem == nm, exts)
        if f:
            return f
    return None


def find_file(pred, exts):
    hits = sorted([p for p in project_files() if p.suffix.lower() in exts and pred(p)],
                  key=lambda p: p.stat().st_mtime, reverse=True)
    if len(hits) > 1:
        key = tuple(str(h) for h in hits)
        if key not in _dup_warned:
            _dup_warned.add(key)
            print("⚠ 找到多個符合的素材，使用最新的 " + str(hits[0].relative_to(PROJECT)) + "；其他："
                  + "、".join(str(h.relative_to(PROJECT)) for h in hits[1:]))
    return hits[0] if hits else None


def _free_slot(pics, shot):
    """自動帶入的參考圖要放哪一格：先放最後一張之後；9 格到底了，就用中間沒被 prompt 提到的空號（由大到小）"""
    s = max(pics) + 1 if pics else 1
    if s <= 9:
        return s
    txt = "\n".join(str(v) for v in (shot.get("prompt") or {}).values())
    txt = re.sub(r"(?m)^.*(同一個角色的.*圖,外觀與所有特徵照|只是麻將牌面樣式參考|的最後一格畫面,這一鏡的第一格).*$", "", txt)   # 程式自己帶入的那幾句不算
    used = {int(x) for x in re.findall(r"<Picture\s*(\d+)>", txt)}
    return next((k for k in range(8, 0, -1) if k not in pics and k not in used), None)


FIRST_FRAME_FOLDER = "參考分鏡/首幀"      # 檔案欄寫「<首幀> 鏡12」：抽鏡12 定稿影片的最後一格放這裡，當這一鏡的開場參考圖


def first_frame_image(src, sid):
    """回傳 src 定稿影片最後一格的 png（Path）；還不能用時回傳原因（字串）"""
    try:
        st = load_state()
    except Exception:
        st = {}
    r = st.get(src) or {}
    if r.get("status") != "定稿":
        return f"等待{src}定稿"
    v = next((x for x in r.get("versions", []) if x.get("ver") == r.get("approved")), None)
    video = Path(v["file"]) if v and v.get("file") else None
    if not video or not video.exists():
        return f"找不到{src}的定稿影片"
    out = PROJECT / FIRST_FRAME_FOLDER / f"{sid}_首幀_{src}_{v['ver']}.png"
    if not out.exists() or out.stat().st_mtime < video.stat().st_mtime:
        ff = find_ffmpeg()
        if not ff:
            return "找不到 ffmpeg，無法抽首幀"
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ff, "-y", "-loglevel", "error", "-sseof", "-0.1", "-i", str(video), "-frames:v", "1", "-update", "1", str(out)],
                       check=False)
        if not out.exists():
            return f"從{src}抽最後一格失敗"
    return out


_CHAR_MISSING_WARNED = set()


def resolve_assets(shot):
    """回傳 {'pictures': {N: Path}, 'videos': {N: Path}, 'missing': [...]}"""
    sid = shot["id"]
    pics, vids, missing = {}, {}, []
    text = shot["pics_text"] + "\n" + shot["model_text"]
    seen = {}
    for m in re.finditer(r"<Picture\s*(\d+)>\s*([^\n]*)", text):
        seen.setdefault(int(m.group(1)), m.group(2).strip())
    for n, desc in sorted(seen.items()):
        if n == 1:
            token = re.split(r"[（(\s]", desc, maxsplit=1)[0]
            want = Path(token).stem if Path(token).suffix.lower() in IMG_EXT else token
            f = find_file(lambda p, w=want: p.stem == w, IMG_EXT) if want else None
            named = Path(token).suffix.lower() in IMG_EXT    # 分鏡表寫了完整檔名，就一定要找到同名檔
            if not f and not named:
                f = find_file(lambda p: any(k in p.stem for k in SCENE_KEYWORDS), IMG_EXT)
            label = f"場景圖 {token if named else want}"
        elif "鏡" in desc and ("png" in desc.lower() or "鏡位" in desc):
            token = re.split(r"[（(\s]", desc, maxsplit=1)[0]
            if Path(token).suffix.lower() in IMG_EXT:
                # 分鏡表寫了完整檔名（例如鏡00_5 借用 老王麻將桌_鏡02.png）就用那個檔，找不到就報缺，不改抓自己鏡號的圖
                f = find_file(lambda p, t=Path(token).name: p.name == t, IMG_EXT)
                label = f"鏡位圖 {token}"
            else:
                f = find_shot_file(sid, IMG_EXT)
                label = f"鏡位圖 {PROJECT.name}_{sid}.png"
        else:
            token = re.split(r"[（(\s]", desc, maxsplit=1)[0]
            f = PROJECT / token
            if not (f.suffix.lower() in IMG_EXT and f.is_file()) and Path(token).suffix.lower() in IMG_EXT:
                # 分鏡表寫了完整檔名（例如 老王_炸毛_背面_直尾_v1.png）：專案資料夾任何子資料夾裡同名的檔都算
                f = find_file(lambda p, t=Path(token).name: p.name == t, IMG_EXT) or f
            if not (f.suffix.lower() in IMG_EXT and f.is_file()):
                # 分鏡表寫「老王」「老王設定檔.jpg」「老王設定搞」都能對到 老王設定搞.jpg
                name = Path(token).stem if Path(token).suffix.lower() in IMG_EXT else token
                for kw in CHARACTER_KEYWORDS:
                    name = name.replace(kw, "")
                f = find_file(lambda p, nm=name: p.stem.startswith(nm)
                              and any(kw in p.stem for kw in CHARACTER_KEYWORDS), IMG_EXT) if name else None
            label = f"角色 {token}"
        if f:
            pics[n] = f
        else:
            missing.append(f"Picture {n}（{label}）")
    # 參考影片：專案資料夾裡有「鏡XX.mkv」就用
    # 只有分鏡表寫了 <Video 1> 才用木偶人影片（固定機位 i2v 只用鏡位圖，就算資料夾裡有 .mkv 也不用）
    if re.search(r"<Video\s*1>", text):
        v = None
        mv = re.search(r"<Video\s*1>\s*([^\s<]+\.(?:mkv|mp4|mov|webm))", text, re.I)
        if mv:                                   # 分鏡表寫了影片檔名（例如鏡00_4 共用 老王麻將桌_鏡00.mkv）就用那個檔
            want = Path(mv.group(1)).stem
            v = find_file(lambda p, w=want: p.stem == w, VID_EXT)
        v = v or find_shot_file(sid, VID_EXT)
        if v:
            vids[1] = v
        else:
            missing.append(f"Video 1（{PROJECT.name}_{sid}.mkv）")
    # 人聲參考：分鏡表「需要用到的聲音」欄，<Audio N> 角色名_人聲.wav
    auds = {}
    for m in re.finditer(r"<Audio\s*(\d+)>\s*([^\n]*)", shot.get("audio_text", "")):
        n, desc = int(m.group(1)), m.group(2).strip()
        token = re.split(r"[（(\s]", desc, maxsplit=1)[0]
        stem = Path(token).stem if Path(token).suffix.lower() in AUD_EXT else token
        if not stem.endswith(VOICE_SUFFIX):
            stem += VOICE_SUFFIX
        f = find_file(lambda p, st=stem: p.stem == st, AUD_EXT)
        if f:
            auds[n] = f
        else:
            missing.append(f"Audio {n}（{stem}.wav）")
    # 接續上一鏡（軟接）：「<首幀> 鏡12」＝ 直接用 鏡12 定稿影片的最後一格替換 <Picture 1> 當場景兼首幀參考
    orig_scene_stem = pics[1].stem if 1 in pics else ""
    first = None
    mf = re.search(r"<首幀>\s*(鏡[^\s<（(]+)", text)
    if mf:
        src = norm_shot(mf.group(1))
        img = first_frame_image(src, sid)
        if isinstance(img, Path):
            pics[1] = img
            missing[:] = [m for m in missing if not m.startswith("Picture 1（")]
            first = (1, src)
        else:
            missing.append(f"首幀（{img}）")
    # 1. 自動補抓漏放的角色圖：subject_definitions 有定義該角色但檔案欄沒放時，自動從專案找設定檔補上
    subj_def = (shot.get("prompt") or {}).get("subject_definitions") or ""
    for line in subj_def.splitlines():
        ms = re.search(r"<Subject\s*\d+>[（(\s]*([^（(),，\s<>]+)", line)
        if not ms:
            continue
        cname = ms.group(1).strip()
        if not cname:
            continue
        if "<Audio" in line and "<Picture" not in line and "參考" not in line:
            continue                    # 只有音色、沒有參考圖＝畫外音角色（人不在畫面裡），不補角色圖
        if any(q.stem.startswith(cname) and any(k in q.stem for k in CHARACTER_KEYWORDS) for q in pics.values()):
            continue
        cf = find_file(lambda q, nm=cname: q.stem.startswith(nm) and any(k in q.stem for k in CHARACTER_KEYWORDS), IMG_EXT)
        if not cf:
            continue
        mp = re.search(r"<Picture\s*(\d+)>", line)
        want_slot = int(mp.group(1)) if mp else None
        slot = want_slot if (want_slot and want_slot not in pics and 1 <= want_slot <= 9) else _free_slot(pics, shot)
        if slot:
            pics[slot] = cf
            missing[:] = [m for m in missing if not m.startswith(f"Picture {slot}（")]
            print(f"  ⚡ {sid} 自動補掛漏放的角色圖：<Picture {slot}> {cf.name}")

    # 2. 純提醒：Prompt 或劇情提到其他已知角色名，但 subject_definitions 與檔案欄都沒有時，印一次提醒（不硬塞圖）
    _ROOM_WORDS = ("客廳", "餐廳", "廚房", "臥室", "房間", "廁所", "浴室", "玄關", "陽台", "走廊", "格局", "場景", "風格")
    known_chars = set()
    for p in PROJECT.rglob("*"):
        if p.is_file() and p.suffix.lower() in IMG_EXT:
            for k in CHARACTER_KEYWORDS:
                if p.stem.endswith(k) and len(p.stem) > len(k):
                    nm = p.stem[:-len(k)]
                    if not any(rw in nm for rw in _ROOM_WORDS):
                        known_chars.add(nm)
    body_txt = "\n".join(filter(None, [
        (shot.get("prompt") or {}).get("summary"),
        (shot.get("prompt") or {}).get("detailed_description"),
        shot.get("action"),
    ]))
    for cname in sorted(known_chars):
        if cname in body_txt and cname not in subj_def and not any(
            q.stem.startswith(cname) and any(k in q.stem for k in CHARACTER_KEYWORDS) for q in pics.values()
        ):
            wkey = (str(PROJECT), sid, cname)
            if wkey not in _CHAR_MISSING_WARNED:
                _CHAR_MISSING_WARNED.add(wkey)
                print(f"  ⚠ {sid} 提示：劇情／Prompt 提到「{cname}」，但檔案欄未放圖（若確定這鏡不入鏡可忽略）")

    extra = {}
    # 角色的「動作參考圖」：用到某角色設定圖時，自動多掛一張「角色名動作參考」當參考（最多 9 個圖片槽）
    for n, p in sorted(list(pics.items())):
        name = next((p.stem[: -len(k)] for k in CHARACTER_KEYWORDS if p.stem.endswith(k)), None)
        if not name:
            continue
        # 檔案欄已經自己列了這個角色的參考圖（例如 老王_炸毛_背面.png、老王動作參考.png），就不再自動帶入其他參考圖
        # 只認「角色名_…」或「角色名動作參考／表情參考…」，避免 老王麻將桌_鏡05.png 這種專案名開頭的鏡位圖被誤認
        if any(q != p and not any(k in q.stem for k in CHARACTER_KEYWORDS)
               and (q.stem.startswith(name + "_") or any(q.stem.startswith(name + sf) for sf in REF_SUFFIXES))
               for q in pics.values()):
            continue
        for suf in REF_SUFFIXES:
            # 檔名「角色名…動作參考…」都算，例如 老王動作參考.png、老王_六格表情參考_v1.png；有多張取最新的
            f = find_file(lambda q, nm=name, sf=suf: q.stem.startswith(nm) and sf in q.stem
                          and not any(k in q.stem for k in CHARACTER_KEYWORDS), IMG_EXT)
            if f and f not in pics.values():
                slot = _free_slot(pics, shot)     # 放在目前最後一張之後；滿了就用中間沒被 prompt 提到的空號
                if slot:
                    pics[slot] = f
                    extra[slot] = (n, name, suf)
    # 麻將牌面樣式參考：場景是麻將桌的鏡次，自動多掛一張牌面參考圖（放在最後一張之後）
    tile = None
    if TILE_REF_FILE and pics and (not TILE_REF_SCENE_KEY or TILE_REF_SCENE_KEY in orig_scene_stem):
        f = find_file(lambda q: q.name == TILE_REF_FILE, IMG_EXT)
        if f and f not in pics.values():
            slot = _free_slot(pics, shot)
            if slot:
                pics[slot] = f
                tile = slot
            else:
                print(f"⚠ {sid} 圖片槽已滿 9 張，這一鏡不帶牌面參考圖 {TILE_REF_FILE}")
    return {"pictures": pics, "videos": vids, "audios": auds, "missing": missing, "pose_refs": extra, "tile_ref": tile,
            "first_frame": first}


_dur_cache = {}


def media_seconds(path):
    key = (str(path), path.stat().st_mtime)
    if key not in _dur_cache:
        d = None
        try:
            import wave
            with wave.open(str(path)) as w:
                d = w.getnframes() / w.getframerate()
        except Exception:
            ff = find_ffmpeg()
            d = shot_seconds_of(path, ff) if ff else None
        _dur_cache[key] = d
    return _dur_cache[key]


def audio_plan(assets):
    """每段人聲要用幾秒：總長超過 15 秒時，平均分配給較長的段落（只裁送進 ComfyUI 的長度，原檔不動）
    回傳 {N: (原長, 使用長度或 None)}，使用長度 None 代表不用裁"""
    durs = {n: media_seconds(p) or 0 for n, p in assets.get("audios", {}).items()}
    use = {n: min(d, AUDIO_TOTAL_MAX) for n, d in durs.items()}
    if sum(use.values()) > AUDIO_TOTAL_MAX:
        remain, left = AUDIO_TOTAL_MAX, sorted(use, key=lambda n: use[n])
        while left:
            share = remain / len(left)
            n = left[0]
            if use[n] <= share:
                remain -= use[n]
                left.pop(0)
            else:
                for k in left:
                    use[k] = round(share - 0.05, 2)
                break
    return {n: (durs[n], use[n] if use[n] < durs[n] - 0.01 else None) for n in durs}


def stage_to_input(path):
    """複製到 ComfyUI\\input\\<專案名>\\，回傳節點要填的檔名"""
    dst_dir = COMFY / "input" / PROJECT.name
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / path.name
    if not dst.exists() or dst.stat().st_mtime < path.stat().st_mtime or dst.stat().st_size != path.stat().st_size:
        shutil.copy2(path, dst)
    return f"{PROJECT.name}/{path.name}"


# ---------------------------------------------------------------- 工作流（UI 格式）
def node_pos(n):
    p = n.get("pos")
    return (p[0], p[1]) if isinstance(p, list) else (p["0"], p["1"])


def group_nodes(wf):
    """{群組標題: [節點]}"""
    res = {}
    for g in wf.get("groups", []):
        gx, gy, gw, gh = g["bounding"]
        res[g["title"]] = [n for n in wf["nodes"]
                           if gx <= node_pos(n)[0] <= gx + gw and gy <= node_pos(n)[1] <= gy + gh]
    return res


def ref_groups(wf, kind):
    """kind='Image' 或 'Video' → {編號: 群組標題}"""
    out = {}
    for t in group_nodes(wf):
        m = re.match(rf"REF2VA {kind} Reference (\d+)", t)
        if m:
            out[int(m.group(1))] = t
    return out


def find_title(wf, key):
    hits = [n for n in wf["nodes"] if key.lower() in str(n.get("title") or "").lower()]
    return hits[0] if hits else None


# 全片限制：生成時自動補進每一鏡 retention_analysis 的「limit:」行（寫法同負面提示詞，只列不要的東西；不改動分鏡表）
# 全域 limit：所有專案、所有鏡次生成時都自動加上（寫法同負面提示詞，只列不要的東西）。
# 清單存在 PROJECTS_ROOT\global_limit.txt，一行一項，你可以直接編輯；審片發現問題時 Codex 提出的項目會自動加進去。
GLOBAL_LIMIT_FILE = "global_limit.txt"
AUTO_ADD_LIMITS = False            # 審片建議的 limit 不再自動加入全域清單（全域只放你自己維護的跨鏡次畫面瑕疵）；單鏡問題由改提示詞時寫進該鏡的 limit: 行
GLOBAL_LIMITS_DEFAULT = [
    "subtitles", "blocky proxy figures", "low-poly placeholder bodies",
    "proxy colors on clothing, fur or objects",
    "mouth corners stretched past the cheeks", "excessive or malformed teeth",
    "smiling mouth with blank or unsmiling eyes", "frozen mask-like grin",
    "distorted or asymmetric mouth", "uncanny forced smile that does not fit the scene's emotion",
]


LIMIT_AB_TEST = False              # 對照測試：480P 每批隨機挑 1 支加上舊的全域 limit，其他不加；比較有無 limit 的問題比例
LIMIT_AB_FILE = "global_limit_ab_backup.txt"   # 對照組用的 limit 清單（放在 PROJECTS_ROOT）
_LIMIT_AB = {"on": False}


def limit_ab_items():
    f = Path(PROJECTS_ROOT) / LIMIT_AB_FILE
    if not f.exists():
        return []
    return [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def global_limits():
    if _LIMIT_AB["on"]:
        return limit_ab_items()
    f = Path(PROJECTS_ROOT) / GLOBAL_LIMIT_FILE
    if not f.exists():
        f.write_text("# 全域 limit：一行一項，英文，只寫不想出現的東西。所有專案生成時都會加上。\n"
                     + "\n".join(GLOBAL_LIMITS_DEFAULT) + "\n", encoding="utf-8")
    return [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def add_global_limits(items):
    have = {x.lower() for x in global_limits()}
    new = []
    for x in items:
        x = x.strip().strip(".,;").strip()
        if re.search(r"smil|grin|laugh|teeth|jaw|mouth", x, re.I):
            continue          # 笑容相關的不再自動加：H3 沒有負面提示詞，寫出「笑」反而可能引導模型去畫笑
        if re.search(r"requirement|instruction|prompt|conflict|timing|deadline|second|frame \d|exit|leav|missing (line|dialogue)|audio|voice|lip.?sync", x, re.I):
            continue          # 不是畫面瑕疵（提示詞矛盾、時間、聲音、走位要求）→ 寫進 limit 沒有用
        if 3 <= len(x) <= 120 and x.lower() not in have:
            new.append(x)
            have.add(x.lower())
    if new:
        f = Path(PROJECTS_ROOT) / GLOBAL_LIMIT_FILE
        lead = "" if (not f.exists() or f.read_bytes().endswith(b"\n")) else "\n"   # 檔尾沒換行時先補，避免兩項黏在一起
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(lead + "\n".join(new) + "\n")
    return new

STYLE_FILE = "風格設定.txt"          # 放在專案資料夾：整個專案統一的畫面風格（英文），生成時加到每一鏡


_STYLE_WARNED = set()
STYLE_TEMPLATE_DIR = "新專案複製用"   # 新專案範本資料夾（它的風格設定只有說明，不算任何一部片的畫風）


def _style_warn(msg):
    key = (str(PROJECT), msg)
    if key not in _STYLE_WARNED:
        _STYLE_WARNED.add(key)
        print(f"⚠ {PROJECT.name}：{msg}")


def _style_path(d):
    """畫風檔：優先用 <專案名>_風格設定.txt（雲端 Google 文件「<專案名>_風格設定」同步下來的），沒有才用 風格設定.txt"""
    named = d / f"{d.name}_{STYLE_FILE}"
    return named if named.exists() else d / STYLE_FILE


def project_style():
    f = _style_path(PROJECT)
    if not f.exists():
        _style_warn(f"找不到 {PROJECT.name}_{STYLE_FILE} 或 {STYLE_FILE}，這部片沒有統一畫風"
                    f"（請在雲端專案資料夾建 Google 文件「{PROJECT.name}_風格設定」，或從「{STYLE_TEMPLATE_DIR}」複製一份來改）")
        return ""
    lines = [l.strip() for l in f.read_text(encoding="utf-8-sig").splitlines() if l.strip() and not l.strip().startswith("#")]
    text = " ".join(lines)
    if not text:
        _style_warn(f"{f.name} 沒有內容（開頭是 # 的行會被當成說明略過），這部片的畫風沒有送出")
        return ""
    try:                                     # 複製別的專案忘了改：畫風跟另一部片一模一樣就提醒
        for d in Path(PROJECTS_ROOT).iterdir():
            o = _style_path(d) if d.is_dir() else d / STYLE_FILE
            if d.is_dir() and d.resolve() != PROJECT.resolve() and d.name != STYLE_TEMPLATE_DIR and o.exists():
                ol = [l.strip() for l in o.read_text(encoding="utf-8-sig").splitlines() if l.strip() and not l.strip().startswith("#")]
                if " ".join(ol) == text:
                    _style_warn(f"{f.name} 跟「{d.name}」一模一樣，可能是複製專案時忘了改成這部片的畫風")
                    break
    except Exception:
        pass
    return text


CHAR_SUPPLEMENT_FILE = "角色補充.txt"   # 放在專案資料夾，一行一個角色：「角色名: 補充描述」


def load_char_supplements():
    f = PROJECT / CHAR_SUPPLEMENT_FILE
    out = {}
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^(.+?)\s*[:：]\s*(.+)$", line)
            if m:
                out[m.group(1).strip()] = m.group(2).strip()
    return out


def char_supplement_lines(assets):
    """這一鏡有用到哪個角色的設定圖，就加上那個角色的補充描述"""
    sup = load_char_supplements()
    lines = []
    for n, p in sorted(assets["pictures"].items()):
        name = p.stem
        for kw in CHARACTER_KEYWORDS:
            name = name.split(kw)[0]
        if name in sup and name != p.stem:
            lines.append(f"Character lock for {name} (<Picture {n}>): {sup[name]}")
    return lines


OBJ_SUPPLEMENT_FILE = "物件補充.txt"   # 放在專案資料夾：檔案欄有某張參考圖（例如 餐廳物件外觀）的鏡次，自動加上固定的物件外觀與色塊對應


def obj_supplement_lines(assets, text):
    """回傳 (一般句子, 色塊對應句子)；{N} 換成這張圖在這一鏡的 Picture 編號；「| 詞」＝ text 裡有這個詞才加"""
    f = PROJECT / OBJ_SUPPLEMENT_FILE
    if not f.exists():
        return [], []
    rules = []
    for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or ":" not in ln:
            continue
        key, body = ln.split(":", 1)
        kw, _, need = key.partition("|")
        rules.append((kw.strip(), need.strip(), body.strip()))
    plain, maps = [], []
    for n, p in sorted(assets.get("pictures", {}).items()):
        for kw, need, body in rules:
            if kw and kw in p.stem and (not need or need in text):
                line = body.replace("{N}", str(n))
                (maps if "→" in line else plain).append(line)
    return plain, maps


DIALOGUE_LEAD_SEC = 1.0   # 第一句台詞前至少留幾秒沒有人聲
DIALOGUE_TAIL_SEC = 1.0   # 最後一句台詞後至少留幾秒沒有人聲；放不下時 py 自動把影片加長（上限 MAX_SECONDS）
SPEECH_CHARS_PER_SEC = 4.0  # 台詞語速：每秒講幾個字（標點也算字，因為語音會停頓）；生成前照這個檢查每句台詞的時間夠不夠講完
ACTION_MIN_SEC = 2.5        # 每個主要動作至少給幾秒（寫給 Claude 撰寫／改寫 prompt 時遵守）
V2V_MAX_SECONDS = 8         # 有木偶人影片（<Video 1>）的鏡頭最長幾秒（照 SKILL）；沒有木偶人的上限是 MAX_SECONDS
_TS = re.compile(r"(\d+(?:\.\d+)?)\s*[-–~～]\s*(\d+(?:\.\d+)?)\s*(?:s|秒)\s*[:：]")


def dialogue_timing(shot):
    """依 detailed_description 的時間軸，算出台詞要往後挪幾秒（shift）和實際要生成幾秒"""
    secs = shot["seconds"] or 0
    d = shot["prompt"].get("detailed_description", "") or ""
    ms = list(_TS.finditer(d))
    spans = []
    for i, m in enumerate(ms):
        body = d[m.end(): ms[i + 1].start() if i + 1 < len(ms) else len(d)]
        if _DLG.search(body):
            spans.append((float(m.group(1)), float(m.group(2))))
    if not spans or not secs:
        return 0.0, secs
    start = min(a for a, _ in spans)
    end = max(b for _, b in spans)
    shift = round(max(0.0, DIALOGUE_LEAD_SEC - start), 1)
    need = end + shift + DIALOGUE_TAIL_SEC
    new = max(secs + shift, need)
    new = int(-(-new // 1))                     # 無條件進位成整數秒
    return shift, max(new, secs)              # 不設上限：超過 MAX_SECONDS 只提醒


_DLG_LINE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[-–~～]\s*(\d+(?:\.\d+)?)\s*(?:s|秒)?\s*[:：]\s*(.*)$")


def _fmt_sec(x):
    return f"{x:.1f}".rstrip("0").rstrip(".")


def _speech_chars(rest):
    """一句台詞有幾個字（「」裡的內容；標點也算，空白不算）"""
    q = re.findall(r"「(.*?)」", rest)
    body = "".join(q) if q else re.split(r"[:：]", rest, maxsplit=1)[-1]
    return len(re.sub(r"\s+", "", body))


def os_lines(shot):
    """「旁白／OS」欄：[{start, end, name, text, raw}]；時間只是分鏡預估，實際位置由後製 AI 看成片決定"""
    out = []
    for ln in (shot.get("os_raw") or "").splitlines():
        m = _DLG_LINE.match(ln)
        if not m:
            continue
        rest = m.group(3).strip()
        mn = re.match(r"([^（(：:「]+)", rest)
        q = re.findall(r"「(.*?)」", rest)
        out.append({"start": float(m.group(1)), "end": float(m.group(2)), "name": (mn.group(1).strip() if mn else ""),
                    "text": "".join(q) if q else re.split(r"[:：]", rest, maxsplit=1)[-1].strip(), "raw": rest})
    return out


def os_need_end(shot):
    """旁白／OS 照語速唸完需要到第幾秒（沒有 OS 回傳 None）"""
    ends = [max(x["end"], x["start"] + _speech_chars(x["raw"]) / SPEECH_CHARS_PER_SEC) for x in os_lines(shot)]
    return round(max(ends), 1) if ends else None


def fit_dialogue_seconds(shot):
    """照語速檢查分鏡表「對話台詞」每句的時間夠不夠講完；不夠就拉長、後面的台詞往後挪，並算出整鏡要幾秒。
    回傳 (新的對話台詞, 新秒數, 說明列表)；不用改就回傳 (None, None, [])"""
    lines = (shot.get("dialogue_raw") or "").splitlines()
    secs = shot.get("seconds") or 0
    out, notes, delta, last_end, changed = [], [], 0.0, None, False
    for ln in lines:
        m = _DLG_LINE.match(ln)
        if not m:
            out.append(ln)
            continue
        a, b, rest = float(m.group(1)), float(m.group(2)), m.group(3).strip()
        n = _speech_chars(rest)
        need = round(n / SPEECH_CHARS_PER_SEC + 0.049, 1)
        a2 = a + delta
        if a2 < DIALOGUE_LEAD_SEC:
            a2 = DIALOGUE_LEAD_SEC
        if last_end is not None and a2 < last_end + 0.3:
            a2 = last_end + 0.3
        a2 = round(a2, 1)
        b2 = round(max(b + (a2 - a), a2 + need), 1)
        if abs(a2 - a) > 0.05 or abs(b2 - b) > 0.05:
            changed = True
            notes.append(f"{n} 字至少要 {_fmt_sec(need)} 秒：{_fmt_sec(a)}-{_fmt_sec(b)}s → {_fmt_sec(a2)}-{_fmt_sec(b2)}s")
        delta = b2 - b
        last_end = b2
        out.append(f"{_fmt_sec(a2)}-{_fmt_sec(b2)}s: {rest}")
    os_end = None                  # 旁白／OS 不拉長單鏡：OS 長就靠後面的特寫鏡頭跨鏡唸完（後製再放）
    if last_end is None and os_end is None:
        return None, None, []
    if os_end is not None:
        notes += [f"旁白／OS 至少要到 {_fmt_sec(os_end)} 秒"] if os_end + DIALOGUE_TAIL_SEC > secs + max(0.0, delta) else []
    last_end = max(x for x in (last_end, os_end) if x is not None)
    cap = V2V_MAX_SECONDS if re.search(r"<Video\s*\d+>", shot.get("files_text") or shot.get("model_text") or "") else None   # 沒有木偶人影片：不設上限
    want = max(secs + max(0.0, delta), last_end + DIALOGUE_TAIL_SEC)   # 台詞後面原本安排的動作時間照留
    new_secs = int(-(-want // 1))
    if cap and new_secs > cap:
        notes.append(f"⚠ 需要 {new_secs} 秒，超過上限 {cap} 秒，只能給到 {cap} 秒：建議刪減台詞或拆鏡")
        new_secs = cap
    elif new_secs > MAX_SECONDS:
        notes.append(f"⚠ 需要 {new_secs} 秒，超過 {MAX_SECONDS} 秒 {new_secs - MAX_SECONDS} 秒（照樣給，生成時間會變長）")
    new_secs = max(new_secs, secs)
    if not changed and new_secs == secs:
        return None, None, []
    return "\n".join(out), new_secs, notes


def _storyboard_header(match):
    import openpyxl
    try:
        ws = openpyxl.load_workbook(find_storyboard(), read_only=True).worksheets[0]
        head = [str(c.value or "").strip() for c in next(ws.iter_rows(max_row=1))]
        return next((h for h in head if match in h), "")
    except Exception:
        return ""


def claude_retime_prompt(shot, assets, old_secs, notes):
    """秒數／台詞時間被語速檢查改過之後，請 Claude 只改 prompt 的時間安排（台詞、站位等其他內容不動）"""
    cur = "\n\n".join(f"{k}:\n{shot['prompt'].get(k) or 'None'}" for k in SECTION_ORDER)
    prompt = f"""你是 AI 短劇的分鏡提示詞修改者。【{shot['id']}】的秒數和台詞時間剛被程式依語速調整過，請只修改時間安排，讓提示詞符合新的時間；不要修改任何檔案。

【程式的調整】秒數 {old_secs} → {shot['seconds']} 秒
{chr(10).join('- ' + x for x in notes)}

【新的對話台詞時間（分鏡表）】
{shot['dialogue_raw']}

【動作說明】{shot['action']}{story_line(shot)}

【目前的提示詞】
{cur}

修改規則：
1. detailed_description 的時間軸改成剛好涵蓋 0 到 {shot['seconds']} 秒（不超過、不漏段）；有台詞的那一段，時間區間對齊上面新的台詞時間。
2. 每個主要動作至少給 {ACTION_MIN_SEC:g} 秒；多出來的時間用來讓動作做完整、做清楚，或讓結尾表情停留，不要新增劇情沒有的動作。
3. 台詞（<d>…</d> 整段）、<Subject N>／<Picture N>／<Video N>／<Audio N> 標籤、站位與左右關係、色塊對應、limit: 行一字不改；其他段落只在提到秒數時跟著改。
4. 標點與排版維持原本的寫法。

只輸出一個 JSON 物件，不要任何其他文字，鍵為：subject_definitions、summary、retention_analysis、detailed_description、overall_soundscape、non_diegetic_music（值皆為字串）。"""
    print(f"  {shot['id']}：請 Claude 照新的秒數改 prompt 的時間軸…", flush=True)
    res, err = _claude_json(prompt, [PROJECT])
    if res is None:
        print(f"  ✗ Claude 改時間軸失敗（照原本的 prompt 生成，時間可能對不上）：{err}")
        return False
    new = {k: (res.get(k) or "").strip() for k in SECTION_ORDER}
    if not new["summary"] or not new["detailed_description"]:
        print("  ✗ Claude 改的內容不完整，不採用")
        return False
    left = prompt_lint(shot, new, assets)
    if left:
        print("  ⚠ 改完程式檢查還有問題（照用，請你留意）：\n" + "\n".join(f"    - {x}" for x in left))
    text = "\n\n".join(f"{k}:\n{new[k] or 'None'}" for k in SECTION_ORDER)
    shot["prompt"].update(new)
    if not write_prompt_to_storyboard(shot["id"], text):
        print(f"  {shot['id']}：改好的 prompt 沒寫進本機分鏡表（可能正用 Excel 開著）")
    cloud_queue_push(shot["id"], "prompt", text)
    print(f"  {shot['id']}：prompt 的時間軸已照 {shot['seconds']} 秒改好並寫回分鏡表")
    return True


def claude_sync_prompt_to_story(shot, assets, old_src):
    """分鏡表的「劇情與動作說明」或「對話台詞」改過 → 請 Claude 只改 prompt 裡跟變動有關的句子，讓 prompt 以劇情欄為準"""
    cur = "\n\n".join(f"{k}:\n{shot['prompt'].get(k) or 'None'}" for k in SECTION_ORDER)
    prompt = f"""你是 AI 短劇的分鏡提示詞修改者。【{shot['id']}】的分鏡表內容被使用者改過了，提示詞必須以分鏡表為準，請修改提示詞；不要修改任何檔案。

【原本的動作說明】{old_src.get('action') or '（無）'}
【新的動作說明（以這個為準）】{shot['action']}{story_line(shot)}
【原本的對話台詞】{old_src.get('dialogue') or '（無）'}
【新的對話台詞（以這個為準）】{shot['dialogue_raw'] or '無'}
【秒數】{shot['seconds']} 秒　【鏡位】{shot.get('camera') or '未填'}

【目前的提示詞】
{cur}

修改規則：
1. 找出新舊劇情與台詞的差異，把提示詞裡跟差異有關的句子全部改成符合新內容（每一段都要檢查，同一件事換了說法寫在別段的也要改到）；跟差異無關的句子一字不改。
2. 提示詞裡不可以留下任何跟新劇情矛盾的描述。
3. 每件事只寫在一個段落：誰、參考圖、音色只在 subject_definitions；劇情 1～2 句、光線、景深只在 summary；站位、構圖、保留程度、色塊對應、limit 只在 retention_analysis；動作、持物、表情、台詞、時間只在 detailed_description。
4. 時間軸剛好涵蓋 0 到 {shot['seconds']} 秒；每個主要動作至少給 {ACTION_MIN_SEC:g} 秒；台詞（<d>…</d>）照新的對話台詞與時間。
5. 標籤、標點與排版照原本的寫法。

只輸出一個 JSON 物件，不要任何其他文字，鍵為：subject_definitions、summary、retention_analysis、detailed_description、overall_soundscape、non_diegetic_music（值皆為字串）。"""
    print(f"  {shot['id']}：分鏡表的劇情／台詞改過了，請 Claude 照新的劇情改 prompt…", flush=True)
    res, err = _claude_json(prompt, [PROJECT])
    if res is None:
        print(f"  ✗ Claude 照劇情改 prompt 失敗（這次照原本的 prompt 生成）：{err}")
        return False
    new = {k: (res.get(k) or "").strip() for k in SECTION_ORDER}
    if not new["summary"] or not new["detailed_description"]:
        print("  ✗ Claude 改的內容不完整，不採用")
        return False
    left = prompt_lint(shot, new, assets)
    if left:
        print("  ⚠ 改完程式檢查還有問題（照用，請你留意）：\n" + "\n".join(f"    - {x}" for x in left))
    text = "\n\n".join(f"{k}:\n{new[k] or 'None'}" for k in SECTION_ORDER)
    shot["prompt"].update(new)
    if not write_prompt_to_storyboard(shot["id"], text):
        print(f"  {shot['id']}：改好的 prompt 沒寫進本機分鏡表（可能正用 Excel 開著）")
    cloud_queue_push(shot["id"], "prompt", text)
    print(f"  {shot['id']}：prompt 已照新的劇情改好並寫回分鏡表")
    return True


def story_src(shot):
    return {"action": (shot.get("action") or "").strip(), "dialogue": (shot.get("dialogue_raw") or "").strip()}


def apply_story_sync(shot, assets, r):
    """以「劇情與動作說明」「對話台詞」為準：跟上次寫 prompt 時不一樣，就請 Claude 改 prompt；第一次只記下目前的內容"""
    cur, old = story_src(shot), (r or {}).get("story_src")
    norm = lambda d: {k: re.sub(r"\s+", "", v) for k, v in d.items()}
    if old and norm(old) != norm(cur) and not prompt_empty(shot):
        claude_sync_prompt_to_story(shot, assets, old)
        return True
    return False


def apply_fit_seconds(shot, assets, r=None):
    """生成前：照語速檢查台詞時間與秒數；有改就寫回分鏡表（本機先、再雲端），prompt 不是空白就請 Claude 補改時間軸"""
    new_dlg, new_secs, notes = fit_dialogue_seconds(shot)
    if new_dlg is None:
        return False
    old_secs, old_key = shot.get("seconds"), _budget_key(shot)
    print(f"  {shot['id']}：台詞時間不夠講完（每秒 {SPEECH_CHARS_PER_SEC:g} 字，標點也算），自動調整：")
    for x in notes:
        print(f"    ・{x}")
    if new_dlg != (shot.get("dialogue_raw") or ""):
        h = _storyboard_header("對話") or _storyboard_header("台詞")
        if h:
            _storyboard_set_cell(shot["id"], h, new_dlg)
            cloud_queue_push(shot["id"], "header:" + h, new_dlg)
        shot["dialogue_raw"] = new_dlg
    if new_secs != old_secs:
        _storyboard_set_cell(shot["id"], "秒數", new_secs)
        cloud_queue_push(shot["id"], "header:秒數", new_secs)
        print(f"    ・秒數 {old_secs} → {new_secs}（已寫回分鏡表）")
        shot["seconds"] = new_secs
    if not prompt_empty(shot):
        claude_retime_prompt(shot, assets, old_secs, notes)
    if r is not None:                                   # py 自己改的，不算你改過素材或 prompt
        b = r.get("budget")
        if b and old_key in b.get("keys", []):
            b["keys"] = (b["keys"] + [_budget_key(shot)])[-30:]
    return True


def _shift_times(text, shift):
    if not shift or not text:
        return text
    f = lambda x: (f"{float(x) + shift:.1f}").rstrip("0").rstrip(".")
    text = re.sub(r"(\d+(?:\.\d+)?)(\s*[-–~～]\s*)(\d+(?:\.\d+)?)(\s*(?:s\b|秒))",
                  lambda m: f"{f(m.group(1))}{m.group(2)}{f(m.group(3))}{m.group(4)}", text)
    return re.sub(r"\b(at|around|by|from|until|after|before)\s+(\d+(?:\.\d+)?)s\b",
                  lambda m: f"{m.group(1)} {f(m.group(2))}s", text)


AUTO_LIPS_LINE = False             # True：有台詞且兩人以上時，程式自動在 detailed_description 補「每句台詞只有該句的說話者張口…」（已改由寫 prompt 的規則處理，預設關掉）
OFFSCREEN_TTS = True               # 畫外音（「XX 的畫外音 (SN) 從手機傳出：<d>…</d>.」）不交給 H3 生成：送出時從 prompt 拿掉，定稿時用 TTS 照人聲參考配音、加上手機／錄音效果混進影片
_OFFSCREEN = re.compile(r"([^\s,.。，:：<>()（）]+?)的畫外音\s*\((?:S\d+)\)\s*從(.+?)\s*[：:]\s*<s?d>(?:\[[^\]]*\])?(.*?)</s?d>\s*\.?")


def offscreen_lines(shot_or_prompt):
    """prompt 裡的畫外音台詞：[{name, source, text, start, end, raw}]（start/end 取所在的時間軸段落）"""
    if not shot_or_prompt:
        return []
    pr = shot_or_prompt.get("prompt", shot_or_prompt) if isinstance(shot_or_prompt, dict) else {}
    d = (pr or {}).get("detailed_description") or ""
    ts = list(_TS.finditer(d))
    out = []
    for m in _OFFSCREEN.finditer(d):
        seg = [t for t in ts if t.start() <= m.start()]
        a, b = (float(seg[-1].group(1)), float(seg[-1].group(2))) if seg else (0.0, 0.0)
        out.append({"name": m.group(1).strip(), "source": m.group(2).strip(), "text": m.group(3).strip(),
                    "start": a, "end": b, "raw": m.group(0)})
    return out


def strip_offscreen(text):
    """送進 H3 前：畫外音台詞換成「不開口」的描述（聲音定稿時另外配）"""
    return _OFFSCREEN.sub("", text or "")   # 只拿掉畫外音台詞，不另外補句子（模型可能把補的句子唸出來）


def effective_prompt(shot, assets, send=False):
    """實際送進工作流的提示詞：分鏡表內容＋角色補充（不改動分鏡表）。send=True：真的要送進 H3 的版本（畫外音拿掉）"""
    pr = dict(shot["prompt"])
    if send and OFFSCREEN_TTS and pr.get("detailed_description"):
        pr["detailed_description"] = strip_offscreen(pr["detailed_description"])
    # 標籤寫錯（<Image N>）時自動改成 <Picture N>
    pr = {k: norm_dialogue(re.sub(r"<\s*Image\s+(\d+)\s*>", r"<Picture \1>", v)) if isinstance(v, str) else v for k, v in pr.items()}
    # 台詞 </d> 後面一律接一個英文句點「.」
    if pr.get("detailed_description"):
        pr["detailed_description"] = re.sub(r"</d>(?!\s*\.)", "</d>.",
                                            re.sub(r"</d>\s*[。．]", "</d>.", pr["detailed_description"]))
    style = project_style()
    # 單鏡拿掉部分畫風：retention_analysis 寫「style-off: smoke, candlelight」→ 這鏡的 Visual style 拿掉含這些字的片段
    #（SKILL 4.2：未生火／純月光的鏡頭不帶 smoke、candlelight，免得模型自己補煙或燭火；送出時這行拿掉，分鏡表保留）
    ra0 = pr.get("retention_analysis") or ""
    offs = []
    for m in re.finditer(r"^\s*style-off\s*:(.*)$", ra0, flags=re.M | re.I):
        offs += [x.strip().lower() for x in m.group(1).split(",") if x.strip()]
    if style and offs:
        full = style.rstrip(".")
        parts = [x.strip() for x in re.split(r",\s*", full) if x.strip()]
        style = ", ".join(x for x in parts if not any(o in x.lower() for o in offs))
        summ = pr.get("summary") or ""
        summ = summ.replace(f"Visual style: {full}. ", "").replace(f"Visual style: {full}.", "")
        pr["summary"] = summ.strip()
    if send and offs:
        pr["retention_analysis"] = re.sub(r"^\s*style-off\s*:.*(\n|$)", "", ra0, flags=re.M | re.I).strip()
    if style and style.lower() not in (pr.get("summary") or "").lower():
        # 專案統一風格：放在 summary 開頭（整體畫面描述）
        pr["summary"] = (f"Visual style: {style.rstrip('.')}. " + (pr.get("summary") or "")).strip()
    if not (pr.get("summary") or "").lstrip().startswith("["):
        # H3 官方：summary 開頭標任務類型；參考圖、木偶人影片都只是引導 → reference generation，有人聲音色參考再加 audio reference
        kinds = ["reference generation"] + (["audio reference"] if assets.get("audios") else [])
        pr["summary"] = f"[{' + '.join(kinds)}] " + (pr.get("summary") or "")
    ra = pr.get("retention_analysis", "")
    GLOBAL_LIMITS = global_limits()
    # 單鏡例外：retention_analysis 寫「allow: on-screen text」→ 這鏡不加那幾項全域 limit
    allow = []
    for m in re.finditer(r"^\s*allow\s*:(.*)$", ra, flags=re.M | re.I):
        allow += [x.strip().lower() for x in m.group(1).split(",") if x.strip()]
    if allow:
        ra = re.sub(r"^\s*allow\s*:.*(\n|$)", "", ra, flags=re.M | re.I).strip()
        GLOBAL_LIMITS = [x for x in GLOBAL_LIMITS if x.strip().lower() not in allow]
    if not _DLG.search(pr.get("detailed_description") or ""):
        # 沒有台詞的鏡頭：人聲只在 limit 行列一次（limit 是負面提示詞用法，只列不要的東西）
        GLOBAL_LIMITS = GLOBAL_LIMITS + ["human voices", "speech", "vocal sounds"]
    elif len(set(re.findall(r"<Subject\s*(\d+)>", pr.get("subject_definitions") or ""))) >= 2:
        # 有台詞的雙人以上鏡頭：壓非說話者張嘴（不放 talking、speech，免得連說話者的聲音都壓掉）
        GLOBAL_LIMITS = GLOBAL_LIMITS + LISTENER_LIMITS
    if GLOBAL_LIMITS:
        m = re.search(r"^\s*limit\s*:(.*)$", ra, flags=re.M | re.I)
        if m:
            # 已有 limit: 行 → 補上還沒寫到的項目
            have = m.group(1).lower()
            new = [x for x in GLOBAL_LIMITS if x.lower() not in have]
            if new:
                line = m.group(0).rstrip().rstrip(".,; ")
                ra = ra[:m.start()] + line + ", " + ", ".join(new) + ra[m.end():]
        else:
            ra = (ra.rstrip() + "\nlimit: " + ", ".join(GLOBAL_LIMITS)).strip()
    pr["retention_analysis"] = ra
    for slot, (base, name, *k) in sorted((assets.get("pose_refs") or {}).items()):
        kind = k[0] if k else POSE_REF_SUFFIX
        line = f"<Picture {slot}> 是 <Picture {base}> 同一個角色的{kind}圖,外觀與所有特徵照 <Picture {base}>,每個姿勢&每種表情都不變."
        if line not in pr.get("retention_analysis", ""):
            pr["retention_analysis"] = (pr.get("retention_analysis", "").rstrip() + "\n" + line).strip()
    dd = pr.get("detailed_description") or ""
    if AUTO_LIPS_LINE and _DLG.search(dd) and len(set(re.findall(r"<Subject\s+(\d+)>", pr.get("subject_definitions") or ""))) >= 2 and "全程閉唇" not in dd:
        pr["detailed_description"] = (dd.rstrip() + "\n每句台詞只有該句的說話者張口,其他入鏡角色在別人說話時全程閉唇,不跟著動嘴.").strip()
    if assets.get("tile_ref"):
        t = assets["tile_ref"]
        line = f"<Picture {t}> 只是麻將牌面樣式參考,桌上牌面的萬&筒&索&字牌圖案依此繪製,不要把這張牌表本身畫進畫面."
        if line not in pr.get("retention_analysis", ""):
            pr["retention_analysis"] = (pr.get("retention_analysis", "").rstrip() + "\n" + line).strip()
    extra = [x for x in char_supplement_lines(assets) if x.strip() not in pr.get("retention_analysis", "")]
    if assets.get("first_frame"):
        fs, fsrc = assets["first_frame"]
        # 移除舊的「忽略 <Picture 1> 固定視角」句子，避免與「嚴格遵循 <Picture 1>」衝突
        ra_clean = pr.get("retention_analysis", "")
        ra_clean = re.sub(r"(?m)^[^\n]*<Picture\s*1>[^\n]*忽略[^\n]*視角[^\n]*\n?", "", ra_clean)
        ra_clean = re.sub(r"(?m)^[^\n]*<Picture\s*1>\s*只(?:當|作為)[^\n]*環境參考[^\n]*\n?", "", ra_clean)
        pr["retention_analysis"] = ra_clean.strip()
        o_first = ([f"Strictly preserve the composition, camera angle, character positions, background, lighting, and table props of <Picture {fs}>, continuing the action naturally from this frame. Every character keeps exactly the same height, head-to-body ratio, leg length and on-screen position as in <Picture {fs}>, with no shrinking, squashing or drifting sideways. The camera keeps the same framing and distance as <Picture {fs}>; it only moves if the shot description asks for a camera move."]
                   if PROMPT_LANGUAGE.startswith("英") else
                   [f"嚴格遵循 <Picture {fs}>（上一鏡{fsrc}的最後一格畫面兼本鏡場景圖）的構圖&視角&人物位置&背景&光線&桌面擺設,從這個畫面自然接續動作.每個人物的身高&頭身比例&腿長&畫面位置都跟 <Picture {fs}> 完全一樣,不縮短&不壓扁&不往旁邊偏移.鏡頭維持 <Picture {fs}> 的取景範圍和距離,除非描述裡有要求運鏡才移動."])
    else:
        o_first = []
        p1 = (assets.get("pictures") or {}).get(1)
        if p1 is not None and re.search(r"_\d{2}$", Path(str(p1)).stem):
            # 換過的 Picture 1（從影片截圖，檔名「原場景名_NN」）通常已經有角色在畫面裡 → 說明圖裡的人就是這幾位，不要再多畫一組
            subs = sorted(set(re.findall(r"<Subject\s*(\d+)>", pr.get("subject_definitions") or "")), key=int)
            if subs:
                names = " & ".join(f"<Subject {n}>" for n in subs)
                has_map = "鏡位圖" in (shot.get("files_text") or "")
                if PROMPT_LANGUAGE.startswith("英"):
                    line = (f"Any person already visible in <Picture 1> is {names} themselves, never an extra person; "
                            f"only {len(subs)} character{'s' if len(subs) > 1 else ''} appear in the frame"
                            + ("." if has_map else f", continuing from their positions in <Picture 1>."))
                else:
                    line = (f"<Picture 1> 裡已經出現的人物就是 {names} 本人,不是多出來的人;畫面中只有 {len(subs)} 個角色"
                            + ("." if has_map else ",照 <Picture 1> 中的位置接續."))
                o_first = [line]
    o_plain, o_maps = obj_supplement_lines(assets, "\n".join(str(v) for v in shot["prompt"].values()) + "\n" + (shot.get("action") or ""))
    ra = pr.get("retention_analysis", "")
    for x in o_maps:                          # 色塊對應放在 limit 行的上一行
        if x.rstrip(". ") not in ra:
            m = re.search(r"(?m)^\s*limit\s*:", ra)
            ra = (ra[:m.start()] + x + "\n" + ra[m.start():]) if m else (ra.rstrip() + "\n" + x).strip()
    _anchor = lambda t: re.search(r"(?m)^.*→.*$", t) or re.search(r"(?m)^\s*limit\s*:", t)
    m = _anchor(ra)                            # 一般句子放在色塊對應前面（沒有色塊對應就放在 limit 行前面）
    for x in o_first + o_plain:
        if x.rstrip(". ") not in ra:            # 已經寫過（包含在較長的句子裡也算）就不重複加
            ra = (ra[:m.start()] + x + "\n" + ra[m.start():]) if m else (ra.rstrip() + "\n" + x).strip()
            m = _anchor(ra)
    pr["retention_analysis"] = ra
    if extra:
        pr["retention_analysis"] = (pr.get("retention_analysis", "").rstrip() + "\n" + "\n".join(extra)).strip()
    shift, secs = dialogue_timing(shot)
    if shift:
        for k in ("detailed_description", "overall_soundscape"):
            pr[k] = _shift_times(pr.get(k, ""), shift)
        pr["detailed_description"] = (f"0-{shift:g}s: The characters hold or begin their own actions.\n"
                                      + pr["detailed_description"])
    ends = [float(m.group(2)) for m in _TS.finditer(shot["prompt"].get("detailed_description", "") or "")]
    if ends and _DLG.search(shot["prompt"].get("detailed_description", "") or ""):
        last = round(max(ends) + shift, 1)      # 時間軸寫到的最後一秒（已經寫到影片結尾就不補）
        if secs - last >= 0.5:
            pr["detailed_description"] = (pr["detailed_description"].rstrip()
                                          + f"\n{last:g}-{secs}s: Each character holds the current expression and pose, with only natural blinking and breathing.")
    # 前後留白只寫在 detailed_description（第 4 欄）；overall_soundscape（第 5 欄）不提人聲，避免模型亂生成聲音
    return pr


def build_ui_workflow(base, shot, assets, seed, prefix, megapixels=None):
    wf = deepcopy(base)
    if megapixels:
        rs = [n for n in wf["nodes"] if n["type"] == "ResolutionSelector"]
        if not rs:
            raise RuntimeError("工作流裡找不到 ResolutionSelector 節點，無法設定解析度")
        for n in rs:
            n["widgets_values"][1] = megapixels
    groups = group_nodes(wf)

    def set_group(title, on):
        for n in groups[title]:
            if n["type"] in ("MarkdownNote", "Note"):
                continue
            n["mode"] = 0 if on else 4

    def loader(title, typ):
        for n in groups[title]:
            if n["type"] == typ:
                return n
        raise RuntimeError(f"群組「{title}」裡找不到 {typ}")

    img_groups, vid_groups = ref_groups(wf, "Image"), ref_groups(wf, "Video")
    for n, title in img_groups.items():
        f = assets["pictures"].get(n)
        set_group(title, bool(f))
        if f:
            loader(title, "LoadImage")["widgets_values"][0] = stage_to_input(f)
    for n, title in vid_groups.items():
        f = assets["videos"].get(n)
        set_group(title, bool(f))
        if f:
            loader(title, "LoadVideo")["widgets_values"][0] = stage_to_input(f)
    # 人聲參考：有指定就打開對應的音訊槽，總長超過 15 秒時自動設定裁切長度
    plan = audio_plan(assets)
    aud_groups = ref_groups(wf, "Audio")
    extra_aud = [n for n in assets.get("audios", {}) if n not in aud_groups]
    if extra_aud:
        raise RuntimeError(f"工作流只有 {len(aud_groups)} 個音訊槽，分鏡用到 Audio {extra_aud}")
    for n, title in aud_groups.items():
        f = assets.get("audios", {}).get(n)
        set_group(title, bool(f))
        if not f:
            continue
        loader(title, "LoadAudio")["widgets_values"][0] = stage_to_input(f)
        trim = next((x for x in groups[title] if x["type"] not in ("LoadAudio", "PreviewAudio")
                     and isinstance(x.get("widgets_values"), list) and len(x["widgets_values"]) == 4), None)
        if trim:
            _, use = plan[n]
            vol = trim["widgets_values"][3]
            trim["widgets_values"] = [True, 0, use, vol] if use else [False, 0, 0, vol]

    extra_pics = [n for n in assets["pictures"] if n not in img_groups]
    if extra_pics:
        raise RuntimeError(f"工作流只有 {len(img_groups)} 個圖片槽，分鏡用到 Picture {extra_pics}")

    ep = effective_prompt(shot, assets, send=True)
    full = find_title(wf, FULL_PROMPT_TITLE)
    if full is not None:
        # 單框工作流：六段寫成一整段（工作流裡再用正則拆回六段）
        full["widgets_values"][0] = "\n\n".join(f"{k}:\n{(ep.get(k) or '').strip() or 'None'}" for k in SECTION_ORDER)
        dyn = find_title(wf, PROMPT_SECTIONS["dynamic_prompts_variables"])
        if dyn is not None:
            dyn["widgets_values"][0] = ep.get("dynamic_prompts_variables", "")
    else:
        for sec, key in PROMPT_SECTIONS.items():
            node = find_title(wf, key)
            if node is None:
                raise RuntimeError(f"工作流找不到標題含「{key}」的文字節點")
            node["widgets_values"][0] = ep.get(sec, "")

    dur = find_title(wf, "Set Duration")
    dur["widgets_values"][0] = dialogue_timing(shot)[1]

    seed_node = next(n for n in wf["nodes"] if n["type"].startswith("Seed"))
    seed_node["widgets_values"][0] = seed

    save = next(n for n in wf["nodes"] if n["type"] == "SaveVideo")
    save["widgets_values"][0] = prefix
    return wf


# ---------------------------------------------------------------- 導演台（API 格式直接組，不用轉換）
OUTPUT_SIZE = (1280, 720)   # 每支生成的影片最後統一成這個尺寸（寬, 高）；改成 None 就不處理
GEN_SIZE = (1280, 736)      # 導演台實際用的寬高：模型只吃 32 的倍數，720 會被砍成 704，所以先生成 736 高，再置中裁成 720


def director_base():
    api = json.loads(Path(DIRECTOR_TEMPLATE).read_text(encoding="utf-8"))
    if GEN_SIZE:                                  # 不管導演台範本存的是多少，生成一律用 GEN_SIZE，整部片尺寸才會一致
        for n in api.values():
            if n.get("class_type") == "MiniMaxH3Director":
                n["inputs"]["width"], n["inputs"]["height"] = GEN_SIZE
    return api


def normalize_video_size(path):
    """生成出來的影片不是 OUTPUT_SIZE 就置中裁切（必要時先等比放大）成 OUTPUT_SIZE，聲音不動；回傳檔案路徑（檔名不變）"""
    if not OUTPUT_SIZE or not path:
        return path
    ff = find_ffmpeg()
    if not ff:
        return path
    path = Path(path)
    r = subprocess.run([ff, "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", r.stderr or "")
    if not m:
        return path
    w, h = int(m.group(1)), int(m.group(2))
    W, H = OUTPUT_SIZE
    if (w, h) == (W, H):
        return path
    tmp = path.with_name(path.stem + "_尺寸統一中" + path.suffix)
    vf = f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},setsar=1"
    res = subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(path), "-vf", vf, "-c:v", "libx264", "-crf", "14",
                          "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "copy", str(tmp)], capture_output=True, text=True)
    if res.returncode != 0 or not tmp.exists():
        print(f"  ⚠ 影片尺寸統一失敗，保留原尺寸 {w}x{h}：{(res.stderr or '')[-200:]}")
        try:
            tmp.unlink()
        except Exception:
            pass
        return path
    os.replace(str(tmp), str(path))
    print(f"  影片尺寸 {w}x{h} → {W}x{H}（置中裁切）")
    return path


def _grid_frames(secs, fps):
    """導演台的幀數網格是 17k+5：取大於等於 秒數×fps 的最小值"""
    need = int(round(secs * fps))
    k = max(0, -(-(need - 5) // 17))
    return 17 * k + 5


def build_director_api(base, shot, assets, seed, prefix):
    api = deepcopy(base)
    did = next(k for k, n in api.items() if n.get("class_type") == "MiniMaxH3Director")
    d = api[did]["inputs"]
    fps = float(d.get("frame_rate") or 24)
    secs = dialogue_timing(shot)[1]
    frames = _grid_frames(secs, fps)
    ep = effective_prompt(shot, assets, send=True)
    text = "\n\n".join(f"{k}:\n{(ep.get(k) or '').strip() or 'None'}" for k in SECTION_ORDER)
    refs = [{"index": n - 1, "imageFile": stage_to_input(p), "fileName": "", "type": "input", "subfolder": ""}
            for n, p in sorted(assets["pictures"].items())]
    auds = []
    for n, p in sorted(assets.get("audios", {}).items()):
        name = stage_to_input(p)
        auds.append({"index": n - 1, "audioFile": name, "fileName": Path(name).name, "type": "input", "subfolder": "",
                     "durationSec": media_seconds(p) or 0})
    vids = [{"index": n - 1, "videoFile": stage_to_input(p), "fileName": "", "type": "input", "subfolder": ""}
            for n, p in sorted(assets.get("videos", {}).items())]
    try:
        old = json.loads(d.get("timeline_data") or "{}")
    except Exception:
        old = {}
    out = dict(old.get("output") or {})
    out.update(exportMode="all", audioMode="generate", continuityEnabled=False,
               width=d.get("width"), height=d.get("height"))
    task = d.get("task_type") or "r2v — 参考主体生视频(Reference to Video)"
    tl = {"version": old.get("version", 5), "editMode": "segment", "timelineMode": "prompt_batch",
          "totalFrames": frames, "frameRate": fps, "width": d.get("width"), "height": d.get("height"),
          "refMaxSize": d.get("ref_max_size"), "output": out, "runSelectEnabled": False, "runSelection": [],
          "gen": {"defaultFrameCount": frames},
          "global": {"taskType": task, "prompt": "", "refs": [], "refAudios": [], "refVideos": [],
                     "commonEnabled": False, "commonCollapsed": True,
                     "referenceVideo": {"videoFile": "", "fileName": "", "type": "input", "subfolder": ""},
                     "continuousReference": False, "genImage": {"imageFile": ""}},
          "segments": [{"id": f"h3batch_{shot['id']}", "start": 0, "length": frames, "frameCount": frames,
                        "durationSec": secs, "prompt": text, "negativePrompt": "", "taskType": "",
                        "refs": refs, "refAudios": auds, "refVideos": vids,
                        "genImage": {"imageFile": "", "fileName": ""}, "startImage": None, "endImage": None,
                        "continuityFromPrev": False, "refImageSize": out.get("refImageSize", "match"), "loras": [],
                        "referenceVideo": {"videoFile": "", "fileName": "", "type": "input", "subfolder": ""}}]}
    d.update(timeline_data=json.dumps(tl, ensure_ascii=False), global_prompt="", seed=int(seed), total_frames=frames)
    for n in api.values():
        if n.get("class_type") == "SaveVideo":
            n["inputs"]["filename_prefix"] = prefix
    return api


class NoConverter:
    """導演台模式不用把 UI 工作流轉成 API（API 範本直接改），沿用原本的 with 寫法"""
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def reload(self):
        pass

    def convert(self, x):
        return x


# ---------------------------------------------------------------- ComfyUI
def http(path, data=None):
    req = urllib.request.Request(COMFY_URL + path,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def comfy_alive():
    try:
        http("/system_stats")
        return True
    except Exception:
        return False


class Converter:
    """用 ComfyUI 自己的網頁把 UI 工作流轉成 API 格式（等同按「匯出 API」）
    Playwright 放在專用的執行緒裡跑：同一個功能表視窗連續執行多次，也不會出現
    「Cannot run the event loop while another loop is running」"""

    def __init__(self, base_wf):
        types = {n["type"] for n in base_wf["nodes"]}
        types |= {n["type"] for sg in base_wf.get("definitions", {}).get("subgraphs", []) for n in sg.get("nodes", [])}
        # 只等真正的節點類型（子圖實例的類型是 UUID，不在註冊表裡）
        self.required_types = sorted(t for t in types if not re.fullmatch(r"[0-9a-f-]{36}", t))
        self.pw = self.browser = self.page = None

    def _run(self, fn, *args):
        return self._ex.submit(fn, *args).result()

    def __enter__(self):
        from concurrent.futures import ThreadPoolExecutor
        self._ex = ThreadPoolExecutor(max_workers=1)
        try:
            self._run(self._start)
        except Exception:
            self.__exit__()
            raise
        return self

    def _start(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        self.page = self.browser.new_page(viewport={"width": 1600, "height": 1000})
        self.page.goto(COMFY_URL, wait_until="domcontentloaded", timeout=120000)
        self._wait_ready()

    def _wait_ready(self):
        # 等到節點定義（含自訂節點）都註冊完成，否則轉出來的 class_type 會是空的
        self.page.wait_for_function(
            """(types) => {
                const a = window.app || (window.comfyAPI && window.comfyAPI.app && window.comfyAPI.app.app);
                const LG = window.LiteGraph || (window.comfyAPI && window.comfyAPI.litegraph && window.comfyAPI.litegraph.LiteGraph);
                if (!a || !a.graph || !LG || !LG.registered_node_types) return false;
                return types.every(t => !!LG.registered_node_types[t]);
            }""", arg=self.required_types, timeout=300000)
        self.page.wait_for_timeout(3000)

    def _reload(self):
        self.page.goto(COMFY_URL, wait_until="domcontentloaded", timeout=120000)
        self._wait_ready()

    def reload(self):
        self._run(self._reload)

    def _evaluate(self, wf):
        return self.page.evaluate(
            """async (wf) => {
                const a = window.app || window.comfyAPI.app.app;
                await a.loadGraphData(wf, true, false);
                const p = await a.graphToPrompt();
                return p.output;
            }""", wf)

    def convert(self, wf):
        api = self._run(self._evaluate, wf)
        bad = [k for k, v in api.items() if not v.get("class_type") or any(i.startswith("UNKNOWN") for i in v.get("inputs", {}))]
        if bad:
            raise RuntimeError(f"轉換不完整：{len(bad)} 個節點缺少類型或輸入名稱（例如 {bad[:5]}），已停止，不送出。")
        return api

    def _close(self):
        try:
            if self.browser:
                self.browser.close()
        finally:
            if self.pw:
                self.pw.stop()

    def __exit__(self, *exc):
        try:
            self._run(self._close)
        except Exception:
            pass
        finally:
            self._ex.shutdown(wait=False)


class VramError(RuntimeError):
    pass


OOM_PAT = re.compile(r"out of memory|OutOfMemory|CUDA error|allocat(e|ion).*(GiB|MiB)", re.I)


def free_vram():
    try:
        http("/free", {"unload_models": True, "free_memory": True})
        time.sleep(15)
    except Exception:
        pass


def comfy_busy_with_others(own_ids=()):
    """佇列裡有不是這支 py 送的任務（例如小說專案）就回傳 True"""
    try:
        q = http("/queue")
        ids = [x[1] for x in q.get("queue_running", []) + q.get("queue_pending", [])]
        return any(i not in own_ids for i in ids)
    except Exception:
        return False


def _comfy_pids():
    r = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True, errors="replace")
    port = COMFY_URL.rsplit(":", 1)[-1].strip("/")
    pids = set()
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(":" + port) and parts[3].upper() == "LISTENING":
            pids.add(parts[4])
    return pids


def _parent_pid(pid):
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').ParentProcessId"],
                       capture_output=True, text=True, errors="replace")
    return r.stdout.strip()


def restart_comfy(reason):
    print(f"\n  ⟳ 重開 ComfyUI（{reason}）")
    waited = 0
    while comfy_busy_with_others() and waited < 1800:
        if waited == 0:
            print("  ComfyUI 正在跑其他任務（例如小說專案），等它跑完再重開…")
        time.sleep(30)
        waited += 30
    for pid in _comfy_pids():
        parent = _parent_pid(pid)
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
        if parent and parent.isdigit():
            # 關掉原本那個 ComfyUI 黑色視窗（bat 結尾有 pause）
            r = subprocess.run(["tasklist", "/FI", f"PID eq {parent}", "/FO", "CSV", "/NH"],
                               capture_output=True, text=True, errors="replace")
            if "cmd.exe" in r.stdout.lower():
                subprocess.run(["taskkill", "/PID", parent, "/T", "/F"], capture_output=True)
    time.sleep(5)
    bat = Path(COMFY_START_BAT)
    subprocess.Popen(f'start "ComfyUI" cmd /k "{bat.name}"', shell=True, cwd=str(bat.parent))
    t0 = time.time()
    while not comfy_alive():
        if time.time() - t0 > 900:
            raise RuntimeError("ComfyUI 重開後 15 分鐘仍沒有回應")
        time.sleep(10)
    print("  ComfyUI 已啟動，等待節點載入與更新…")
    for left in range(RESTART_SETTLE_MINUTES * 60, 0, -1):
        print(f"\r  重開後等待：{left // 60:02d}:{left % 60:02d}", end="", flush=True)
        time.sleep(1)
    print()


SLOW_WARN_RATIO = 2.0              # 生成時間超過平常的幾倍就提醒（只提醒、不中斷）
_slow = {"expect": None, "label": "", "warned": False}


def expected_gen_seconds(st, tag, video_sec, shot_secs):
    """依這個專案過去同解析度的紀錄，估「每 1 秒影片要生成幾秒」的中位數 × 影片秒數；紀錄不到 3 筆回傳 None"""
    rates = []
    for sid, r in st.items():
        for v in r.get("versions", []):
            res = v.get("res") or ("720p" if "_720p" in v.get("file", "") else "480p" if "_480p" in v.get("file", "") else "")
            sec = v.get("video_seconds") or shot_secs.get(sid)
            if res == tag and v.get("seconds_taken") and sec:
                rates.append(v["seconds_taken"] / sec)
    if len(rates) < 3:
        return None
    rates.sort()
    return rates[len(rates) // 2] * video_sec


def run_prompt(api_prompt, front=False):
    cid = str(uuid.uuid4())
    payload = {"prompt": api_prompt, "client_id": cid}
    if front:
        payload["front"] = True
    res = http("/prompt", payload)
    if res.get("node_errors"):
        raise RuntimeError("ComfyUI 回報節點錯誤：" + json.dumps(res["node_errors"], ensure_ascii=False)[:1500])
    pid = res["prompt_id"]
    t0 = time.time()
    while True:
        time.sleep(10)
        h = http(f"/history/{pid}")
        if pid in h:
            status = h[pid].get("status", {})
            if status.get("status_str") == "error":
                msgs = [m for m in status.get("messages", []) if m[0] == "execution_error"]
                txt = json.dumps(msgs, ensure_ascii=False)
                if OOM_PAT.search(txt):
                    raise VramError("顯存不足（VRAM 爆了）")
                raise RuntimeError("生成失敗：" + txt[:1500])
            return time.time() - t0
        el = time.time() - t0
        print(f"\r  生成中… {int(el)} 秒", end="", flush=True)
        if _slow["expect"] and not _slow["warned"] and el > _slow["expect"] * SLOW_WARN_RATIO:
            _slow["warned"] = True
            print(f"\n  ⚠ 這鏡已經生成 {int(el)} 秒，平常{_slow['label']}大約 {int(_slow['expect'])} 秒，比平常久 {SLOW_WARN_RATIO:g} 倍以上。"
                  f"\n    可能是顯存不夠、用到共享記憶體，可以打開工作管理員看 GPU。（只提醒，會繼續等它跑完）")


def find_output(prefix):
    folder = COMFY / "output" / Path(prefix).parent
    stem = Path(prefix).name
    hits = sorted([h for h in folder.glob(f"{stem}*.mp4") if "_尺寸統一中" not in h.stem], key=lambda p: p.stat().st_mtime, reverse=True)
    return normalize_video_size(hits[0]) if hits else None


def make_review_sheet(video, shot_id, ver):
    """抽 12 張影格拼成一張總表，給 Claude 檢查殘影、人物錯位、與分鏡的差異"""
    ff = shutil.which("ffmpeg")
    if not ff:
        try:
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            print("  （找不到 ffmpeg，略過縮圖總表）")
            return None
    out_dir = PROJECT / REVIEW_FOLDER
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"{shot_id}_{ver}.jpg"
    dur = shot_seconds_of(video, ff) or 5
    fps = 12 / max(dur, 1)
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(video),
                    "-vf", f"fps={fps:.4f},scale=480:-1,tile=4x3", "-frames:v", "1", str(out)], check=False)
    return out if out.exists() else None


LIP_CHECK = True                  # 審片時另外附「台詞時段」的原尺寸影格，專門檢查非說話者有沒有跟著動嘴
LIP_FRAMES = 6


def dialogue_spans(shot):
    """台詞在實際影片裡的時段（已加上台詞往後挪的秒數）"""
    d = shot["prompt"].get("detailed_description", "") or ""
    ms = list(_TS.finditer(d))
    spans = []
    for i, m in enumerate(ms):
        body = d[m.end(): ms[i + 1].start() if i + 1 < len(ms) else len(d)]
        if _DLG.search(body):
            spans.append((float(m.group(1)), float(m.group(2))))
    shift = dialogue_timing(shot)[0] if spans else 0
    return [(a + shift, b + shift) for a, b in spans]


def make_lip_sheet(video, shot, ver):
    """台詞時段平均抽 LIP_FRAMES 張原尺寸畫面（3x2），回傳 (圖檔, 開始秒, 結束秒)；沒有台詞就回 None"""
    if not LIP_CHECK:
        return None
    try:
        spans = dialogue_spans(shot)
        if not spans:
            return None
        ff = find_ffmpeg()
        if not ff:
            return None
        a, b = min(x for x, _ in spans), max(y for _, y in spans)
        dur = shot_seconds_of(video, ff) or b
        b = min(b, dur - 0.05)
        if b - a < 0.3:
            return None
        out = PROJECT / REVIEW_FOLDER / f"{shot['id']}_{ver}_台詞放大.jpg"
        out.parent.mkdir(exist_ok=True)
        subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{a:.2f}", "-t", f"{b - a:.2f}", "-i", str(video),
                        "-vf", f"fps={LIP_FRAMES / (b - a):.4f},scale='min(960,iw)':-2,tile=3x2", "-frames:v", "1", str(out)],
                       check=False)
        return (out, a, b) if out.exists() else None
    except Exception:
        return None


def lip_rule(items):
    """items：[(附圖編號, 標籤, 開始秒, 結束秒)]"""
    if not items:
        return ""
    lst = "；".join(f"附圖 {n}{('（' + lab + '）') if lab else ''}約 {a:.1f}–{b:.1f} 秒" for n, lab, a, b in items)
    return (f"\n\n【台詞時段放大檢查】{lst}：這幾張是台詞時段平均抽出的 {LIP_FRAMES} 張原尺寸畫面（由左到右、由上到下依時間排列），"
            "專門用來看嘴型。請逐張檢查每一張臉：只有該句台詞的說話者可以張口；其他人（包含在聽電話、聽廣播、聽別人說話的人）"
            "嘴唇要閉合、下顎不動。非說話者在 2 張以上畫面明顯張嘴或嘴型在變，就判 redo，reasons 寫「對嘴：非說話者跟著張嘴（附圖 N 第幾張）」；"
            "說話者本人張嘴是正常的。")


def shot_seconds_of(video, ff):
    try:
        r = subprocess.run([ff, "-i", str(video)], capture_output=True, text=True, errors="replace")
        m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", r.stderr)
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    except Exception:
        return None


# ---------------------------------------------------------------- 指令
# ---------------------------------------------------------------- Claude 撰寫 prompt
def prompt_empty(shot):
    return not any((shot["prompt"].get(k) or "").strip() for k in SECTION_ORDER)


def _claude_json(prompt, dirs):
    exe = CLAUDE_EXE if CLAUDE_EXE and Path(CLAUDE_EXE).exists() else shutil.which("claude")
    if not exe:
        return None, "找不到 claude 指令（請安裝 Claude Code 並登入）"
    # --strict-mcp-config 且不給設定檔＝不載入任何 MCP 伺服器，避免 Claude 把工作轉交給其他 AI（例如 Codex/ChatGPT）
    cmd = [exe, "-p", "--output-format", "json", "--allowedTools", "Read", "--strict-mcp-config"]
    for d in dirs:
        cmd += ["--add-dir", str(d)]
    if CLAUDE_MODEL:
        cmd += ["--model", CLAUDE_MODEL]
    try:
        r = subprocess.run(cmd, input=prompt, text=True, encoding="utf-8", errors="replace",
                           capture_output=True, timeout=PROMPT_WRITE_TIMEOUT_SEC, cwd=str(PROJECT))
    except subprocess.TimeoutExpired:
        return None, "Claude 逾時"
    out = (r.stdout or "").strip()
    try:
        env = json.loads(out)
        text = env.get("result", "") if isinstance(env, dict) else out
        if isinstance(env, dict) and env.get("is_error"):
            return None, "Claude 回報錯誤：" + str(text)[:500]
    except Exception:
        text = out
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return None, "Claude 沒有回傳 JSON：" + (text or r.stderr or "")[-600:]
    try:
        return json.loads(m.group()), ""
    except Exception:
        return None, "Claude 回傳的 JSON 無法解析：" + m.group()[:500]


CLAUDE_REVIEW_RULES = """【導演角度，另外檢查（Claude 專屬）】
A. 表演與表情（不對就判 redo）：每個人的情緒是否符合劇情與台詞；只限制笑容：笑時嘴角不可拉很寬、不可露出大片牙齒、不可僵硬假笑；說話、大喊、驚訝時嘴巴張開是正常的，不算問題。另外不可有空洞的眼神、跟劇情相反的情緒。
B. 動物角色的擬人反應（老王或任何貓有出場時檢查，不對就判 redo）：外型必須是真的貓（真實身體、毛色、貓臉、不穿衣服），
   表情和動作要擬人（像人一樣坐著打牌、用前掌比手勢、得意壞笑、斜睨、攤掌等）；只要有人對牠說話，牠要轉頭看向說話的人並有明顯的擬人反應。
   像擺設一樣完全不動、只像普通的貓、或沒有看向說話者，就判 redo。擬人的表情與手勢是要求的，不算外觀錯誤；只有畫出人類的嘴唇牙齒、或折耳立起來才算問題。
C. 畫風（只記錄，不判 redo）：是否符合專案的 2.5D 半寫實風格，有沒有偏太寫實或太卡通。
D. 連貫性（只記錄，不判 redo）：座位、牌桌進度（牌牆、棄牌、三張紅中、發）跟前後鏡的劇情是否接得上。"""

CLAUDE_REVIEW_KEYS = "verdict（pass 或 redo）、cause、ref_problem、ref_fix、detail_notes（字串陣列，不影響判斷的細節提醒）、reasons（字串陣列，判 redo 的具體原因並標明第幾張畫面）、performance、cat_reaction、style、continuity、layout_notes（字串陣列）"


def claude_review(shot, assets, v, shots, note=""):
    """Codex 審過的 480P 再給 Claude 審一次；回傳 (結果, 錯誤)"""
    sheet = Path(v.get("sheet") or "")
    if not sheet.exists():
        return None, "沒有縮圖總表"
    ref = ref_video_sheet(shot, assets)
    imgs = [sheet] + ([ref] if ref else []) + [p for _, p in sorted(assets["pictures"].items())]
    idx = next((i for i, x in enumerate(shots) if x["id"] == shot["id"]), 0)
    near = "\n".join(f"- {x['id']}：{x.get('story') or x['action']}" for x in shots[max(0, idx - 1): idx + 2])
    body = review_prompt(shot, assets, v.get("audio") or {}, ref, note)
    prompt = ("請先用 Read 工具依序讀取下列圖片，「附圖 N」就是第 N 張：\n"
              + "\n".join(f"附圖 {i}：{p}" for i, p in enumerate(imgs, 1))
              + "\n\n" + body
              + f"\n\n【專案畫風】{project_style() or '未設定'}\n【前後鏡劇情（連貫性參考）】\n{near}\n\n"
              + CLAUDE_REVIEW_RULES
              + "\n\n請依上面的一般標準與 A～D 獨立判斷。cause：pass 填 none；redo 時填 random、prompt 或 reference（意思同上）；cause 是 reference 時也要填 ref_problem 與 ref_fix。"
              + f"\n只輸出一個 JSON 物件，不要任何其他文字，鍵為：{CLAUDE_REVIEW_KEYS}；說明一律用繁體中文。")
    res, err = _claude_json(prompt, [PROJECT])
    if res is None:
        return None, err
    if res.get("verdict") not in ("pass", "redo"):
        return None, "Claude 回傳的 verdict 不正確"
    try:
        (PROJECT / REVIEW_FOLDER / f"_{shot['id']}_claude_review.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    return res, ""


def print_claude_review(res):
    print(f"  Claude 審片：{'通過' if res['verdict'] == 'pass' else '重做'}")
    for k, name in (("performance", "表演"), ("cat_reaction", "老王反應"), ("style", "畫風"), ("continuity", "連貫")):
        if res.get(k):
            print(f"    {name}：{res[k]}")
    for x in res.get("reasons", []):
        print(f"    {'✂' if res.get('verdict') == 'pass' and str(x).startswith('可剪') else '✗'} {x}")
    for x in res.get("layout_notes", []):
        print(f"    △ 鏡位：{x}")


# ---------------------------------------------------------------- 程式檢查 prompt（提醒 AI 與使用者）
_VOICE_WORDS = re.compile(r"<s?d>|<Audio|台詞|說話|講話|人聲|對白|嘴型|對嘴|\bvoices?\b|\bspeech\b|\bspeak|\bdialogue\b|\blip", re.I)


def prompt_lint(shot, pr, assets):
    """檢查 prompt 有沒有違反規則，回傳問題清單（空的＝沒問題）"""
    issues = []
    allpics = set(assets.get("pictures", {})) - set((assets.get("pose_refs") or {}).keys())
    auds = set(assets.get("audios", {}))
    vids = set(assets.get("videos", {}))
    full = "\n".join(pr.get(k, "") or "" for k in SECTION_ORDER)
    sd = pr.get("subject_definitions", "") or ""
    # 1. 角色：用到的 <Subject N> 要在 subject_definitions 定義，而且對應的 Picture 要在檔案欄
    for n in sorted({int(x) for x in re.findall(r"<Subject\s+(\d+)>", full)}):
        segs = [seg for seg in re.split(r"[\n。]|(?<=\.)\s", sd) if re.search(rf"<Subject\s+{n}>", seg)]
        if not segs:
            issues.append(f"<Subject {n}> 在 prompt 裡出現，但 subject_definitions 沒有定義他；不在畫面上的角色請直接寫名字，不要用標籤")
            continue
        pics = {int(x) for seg in segs for x in re.findall(r"<(?:Picture|Image)\s+(\d+)>", seg)}
        if not pics and not re.search(r"場景|環境|房間|客廳|scene|environment|room", " ".join(segs), re.I):
            issues.append(f"<Subject {n}> 沒有對應的設定圖（Picture）：檔案欄沒有他的圖，代表他不在畫面上，不要讓他入鏡")
        bad = [m for m in pics if m not in allpics]
        if bad:
            issues.append(f"<Subject {n}> 對應的 Picture {bad} 不在檔案欄：這個角色不在畫面上，不要讓他入鏡")
    # 1b. 鏡位欄提到的角色，檔案欄要有他的設定圖
    cam = re.sub(r"(?m)^\s*位置[：:].*$", "", shot.get("camera") or "")   # 「位置：」那行講的是房間，不是角色
    if cam.strip():
        files_txt = " ".join(str(shot.get(k) or "") for k in ("files_text", "pics_text"))
        # 只算角色：「場景設定」資料夾裡的 客廳設定檔 這類是場景，不算
        names = {next((f.stem[: -len(k)] for k in CHARACTER_KEYWORDS if f.stem.endswith(k)), None)
                 for f in project_files() if "場景" not in f.parent.name}
        for name in sorted(x for x in names if x):
            if name in cam and not any(name + k in files_txt for k in CHARACTER_KEYWORDS):
                issues.append(f"分鏡表鏡位欄提到「{name}」，但檔案欄沒有{name}的設定圖：{name}要入鏡就補設定圖，不入鏡就把鏡位欄改掉")
    # 2. 標籤
    if re.search(r"<\s*Image\s+\d+\s*>", full):
        issues.append("用了 <Image N> 標籤，請改成 <Picture N>")
    auto_free = re.sub(r"(?m)^.*(同一個角色的.*圖,外觀與所有特徵照|只是麻將牌面樣式參考|的最後一格畫面,這一鏡的第一格).*$", "", full)   # 程式自動帶入的參考圖說明不算
    for m in sorted({int(x) for x in re.findall(r"<Picture\s+(\d+)>", auto_free)}):
        if m not in allpics:
            issues.append(f"引用了 <Picture {m}>，但檔案欄沒有這張圖")
    for m in sorted({int(x) for x in re.findall(r"<Audio\s+(\d+)>", full)}):
        if m not in auds:
            issues.append(f"引用了 <Audio {m}>，但檔案欄沒有這段聲音")
    if re.search(r"<Video\s+1>", full) and 1 not in vids:
        issues.append("引用了 <Video 1>，但檔案欄沒有木偶人影片")
    # 3. 第 5 欄不寫人聲
    snd = pr.get("overall_soundscape", "") or ""
    hit = _VOICE_WORDS.findall(snd)
    if hit:
        issues.append(f"overall_soundscape 出現人聲相關字眼（{'、'.join(sorted(set(h.strip() for h in hit)))}）：第 5 欄只寫環境音與物品音效")
    # 4. 時間軸
    dd = pr.get("detailed_description", "") or ""
    segs = sorted((float(m.group(1)), float(m.group(2))) for m in _TS.finditer(dd))
    secs = dialogue_timing(dict(shot, prompt=pr))[1] or shot.get("seconds") or 0
    if segs:
        if secs and segs[-1][1] > secs + 0.01:
            issues.append(f"時間軸寫到 {segs[-1][1]:g} 秒，超過影片長度 {secs} 秒")
        if segs[0][0] > 0.01:
            issues.append(f"時間軸從 {segs[0][0]:g} 秒才開始，0 秒起的那段漏了")
        for (a1, b1), (a2, b2) in zip(segs, segs[1:]):
            if a2 > b1 + 0.01:
                issues.append(f"時間軸 {b1:g}～{a2:g} 秒漏了一段")
    # 5. 聲音參考只寫在 subject_definitions
    if re.search(r"voice references?\s*:|voice matches|的聲音參考\s*<Audio", dd, re.I):
        issues.append("detailed_description 有聲音參考那一行：聲音參考只寫在 subject_definitions")
    # 5b. 台詞 </d> 後面要有「.」
    if re.search(r"</s?d>(?!\s*\.)", pr.get("detailed_description", "") or ""):
        issues.append("台詞 </d> 後面少了英文句點「.」（生成時程式會自動補）")
    # 6. limit 格式
    for line in (pr.get("retention_analysis", "") or "").splitlines():
        if re.match(r"^\s*[^\s:：<]{0,8}限制\s*[:：]", line):
            issues.append(f"retention_analysis 有「{line.strip()[:20]}…」這種中文限制標題：要當負面提示詞請寫成「limit: 項目, 項目」")
    # 6b. 標點與排版：不可有分號、不用「-」項目符號；全形標點建議改英文半形（台詞 <d> 內不檢查）
    body_p = re.sub(r"<s?d>.*?</s?d>", "", full, flags=re.S)
    if re.search(r"[;；]", body_p):
        issues.append(f"有分號 {len(re.findall(r'[;；]', body_p))} 個：全形與半形分號都不可以用，改成 , 或 . 並把不同的事分行寫")
    nb = [l.strip()[:20] for l in body_p.splitlines() if re.match(r"^\s*[-－–•]\s", l)]
    if nb:
        issues.append(f"有 {len(nb)} 行用「-」項目符號開頭（例如「{nb[0]}…」）：不用項目符號，一行寫一件事")
    sd_free = "\n".join(l for l in body_p.splitlines() if not l.lstrip().startswith("<Subject") or "（" not in l)
    fw = len(re.findall(r"[，。、]", sd_free))
    if fw:
        issues.append(f"有全形標點 {fw} 個（，。、）：標點只用英文半形 , . ? ! &")
    # 7. 語言
    if PROMPT_LANGUAGE.startswith("繁") or PROMPT_LANGUAGE.startswith("中"):
        body = "\n".join(l for l in full.splitlines() if not re.match(r"^\s*limit\s*:", l, re.I) and "→" not in l)
        body = re.sub(r"<s?d>.*?</s?d>|<[^>]+>", "", body)
        cjk = len(re.findall(r"[\u4e00-\u9fff]", body))
        eng = len(re.findall(r"[A-Za-z]+", body))
        if eng > 40 and cjk < eng:
            issues.append("內容大部分是英文：請改用繁體中文（段落標題、標籤、limit 行、色塊對應維持英文）")
    elif PROMPT_LANGUAGE.startswith("英"):
        body = "\n".join(l for l in full.splitlines() if not re.match(r"^\s*limit\s*:", l, re.I))
        body = re.sub(r"<s?d>.*?</s?d>|<[^>]+>|（[^）]*）", "", body)
        cjk = len(re.findall(r"[\u4e00-\u9fff]", body))
        if cjk > 20:
            issues.append(f"描述裡還有 {cjk} 個中文字：描述一律用英文，只有台詞 <d>[中文]…</d> 裡用中文")
    return issues


def cmd_cwrite(shots, st, targets):
    """Claude 照最新規則重寫指定鏡次的 prompt（舊的分鏡表先備份；定稿的不動）"""
    if not PROMPT_WRITER:
        print("PROMPT_WRITER 沒開，Claude 不能寫 prompt")
        return
    try:
        sb = find_storyboard()
        shutil.copy2(sb, backup_path(sb, f"{Path(sb).stem}_備份_Claude重寫前_{time.strftime('%Y%m%d_%H%M%S')}{Path(sb).suffix}"))
    except Exception as e:
        print(f"（分鏡表備份失敗：{e}）")
    done = 0
    for s in shots:
        if targets and s["id"] not in targets:
            continue
        r = st.get(s["id"], {})
        if r.get("status") == "定稿":
            print(f"略過 {s['id']}：已定稿")
            continue
        a = resolve_assets(s)
        if a["missing"]:
            print(f"略過 {s['id']}：缺素材（{'、'.join(a['missing'])}）")
            continue
        print(f"\n▶ {s['id']}：Claude 重寫 prompt…", flush=True)
        if claude_write_prompt(s, a, shots):
            st.setdefault(s["id"], {})["story_src"] = story_src(s)
            save_state(st)
            done += 1
    print(f"\n完成：Claude 重寫了 {done} 鏡的 prompt（本機與雲端分鏡表都已更新）")


def claude_write_prompt(shot, assets, shots):
    skill = Path(SKILL_FILE).read_text(encoding="utf-8", errors="replace") if Path(SKILL_FILE).exists() else ""
    story = "\n".join(f"- {x['id']}（{x['seconds']}秒）{x.get('theme', '')}：{x.get('story') or x['action']}" for x in shots)
    idx = next((i for i, x in enumerate(shots) if x["id"] == shot["id"]), 0)
    prev = next((x for x in reversed(shots[:idx]) if not prompt_empty(x)), None)
    prev_txt = "\n\n".join(f"{k}:\n{prev['prompt'].get(k, '')}" for k in SECTION_ORDER) if prev else "（沒有）"
    files = "\n".join([f"- <Picture {n}>：{p}" for n, p in sorted(assets["pictures"].items())]
                      + [f"- <Video {n}>：{p}" for n, p in sorted(assets["videos"].items())]
                      + [f"- <Audio {n}>：{p.name}" for n, p in sorted(assets.get("audios", {}).items())])
    ref = ref_video_sheet(shot, assets)
    ref_line = f"- 木偶人參考影片抽出的 12 格縮圖（看運鏡與走位用）：{ref}" if ref else ""
    sup = "\n".join(char_supplement_lines(assets)) or "無"
    prompt = f"""你是 AI 短劇的分鏡提示詞撰寫者。請替【{shot['id']}】寫出送進 MiniMax H3 影片模型的六段提示詞。
請先用 Read 工具實際看過下面列出的圖片（角色設定圖、場景圖、鏡位圖、木偶人縮圖），再依實際畫面撰寫；不要修改任何檔案。

【技能規則（shortstory-maker，必須遵守）】
{skill}

【程式規則（與技能衝突時以此為準）】
{PY_RULES}
語言：六個段落的內容一律用 {PROMPT_LANGUAGE} 撰寫，只有台詞 <d>[中文]…</d> 裡用中文（段落標題、<Subject N> 等標籤、時間軸「0-1s:」、limit 行與色塊對應維持英文，subject_definitions 可照規定括號格式）；描述正面、具體、精簡。
各區塊分工：subject_definitions 每個角色一行，只寫「<Subject N>（名字,參考：<Picture N>,外型嚴格遵循參考圖）」，有人聲參考的角色再加「,音色：<Audio N>」，例如「<Subject 1>（艾莉亞,參考：<Picture 2>,外型嚴格遵循參考圖,音色：<Audio 1>）」；不寫身分、外觀、持物、代表色（外觀一律嚴格照參考圖，色塊對應只放在 retention_analysis 最後），不寫動作與限制；summary 先用 1～2 句寫分鏡表的「劇情與動作說明」（誰、做什麼、情緒與結果），接著光線 1 句、景深 1 句，不寫景別、構圖、鏡位圖、人物在畫面哪一邊、秒數、參考圖用法、限制；retention_analysis 寫景別構圖與參考圖怎麼用（構圖以分鏡表「鏡位」欄為準；有 <Video 1> 的 v2v 鏡頭，木偶人影片只管人物走位與動作（影片裡攝影機固定），寫一句「人物走位依照 <Video 1>,鏡頭為<鏡位欄的景別與運鏡>.」，運鏡照鏡位欄用文字寫，不另外描述人物位置；有鏡位圖的鏡頭寫開場畫面的場景、構圖、人物在畫面的位置（鏡位圖只是開場構圖與站位參考，不寫固定構圖、固定機位、固定鏡頭、static shot，運鏡依「鏡位」欄，鏡位欄沒寫運鏡就交給模型），直接寫實際用哪一張，不寫「若有…若無…」二選一）與整段要保持不變的東西，最後放色塊對應與 limit 行，不寫動作過程；detailed_description 用時間軸逐段寫動作、表情、台詞、反應，時間軸剛好涵蓋影片秒數（不超過、不漏段）；overall_soundscape 只寫環境音與物品音效（例如牌碰撞、椅子聲），不寫角色發出的聲音（笑聲、呼吸、驚呼等交給模型判斷）；non_diegetic_music 預設 None。標籤只用 <Picture N>，不用 <Image N>。給模型留空間，不要過度描述。每件事只寫在一個段落：誰、參考圖、音色只在 subject_definitions；劇情 1～2 句、光線、景深只在 summary；站位、構圖、保留程度、色塊對應、limit 只在 retention_analysis；動作、持物、表情、台詞、時間只在 detailed_description。同一件事換了說法寫在別的段落也算重複，寫完要自己逐段檢查並刪掉，只留在規定的段落。時間軸第一段的長度依動作需要決定，不要把進場、拔槍這類動作硬塞在 0-1s 裡，每個主要動作至少給 2.5 秒。入鏡角色以檔案欄與鏡位圖為準：檔案欄沒有某角色的設定圖、鏡位圖也沒有他的色塊，他就不在這個畫面裡——即使台詞提到他、對他說話，也不要讓他入鏡、不要寫他的位置或反應（動物角色「被搭話就轉頭反應」只適用於有入鏡的時候）。不在畫面上的角色不用 <Subject N> 標籤稱呼，直接寫名字（例如「調侃老王請吃宵夜」），也不要在 subject_definitions 定義他。結尾停留：這一鏡的結尾是表情或反應（例如忍笑、故作嚴肅、驚訝、得意）時，讓表情停留 1～2 秒（秒數由分鏡表決定，不要自己改秒數）。寫法：說台詞的那段秒數剛好夠說完就好（一句短台詞約 2 秒）；台詞以「</d>.」結尾，同一段 </d>. 後面不接任何字（後面的字會被唸出來）；說完後的反應（閉唇淺笑、瞥向某人、抬下巴）寫在下一個時間段；沒有台詞的秒數要寫滿畫面裡的動作與表情，不留空檔，否則模型會自己補話；不寫否定句（「還沒有人說話」「沒有人開口」「不再說話」、nobody speaks 都不寫），改寫狀態（lips sealed、silent、holds still）；有台詞而且畫面上有兩個以上的人時：同一個時間段裡先寫聽的人（只寫他在做什麼，句尾一次 lips sealed），再寫說話者，說話者用畫面位置加一個最明顯的外觀特徵標明，接「(SN) says＋語氣: <d>[中文]台詞</d>.」，例如「1.0-3.5s: <Subject 2>, back to camera, stays still with lips sealed. The silver-haired <Subject 1> on the left (S1) says coldly: <d>[中文]站住,東西留下!</d>.」；不要用「兩人」「所有人」（both, everyone）把說話者和聽的人寫在同一句；非說話者盡量安排背對鏡頭、側臉偏開、在前景虛焦或畫面很小；非說話者盡量安排側臉、低頭或背對鏡頭；有出牌、拿牌動作的鏡次：明寫除了正在打出的那一張牌之外，所有牌牆與既有棄牌的位置、排列與形狀全程靜止不動；打出的牌用正面描述（與桌上其他麻將同尺寸、四角方正的長方體，背面朝下、牌面朝上）；落點選空的絨布，避開桌心印花與其他牌；手從牌牆上方經過、平放後收手，不寫拋出、滑出；limit 不寫形狀的相反詞（例如圓形、圓盤），limit 和正文在同一個框裡，寫了反而容易被畫出來；所有動物角色（老王和之後出現的每一隻貓）都一定要擬人化：外型保持真實的貓（真實毛色、貓臉、折耳貼頭、不穿衣服），表情和肢體擬人而且可以誇張——表情如得意的嘴角微翹、壞笑、瞇眼斜睨、翻白眼、無奈、心虛偷瞄、驚呆張嘴；肢體如用前掌托下巴、雙掌抱胸、攤開前掌、拍桌、搖頭嘆氣、用掌摀臉、比讚；有人對牠說話就轉頭看向對方並做出擬人反應。只限制兩件事：嘴巴是貓嘴，不畫人類的嘴唇和牙齒；折耳貓的耳朵一直貼頭，不寫耳朵動作。不要寫 Do not anthropomorphize 或 non-anthropomorphic。
光線與景深寫在 summary：summary 依序寫劇情動作 1～2 句、光線 1 句、景深 1 句（例如「右側窗外透入傍晚 18:30 琥珀色夕陽,室內已開燈.」「焦點在 <Subject 1> 與熱菜上,後方廚房走道柔和虛化.」）。光線方向、顏色與時段要跟 <Picture 1> 和劇情時間一致，景深依景別決定；光線來自場景圖，不沿用木偶人或白膜的灰色打光。retention_analysis 不寫光線與景深。鏡頭中途光線有變化（開燈、手機螢幕亮起照亮臉）時，才另外寫進 detailed_description 對應的時間段。風格設定檔只放畫風，不寫光線與景深。
標點與排版：prompt 的敘述用英文（台詞 <d> 裡用中文），標點只用英文半形 , . ? ! &（列舉用 &，例如「銀白短髮&細金邊老花眼鏡」；句子之間用 .）。全形與半形分號都不可以用；不用「-」項目符號，一行寫一件事；同一件事只寫一次，不要用分號或逗號把不同的事接在同一句後面。例外（維持原樣）：段落標題與時間軸的冒號（summary:、0-1s:）、<Subject N> 等標籤、色塊對應的 →、subject_definitions 的括號（老翰,…,參考：<Picture 2>）、<d>[中文]台詞</d> 裡台詞本身的中文標點與「…」「...」、畫面上必須出現的文字用的引號。
多物件拼貼參考圖：參考圖是拼了多個物件的拼貼圖（例如 餐廳物件外觀.png）時，在 retention_analysis 用「圖中位置＋名稱＋外觀特徵」逐一點名這鏡畫面裡會出現的物件，並加一行「<Picture N> 只參考物件外觀,不把它的排版&文字說明&白色背景畫進畫面.」；物件顏色以參考圖為準，不另外指定；連續鏡的物件數量與擺放位置要一致。
另外：想避免的畫面瑕疵優先用正面描述寫進正文（例如「牌身尺寸與桌上其他麻將一致」「其他人全程閉唇」「折耳全程貼頭」），寫出想要的樣子。只有這幾種情況可以在 limit 行加防錯詞（英文、簡短、只列不要的東西，照技能第四章）：飛劍、光波等特效或懸浮道具的鏡頭加 extra arm, three hands, duplicate limbs, kitchen knife, hand holding blade；有木偶人鏡位圖的鏡頭加 3D mannequin, extra people, extra background person, background silhouettes；容易重複或變大的小道具（蛋、粉包、蔥花等）加對應防錯詞（例如 extra eggs, giant scallion）；85mm 局部特寫加 extra people, extra faces。其他畫面瑕疵不新增 limit 項目；原有的 limit 行保持原樣，不寫中文「限制：」段落；
但技能要求的句子要保留（例如色塊對應 purple → <Subject 2> 這類定位句、v2v 鏡頭的「人物走位依照 <Video 1>,鏡頭為<鏡位欄的景別與運鏡>.」）。
角色補充（程式會自動附加，不用寫進去，但描述不可與它矛盾）：{sup}
專案統一畫面風格（程式會自動加在 summary 開頭，不用重複寫，但所有描述都必須符合這個風格）：{project_style() or '未設定'}

【整部短片的分鏡】
{story}

【這一鏡：{shot['id']}，{shot['seconds']} 秒，主題：{shot.get('theme', '')}】
動作說明（改寫 Prompt 必須完整對應，不能漏掉關鍵動作與道具狀態）：{shot['action']}{story_line(shot)}
鏡位（分鏡表）：{shot.get('camera') or '未填'}
對話台詞：{shot['dialogue_raw'] or '無'}
{os_prompt_note(shot)}沒有台詞的鏡頭（對話台詞欄是「無」，只有旁白／OS 也算沒有台詞）：limit: 行一定要加上 human voice, speech, talking（無人聲）。
動作要寫得詳細：木偶人只有開場鏡位圖、沒有動作影片，畫面中途的每個動作都要在 detailed_description 寫清楚：誰、用哪個身體部位、往哪個方向（畫面左右、朝向誰或哪個物件）、從哪裡移動到哪裡、走幾步、速度與力道、手和道具怎麼接觸、動作結束時停在什麼姿勢；轉身要寫轉向哪一邊，走位要寫相對家具的位置（例如走到丹爐左側）。每個主要動作仍至少 2.5 秒，同一件事只寫一處。
聽的人的嘴巴少寫：有台詞的鏡頭，聽的人每個時間段寫一次「lips sealed, chin still」（嘴唇閉著、下巴不動，兩個都要寫，只寫一次），不要再重複描寫他的嘴唇、下巴、jaw；其餘字數寫他看向哪裡、手在做什麼、身體姿勢（一直描述嘴，模型反而容易去動它）。
技能第四章（防多出人影、多手、道具失控）：a. 一鏡只做一個特效動作（飛劍、結印、施法），不要同時要求喊台詞＋右手結印＋左手施法；分鏡真的要求兩個特效時，動作錯開時間寫，並在 rule_conflicts 註明建議拆鏡。b. 飛劍、光波、懸浮物在動的時候，施術者的身體與手勢寫成靜止錨點（例如 holding body and right sword-finger pose completely stationary as a static anchor），另一手垂放貼身不動（例如 keeping left hand hanging motionless at his side）。c. 不寫「從腰間自己飛出來」這類沒有接觸的起手：開場就讓特效道具已經發光懸浮在目標上方（例如 already hovering glowing in midair above ... with glowing silver energy trails）。d. summary、retention_analysis、detailed_description 不寫任何畫面裡不該出現的人（連 no patrol disciple、unseen patrol 都不寫），只描述空蕩的環境（例如 empty moonlit stone path、empty courtyard）。e. 有木偶人鏡位圖的鏡頭，retention_analysis 寫「<Subject …> completely replace the solid-color proxy figures in <Picture N>, no proxy figures remain and all other areas stay empty.」。f. 容易重複或變大的小道具要鎖死數量與尺寸（例如 Only one spirit egg exists in frame、a tiny 1 cm chopped green scallion bit）。g. 還沒生火、只有月光冷色調的鏡頭，在 retention_analysis 加一行「style-off: smoke, candlelight」（程式會把這鏡 Visual style 裡的煙霧與燭光拿掉，這行不會送出）。
時間分配：台詞照上面的時間區間（已照每秒 {SPEECH_CHARS_PER_SEC:g} 字、標點也算的語速檢查過）；每個主要動作至少給 {ACTION_MIN_SEC:g} 秒，把動作做完整；時間軸剛好涵蓋 {shot['seconds']} 秒。
分鏡表列的檔案：
{shot.get('files_text', '')}
實際檔案位置（請用 Read 看圖）：
{files}
{ref_line}

【前一鏡的提示詞（保持角色描述與風格一致）】
{prev_txt}

只輸出一個 JSON 物件，不要任何其他文字，鍵為：subject_definitions、summary、retention_analysis、detailed_description、overall_soundscape、non_diegetic_music（值皆為字串），
以及 notes（字串陣列，用繁體中文寫你看圖後的判斷或需要使用者注意的地方，例如素材與劇情不符）。"""
    dirs = {PROJECT} | {p.parent for p in assets["pictures"].values()} | {p.parent for p in assets["videos"].values()}
    if ref:
        dirs.add(ref.parent)
    print(f"  {shot['id']} 的 prompt 是空白，請 Claude 撰寫…", flush=True)
    res, err = _claude_json(prompt, sorted(dirs))
    if res is None:
        print(f"  ✗ Claude 撰寫失敗：{err}")
        return False
    new = {k: (res.get(k) or "").strip() for k in SECTION_ORDER}
    if not new["summary"] or not new["detailed_description"]:
        print("  ✗ Claude 撰寫的內容不完整，不採用")
        return False
    issues = prompt_lint(shot, new, assets)
    if issues:
        print("  程式檢查發現問題，請 Claude 再修一次：\n" + "\n".join(f"    - {x}" for x in issues))
        draft = "\n\n".join(f"{k}:\n{new[k] or 'None'}" for k in SECTION_ORDER)
        res2, err2 = _claude_json(prompt + f"\n\n【你剛寫的版本】\n{draft}\n\n【程式檢查發現的問題（必須修正，其他內容不要動）】\n"
                                  + "\n".join(f"- {x}" for x in issues), sorted(dirs))
        if res2:
            new2 = {k: (res2.get(k) or "").strip() for k in SECTION_ORDER}
            if new2["summary"] and new2["detailed_description"]:
                new, res = new2, res2
        left = prompt_lint(shot, new, assets)
        if left:
            print("  ⚠ 修正後仍有問題（照用，請你留意）：\n" + "\n".join(f"    - {x}" for x in left))
    text = "\n\n".join(f"{k}:\n{new[k] or 'None'}" for k in SECTION_ORDER)
    shot["prompt"].update(new)
    for n in res.get("notes") or []:
        print(f"    ・{n}")
    log = PROJECT / REVIEW_FOLDER / f"{shot['id']}_Claude撰寫_{time.strftime('%Y%m%d_%H%M')}.txt"
    log.parent.mkdir(exist_ok=True)
    log.write_text(text + "\n\n# 備註\n" + "\n".join(res.get("notes") or []), encoding="utf-8")
    if CLOUD_SYNC:
        try:
            cloud_write_prompt(shot["id"], text)
        except Exception as e:
            print(f"  寫回雲端失敗：{e}")
    write_prompt_to_storyboard(shot["id"], text)
    print(f"  Claude 已寫好 {shot['id']} 的 prompt（存檔：{log.name}）")
    return True


def cmd_check(shots):
    print(f"專案：{PROJECT}")
    ok_all = True
    for s in shots:
        a = resolve_assets(s)
        cam = "有" if any(p.stem in shot_file_names(s["id"]) for p in a["pictures"].values()) else "—"
        vid = a["videos"][1].name if a["videos"] else "—"
        sec_ok = s["seconds"] is not None and MIN_SECONDS <= s["seconds"]
        flag = "OK" if not a["missing"] and sec_ok else "缺"
        ok_all &= flag == "OK"
        pics = ",".join(f"P{n}" for n in sorted(a["pictures"]))
        plan = audio_plan(a)
        aud = ",".join(f"A{n}" for n in sorted(plan)) or "—"
        print(f"[{flag}] {s['id']:<8} {s['seconds']}秒  鏡位圖:{cam}  影片:{vid}  圖片槽:{pics}  聲音槽:{aud}")
        _sh, _sec = dialogue_timing(s)
        p1 = a["pictures"].get(1)
        if p1 and _sec > LONG_SHOT_WARN_SEC and any(k in p1.name for k in LONG_SHOT_KEYWORDS):
            print(f"        ⚠ 實際生成 {_sec} 秒，超過 {LONG_SHOT_WARN_SEC} 秒：麻將桌這類細節多的鏡頭越長越容易走樣（牌亂跳、變色），建議拆成兩鏡")
        if _sec != s["seconds"] or _sh:
            print(f"        台詞前後各留 {DIALOGUE_LEAD_SEC:g} 秒：實際生成 {_sec} 秒" + (f"，時間軸整體往後挪 {_sh:g} 秒" if _sh else ""))
        if prompt_empty(s):
            print("        prompt 空白：" + ("生成時由 Claude 撰寫" if PROMPT_WRITER else "會被略過"))
        for n in sorted(a["pictures"]):
            p = a["pictures"][n]
            kind = "場景圖" if n == 1 else ("鏡位圖" if p.stem in shot_file_names(s["id"]) else "角色圖")
            print(f"        Picture {n}：{kind} {p.relative_to(PROJECT)}")
        for n, (d, use) in sorted(plan.items()):
            p = a["audios"][n]
            note = f"，總長超過 {AUDIO_TOTAL_MAX:g} 秒，送進 ComfyUI 時裁成前 {use:g} 秒" if use else ""
            if d and d < AUDIO_MIN:
                note += f"，⚠ 短於 {AUDIO_MIN:g} 秒（H3 規格每段 2～15 秒）"
            print(f"        Audio {n}：{p.name} {d:.1f} 秒{note}")
        for m in a["missing"]:
            print(f"        缺少 {m}")
        colors = sorted({w.lower() for k in ("summary", "detailed_description")
                         for w in re.findall(r"\b(purple|yellow|red|blue)\b(?!\s+(?:dragon|felt|tile))",
                                             s["prompt"].get(k, ""), flags=re.I)})
        if colors and cam != "—" or colors and a["videos"]:   # 只有用到木偶人鏡位圖／影片才有串色風險
            print(f"        ⚠ summary/detailed_description 出現色塊顏色詞 {colors}，容易串色（違反防串色規則）")
        if not sec_ok:
            print(f"        秒數至少 {MIN_SECONDS} 秒")
        elif s["seconds"] > MAX_SECONDS:
            print(f"        ⚠ {s['seconds']} 秒，超過 {MAX_SECONDS} 秒 {s['seconds'] - MAX_SECONDS} 秒（照樣生成，生成時間會變長）")
        if not prompt_empty(s):
            for x in prompt_lint(s, s["prompt"], a):
                print(f"        ⚠ prompt：{x}")
    return ok_all


def cmd_status(shots, st):
    for s in shots:
        r = st.get(s["id"], {})
        vers = r.get("versions", [])
        last = vers[-1] if vers else None
        print(f"{s['id']:<8} 狀態:{r.get('status', '未生成'):<6} 版本數:{len(vers)}"
              + (f"  最新:{last['ver']} {Path(last['file']).name if last.get('file') else ''}" if last else ""))
        if r.get("status") == "定稿":
            continue
        for x in r.get("layout_notes", []):
            print(f"          △ 鏡位：{x}")


def cmd_approve(targets, st):
    """定稿（不審片）：可寫 鏡02_1:v29 或 02_1_v29；紀錄裡沒有的版本會到 output 找同名影片補登後直接定稿"""
    dst_dir = PROJECT / APPROVED_FOLDER
    dst_dir.mkdir(exist_ok=True)
    for t in targets:
        sid, _, ver = norm_shot(t).partition(":")
        r = st.get(sid)
        if (not r or not r.get("versions")) and ver and Path(ver).suffix.lower() in VID_EXT:
            r = st.setdefault(sid, {})                 # 從沒用 py 生成過的鏡次，也能直接用自己生成的影片定稿
            r.setdefault("versions", [])
        if not r or not r.get("versions") and not (ver and Path(ver).suffix.lower() in VID_EXT):
            print(f"{sid}：沒有生成紀錄")
            continue
        if ver and Path(ver).suffix.lower() in VID_EXT:
            # 自己生成、檔名不照規則的影片：寫 鏡00_5:檔名.mp4，到常用資料夾找這個檔名（忽略空白）
            want = re.sub(r"\s+", "", ver).lower()
            dirs = approve_search_dirs()
            hits = [f for d in dirs if d.is_dir() for f in d.iterdir()
                    if f.is_file() and re.sub(r"\s+", "", f.name).lower() == want]
            if not hits:
                print(f"{sid}：在 {'、'.join(str(d) for d in dirs)} 都找不到 {ver}")
                if not r.get("versions"):
                    st.pop(sid, None)
                continue
            f = max(hits, key=lambda x: x.stat().st_mtime)
            nv = f"v{len(r['versions']) + 1}"
            v = {"ver": nv, "seed": None, "file": str(f), "sheet": "", "adopted": True, "manual_pick": True,
                 "source_name": f.name, "time": time.strftime("%Y-%m-%d %H:%M")}
            r["versions"].append(v)
            print(f"{sid}：補登你自己生成的 {f.name}（記為 {nv}），直接定稿、不審片")
            move_to_approved(sid, v, r)
            continue
        v = next((x for x in r["versions"] if x["ver"] == ver), None) if ver else r["versions"][-1]
        if ver and (not v or not v.get("file") or not Path(v["file"]).exists()):
            # 紀錄裡沒有（例如在 ComfyUI 手動跑的）：到 output\H3、720p、審片、待剪接 找檔名含「鏡次_版本」的影片，補登後直接定稿
            dirs = [COMFY / "output" / OUTPUT_SUBFOLDER, Path(FAILED_720_DIR), PROJECT / REVIEW_FOLDER, PROJECT / APPROVED_FOLDER]
            hits = [f for d in dirs if d.is_dir() for pat in (f"*{sid}_{ver}.mp4", f"*{sid}_{ver}_*.mp4") for f in d.glob(pat)]
            if hits:
                f = max(hits, key=lambda x: x.stat().st_mtime)
                nv = f"v{len(r['versions']) + 1}"
                v = {"ver": nv, "seed": None, "file": str(f), "sheet": "", "adopted": True, "manual_pick": True,
                     "time": time.strftime("%Y-%m-%d %H:%M")}
                r["versions"].append(v)
                print(f"{sid}：補登 {f.name}（記為 {nv}），直接定稿、不審片")
        if not v or not v.get("file") or not Path(v["file"]).exists():
            print(f"{sid}：找不到版本 {ver or '最新'} 的影片檔")
            continue
        if (v.get("review") or {}).get("verdict") == "redo":
            why = input(f"  {sid} {v['ver']} 審片沒通過，你覺得可以的原因（Enter 略過）：").strip()
            log_user_verdict(sid, v, "審片打回，使用者覺得可以並定稿", why)
        move_to_approved(sid, v, r)
    save_state(st)


def approve_search_dirs():
    """定稿時找「自己生成的影片」的資料夾"""
    return [PROJECT / APPROVED_FOLDER, PROJECT / REVIEW_FOLDER, COMFY / "output" / OUTPUT_SUBFOLDER,
            COMFY / "output" / "video", Path(FAILED_720_DIR)]


OFFSCREEN_FX = {   # 依「從哪裡傳出」套聲音效果（ffmpeg 濾鏡）；錄音／擴音的聲音跟本人不同：窄頻、壓縮、一點失真與房間回音
    "手機": "highpass=f=350,lowpass=f=3400,acompressor=threshold=-20dB:ratio=4:attack=5:release=80,acrusher=bits=12:mode=log:aa=1:mix=0.12,aecho=0.8:0.5:14:0.18,volume=0.85",
    "電話": "highpass=f=350,lowpass=f=3400,acompressor=threshold=-20dB:ratio=4:attack=5:release=80,acrusher=bits=12:mode=log:aa=1:mix=0.12,aecho=0.8:0.5:14:0.18,volume=0.85",
    "廣播": "highpass=f=250,lowpass=f=5000,acompressor=threshold=-18dB:ratio=3,aecho=0.8:0.6:60:0.3,volume=0.8",
    "電視": "highpass=f=150,lowpass=f=7000,acompressor=threshold=-18dB:ratio=3,aecho=0.8:0.5:30:0.2,volume=0.8",
    "門外": "lowpass=f=1800,volume=0.6,aecho=0.8:0.6:40:0.3",
    "心": "aecho=0.8:0.4:30:0.12,volume=0.95",          # 內心話：原聲，只加一點空間感
    "內心": "aecho=0.8:0.4:30:0.12,volume=0.95",
}
OFFSCREEN_FX_DEFAULT = "highpass=f=300,lowpass=f=4000,acompressor=threshold=-20dB:ratio=3,volume=0.85"


def _has_audio(ff, path):
    r = subprocess.run([ff, "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return "Audio:" in (r.stderr or "")


TTS_TEMPERATURE = 0.6     # Qwen3-TTS 隨機性（原本 0.9；越高越容易漏字、尾巴亂念）


def _tts_clone(name, text, ref, out_wav):
    """Qwen3-TTS VoiceClone：照 角色名_人聲 的聲音念 text（有同名 .txt 就當參考文字，沒有就只用聲紋）"""
    ref_txt = ref.with_suffix(".txt")
    ref_text = ref_txt.read_text(encoding="utf-8").strip() if ref_txt.exists() else ""
    prefix = f"TTS通用/{project_label()}_{name}_畫外音_{int(time.time())}"
    wf = {"1": {"class_type": "LoadAudio", "inputs": {"audio": stage_to_input(ref)}},
          "2": {"class_type": "FB_Qwen3TTSVoiceClone", "inputs": {
              "target_text": text, "model_choice": "1.7B", "device": "auto", "precision": "bf16", "language": "Chinese",
              "ref_audio": ["1", 0], "ref_text": ref_text, "seed": random.randint(1, 2 ** 31), "max_new_tokens": 2048,
              "top_p": 0.8, "top_k": 20, "temperature": TTS_TEMPERATURE, "repetition_penalty": 1.05, "x_vector_only": not ref_text,
              "instruct": "", "attention": "auto", "unload_model_after_generate": True}},   # 用完就卸載，不佔 H3 的顯存
          "3": {"class_type": "SaveAudio", "inputs": {"filename_prefix": prefix, "audio": ["2", 0]}}}
    run_prompt(wf)
    folder = COMFY / "output" / Path(prefix).parent
    hits = sorted(folder.glob(Path(prefix).name + "*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not hits:
        raise RuntimeError(f"TTS 完成但找不到輸出：{prefix}")
    subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(hits[0]), "-ac", "1", "-ar", "48000", str(out_wav)], check=True)
    return out_wav


def add_offscreen_audio(sid, video, lines, r=None):
    """定稿影片配上畫外音：TTS（照人聲參考）→ 手機／錄音效果 → 依時間軸混進影片。回傳缺人聲參考的角色"""
    ff = find_ffmpeg()
    if not ff:
        print("  （找不到 ffmpeg，畫外音沒配上）")
        return [x["name"] for x in lines]
    video = Path(video)
    dst_dir = video.parent
    missing, parts = [], []
    for i, x in enumerate(lines, 1):
        ref = find_file(lambda p, st=x["name"] + VOICE_SUFFIX: p.stem == st, AUD_EXT)
        if not ref:
            missing.append(x["name"])
            continue
        if not comfy_alive():
            print("  ComfyUI 沒開，畫外音先不配（之後用功能表 22 補做）")
            missing.append(x["name"])
            continue
        raw = dst_dir / f"{sid}_畫外音{i}_{x['name']}_原聲.wav"
        print(f"  畫外音：用 {ref.name} 的聲音念「{x['text']}」…", flush=True)
        _tts_clone(x["name"], x["text"], Path(ref), raw)
        fx = next((v for k, v in OFFSCREEN_FX.items() if k in x["source"]), OFFSCREEN_FX_DEFAULT)
        dur, span = media_seconds(raw) or 0, max(0.5, x["end"] - x["start"])
        if dur > span + 0.3 and dur / span <= 1.3:            # 稍微超出時間段 → 小幅加快塞進去
            fx = f"atempo={dur / span:.3f}," + fx
        elif dur > span + 0.3:
            print(f"  ⚠ 畫外音 {dur:.1f} 秒，比時間段 {span:g} 秒長很多，會延續到後面（剪接時可以調）")
        proc = dst_dir / f"{sid}_畫外音{i}_{x['name']}.wav"
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(raw), "-af", fx, "-ar", "48000", str(proc)], check=True)
        parts.append((proc, x["start"]))
    if parts:
        orig = video.with_name(f"{video.stem}_無畫外音{video.suffix}")
        if not orig.exists():
            shutil.move(str(video), str(orig))
        args = [ff, "-y", "-loglevel", "error", "-i", str(orig)] + sum([["-i", str(p)] for p, _ in parts], [])
        chains, labels = [], []
        for j, (_, st_) in enumerate(parts, 1):
            ms = int(st_ * 1000)
            chains.append(f"[{j}:a]adelay={ms}|{ms},apad[o{j}]")
            labels.append(f"[o{j}]")
        base = "[0:a]" if _has_audio(ff, orig) else ""
        n = len(parts) + (1 if base else 0)
        fc = ";".join(chains) + f";{base}{''.join(labels)}amix=inputs={n}:duration=first:dropout_transition=0:normalize=0[a]" if base \
            else ";".join(chains) + (f";{''.join(labels)}amix=inputs={len(parts)}:normalize=0[a]" if len(parts) > 1 else "") 
        out_label = "[a]" if (base or len(parts) > 1) else "[o1]"
        subprocess.run(args + ["-filter_complex", fc, "-map", "0:v", "-map", out_label, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                               "-shortest", str(video)], check=True)
        print(f"  ✓ 畫外音已混進 {video.name}（原檔留著：{orig.name}；單獨的畫外音：{', '.join(p.name for p, _ in parts)}）")
    if r is not None:
        if missing:
            r["offscreen_missing"] = sorted(set(missing))
        else:
            r.pop("offscreen_missing", None)
    if missing:
        print(f"  ⚠ 還沒配上的畫外音：{'、'.join(sorted(set(missing)))}（缺「角色名{VOICE_SUFFIX}」人聲參考就先用功能表 12、13 做，再用功能表 22 補做）")
    return missing


def cmd_offscreen(targets, st):
    """功能表 22：已定稿的鏡次補做畫外音"""
    for sid in targets:
        r = st.get(sid, {})
        v = next((x for x in reversed(r.get("versions", [])) if x.get("ver") == r.get("approved")), None)
        if r.get("status") != "定稿" or not v or not Path(v.get("file") or "").exists():
            print(f"{sid}：還沒定稿或找不到定稿影片，略過")
            continue
        lines = v.get("offscreen") or offscreen_lines(_LAST_SHOTS.get(sid))
        if not lines:
            print(f"{sid}：prompt 裡沒有畫外音")
            continue
        f = Path(v["file"])
        orig = f.with_name(f"{f.stem}_無畫外音{f.suffix}")
        if orig.exists() and f.exists():
            f.unlink()                       # 重做：從沒有畫外音的原檔開始
            shutil.move(str(orig), str(f))
        print(f"\n{sid}")
        add_offscreen_audio(sid, f, lines, r)
        save_state(st)


OS_ALL_TEMPO = 1.15       # 功能表 28／29 OS 生成的語速倍數（乾淨原聲、不加效果；1.3 太快尾巴會斷）
OS_TAIL_PAD_SEC = 1.5     # OS 音檔結尾多留幾秒空白：剪輯軟體加回音、殘響時，尾音才不會被切掉
OS_CHECK_TRIES = 3        # 每一小句最多念幾次：語音辨識跟原文差太多就重念，挑最接近的
OS_CHECK_MIN_SIM = 0.8    # 跟原文的相似度達到這個值就算念對


def _sound_units(t):
    """比對讀音用：有裝 pypinyin 就轉成不帶聲調的拼音（零食＝靈石、繁簡都一樣）；沒裝就逐字比"""
    t = _plain(t)
    try:
        from pypinyin import lazy_pinyin
        return lazy_pinyin(t)
    except Exception:
        return list(t)


def _split_os_sentences(text):
    """長句拆成小句分開念（Qwen3-TTS 句子太長時，尾巴幾個字容易亂念）；太短的小句併到前一句"""
    parts = [x.strip() for x in re.findall(r"[^。！？!?…]+[。！？!?…]*", text) if x.strip()]
    out = []
    for x in parts:
        if out and len(_plain(x)) < 6:
            out[-1] += x
        else:
            out.append(x)
    final = []
    for x in out or [text]:                 # 還是太長（超過 22 字）就在逗號再切一次
        if len(_plain(x)) <= 22:
            final.append(x)
            continue
        buf = ""
        for seg in re.findall(r"[^，,、]+[，,、]*", x):
            if buf and len(_plain(buf + seg)) > 22:
                final.append(buf)
                buf = seg
            else:
                buf += seg
        if buf:
            final.append(buf)
    return final


def _whisper_wav(wav):
    """單獨辨識一個音檔（不給原文當提示，才抓得到念錯）；失敗回傳 None"""
    ff = find_ffmpeg()
    tmp = Path(str(wav) + "_16k.wav")
    try:
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(wav), "-ac", "1", "-ar", "16000", str(tmp)], check=True)
        env = dict(os.environ, KMP_DUPLICATE_LIB_OK="TRUE", PYTHONIOENCODING="utf-8")
        r = subprocess.run([sys.executable, "-c", WHISPER_SCRIPT, str(tmp), WHISPER_MODEL, "以下是繁體中文。"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=600)
        out = (r.stdout or "").strip().splitlines()
        return json.loads(out[-1]).get("text", "") if r.returncode == 0 and out else None
    except Exception:
        return None
    finally:
        try:
            tmp.unlink()
        except Exception:
            pass


OS_ENGINE = "director"     # OS 聲音由誰生成："director"＝導演台（黑背景臉部特寫短片，只取聲音）；"tts"＝Qwen3-TTS
OS_DIR_SIZE = (512, 288)  # 導演台生成 OS 用的小尺寸（32 的倍數，越小越快；畫面不會用到）


def _director_voice(name, text, ref, out_wav, seed):
    """用導演台生成「角色對著鏡頭說這句話」的小尺寸短片，只抽出聲音存成 out_wav"""
    img = find_file(lambda p, nm=name: nm in p.stem and any(k in p.stem for k in CHARACTER_KEYWORDS), IMG_EXT)
    secs = round(0.6 + len(_plain(text)) / SPEECH_CHARS_PER_SEC + 1.2, 1)
    end = round(secs - 1.0, 1)
    pic = "ref: <Picture 1>, appearance strictly follows ref, " if img else ""
    prompt = (f"subject_definitions:\n<Subject 1> ({name}, {pic}voice: <Audio 1>)\n\n"
              "summary:\n[reference generation + audio reference] Extreme close-up of <Subject 1>'s face, front view, "
              "against a plain solid black background, soft even light on the face.\n\n"
              "retention_analysis:\nStatic locked-off camera. Only <Subject 1>'s face fills the frame, the background stays solid black.\n"
              "limit: subtitles, music, background music, extra people, sound effects\n\n"
              f"detailed_description:\n0-0.6s: <Subject 1> looks straight at the camera, lips sealed.\n"
              f"0.6-{end}s: <Subject 1> (S1) says naturally: <d>[中文]{text}</d>.\n"
              f"{end}-{secs}s: <Subject 1> holds still with lips sealed, chin still.\n\n"
              "overall_soundscape:\nComplete silence, no ambient sound.\n\nnon_diegetic_music:\nNone")
    api = director_base()
    did = next(k for k, n in api.items() if n.get("class_type") == "MiniMaxH3Director")
    d = api[did]["inputs"]
    d["width"], d["height"] = OS_DIR_SIZE
    fps = float(d.get("frame_rate") or 24)
    frames = _grid_frames(secs, fps)
    refs = ([{"index": 0, "imageFile": stage_to_input(img), "fileName": "", "type": "input", "subfolder": ""}] if img else [])
    an = stage_to_input(Path(ref))
    auds = [{"index": 0, "audioFile": an, "fileName": Path(an).name, "type": "input", "subfolder": "",
             "durationSec": media_seconds(Path(ref)) or 0}]
    try:
        old = json.loads(d.get("timeline_data") or "{}")
    except Exception:
        old = {}
    out = dict(old.get("output") or {})
    out.update(exportMode="all", audioMode="generate", continuityEnabled=False, width=OS_DIR_SIZE[0], height=OS_DIR_SIZE[1])
    task = d.get("task_type") or "r2v — 参考主体生视频(Reference to Video)"
    blank = {"videoFile": "", "fileName": "", "type": "input", "subfolder": ""}
    tl = {"version": old.get("version", 5), "editMode": "segment", "timelineMode": "prompt_batch",
          "totalFrames": frames, "frameRate": fps, "width": OS_DIR_SIZE[0], "height": OS_DIR_SIZE[1],
          "refMaxSize": d.get("ref_max_size"), "output": out, "runSelectEnabled": False, "runSelection": [],
          "gen": {"defaultFrameCount": frames},
          "global": {"taskType": task, "prompt": "", "refs": [], "refAudios": [], "refVideos": [], "commonEnabled": False,
                     "commonCollapsed": True, "referenceVideo": dict(blank), "continuousReference": False, "genImage": {"imageFile": ""}},
          "segments": [{"id": "h3batch_os", "start": 0, "length": frames, "frameCount": frames, "durationSec": secs,
                        "prompt": prompt, "negativePrompt": "", "taskType": "", "refs": refs, "refAudios": auds, "refVideos": [],
                        "genImage": {"imageFile": "", "fileName": ""}, "startImage": None, "endImage": None,
                        "continuityFromPrev": False, "refImageSize": out.get("refImageSize", "match"), "loras": [],
                        "referenceVideo": dict(blank)}]}
    prefix = f"{OUTPUT_SUBFOLDER}/OS聲音/{project_label()}_{Path(out_wav).stem}"
    d.update(timeline_data=json.dumps(tl, ensure_ascii=False), global_prompt="", seed=int(seed), total_frames=frames)
    for n in api.values():
        if n.get("class_type") == "SaveVideo":
            n["inputs"]["filename_prefix"] = prefix
    run_prompt(api)
    folder = COMFY / "output" / Path(prefix).parent
    hits = sorted(folder.glob(Path(prefix).name + "*.mp4"), key=lambda q: q.stat().st_mtime, reverse=True)
    if not hits:
        raise RuntimeError(f"導演台生成完成但找不到 {Path(prefix).name}*.mp4")
    subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(hits[0]), "-vn", "-ac", "1", "-ar", "48000", str(out_wav)], check=True)


def _os_say(name, text, ref, out_dir, tag):
    """念一小句：最多 OS_CHECK_TRIES 次，語音辨識比對原文，回傳 (最好的音檔, 相似度)"""
    import difflib
    best, best_sim = None, -1.0
    for t in range(1, OS_CHECK_TRIES + 1):
        raw = out_dir / f"_raw_{tag}_{t}.wav"
        if OS_ENGINE == "director":
            _director_voice(name, text, ref, raw, random.randint(1, 2 ** 48))
        else:
            _tts_clone(name, text, Path(ref), raw)
        got = _whisper_wav(raw)
        sim = 1.0 if got is None else difflib.SequenceMatcher(None, _sound_units(text), _sound_units(got)).ratio()
        if sim > best_sim:
            if best:
                best.unlink(missing_ok=True)
            best, best_sim = raw, sim
        else:
            raw.unlink(missing_ok=True)
        if got is None or sim >= OS_CHECK_MIN_SIM:
            break
        print(f"    第 {t} 次念的讀音跟原文差太多（相似度 {sim:.2f}，辨識：{got[:30]}），重念", flush=True)
    return best, best_sim


def cmd_os_all(shots, targets=None):
    """功能表 28：分鏡表「旁白／OS」欄每一句各生成一個音檔（含隱藏鏡），存到 後製\\OS全部_日期時間，自己拖到剪輯軟體排位置"""
    ff = find_ffmpeg()
    if not ff:
        print("找不到 ffmpeg")
        return
    if not comfy_alive():
        print("ComfyUI 沒開，先開 ComfyUI 再跑")
        return
    if targets:                       # 指定鏡次（網頁單鏡「生成 OS」）：放 後製\OS重做，檔名加時間不蓋舊檔
        shots = [s for s in shots if s["id"] in set(targets)]
        out_dir = PROJECT / "後製" / "OS重做"
    else:
        out_dir = PROJECT / "後製" / f"OS全部_{time.strftime('%Y%m%d_%H%M')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, skipped, n_all = [], [], 0
    for s in shots:
        for i, x in enumerate(os_lines(s), 1):
            n_all += 1
            name, text = (x.get("name") or "").strip(), (x.get("text") or "").strip()
            tag = f"{s['id']}_{i:02d}"
            if not name or not text:
                skipped.append(f"{tag}：讀不到說話者或台詞（{x.get('raw', '')[:30]}）")
                continue
            ref = find_file(lambda p, st=name + VOICE_SUFFIX: p.stem == st, AUD_EXT)
            if not ref:
                skipped.append(f"{tag}：{name} 沒有人聲參考（{name}{VOICE_SUFFIX}.wav）")
                continue
            safe = re.sub(r'[\\/:*?"<>|\s]+', "", text)[:14]
            out = out_dir / (f"{tag}_{name}_{safe}" + (f"_{time.strftime('%m%d_%H%M%S')}" if targets else "") + ".wav")
            print(f"  {tag} {name}：{text[:40]}", flush=True)
            try:
                chunks = [text] if OS_ENGINE == "director" and len(_plain(text)) <= 40 else _split_os_sentences(text)
                parts, sims = [], []
                for ci, ch in enumerate(chunks, 1):
                    pth, sim = _os_say(name, ch, ref, out_dir, f"{tag}_{ci}")
                    parts.append(pth)
                    sims.append(sim)
                th = "-45dB" if OS_ENGINE == "director" else "-60dB"     # 導演台的聲音帶一點底噪，門檻放寬才裁得掉頭尾
                trim = (f"silenceremove=start_periods=1:start_silence=0.1:start_threshold={th},areverse,"
                        f"silenceremove=start_periods=1:start_silence=0.1:start_threshold={th},areverse")
                fc = "".join(f"[{i}:a]{trim}" + (",apad=pad_dur=0.15" if i < len(parts) - 1 else "") + f"[p{i}];" for i in range(len(parts)))
                fc += "".join(f"[p{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1,"
                fc += f"atempo={OS_ALL_TEMPO:.3f},areverse,afade=t=in:d=0.06,areverse,apad=pad_dur={OS_TAIL_PAD_SEC:g}[out]"
                cmd = [ff, "-y", "-loglevel", "error"]
                for pth in parts:
                    cmd += ["-i", str(pth)]
                subprocess.run(cmd + ["-filter_complex", fc, "-map", "[out]", "-ac", "2", "-ar", "48000", str(out)], check=True)
                for pth in parts:
                    pth.unlink(missing_ok=True)
                dur = float((_ff_info(ff, out) or {}).get("dur") or 0)
                low = min(sims) if sims else 1.0
                warn = f"⚠可能念錯({low:.2f})" if low < OS_CHECK_MIN_SIM else ""
                rows.append(f"{s['id']}\t{i}\t{'隱藏' if s.get('hidden') else ''}\t{name}\t{dur:.1f}秒\t{warn}\t{text}\t{out.name}")
            except Exception as e:
                skipped.append(f"{tag}：生成失敗（{str(e)[:80]}）")
            finally:
                for junk in out_dir.glob(f"_raw_{tag}_*"):
                    junk.unlink(missing_ok=True)
    (out_dir / ("OS清單.txt" if not targets else f"OS清單_{time.strftime('%m%d_%H%M%S')}.txt")).write_text(
        f"OS 全部生成　{time.strftime('%Y-%m-%d %H:%M')}　語速 {OS_ALL_TEMPO} 倍、乾淨原聲、長句分句念、每句語音辨識檢查（最多念 {OS_CHECK_TRIES} 次）\n"
        "鏡次\t第幾句\t隱藏\t說話者\t長度\t檢查\t台詞\t檔名\n" + "\n".join(rows)
        + ("\n\n沒做的：\n" + "\n".join(skipped) if skipped else "") + "\n", encoding="utf-8")
    print(f"\n完成：{len(rows)}／{n_all} 句 → {out_dir}")
    for x in skipped:
        print("  略過 " + x)


SRT_FOLDER = "字幕"          # 功能表 30：剪好的成片放 後製\字幕，產生的 .srt 放同一個資料夾
SRT_MAX_CHARS = 16           # 一條字幕最多幾個字（超過在標點切開）
SRT_MIN_SIM = 0.6            # 辨識出來的聲音跟分鏡表台詞讀音相似度達到這個值，才換成分鏡表的正確文字

WHISPER_SEG_SCRIPT = r"""
import sys, json, wave
import numpy as np
from faster_whisper import WhisperModel
wav, model, hint = sys.argv[1], sys.argv[2], sys.argv[3] or None
with wave.open(wav, "rb") as w:
    pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
m = WhisperModel(model, device="cpu", compute_type="int8")
segs, _ = m.transcribe(pcm, language="zh", initial_prompt=hint, vad_filter=True, word_timestamps=True)
out = []
for s in segs:
    ws = [[w.word, w.start, w.end] for w in (s.words or [])] or [[s.text, s.start, s.end]]
    out.append({"start": s.start, "end": s.end, "text": s.text, "words": ws})
    print("  ", round(s.start, 1), s.text.strip(), flush=True, file=sys.stderr)
print(json.dumps(out, ensure_ascii=False))
"""


def _srt_units(text):
    """一句台詞切成字幕條：在標點切、每條不超過 SRT_MAX_CHARS 字；句尾的，。、；拿掉"""
    pieces = [x for x in re.findall(r"[^，,、。！？!?…；;]+[，,、。！？!?…；;]*", text) if _plain(x)]
    out, buf = [], ""
    for p in pieces:
        if buf and len(_plain(buf + p)) > SRT_MAX_CHARS:
            out.append(buf)
            buf = p
        else:
            buf += p
    if buf:
        out.append(buf)
    final = []
    for x in out:                       # 沒標點的長句硬切
        while len(_plain(x)) > SRT_MAX_CHARS * 1.5:
            final.append(x[:SRT_MAX_CHARS])
            x = x[SRT_MAX_CHARS:]
        final.append(x)
    return [re.sub(r"[，,、。；;\s]+$", "", x).strip() for x in final if _plain(x)]


def _py1(c):
    try:
        from pypinyin import lazy_pinyin
        return lazy_pinyin(c)[0]
    except Exception:
        return c


def _srt_time(t):
    ms = int(round(max(0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def cmd_srt(shots):
    """功能表 30：把 後製\\字幕 裡最新的成片做語音辨識抓時間，文字換成分鏡表的正確台詞／OS，輸出 .srt（CapCut 電腦版可匯入、逐條可改）"""
    import difflib
    ff = find_ffmpeg()
    if not ff:
        print("找不到 ffmpeg")
        return
    folder = PROJECT / "後製" / SRT_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    vids = sorted([p for p in folder.iterdir() if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".m4v")],
                  key=lambda p: p.stat().st_mtime)
    if not vids:
        print(f"{folder} 裡沒有影片。把 CapCut 匯出的成片放進這個資料夾再跑一次。")
        return
    video = vids[-1]
    print(f"成片：{video.name}", flush=True)

    # 1. 分鏡表的正確文字（對話台詞＋旁白／OS，依分鏡表順序，隱藏鏡也算：剪輯時可能又放回來）
    refs = []
    for s in shots:
        lines = list(expected_lines(s)) + [x["text"] for x in os_lines(s) if x.get("text")]
        for ln in lines:
            for u in _srt_units(ln):
                pl = _plain(u)
                refs.append({"shot": s["id"], "text": u, "py": [_py1(c) for c in pl]})
    if not refs:
        print("分鏡表沒有讀到任何台詞或 OS")
        return

    # 2. 語音辨識（含每個字的時間）
    wav = folder / "_tmp_srt.wav"
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(wav)], check=False)
    env = dict(os.environ, KMP_DUPLICATE_LIB_OK="TRUE", PYTHONIOENCODING="utf-8")
    print("語音辨識中（用 CPU 跑，成片越長越久）…", flush=True)
    try:
        r = subprocess.run([sys.executable, "-c", WHISPER_SEG_SCRIPT, str(wav), WHISPER_MODEL, "以下是繁體中文。"],
                           stdout=subprocess.PIPE, stderr=None, text=True, encoding="utf-8", errors="replace",
                           env=env, timeout=7200)
        segs = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception as e:
        print(f"語音辨識失敗：{e}")
        return
    finally:
        try:
            wav.unlink()
        except Exception:
            pass

    # 3. 攤平成「每個字＋時間」
    chars = []                           # [字, 開始, 結束]
    for sg in segs:
        for w, a, b in sg["words"]:
            pl = _plain(w)
            if not pl:
                continue
            step = (b - a) / len(pl)
            for i, c in enumerate(pl):
                chars.append([c, a + i * step, a + (i + 1) * step])
    if not chars:
        print("辨識不到任何人聲")
        return
    rpy = [_py1(c[0]) for c in chars]
    used = [False] * len(chars)

    def best(ref, lo, hi):
        n = len(ref["py"])
        top = (0, None, None)
        for L in {max(1, int(n * 0.75)), n, int(n * 1.25) + 1}:
            for i in range(max(0, lo), min(len(rpy), hi) - L + 1):
                if any(used[i:i + L]):
                    continue
                sim = difflib.SequenceMatcher(None, ref["py"], rpy[i:i + L], autojunk=False).ratio()
                if sim > top[0]:
                    top = (sim, i, i + L)
        return top

    # 4. 依順序比對：先往後找一段，找不到再全片找（門檻較高）；比不到的台詞＝剪掉了
    subs, ptr, dropped = [], 0, []
    for ref in refs:
        sim, i, j = best(ref, ptr, ptr + 40 + len(ref["py"]) * 6)
        if sim < SRT_MIN_SIM:
            sim, i, j = best(ref, 0, len(rpy))
            if sim < 0.75:
                dropped.append(ref)
                continue
        for k in range(i, j):
            used[k] = True
        subs.append({"start": chars[i][1], "end": chars[j - 1][2], "text": ref["text"], "shot": ref["shot"], "sim": sim})
        ptr = max(ptr, j)

    # 5. 沒對上分鏡表的人聲（即興、加詞）照辨識文字放進去，前面加 ※ 方便在 CapCut 找出來改
    run = []
    def flush():
        if len(run) >= 2:
            subs.append({"start": chars[run[0]][1], "end": chars[run[-1]][2],
                         "text": "※" + "".join(chars[k][0] for k in run), "shot": "", "sim": 0})
        run.clear()
    for k in range(len(chars)):
        if used[k]:
            flush()
        else:
            if run and chars[k][1] - chars[run[-1]][2] > 0.8:
                flush()
            run.append(k)
    flush()

    subs.sort(key=lambda x: x["start"])
    for a, b in zip(subs, subs[1:] + [None]):          # 結尾多留一點，但不蓋到下一條；每條至少 0.8 秒
        end = max(a["end"] + 0.25, a["start"] + 0.8)
        if b:
            end = min(end, b["start"] - 0.02)
        a["end"] = max(end, a["start"] + 0.3)
    out = folder / (video.stem + ".srt")
    with open(out, "w", encoding="utf-8") as f:
        for n, x in enumerate(subs, 1):
            f.write(f"{n}\n{_srt_time(x['start'])} --> {_srt_time(x['end'])}\n{x['text']}\n\n")
    rep = folder / (video.stem + "_字幕檢查.txt")
    with open(rep, "w", encoding="utf-8") as f:
        f.write("時間\t鏡次\t相似度\t字幕\n")
        for x in subs:
            f.write(f"{_srt_time(x['start'])}\t{x['shot']}\t{x['sim']:.2f}\t{x['text']}\n")
        f.write("\n【分鏡表有、成片裡沒找到（多半是剪掉了）】\n")
        for x in dropped:
            f.write(f"{x['shot']}\t{x['text']}\n")
    nq = sum(1 for x in subs if x["text"].startswith("※"))
    print(f"\n完成：{out.name}（{len(subs)} 條，其中 {nq} 條 ※ 是分鏡表沒有、照辨識文字放的，要自己看一下）")
    print(f"檢查表：{rep.name}（相似度低於 0.7 的也建議看一下時間對不對）")
    print("CapCut 電腦版：字幕 → 新增字幕 → 匯入檔案，選這個 .srt")


def move_to_approved(sid, v, r):
    dst_dir = PROJECT / APPROVED_FOLDER
    dst_dir.mkdir(exist_ok=True)
    # 換定稿版本：原本定稿的那一版移出待剪接（改到審片資料夾，檔名加「_換下」，不刪），待剪接只留一版
    prev = next((x for x in r.get("versions", []) if x.get("ver") == r.get("approved") and x is not v), None)
    if prev and prev.get("file") and Path(prev["file"]).exists() and Path(prev["file"]).parent == dst_dir:
        pf = Path(prev["file"])
        out = PROJECT / REVIEW_FOLDER / f"{sid}_{prev['ver']}_換下{pf.suffix}"
        shutil.move(str(pf), str(out))
        prev["file"] = str(out)
        print(f"  原本定稿的 {prev['ver']} 移出待剪接 → {out.name}")
    src = Path(v["file"])
    dst = dst_dir / f"{sid}_{v['ver']}{src.suffix}"
    shutil.move(str(src), str(dst))
    v["file"] = str(dst)
    r["status"] = "定稿"
    r["approved"] = v["ver"]
    _storyboard_set_approved(sid, "定稿")
    print(f"  {sid} {v['ver']} 定稿 → {dst}")
    lines = (v.get("offscreen") or offscreen_lines(_LAST_SHOTS.get(sid))) if OFFSCREEN_TTS else []
    if lines:
        try:
            add_offscreen_audio(sid, dst, lines, r)
        except Exception as e:
            r["offscreen_missing"] = sorted({x["name"] for x in lines})
            print(f"  ⚠ 畫外音配音失敗：{str(e)[:300]}（之後用功能表 22 補做）")


def find_ffmpeg():
    ff = shutil.which("ffmpeg")
    if ff:
        return ff
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


# ---------------------------------------------------------------- 聲音檢查
def os_prompt_note(shot):
    """寫／改 prompt 時給 AI 的說明：旁白／OS 不寫進 prompt"""
    if not os_lines(shot):
        return ""
    return ("旁白／OS（不是畫面裡的人開口說的話，後製才另外配音）："
            + "；".join(f"{x['start']:g}-{x['end']:g}s {x['name']}「{x['text']}」" for x in os_lines(shot))
            + "\n→ 這幾句完全不要寫進 prompt（不寫 <d>、不寫畫外音、不寫「沒有人開口」）。但 OS 的說話者在畫面裡時，那段時間必須對照 OS 的內容與情緒，寫出對應的表情：眼神、眉頭、視線方向、臉頰泛紅、嘴角（例如嘴角微微抽動、抿嘴忍笑）、肩膀與手的小動作；OS 情緒有轉折就分段寫出表情變化。嘴巴只寫表情，不寫張嘴、說話、唸。\n")


def expected_lines(shot):
    raw = shot.get("dialogue_raw", "")
    lines = re.findall(r"<s?d>(?:\[[^\]]*\])?(.*?)</s?d>", raw, flags=re.S)
    if not lines:      # 分鏡表「對話台詞」欄的寫法是「沈澈：「…」」，沒有 <d> 標籤 → 改抓「」裡的內容
        lines = re.findall(r"「(.*?)」(?=\s*(?:$|\n))", raw, flags=re.M) or re.findall(r"「(.*?)」", raw)
    off = {_plain(x["text"]) for x in offscreen_lines(shot)} if OFFSCREEN_TTS else set()
    return [l.strip() for l in lines if l.strip() and _plain(l) not in off]


def _plain(t):
    return re.sub(r"[\s\W_]+", "", t or "")


WHISPER_SCRIPT = r"""
import sys, json, wave
import numpy as np
from faster_whisper import WhisperModel
wav, model, hint = sys.argv[1], sys.argv[2], sys.argv[3] or None
with wave.open(wav, "rb") as w:
    pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
m = WhisperModel(model, device="cpu", compute_type="int8")
segs, _ = m.transcribe(pcm, language="zh", initial_prompt=hint, vad_filter=True)
text = "".join(s.text for s in segs).strip()
if not text and hint:
    # 人聲偵測（VAD）常把邊跑邊喊、大喊的聲音當成雜音濾掉 → 有預定台詞時，關掉 VAD、不給提示再聽一次
    segs, _ = m.transcribe(pcm, language="zh", vad_filter=False)
    text = "".join(s.text for s in segs).strip()
print(json.dumps({"text": text}, ensure_ascii=False))
"""


def audio_check(video, shot):
    """回傳給審片用的聲音報告（dict）"""
    rep = {"expected_dialogue": expected_lines(shot), "transcript": "", "similarity": None,
           "mean_volume_db": None, "max_volume_db": None, "notes": []}
    ff = find_ffmpeg()
    if not ff:
        rep["notes"].append("找不到 ffmpeg，未做聲音檢查")
        return rep
    r = subprocess.run([ff, "-i", str(video), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, errors="replace")
    m1 = re.search(r"mean_volume:\s*(-?[\d.]+)", r.stderr)
    m2 = re.search(r"max_volume:\s*(-?[\d.]+)", r.stderr)
    if m1:
        rep["mean_volume_db"] = float(m1.group(1))
    if m2:
        rep["max_volume_db"] = float(m2.group(1))
    if not m1:
        rep["notes"].append("影片沒有音軌")
        return rep
    if rep["mean_volume_db"] < -55:
        rep["notes"].append("整段幾乎無聲")
    if rep["max_volume_db"] is not None and rep["max_volume_db"] >= -0.1:
        rep["notes"].append("可能爆音（峰值 0 dB）")

    wav = PROJECT / REVIEW_FOLDER / "_tmp_audio.wav"
    wav.parent.mkdir(exist_ok=True)
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(wav)],
                   check=False)
    hint = "，".join(rep["expected_dialogue"])
    if hint and WHISPER_TERMS:
        hint += "。" + WHISPER_TERMS             # 只加在第一次辨識；備援辨識照原設計不給提示
    # 語音辨識放在獨立子程式執行：Anaconda 的 numpy 與 faster-whisper 會各帶一份 OpenMP，同一程式內會衝突當掉
    env = dict(os.environ, KMP_DUPLICATE_LIB_OK="TRUE", PYTHONIOENCODING="utf-8")
    print("  語音辨識中（第一次會下載模型）…", flush=True)
    try:
        r = subprocess.run([sys.executable, "-c", WHISPER_SCRIPT, str(wav), WHISPER_MODEL, hint],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, timeout=900)
    except subprocess.TimeoutExpired:
        rep["notes"].append("語音辨識逾時")
        return rep
    out = (r.stdout or "").strip().splitlines()
    if r.returncode != 0 or not out:
        err = (r.stderr or "").strip()
        if "No module named" in err and "faster_whisper" in err:
            rep["notes"].append("沒安裝 faster-whisper，未辨識台詞")
        else:
            rep["notes"].append("語音辨識失敗：" + (err[-300:] or f"結束代碼 {r.returncode}"))
        return rep
    try:
        rep["transcript"] = json.loads(out[-1]).get("text", "")
    except Exception:
        rep["notes"].append("語音辨識結果無法解析")
        return rep

    exp = _plain("".join(rep["expected_dialogue"]))
    got = _plain(rep["transcript"])
    if exp:
        import difflib
        rep["similarity"] = round(difflib.SequenceMatcher(None, exp, got).ratio(), 2)
        if rep["similarity"] < DIALOGUE_MIN_SIMILARITY:
            rep["notes"].append(f"台詞相似度偏低（{rep['similarity']}，辨識可能是簡體字，請一併判斷）")
    elif len(got) >= 4:
        rep["notes"].append("分鏡沒有台詞，但辨識到人聲")
    return rep


# ---------------------------------------------------------------- Codex 審片
USABLE_SCHEMA = {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                            "required": ["start", "end", "note"],
                                            "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                                                           "note": {"type": "string"}}}}
USABLE_RULE = ("\n\n【可用片段 usable_segments】列出這支影片可以直接剪進成片的連續片段（秒數 start～end，每段至少 1 秒），note 寫這段好在哪裡。"
               "可用片段內必須同時做到：所有人物完全沒有殘影、重影、拖影、多手多腳或肢體變形（只要有一點人物殘影就不能算）；"
               "人物外觀、站位正確；沒有 3D 色塊殘留。麻將牌桌在這裡可以從寬（這些片段也會拿去截場景圖）。整支通過也要列出最好的片段；完全沒有就回傳空陣列。")
REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "cause", "layout_notes", "character_suggestions", "limit_suggestions", "ghosting", "position", "appearance", "storyboard", "forbidden", "audio", "reasons", "scene_frame", "ref_problem", "ref_fix", "detail_notes", "usable_segments"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "redo"]},
        "cause": {"type": "string", "enum": ["none", "random", "prompt", "reference"]},
        "ref_problem": {"type": "string"},
        "detail_notes": {"type": "array", "items": {"type": "string"}},
        "usable_segments": USABLE_SCHEMA,
        "ref_fix": {"type": "string"},
        "layout_notes": {"type": "array", "items": {"type": "string"}},
        "ghosting": {"type": "string"},
        "position": {"type": "string"},
        "appearance": {"type": "string"},
        "storyboard": {"type": "string"},
        "forbidden": {"type": "string"},
        "audio": {"type": "string"},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "character_suggestions": {"type": "array", "items": {"type": "string"}},
        "limit_suggestions": {"type": "array", "items": {"type": "string"}},
        "scene_frame": {"type": "integer"},
    },
}


def ref_video_sheet(shot, assets):
    """木偶人參考影片也抽 12 格，給審片比對運鏡與走位（影片沒變就沿用上次的圖）"""
    vid = assets["videos"].get(1)
    if not vid:
        return None
    out = PROJECT / REVIEW_FOLDER / f"{shot['id']}_木偶人參考.jpg"
    if out.exists() and out.stat().st_mtime >= vid.stat().st_mtime:
        return out
    if out.exists():
        out.unlink()
    return make_review_sheet(vid, shot["id"], "木偶人參考")


REVIEW_RULES = {
    "嚴格": "判斷原則（嚴格）：任何看得出來、會讓觀眾注意到的瑕疵都判 redo。",
    "一般": """判斷原則（一般）：會讓觀眾明顯注意到、影響成片的問題判 redo；輕微瑕疵寫在說明裡但判 pass。下列判 redo：
  - 殘影、重影、肢體變形、多手多腳（就算只出現在少數幾張，只要清楚可見）
  - 主要人物外觀和設定圖不符（臉、髮型、服裝、物種，或違反角色補充描述的固定特徵）
  - 主要人物左右對調、消失或多出人物
  - 出現方塊人、3D 色塊模型、字幕（場景裡的招牌、螢幕、道具上的文字不算）
  - 台詞說錯、多說或漏說，或不該說話時出現人聲而且畫面上有人的嘴在動
  - 劇情動作沒有發生，或順序明顯錯誤
  - 表情明顯不對：笑容過大（嘴角拉很寬、露出大片牙齒）、僵硬的假笑，或情緒和劇情相反。說話、大喊、驚訝時嘴巴張開是正常的，不算問題
  - 背景或場景明顯扭曲、融化變形
畫面上沒有人的嘴在動、只是音軌多出一段不屬於台詞的人聲，而且跟真正的台詞間隔 0.3 秒以上（後製可以靜音）：判 pass，在說明寫「需後製清音：X～Y 秒」。
以下只記錄、不判 redo：小道具或文字細節（例如牌面字形）、畫面邊緣的輕微瑕疵、
音量偏大但沒有明顯破音、輕微的毛色或光影差異。""",
    "寬鬆": """判斷原則（寬鬆）：只有下列嚴重問題才判 redo，其他一律判 pass，問題寫在各項說明裡即可：
  - 明顯的殘影、重影、肢體變形、多手多腳，且持續多張畫面
  - 主要人物外觀明顯錯誤（認不出是誰、物種錯誤、服裝髮型完全不同、違反角色補充描述的固定特徵）
  - 主要人物左右對調、消失或多出人物
  - 出現方塊人、3D 色塊模型、字幕（場景裡的招牌、螢幕、道具上的文字不算）
  - 台詞明顯說錯、多說或漏說，或不該說話時出現人聲而且畫面上有人的嘴在動
  - 劇情最關鍵的動作完全沒有發生
畫面上沒有人的嘴在動、只是音軌多出一段不屬於台詞的人聲，而且跟真正的台詞間隔 0.3 秒以上（後製可以靜音）：判 pass，在說明寫「需後製清音：X～Y 秒」。
以下只記錄、不判 redo：小道具或文字細節（例如牌面字形）、表情或動作幅度不夠到位、
畫面邊緣或只出現一兩張的輕微瑕疵、音量偏大但沒有明顯破音、輕微的毛色或光影差異。""",
}
IGNORE_HINT = {
    "道具文字": "道具上的文字或字形（例如麻將牌面）",
    "聲音": "聲音與台詞",
    "分鏡動作": "劇情動作是否完全照分鏡演出",
    "表情": "人物表情是否到位",
}


CUT_OK_SEC = 0.5                   # 瑕疵只在影片開頭或結尾、連續不超過幾秒，剪掉不影響台詞和關鍵動作 → 算通過（附註要剪哪裡）
CUT_RULE = (f"\n【可剪的瑕疵】瑕疵只出現在影片最開頭或最後面、連續不超過 {CUT_OK_SEC:g} 秒，而且剪掉這一小段不會切到台詞和劇情關鍵動作"
            "（不管是哪一類問題，包括牌桌、對嘴、殘影）→ verdict 判 pass，cause 填 none，在 reasons 寫一條以「可剪：」開頭的說明，"
            "例如「可剪：4.6～5.0 秒老王嘴巴張開，剪掉後可用」。瑕疵在影片中間、超過這個長度、或剪掉會切到台詞或關鍵動作，照原本規則判斷。")


def review_rule_text():
    t = REVIEW_RULES.get(REVIEW_LEVEL, REVIEW_RULES["一般"]) + CUT_RULE
    ign = [IGNORE_HINT.get(x, x) for x in REVIEW_IGNORE]
    if ign:
        t += "\n另外，以下項目只記錄在說明裡，無論多嚴重都不能作為 redo 的理由：" + "、".join(ign) + "。"
    return t


def user_standard_text():
    """使用者的審片標準＋最近 10 筆使用者推翻審片的紀錄（審片時優先級最高）"""
    out = []
    try:
        lines = [x.strip() for x in (Path(__file__).resolve().parent / USER_STANDARD_FILE).read_text(encoding="utf-8").splitlines()
                 if x.strip() and not x.strip().startswith("#")]
        if lines:
            out.append("【使用者的審片標準（優先級最高，和其他規則衝突時以這裡為準）】\n" + "\n".join(f"- {x}" for x in lines))
    except Exception:
        pass
    try:
        logs = json.loads((Path(__file__).resolve().parent / USER_VERDICT_FILE).read_text(encoding="utf-8"))[-10:]
        if logs:
            out.append("【使用者過去的判斷（你和使用者看法不同的例子，請學習使用者的眼光）】\n" + "\n".join(
                f"- {x['shot']} {x['ver']}：{x['kind']}。審片原本說：{'；'.join(x.get('review_reasons') or []) or '（通過）'}"
                f"。使用者的看法：{x.get('user_reason') or '（沒有說明）'}" for x in logs))
    except Exception:
        pass
    return ("\n\n".join(out) + "\n") if out else ""


def log_user_verdict(sid, v, kind, reason):
    """記錄使用者推翻審片判斷的例子"""
    try:
        data = json.loads((Path(__file__).resolve().parent / USER_VERDICT_FILE).read_text(encoding="utf-8"))
    except Exception:
        data = []
    data.append({"time": time.strftime("%Y-%m-%d %H:%M"), "project": PROJECT.name, "shot": sid, "ver": v.get("ver", ""),
                 "kind": kind, "review_reasons": (v.get("review") or {}).get("reasons", []), "user_reason": reason})
    (Path(__file__).resolve().parent / USER_VERDICT_FILE).write_text(json.dumps(data[-200:], ensure_ascii=False, indent=1), encoding="utf-8")


def shot_as_generated(shot, v):
    """審片用：換成這一版生成當時的提示詞（舊版沒有記錄就用分鏡表目前的）"""
    pu = v.get("prompt_used") if v else None
    return dict(shot, prompt=pu) if pu else shot


def _shot_review_note(sid):
    try:
        r = load_state().get(sid) or {}
        n = (r.get("review_note") or "").strip()
        return f"【使用者對 {sid} 的單鏡審片交代（最高優先）】\n- {n}\n" if n else ""
    except Exception:
        return ""


def review_prompt(shot, assets, audio, ref_sheet=None, note="", multi=None):
    nv = len(multi) if multi else 1
    off = nv + (2 if ref_sheet else 1)
    pics = "\n".join(f"- 附圖 {i + off}：Picture {n}（{p.name}）"
                     for i, (n, p) in enumerate(sorted(assets["pictures"].items())))
    ref_line = (f"附圖 {nv + 1} 是木偶人參考影片（" + assets["videos"][1].name + "）同樣抽出的 12 格，代表預定的運鏡、"
                f"景別與人物走位；請拿它和{'各支候選' if multi else '附圖 1'}逐格比對，差異寫在 layout_notes。\n") if ref_sheet else ""
    secs = dialogue_timing(shot)[1]
    if multi:
        head = (f"這次有 {nv} 支候選影片（同一份提示詞、不同 seed），附圖 1～{nv} 依序是候選 1～{nv} 的縮圖總表："
                f"各從 {secs} 秒影片平均抽出 12 張畫面，由左到右、由上到下依時間排列。")
        audio_block = "\n".join(
            f"候選 {i}：語音辨識結果：{(v.get('audio') or {}).get('transcript') or '（沒有辨識到人聲）'}；"
            f"台詞相似度：{(v.get('audio') or {}).get('similarity')}；平均音量 dB：{(v.get('audio') or {}).get('mean_volume_db')}，"
            f"峰值 dB：{(v.get('audio') or {}).get('max_volume_db')}；程式備註：{(v.get('audio') or {}).get('notes') or '無'}"
            for i, v in enumerate(multi, 1))
        audio_block = f"分鏡台詞：{audio['expected_dialogue'] or '無'}\n" + audio_block
    else:
        head = f"附圖 1 是這支影片的縮圖總表：從 {secs} 秒影片平均抽出 12 張畫面，由左到右、由上到下依時間排列。"
        audio_block = (f"分鏡台詞：{audio['expected_dialogue'] or '無'}\n"
                       f"語音辨識結果：{audio['transcript'] or '（沒有辨識到人聲）'}\n"
                       f"台詞相似度：{audio['similarity']}\n"
                       f"平均音量 dB：{audio['mean_volume_db']}，峰值 dB：{audio['max_volume_db']}\n"
                       f"程式備註：{audio['notes'] or '無'}")
    return f"""你是短劇影片的審片員，只負責檢查並回報，不要執行任何指令、不要修改任何檔案。

{head}
{ref_line}其餘附圖是生成時使用的參考圖：
{pics}

{user_standard_text()}
{_shot_review_note(shot['id'])}{(f"【首幀接續說明】這鏡使用了「<首幀> {assets['first_frame'][1]}」，Picture {assets['first_frame'][0]} 就是上一鏡 {assets['first_frame'][1]} 已定稿影片的最後一格畫面；本鏡的起始構圖、視角、光線、背景與道具擺設須嚴格接續 Picture {assets['first_frame'][0]}。" + chr(10)) if assets.get("first_frame") else ""}【整部片的分鏡劇情（用來判斷這一鏡的場景與道具應該是什麼狀態，例如麻將打到哪個階段）】
{story_outline(shot)}

【分鏡 {shot['id']}】
動作說明（審片必看基準）：{shot['action']}{story_line(shot)}
鏡位（分鏡表）：{shot.get('camera') or '未填'}
對白（分鏡）：{shot['dialogue_raw']}
{("旁白／OS（後製才另外配音）：" + "；".join(f"{x['name']}「{x['text']}」" for x in os_lines(shot)) + "。影片裡沒有這幾句聲音是正常的，不能因此判 redo；這段期間畫面裡的人照劇情做表情動作、不開口說話。" + chr(10)) if os_lines(shot) else ""}{("畫外音（定稿後才用 TTS 另外配上）：" + "；".join(f"{x['name']}「{x['text']}」" for x in offscreen_lines(shot)) + "。影片裡沒有這幾句聲音是正常的，不能因此判 redo；這段期間畫面裡的人應該閉嘴聆聽。") if OFFSCREEN_TTS and offscreen_lines(shot) else ""}
完整提示詞（實際送進模型的版本，含程式自動加上的內容）：
{effective_prompt(shot, assets, send=True).get('summary', '')}

{effective_prompt(shot, assets, send=True).get('retention_analysis', '')}

{effective_prompt(shot, assets, send=True).get('detailed_description', '')}

【聲音檢查（程式自動量測）】
{audio_block}

請逐項檢查並用繁體中文說明：
1. ghosting：人物或物件有沒有重影、拖影、閃爍、肢體變形、多手多腳。
2. position：每個人的位置是否符合鏡位圖或提示詞的站位（色塊與人物的對應請依上方提示詞，例如「紅色方塊人物代表 <Subject 5>」），有沒有左右對調或多人、少人。
3. appearance：長相、服裝、物種是否和角色參考圖及提示詞一致（動物角色的外型要是真實動物：真實身體、毛色、動物臉、不穿衣服；擬人的表情與動作是要求的，不算錯，只有畫出人類的嘴唇牙齒或折耳立起來才算問題）。
4. storyboard：審片前請先對照上方分鏡表的「動作說明」與整部片劇情，逐一確認這鏡該發生的核心動作、情緒、道具狀態與前後連貫（例如菜盤是否冷掉無煙、角色是否拿對東西）是否完整發生；就算提示詞寫得較簡略，仍須以「劇情與動作說明」為準。
5. forbidden：有沒有出現方塊人、3D 色塊模型、字幕（場景裡的招牌、螢幕、道具上的文字只記錄，不算違規）。
6. audio：依聲音檢查結果判斷台詞是否正確（語音辨識可能輸出簡體字或有少量錯字，意思相同就算正確）；語音辨識常漏掉開頭或停頓前的短句：台詞相似度 0.75 以上、只是少了開頭或中間停頓前的一小段、而且畫面上說話者的嘴巴在那段時間有在動，就判斷是辨識漏掉，只記錄、不判 redo、不寫進 reasons、不該說話時是否有人聲、是否無聲或爆音。

{review_rule_text()}
小配件顏色：鞋子、鞋帶、襪子、髮飾、首飾等小地方的顏色或細節和設定圖有偏差（例如鞋子偏藍），只記錄、不判 redo，也不要寫進 reasons；
衣服、髮型、髮色、臉、物種等明顯外觀仍照標準檢查。
環境細節從寬：背景、牆面、光斑、窗戶光、擺設、道具位置這類環境細節，就算和提示詞的要求不同（例如提示詞要求移除某個光斑、牆面要均勻），只要畫面自然、不影響美觀和劇情，只記錄、不判 redo、不寫進 reasons；
只有明顯的瑕疵才判 redo：扭曲、像水一樣流動、融化變形、閃爍、穿幫（例如 3D 色塊、多出來的人）。不要因為「提示詞有寫但沒做到」的環境細節就打回。
麻將牌桌審片要嚴格：正常播放看得出來的麻將牌問題都判 redo，包括牌在畫面中位置亂跳、憑空出現或消失、變形融化或閃爍變色、
同一張牌前後花樣或顏色改變、劇情關鍵的牌或動作沒有出現或出錯（例如拍出的「發」看不到、該推倒的手牌沒推倒）、牌桌進度和劇情明顯不符。
只有牌面字形的細微筆畫差異、牌背顏色深淺的輕微差異，才只記錄、不判 redo。
時間容許：提示詞裡的秒數只是大概的安排。動作或走位比指定時間早或晚 1～2 秒、空景停留比預期短，都不算問題、不可因此判 redo；
只看動作有沒有發生、順序對不對。台詞的時間另外依聲音檢查結果判斷。
{_res_rule()}
無台詞鏡頭的人聲：分鏡沒有安排台詞、語音辨識卻聽到少量字詞（例如「老王」），只記錄、不判 redo、不寫進 reasons，剪接時會把聲音換掉或靜音；
但畫面上明顯有人在說話（嘴巴持續開合像在講話）仍要判 redo。
scene_frame：如果所有人物的位置、座位、左右關係都正確，從縮圖總表 12 張裡挑一張「背景露出最多、最清楚、沒有扭曲變形或殘影」的畫面，填它的編號（1～12）；
優先挑前段、劇情關鍵動作（例如打牌、拍牌、推倒手牌）發生之前的畫面，因為這張會當成這一鏡「開始時」的場景參考；
場景裡的道具狀態也必須和場景圖（附圖裡的 Picture 1）以及這一鏡的劇情階段一致才可以填，例如麻將牌桌的牌背顏色、牌牆長短、桌上的棄牌；道具狀態跟場景圖不同（例如場景圖是打到一半、影片卻是剛開局的完整牌牆）就填 0。
人物位置不對、或沒有合適的畫面就填 0。這一項不影響 verdict。
嘴型收尾：台詞說完後嘴唇沒有完全閉上、但嘴巴已經停住不動，不算問題、不可因此判 redo（即使提示詞寫了閉唇收尾）；
只有台詞結束後嘴巴還在像說話一樣持續開合，才算問題。
reasons 列出判 redo 的具體原因，並標明是第幾張畫面；pass 時可留空陣列。只有使用者也會打回的問題（依【使用者的審片標準】與【使用者過去的判斷】）才寫進 reasons、判 redo。
detail_notes：其他你看到的細節（某一格手指怪、某一秒表情有點僵、背景某處閃一下、構圖可以更好等），不論大小都列出來並標明第幾張或第幾秒，給使用者參考；這些不影響 verdict。沒有就留空陣列。
cause：pass 時填 none。redo 時判斷問題來源——
  random：偶發的生成瑕疵（殘影、變形、閃爍），換 seed 重生就可能解決；
  prompt：提示詞造成、換 seed 也會重複出現的問題（例如色塊顏色被畫成服裝或物件、提示詞缺少限制、道具文字錯誤）；
  reference：參考圖本身就錯，影片只是照著它畫——影片裡錯的地方，在某張參考圖裡也是同樣的錯，而且那張圖跟劇情、提示詞或整部片的進度不符
  （例如劇情已經打到一半，場景圖或鏡位圖卻是剛開局的完整牌牆；場景圖的時段、擺設和前後鏡矛盾；角色圖的服裝和劇情不符）。這種問題改提示詞也沒用。
  鏡位圖、木偶人影片的構圖與角度差異仍然只寫 layout_notes，不算 reference。
ref_problem：cause 是 reference 時，用繁體中文寫出是哪一張參考圖（Picture N 與檔名）、圖裡哪裡不對、跟劇情哪裡矛盾；其他情況填空字串。
ref_fix：cause 是 reference 時，用繁體中文具體描述「正確的參考圖應該畫出什麼」（視角、場景、道具狀態、哪些東西不要出現），讓人拿去請 AI 重畫這張圖；其他情況填空字串。

【鏡位問題另外記錄，不影響判斷】
鏡位以分鏡表的「鏡位」欄和鏡位圖／木偶人影片為準，只看人物位置和角度對不對。
比例上差一點的不用管、也不要寫：邊緣角色多露或少露一些、前景佔比不同、鏡頭稍高稍低稍近稍遠，只要人物都在、左右位置對、畫面自然就略過。
只有明顯的鏡位問題——角度整個不對（例如該俯拍變平視）、景別差很多、該入鏡的人完全沒入鏡或不該入鏡的人跑進來——才寫在 layout_notes（標明第幾張畫面），
不要寫進 reasons，也不能因為這些問題判 redo。這類問題由人修改鏡位圖或木偶人影片。
但主要人物左右對調、主要人物消失或多出人物，仍屬於 position 問題，可以判 redo。
verdict 只依照鏡位以外的問題決定。

【角色外觀建議】
如果角色外觀和角色參考圖有落差，而且這是角色本身的固定特徵（例如耳型、毛色花紋、髮型、配件），
請在 character_suggestions 寫一句可以套用到所有鏡次的英文補充描述，格式為「角色名: 描述」，
例如「老王: Scottish Fold cat, ears folded flat against the head, never upright pointed ears.」。沒有就留空陣列。

【全域 limit 建議】
只要判 redo，就在 limit_suggestions 列出可以預防同類問題再發生的 limit 項目：英文、簡短、寫法同負面提示詞，
只描述不想出現的瑕疵或錯誤（例如 "blocky proxy figures"、"ghosting trails on moving hands"、"duplicated mahjong tiles"），
不可列正常的表情、動作或劇情內容（例如不能寫 "smiling"、"open mouth"、"standing"），也不可列只跟這一鏡有關的東西。
目前已經有的全域 limit：{', '.join(global_limits())}
已經有的不用重複；pass 或沒有適合項目時留空陣列。""" + (f"""

【使用者指出的問題（優先檢查）】
{note}
請逐張畫面特別檢查這個問題。只要確實看得出來，就依它判 redo，並把它寫進 reasons（標明第幾張畫面）；
如果在畫面或聲音檢查結果裡都看不到，請在對應的項目說明裡寫出你檢查了哪些畫面、為什麼判斷不存在。""" if note else "")


_CODEX_DOWN = {"msg": ""}               # Codex 額度用完後，這次執行就不再呼叫 Codex


def run_codex(name, prompt, images, schema_obj):
    if _CODEX_DOWN["msg"]:
        return None, _CODEX_DOWN["msg"]
    exe = shutil.which("codex")
    if not exe:
        return None, "找不到 codex 指令"
    d = PROJECT / REVIEW_FOLDER
    d.mkdir(exist_ok=True)
    schema = d / f"_{name}_schema.json"
    schema.write_text(json.dumps(schema_obj, ensure_ascii=False), encoding="utf-8")
    out = d / f"_{name}_result.json"
    if out.exists():
        out.unlink()
    cmd = [exe, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-C", str(d),
           "--output-schema", str(schema), "-o", str(out), "--color", "never"]
    if CODEX_MODEL:
        cmd += ["-m", CODEX_MODEL]
    for im in images:
        cmd += ["-i", str(im)]
    cmd.append("-")
    try:
        r = subprocess.run(cmd, input=prompt, text=True, encoding="utf-8",
                           errors="replace", capture_output=True, timeout=REVIEW_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return None, "Codex 逾時"
    if not out.exists():
        tail = (r.stderr or "") + (r.stdout or "")
        if "usage limit" in tail.lower():
            m = re.search(r"try again at ([^.\n]+)", tail)
            _CODEX_DOWN["msg"] = "Codex 額度已用完" + (f"（{m.group(1).strip()} 恢復）" if m else "") + "，這次執行不再呼叫 Codex"
            return None, _CODEX_DOWN["msg"]
        return None, "Codex 沒有回傳結果：" + tail[-300:]
    txt = out.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"\{.*\}", txt, flags=re.S)
    try:
        return json.loads(m.group() if m else txt), ""
    except Exception:
        return None, "Codex 回傳格式無法解析：" + txt[:800]


def motion_strip(video, out_jpg, fps=8, width=480, win=6):
    """找出「扣掉鏡頭整體移動後，畫面還在亂動」最嚴重的兩段，各取連續 6 格做成一張圖；回傳 (圖檔, 說明文字) 或 (None, 原因)"""
    try:
        import cv2
        import numpy as np
    except Exception:
        return None, "沒有安裝 OpenCV（pip install opencv-python），略過連續影格檢查"
    cap = cv2.VideoCapture(str(video))
    vf = cap.get(cv2.CAP_PROP_FPS) or 24
    step = max(1, int(round(vf / fps)))
    color, gray, i = [], [], 0
    while True:
        ok, f = cap.read()
        if not ok:
            break
        if i % step == 0:
            hh, ww = f.shape[:2]
            f = cv2.resize(f, (width, int(hh * width / ww)))
            color.append(f)
            gray.append(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY))
        i += 1
    cap.release()
    if len(gray) < win + 1:
        return None, "影片太短，略過連續影格檢查"
    score = []
    for a, b in zip(gray, gray[1:]):
        flow = cv2.calcOpticalFlowFarneback(a, b, None, 0.5, 3, 21, 3, 5, 1.1, 0)
        H, W = a.shape
        ys, xs = np.mgrid[0:H:8, 0:W:8]
        src = np.stack([xs.ravel(), ys.ravel()], 1).astype(np.float32)
        dst = src + flow[ys.ravel(), xs.ravel()]
        M, _ = cv2.estimateAffine2D(src, dst, ransacReprojThreshold=1.0)
        if M is None:
            score.append(1.0)
            continue
        r = np.linalg.norm(dst - (src @ M[:, :2].T + M[:, 2]), axis=1)
        score.append(float((r > 1.0).mean()))
    score = np.array(score)
    sums = np.convolve(score, np.ones(win - 1), "valid")
    picks = []
    for k in np.argsort(-sums):
        if all(abs(int(k) - p) >= win for p in picks):
            picks.append(int(k))
        if len(picks) == 2:
            break
    rows = []
    for p in sorted(picks):
        row = [color[j].copy() for j in range(p, p + win)]
        for j, im in enumerate(row):
            cv2.putText(im, f"{(p + j) / fps:.2f}s", (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
        rows.append(np.hstack(row))
    cv2.imwrite(str(out_jpg), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85])
    times = "、".join(f"{p / fps:.1f}～{(p + win - 1) / fps:.1f} 秒" for p in sorted(picks))
    info = (f"程式量測：扣掉鏡頭整體移動後，平均每兩格之間有 {score.mean() * 100:.0f}% 的畫面還在不規則移動"
            f"（最嚴重的時段 {score.max() * 100:.0f}%）。這個數字也包含人物本身的動作和跟拍時的前後景視差，只是參考，"
            f"請以連續影格圖親眼判斷。連續影格取自變動最大的兩段：{times}。")
    return out_jpg, info


MULTI_REVIEW_SCHEMA = json.loads(json.dumps(REVIEW_SCHEMA))
MULTI_REVIEW_SCHEMA["required"] = MULTI_REVIEW_SCHEMA["required"] + ["best", "closest", "candidates"]
MULTI_REVIEW_SCHEMA["properties"].update({
    "best": {"type": "integer"},
    "closest": {"type": "integer"},
    "candidates": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["index", "verdict", "cause", "reasons", "usable_segments"],
        "properties": {"index": {"type": "integer"},
                       "verdict": {"type": "string", "enum": ["pass", "redo"]},
                       "cause": {"type": "string", "enum": ["none", "random", "prompt", "reference"]},
                       "reasons": {"type": "array", "items": {"type": "string"}},
                       "usable_segments": USABLE_SCHEMA}}},
})


def multi_review(shot, assets, vs, shots=None):
    """480P 多支候選合併成一次審片：回傳 (結果, 挑中或最接近的那支, 錯誤)"""
    _review_ctx["res"] = "480p"
    _review_ctx["strip"] = None
    print(f"  審片中：聲音檢查（{len(vs)} 支）…", flush=True)
    for v in vs:
        v["audio"] = audio_check(Path(v["file"]), shot)
        if not v.get("sheet") or not Path(v["sheet"]).exists():
            sh = make_review_sheet(Path(v["file"]), shot["id"], v["ver"])
            v["sheet"] = str(sh) if sh else ""
    vs = [v for v in vs if v.get("sheet")]
    if not vs:
        return None, None, "沒有縮圖總表"
    ref = ref_video_sheet(shot, assets)
    imgs = [Path(v["sheet"]) for v in vs] + ([ref] if ref else []) + [p for _, p in sorted(assets["pictures"].items())]
    n = len(vs)
    lip_items = []
    for i, v in enumerate(vs, 1):
        lip = make_lip_sheet(Path(v["file"]), shot_as_generated(shot, v), v["ver"])
        if lip:
            imgs.append(lip[0])
            lip_items.append((len(imgs), f"候選 {i}", lip[1], lip[2]))
    tail = f"""

【這次是 {n} 支候選一起審】
請用上面同樣的標準逐支判斷，在 candidates 填每一支的結果（index 1～{n}、verdict、cause、reasons，reasons 要標明是第幾張畫面）。
best：通過的候選裡表現最好的一支編號（表情、動作、對嘴最自然的優先）；全部都不通過就填 0。
closest：best 是 0 時，填最接近通過的那一支編號；best 不是 0 時填同一個編號。
verdict、cause、ghosting、position、appearance、storyboard、forbidden、audio、reasons、scene_frame、ref_problem、ref_fix、layout_notes
這些欄位都描述 best 那一支（best 是 0 就描述 closest 那一支）；全部不通過時，cause 依「所有候選共同的問題」判斷：
大家都有同樣的問題就是 prompt 或 reference，只是各自不同的偶發瑕疵就是 random。"""
    body = (review_prompt(shot_as_generated(shot, vs[0]), assets, vs[0]["audio"], ref, multi=vs) + tail + lip_rule(lip_items)
            + USABLE_RULE + "candidates 每一支也要填自己的 usable_segments。")
    res, err, who = None, "", ""
    if REVIEW_480_BY == "agy":
        print(f"  審片中：{n} 支候選一起交給 Antigravity（直接看 mp4、聽原音）…", flush=True)
        head = ("【僅限唯讀審片】只用 read_file 工具讀取下列影片與圖片，嚴禁修改任何檔案、嚴禁執行任何終端機指令。\n"
                "請先用 read_file 讀取每一支候選影片本身，完整看過動態、聽過原音：\n"
                + "\n".join(f"候選 {i} 影片：{v['file']}" for i, v in enumerate(vs, 1)) + "\n"
                "再依序讀取下列圖片，「附圖 N」就是第 N 張：\n"
                + "\n".join(f"附圖 {i}：{p}" for i, p in enumerate(imgs, 1)) + "\n\n")
        agy_tail = ("\n\n【聲音判斷】語音辨識（Whisper）結果只作輔助：以你實際看影片、聽到的人聲與對嘴為主；"
                    "清楚說出了該句台詞、對嘴正常，即使 Whisper 漏字也要放行。audio 欄位請寫出你實際聽到的台詞內容。"
                    "\n只輸出一個符合指定 JSON schema 的物件，不要任何其他文字。")
        res, err = run_agy(f"{shot['id']}_review{n}", head + body + agy_tail, MULTI_REVIEW_SCHEMA,
                           must_read=[v["file"] for v in vs])
        who = f"Antigravity（合併審片，{AGY_MODEL}）"
        if res is None:
            print(f"  （Antigravity 審片失敗：{str(err)[:200]}）→ 改用 Codex 審")
    if res is None:
        print(f"  審片中：{n} 支候選一起交給 Codex…", flush=True)
        res, err = run_codex(f"{shot['id']}_review{n}", body, imgs, MULTI_REVIEW_SCHEMA)
        who = "Codex（合併審片）"
        if res is None and REVIEW_480_BY != "agy":
            print(f"  （Codex 審片失敗：{str(err)[:200]}）→ 改用 Antigravity 審")
            res, err = run_agy(f"{shot['id']}_review{n}", body, MULTI_REVIEW_SCHEMA)
            who = f"Antigravity（合併審片，{AGY_MODEL}）"
    if res is None:
        return None, None, err
    res["reviewer"] = who
    best = int(res.get("best") or 0)
    best = best if 1 <= best <= n else 0
    close = int(res.get("closest") or 1)
    close = close if 1 <= close <= n else 1
    pick = vs[(best or close) - 1]
    res["best"] = best
    res["verdict"] = "pass" if best else "redo"
    for i, v in enumerate(vs, 1):
        c = next((x for x in res.get("candidates", []) if int(x.get("index") or 0) == i), {})
        v["review"] = dict(res) if v is pick else {"verdict": c.get("verdict", "redo"), "cause": c.get("cause", "random"),
                                                   "reasons": c.get("reasons", []), "reviewer": res.get("reviewer", "")}
        v["usable_segments"] = c.get("usable_segments") or (res.get("usable_segments") if v is pick else []) or []
    print("  候選結果：" + "　".join(f"{v['ver']}={'通過' if (v.get('review') or {}).get('verdict') == 'pass' else '不過'}" for v in vs)
          + (f"　→ 挑中 {pick['ver']}" if best else ""))
    try:
        exp_resolve(shot["id"], res, pick)
    except Exception:
        pass
    return res, pick, ""


def locate_video(v):
    """紀錄裡的影片路徑不見了（例如移到 720p 資料夾後程式被中斷、沒存到新路徑）→ 照檔名到 py 會搬去的資料夾找，找到就更新紀錄裡的路徑"""
    f = Path(v.get("file") or "")
    if v.get("file") and f.is_file():
        return f
    name = re.split(r"[\\/]", str(v.get("file") or ""))[-1]
    if not name:
        return None
    for d in (COMFY / "output" / OUTPUT_SUBFOLDER, Path(FAILED_720_DIR), PROJECT / REVIEW_FOLDER, PROJECT / APPROVED_FOLDER):
        g = d / name
        if g.is_file():
            v["file"] = str(g)
            print(f"  影片被移過，已找到：{g}")
            return g
    return None


def move_failed_720(v):
    """720P 審片沒過的影片移到 FAILED_720_DIR"""
    try:
        src = Path(v.get("file") or "")
        if not src.is_file():
            return
        dst_dir = Path(FAILED_720_DIR)
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        shutil.move(str(src), str(dst))
        v["file"] = str(dst)
        print(f"  720P 沒過的影片已移到：{dst}")
    except Exception as e:
        print(f"  （移動 720P 影片失敗：{e}）")


def run_agy(name, prompt, schema_obj, must_read=None):
    """呼叫 Antigravity CLI（agy，stream-json），回傳 (結果 dict, 錯誤訊息)。
    must_read：一定要用 read_file 讀成功的檔案（例如影片）；沒讀到就當這次失敗，不採用它的結論"""
    exe = AGY_EXE if Path(AGY_EXE).is_file() else shutil.which("agy")
    if not exe:
        return None, "找不到 agy"
    d = PROJECT / REVIEW_FOLDER
    d.mkdir(exist_ok=True)
    schema = d / f"_{name}_agy_schema.json"
    schema.write_text(json.dumps(schema_obj, ensure_ascii=False), encoding="utf-8")
    if len(prompt) > 8000:
        pfile = d / f"_{name}_agy_prompt.txt"
        pfile.write_text(prompt, encoding="utf-8")
        cli_prompt = f"請先用 view_file（或 read_file）讀取 {pfile}，裡面是本次完整指示與資料，讀完後嚴格依指示處理並只輸出指定 JSON。"
    else:
        cli_prompt = prompt
    cmd = [exe, "--model", AGY_MODEL, "--output-format", "stream-json", "--json-schema", str(schema),
           "--add-dir", str(PROJECT), "--disable-slash-commands", "--dangerously-skip-permissions", "-p", cli_prompt]
    r = None
    for attempt in (1, 2):                       # agy 非互動模式偶爾會卡住：逾時就重試一次
        try:
            r = subprocess.run(cmd, text=True, encoding="utf-8", errors="replace", capture_output=True,
                               timeout=REVIEW_TIMEOUT_SEC, cwd=str(d))
            break
        except subprocess.TimeoutExpired:
            if attempt == 1:
                print("  （agy 逾時，重試一次…）", flush=True)
    if r is None:
        return None, "agy 逾時（已重試一次）"
    env, reads = None, []
    for line in (r.stdout or "").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("event") == "result":
            env = ev.get("result") if isinstance(ev.get("result"), dict) else ev
            continue
        su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else ev
        info = su.get("tool_info") or {}
        if su.get("step_type") == "tool" and (su.get("tool_name") or info.get("name")) == "read_file" \
                and su.get("state", "DONE") == "DONE":
            er = info.get("error") or su.get("error") or {}
            reads.append({"params": json.dumps(info.get("parameters", ""), ensure_ascii=False),
                          "ok": not er, "error": (er.get("message", "") if isinstance(er, dict) else str(er))})
    log = ["[read_file]"] + [f"{'OK ' if x['ok'] else 'ERR'} {x['params'][:300]} {x['error'][:200]}" for x in reads]
    (d / f"_{name}_agy_result.txt").write_text("\n".join(log) + "\n\n" + (r.stdout or "")[-20000:]
                                               + "\n\n[stderr]\n" + (r.stderr or "")[-3000:], encoding="utf-8")
    if not isinstance(env, dict):
        return None, "agy 沒有回傳結果：" + ((r.stderr or r.stdout or "")[-600:])
    if env.get("status") != "SUCCESS":
        return None, f"agy 狀態 {env.get('status')}：" + str(env.get("error") or "")[:600]
    norm = lambda t: str(t).replace("\\\\", "/").replace("\\", "/").lower()
    missing = [f for f in (must_read or [])
               if not any(x["ok"] and (norm(f) in norm(x["params"]) or Path(f).name.lower() in x["params"].lower()) for x in reads)]
    if missing:
        return None, "agy 沒有成功讀取：" + "、".join(Path(f).name for f in missing) + "（這次審片不採用）"
    resp = env.get("structured_output") or env.get("response", env)
    if isinstance(resp, str):
        m = re.search(r"\{.*\}", resp, flags=re.S)
        try:
            resp = json.loads(m.group() if m else resp)
        except Exception:
            return None, "agy 回傳的 response 不是 JSON：" + resp[:600]
    return (resp, "") if isinstance(resp, dict) else (None, "agy 回傳的 response 不是物件")


def agy_review(shot, assets, v, note=""):
    """720P 成片交給 Antigravity：直接讀 mp4（看動態、聽原音）與參考圖；失敗時回傳 (None, 錯誤)"""
    audio = v.get("audio") or {}
    ref = ref_video_sheet(shot, assets)
    imgs = [Path(v["sheet"])] + ([ref] if ref else []) + [p for _, p in sorted(assets["pictures"].items())]
    extra = ""
    strip = _review_ctx.get("strip")
    if strip and strip[0]:
        imgs.append(strip[0])
        extra = (f"\n\n【連續影格（附圖 {len(imgs)}）】兩列各是連續 6 格（每格相隔 0.125 秒）。{strip[1]}\n"
                 "只有連續 3 格以上（約 0.35 秒）、正常播放也看得出來的大面積背景流動，或主要人物、關鍵物件嚴重變形，才判 redo；"
                 "單格或 1～2 格的短暫微瑕只寫進 detail_notes。")
    lip = _review_ctx.get("lip")
    if lip:
        imgs.append(lip[0])
        extra += lip_rule([(len(imgs), "", lip[1], lip[2])])
    head = ("【僅限唯讀審片】只用 read_file 工具讀取下列影片與圖片，嚴禁修改任何檔案、嚴禁執行任何終端機指令。\n"
            f"請先用 read_file 讀取這支影片本身，完整看過動態、聽過原音：{v['file']}\n"
            "再依序讀取下列圖片，「附圖 N」就是第 N 張（附圖 1 是這支影片的縮圖總表，其餘是參考圖）：\n"
            + "\n".join(f"附圖 {i}：{p}" for i, p in enumerate(imgs, 1)) + "\n\n")
    tail = ("\n\n【聲音判斷】上面的語音辨識（Whisper）結果只作輔助：以你實際看影片、聽到的人聲與對嘴為主。"
            "清楚說出了該句台詞、對嘴正常，即使 Whisper 漏字也要放行。audio 欄位請寫出你實際聽到的台詞內容。"
            "\n只輸出一個符合指定 JSON schema 的物件，不要任何其他文字。")
    res, err = run_agy(f"{shot['id']}_{v.get('ver', '')}_review", head + review_prompt(shot, assets, audio, ref, note) + extra + USABLE_RULE + tail,
                       REVIEW_SCHEMA, must_read=[v["file"]])
    if res is not None and res.get("verdict") not in ("pass", "redo"):
        return None, "agy 回傳的 verdict 不正確"
    if res is not None:
        res["reviewer"] = f"Antigravity ({AGY_MODEL})"
    return res, err


def codex_review(sheet, shot, assets, audio, note=""):
    ref = ref_video_sheet(shot, assets)
    imgs = [sheet] + ([ref] if ref else []) + [p for _, p in sorted(assets["pictures"].items())]
    extra = ""
    strip = _review_ctx.get("strip")
    if strip and strip[0]:
        imgs.append(strip[0])
        extra = (f"\n\n【連續影格（最後一張附圖，附圖 {len(imgs)}）】兩列各是連續 6 格（每格相隔 0.125 秒，左上角標時間）。"
                 f"{strip[1]}\n請特別檢查：同一個背景物件（牆、窗、家具、牌桌、麻將牌）在連續幾格之間有沒有扭曲、像水一樣流動、融化變形、"
                 "位置亂跳或顏色改變。鏡頭本身平移、推近，或人物自己的動作，不算問題。只有連續 3 格以上（約 0.35 秒）、正常播放也看得出來的大面積背景流動，"
                 "或主要人物、關鍵物件嚴重變形，才判 redo，並在 reasons 寫出時間點；單格或 1～2 格的短暫微瑕只寫進 detail_notes，不判 redo。")
    lip = _review_ctx.get("lip")
    if lip:
        imgs.append(lip[0])
        extra += lip_rule([(len(imgs), "", lip[1], lip[2])])
    res, err = run_codex(f"{shot['id']}_review", review_prompt(shot, assets, audio, ref, note) + extra + USABLE_RULE, imgs, REVIEW_SCHEMA)
    if res is not None and res.get("verdict") not in ("pass", "redo"):
        return None, "Codex 回傳的 verdict 不正確"
    return res, err


# ---------------------------------------------------------------- Codex 改寫提示詞
SECTION_ORDER = ["subject_definitions", "summary", "retention_analysis", "detailed_description",
                 "overall_soundscape", "non_diegetic_music"]
FIX_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": SECTION_ORDER + ["changes", "rule_conflicts"],
    "properties": {**{k: {"type": "string"} for k in SECTION_ORDER},
                   "changes": {"type": "array", "items": {"type": "string"}},
                   "rule_conflicts": {"type": "array", "items": {"type": "string"}}},
}


def note_improve(r, v, res):
    """480P 通過時，把審片的細節提醒記成這鏡的「可加強處」；prompt 先不改，720P 照原樣用同一個 seed 跑"""
    notes = [str(x).strip() for x in (res.get("detail_notes") or []) if str(x).strip()]
    if not notes:
        r.pop("improve_notes", None)
        return
    r["improve_notes"] = {"ver": v.get("ver", ""), "time": time.strftime("%Y-%m-%d %H:%M"), "notes": notes}
    print("  可加強（prompt 先不改；720P 沒過時會一起交給 AI 改）：")
    for x in notes[:6]:
        print(f"    · {x[:200]}")


def user_fix_standard_text():
    """使用者的審片標準＋改寫 Prompt 標準（AI 改寫提示詞時優先級最高）"""
    out = []
    base = user_standard_text()
    if base:
        out.append(base)
    try:
        lines = [x.strip() for x in (Path(__file__).resolve().parent / "rewrite_standard.txt").read_text(encoding="utf-8").splitlines()
                 if x.strip() and not x.strip().startswith("#")]
        if lines:
            out.append("【使用者的改寫 Prompt 標準（優先級最高，必須遵守）】\n" + "\n".join(f"- {x}" for x in lines))
    except Exception:
        pass
    return ("\n\n".join(out) + "\n") if out else ""


def fix_prompt_text(shot, res):
    skill = ""
    if SKILL_FILE and Path(SKILL_FILE).exists():
        skill = Path(SKILL_FILE).read_text(encoding="utf-8", errors="replace")
    cur = "\n\n".join(f"{k}:\n{shot['prompt'].get(k, '')}" for k in SECTION_ORDER)
    problems = "\n".join(f"- {x}" for x in res.get("reasons", []))
    if res.get("user_note"):
        problems = f"- 使用者看片後指出：{res['user_note']}\n" + problems
    return f"""你是短劇分鏡的提示詞編修員。不要執行任何指令、不要修改任何檔案，只輸出修改後的提示詞。
{user_fix_standard_text()}{('以下是撰寫提示詞的技能規則（shortstory-maker）。若與後面「修改規則」衝突，以「修改規則」為準，例如語言一律用 ' + PROMPT_LANGUAGE + '、每鏡上限 ' + str(MAX_SECONDS) + ' 秒：' + chr(10) + skill + chr(10)) if skill else ''}
【分鏡 {shot['id']}】{shot['seconds']} 秒
動作說明（改寫 Prompt 必須完整對應，不能漏掉關鍵動作與道具狀態）：{shot['action']}{story_line(shot)}
鏡位（分鏡表）：{shot.get('camera') or '未填'}
對白：{shot['dialogue_raw']}
{os_prompt_note(shot)}
【專案統一畫面風格（程式會自動加在 summary 開頭，不用重複寫，但描述必須符合）】
{project_style() or '未設定'}

【程式規定一定要有的內容（已經寫在目前的提示詞裡；沒有的話程式生成前會自動補上）：原樣保留，不要刪改，也不要寫出相反的要求】
{("【首幀接續規則】這鏡使用了「<首幀> " + resolve_assets(shot)["first_frame"][1] + "」，程式已將 <Picture 1> 替換為上一鏡最後一格畫面。改寫時不可寫「忽略 <Picture 1> 固定視角」，必須要求嚴格遵循 <Picture 1> 的構圖、視角、光線與桌面擺設接續動作。" + chr(10)) if resolve_assets(shot).get("first_frame") else ""}summary 開頭的任務標籤 [reference generation…] 與「Visual style: …」風格句；limit 行的全域項目；參考圖說明（角色動作參考、麻將牌面參考）；角色補充：
{chr(10).join(char_supplement_lines(resolve_assets(shot))) or '無'}
台詞時間調整加上的「The characters hold or begin their own actions」「Each character holds the current expression and pose」時間段。

【目前的提示詞】
{cur}

【審片發現的問題】（換 seed 也會重複出現，需要改提示詞）
{problems}
審片細節：站位：{res.get('position', '')}；外觀：{res.get('appearance', '')}；禁止項目：{res.get('forbidden', '')}
{("【480P 通過時記下的可加強處（次要，順便改善；不要為了它們大改提示詞）】" + chr(10) + chr(10).join("- " + x for x in res["improve_notes"])) if res.get("improve_notes") else ""}
{exp_hints(issue_cats(" ".join(res.get("reasons", [])) + " " + (res.get("user_note") or "")))}
{fix_history_text(shot['id'], res)}

修改規則：
1. 針對上述問題修改相關描述；沒有問題的內容保留原意，不要刪減劇情與動作。
1b. 六個段落的內容使用 {PROMPT_LANGUAGE} 撰寫（原本是英文的段落也改寫成 {PROMPT_LANGUAGE}）；維持原樣、不翻譯的部分：段落標題（subject_definitions 等）、<Subject N>／<Picture N>／<Video N>／<Audio N> 標籤、時間軸格式「0-1s:」、台詞 <d>[中文]...</d>、retention_analysis 的「limit:」行（英文負面提示詞）、色塊對應（例如 purple → <Subject 2>）；畫面上必須出現的文字用引號標出。描述要正面、具體、精簡，修改時優先刪減或改寫不清楚的句子，不要一直疊加限制句。
2. 保留 <Subject N>、<Picture N>、<Video N> 標記與編號，不可增減參考圖。
3. 台詞保持 <Subject X> (SX)：<d>[中文]...</d>. 格式與原本內容，不可改台詞；</d> 後面要有一個英文句點「.」；畫面外的聲音寫「畫外音 (SN) 從哪裡傳出」，接著寫畫面裡的人嘴唇全程閉合。
4. 防串色：summary 與 detailed_description 不可出現任何色塊顏色詞（purple、yellow、red、blue、紫、黃、紅、藍等）；色塊對應（例如 purple → <Subject 2>）只能寫在 retention_analysis 最後（有 limit 行時放在 limit 行的上一行），只寫對應、不寫「不可把色塊畫成服裝、毛色或物件」這類限制句（全域 limit 已經統一加上）；原本有的限制句請刪掉。
5. 不要讓提示詞變得冗長。若問題是道具或文字細節（例如麻將牌面字形不清），要具體寫出正確外觀（例如 a single clearly legible centered 發 character）。
6. 非劇情音樂沒有內容時填 None。
5c. 鞋子、鞋帶、襪子、髮飾、首飾等小配件的顏色不用特別修正，不要為它加描述或 limit。
5d. 不要為了不影響美觀與劇情的環境細節（牆上的光斑、窗戶光、擺設）寫「移除某某」「改成某某」這類指令；目前提示詞裡若有這類指令（例如「將兩塊重疊的光斑移除」），請刪掉。為了畫面美觀寫在 limit 行的光影項目（例如生硬的矩形光斑、牆面閃爍）可以保留。
5b. 不要為了審片指出的秒數偏差去寫更精確的秒數（例如「7.3 秒前完全離場」）；時間軸維持整數或 0.5 秒的大概安排即可。
6a. 台詞時間：第一句台詞最早從第 1 秒開始，最後一句台詞在影片結束前 1 秒說完；放不下時程式會自動加長影片，不要為了塞進去而刪減台詞或動作。
6b. 所有動物角色（老王和之後出現的每一隻貓）都一定要擬人化：外型保持真實的貓（真實毛色、貓臉、折耳貼頭、不穿衣服），表情和肢體擬人而且可以誇張——表情如得意的嘴角微翹、壞笑、瞇眼斜睨、翻白眼、無奈、心虛偷瞄、驚呆張嘴；肢體如用前掌托下巴、雙掌抱胸、攤開前掌、拍桌、搖頭嘆氣、用掌摀臉、比讚；有人對牠說話就轉頭看向對方並做出擬人反應。只限制兩件事：嘴巴是貓嘴，不畫人類的嘴唇和牙齒；折耳貓的耳朵一直貼頭，不寫耳朵動作。不要寫 Do not anthropomorphize 或 non-anthropomorphic。技能若寫不可擬人，以這條為準。
6c. 每件事只寫在一個欄位，不要在不同欄位重複同樣的提示：台詞、誰說話、說話時間與語氣只寫在 detailed_description；overall_soundscape 只寫場景音與音效，不可出現台詞、說話者、台詞時間、對嘴或「把台詞說清楚」這類要求（寫在那裡模型會亂生成人聲）；外觀不另外用文字描述，一律嚴格照參考圖；畫面瑕疵寫在 retention_analysis 的 limit 行；角色的聲音參考只寫在 subject_definitions（例如「<Subject 4>（阿哲,參考：<Picture 4>,音色：<Audio 1>）」），其他欄位不寫。沒有台詞的鏡頭，「不要有人聲」由程式自動列進 limit 行（human voices, speech, vocal sounds），任何欄位都不要再寫（包括 overall_soundscape 的 no voices）。字幕也由全域 limit 處理，summary 不要寫 No speaking、No subtitles、No text 這類句子，原本有的請刪掉。目前提示詞裡若有重複或寫錯欄位的句子，請刪掉或搬到正確欄位。
6e. retention_analysis 的構圖描述以分鏡表「鏡位」欄與鏡位圖為準，寫得具體（誰在畫面哪裡、邊緣角色露出多少），不要寫跟它們矛盾的構圖；有 <Video 1> 的 v2v 鏡頭：木偶人影片只管人物走位與動作（影片裡攝影機固定），寫「人物走位依照 <Video 1>,鏡頭為<鏡位欄的景別與運鏡>.」一句，運鏡照鏡位欄用文字寫。鏡位圖也只代表開場人物站位，運鏡一樣照鏡位欄用文字寫。
6f. 光線與景深寫在 summary：summary 依序寫劇情動作 1～2 句、光線 1 句、景深 1 句（例如「右側窗外透入傍晚 18:30 琥珀色夕陽,室內已開燈.」「焦點在 <Subject 1> 與熱菜上,後方廚房走道柔和虛化.」）。光線方向、顏色與時段要跟 <Picture 1> 和劇情時間一致，景深依景別決定；光線來自場景圖，不沿用木偶人或白膜的灰色打光。retention_analysis 不寫光線與景深。鏡頭中途光線有變化（開燈、手機螢幕亮起照亮臉）時，才另外寫進 detailed_description 對應的時間段。風格設定檔只放畫風，不寫光線與景深。
6i. 時間軸不要切太細：每段至少 1.5～2 秒、只放一個主要動作；5 秒的鏡頭最多 3 段，8 秒最多 4 段；同一鏡轉頭（視線換對象）不超過 2 次。目前提示詞切得太細（例如每 1 秒一段、一鏡轉頭 3 次以上）就合併或刪掉次要動作。
6j. 檔案欄有平面格局圖（例如 老翰家格局.jpg）時，retention_analysis 要保留或補上一句這一鏡在格局圖的哪個空間（分鏡表鏡位欄有「位置：」就照它寫），用格局圖上的方位描述，不用畫面左右；有 <Video 1> 的 v2v 鏡頭只寫在哪個房間（或人物從哪個房間到哪個房間），運鏡照鏡位欄用文字寫，不交給 <Video 1>。
6k. 動作要寫得詳細：木偶人只有開場鏡位圖、沒有動作影片，畫面中途的每個動作都要在 detailed_description 寫清楚：誰、用哪個身體部位、往哪個方向（畫面左右、朝向誰或哪個物件）、從哪裡移動到哪裡、走幾步、速度與力道、手和道具怎麼接觸、動作結束時停在什麼姿勢；轉身要寫轉向哪一邊，走位要寫相對家具的位置（例如走到丹爐左側）。每個主要動作仍至少 2.5 秒，同一件事只寫一處。
6l. 沒有台詞的鏡頭（對話台詞欄是「無」，只有旁白／OS 也算沒有台詞）：limit: 行一定要加上 human voice, speech, talking（無人聲）。
6n. 聽的人的嘴巴少寫：有台詞的鏡頭，聽的人每個時間段寫一次「lips sealed, chin still」（嘴唇閉著、下巴不動，兩個都要寫，只寫一次），不要再重複描寫他的嘴唇、下巴、jaw；其餘字數寫他看向哪裡、手在做什麼、身體姿勢（一直描述嘴，模型反而容易去動它）。
6m. 技能第四章（防多出人影、多手、道具失控）：a. 一鏡只做一個特效動作（飛劍、結印、施法），不要同時要求喊台詞＋右手結印＋左手施法；分鏡真的要求兩個特效時，動作錯開時間寫，並在 rule_conflicts 註明建議拆鏡。b. 飛劍、光波、懸浮物在動的時候，施術者的身體與手勢寫成靜止錨點（例如 holding body and right sword-finger pose completely stationary as a static anchor），另一手垂放貼身不動（例如 keeping left hand hanging motionless at his side）。c. 不寫「從腰間自己飛出來」這類沒有接觸的起手：開場就讓特效道具已經發光懸浮在目標上方（例如 already hovering glowing in midair above ... with glowing silver energy trails）。d. summary、retention_analysis、detailed_description 不寫任何畫面裡不該出現的人（連 no patrol disciple、unseen patrol 都不寫），只描述空蕩的環境（例如 empty moonlit stone path、empty courtyard）。e. 有木偶人鏡位圖的鏡頭，retention_analysis 寫「<Subject …> completely replace the solid-color proxy figures in <Picture N>, no proxy figures remain and all other areas stay empty.」。f. 容易重複或變大的小道具要鎖死數量與尺寸（例如 Only one spirit egg exists in frame、a tiny 1 cm chopped green scallion bit）。g. 還沒生火、只有月光冷色調的鏡頭，在 retention_analysis 加一行「style-off: smoke, candlelight」（程式會把這鏡 Visual style 裡的煙霧與燭光拿掉，這行不會送出）。
6g. 標點與排版：prompt 的敘述用英文（台詞 <d> 裡用中文），標點只用英文半形 , . ? ! &（列舉用 &，例如「銀白短髮&細金邊老花眼鏡」；句子之間用 .）。全形與半形分號都不可以用；不用「-」項目符號，一行寫一件事；同一件事只寫一次，不要用分號或逗號把不同的事接在同一句後面。例外（維持原樣）：段落標題與時間軸的冒號（summary:、0-1s:）、<Subject N> 等標籤、色塊對應的 →、subject_definitions 的括號（老翰,…,參考：<Picture 2>）、<d>[中文]台詞</d> 裡台詞本身的中文標點與「…」「...」、畫面上必須出現的文字用的引號。
6h. 多物件拼貼參考圖：參考圖是拼了多個物件的拼貼圖（例如 餐廳物件外觀.png）時，在 retention_analysis 用「圖中位置＋名稱＋外觀特徵」逐一點名這鏡畫面裡會出現的物件，並加一行「<Picture N> 只參考物件外觀,不把它的排版&文字說明&白色背景畫進畫面.」；物件顏色以參考圖為準，不另外指定；連續鏡的物件數量與擺放位置要一致。
6d. 各區塊分工：subject_definitions 每個角色一行，只寫「<Subject N>（名字,參考：<Picture N>,外型嚴格遵循參考圖）」，有人聲參考的角色再加「,音色：<Audio N>」，例如「<Subject 1>（艾莉亞,參考：<Picture 2>,外型嚴格遵循參考圖,音色：<Audio 1>）」；不寫身分、外觀、持物、代表色（外觀一律嚴格照參考圖，色塊對應只放在 retention_analysis 最後），不寫動作與限制；summary 先用 1～2 句寫分鏡表的「劇情與動作說明」（誰、做什麼、情緒與結果），接著光線 1 句、景深 1 句，不寫景別、構圖、鏡位圖、人物在畫面哪一邊、秒數、參考圖用法、限制；retention_analysis 寫景別構圖與參考圖怎麼用（構圖以分鏡表「鏡位」欄為準；有 <Video 1> 的 v2v 鏡頭，木偶人影片只管人物走位與動作（影片裡攝影機固定），寫一句「人物走位依照 <Video 1>,鏡頭為<鏡位欄的景別與運鏡>.」，運鏡照鏡位欄用文字寫，不另外描述人物位置；有鏡位圖的鏡頭寫開場畫面的場景、構圖、人物在畫面的位置（鏡位圖只是開場構圖與站位參考，不寫固定構圖、固定機位、固定鏡頭、static shot，運鏡依「鏡位」欄，鏡位欄沒寫運鏡就交給模型），直接寫實際用哪一張，不寫「若有…若無…」二選一）與整段要保持不變的東西，最後放色塊對應與 limit 行，不寫動作過程；detailed_description 用時間軸逐段寫動作、表情、台詞、反應，時間軸剛好涵蓋影片秒數（不超過、不漏段）；overall_soundscape 只寫環境音與物品音效（例如牌碰撞、椅子聲），不寫角色發出的聲音（笑聲、呼吸、驚呼等交給模型判斷）；non_diegetic_music 預設 None。標籤只用 <Picture N>，不用 <Image N>。給模型留空間，不要過度描述。每件事只寫在一個段落：誰、參考圖、音色只在 subject_definitions；劇情 1～2 句、光線、景深只在 summary；站位、構圖、保留程度、色塊對應、limit 只在 retention_analysis；動作、持物、表情、台詞、時間只在 detailed_description。同一件事換了說法寫在別的段落也算重複，寫完要自己逐段檢查並刪掉，只留在規定的段落。時間軸第一段的長度依動作需要決定，不要把進場、拔槍這類動作硬塞在 0-1s 裡，每個主要動作至少給 2.5 秒。入鏡角色以檔案欄與鏡位圖為準：檔案欄沒有某角色的設定圖、鏡位圖也沒有他的色塊，他就不在這個畫面裡——即使台詞提到他、對他說話，也不要讓他入鏡、不要寫他的位置或反應（動物角色「被搭話就轉頭反應」只適用於有入鏡的時候）。不在畫面上的角色不用 <Subject N> 標籤稱呼，直接寫名字（例如「調侃老王請吃宵夜」），也不要在 subject_definitions 定義他。結尾停留：這一鏡的結尾是表情或反應（例如忍笑、故作嚴肅、驚訝、得意）時，讓表情停留 1～2 秒（秒數由分鏡表決定，不要自己改秒數）。寫法：說台詞的那段秒數剛好夠說完就好（一句短台詞約 2 秒）；台詞以「</d>.」結尾，同一段 </d>. 後面不接任何字（後面的字會被唸出來）；說完後的反應（閉唇淺笑、瞥向某人、抬下巴）寫在下一個時間段；沒有台詞的秒數要寫滿畫面裡的動作與表情，不留空檔，否則模型會自己補話；不寫否定句（「還沒有人說話」「沒有人開口」「不再說話」、nobody speaks 都不寫），改寫狀態（lips sealed、silent、holds still）；有台詞而且畫面上有兩個以上的人時：同一個時間段裡先寫聽的人（只寫他在做什麼，句尾一次 lips sealed），再寫說話者，說話者用畫面位置加一個最明顯的外觀特徵標明，接「(SN) says＋語氣: <d>[中文]台詞</d>.」，例如「1.0-3.5s: <Subject 2>, back to camera, stays still with lips sealed. The silver-haired <Subject 1> on the left (S1) says coldly: <d>[中文]站住,東西留下!</d>.」；不要用「兩人」「所有人」（both, everyone）把說話者和聽的人寫在同一句；非說話者盡量安排背對鏡頭、側臉偏開、在前景虛焦或畫面很小；非說話者盡量安排側臉、低頭或背對鏡頭；有出牌、拿牌動作的鏡次：明寫除了正在打出的那一張牌之外，所有牌牆與既有棄牌的位置、排列與形狀全程靜止不動；打出的牌用正面描述（與桌上其他麻將同尺寸、四角方正的長方體，背面朝下、牌面朝上）；落點選空的絨布，避開桌心印花與其他牌；手從牌牆上方經過、平放後收手，不寫拋出、滑出；limit 不寫形狀的相反詞（例如圓形、圓盤），limit 和正文在同一個框裡，寫了反而容易被畫出來；所有動物角色（老王和之後出現的每一隻貓）都一定要擬人化：外型保持真實的貓（真實毛色、貓臉、折耳貼頭、不穿衣服），表情和肢體擬人而且可以誇張——表情如得意的嘴角微翹、壞笑、瞇眼斜睨、翻白眼、無奈、心虛偷瞄、驚呆張嘴；肢體如用前掌托下巴、雙掌抱胸、攤開前掌、拍桌、搖頭嘆氣、用掌摀臉、比讚；有人對牠說話就轉頭看向對方並做出擬人反應。只限制兩件事：嘴巴是貓嘴，不畫人類的嘴唇和牙齒；折耳貓的耳朵一直貼頭，不寫耳朵動作。不要寫 Do not anthropomorphize 或 non-anthropomorphic。
7. 想避免的畫面瑕疵優先用正面描述寫進正文（例如「牌身尺寸與桌上其他麻將一致」「其他人全程閉唇」「折耳全程貼頭」），寫出想要的樣子。只有這幾種情況可以在 limit 行加防錯詞（英文、簡短、只列不要的東西，照技能第四章）：飛劍、光波等特效或懸浮道具的鏡頭加 extra arm, three hands, duplicate limbs, kitchen knife, hand holding blade；有木偶人鏡位圖的鏡頭加 3D mannequin, extra people, extra background person, background silhouettes；容易重複或變大的小道具（蛋、粉包、蔥花等）加對應防錯詞（例如 extra eggs, giant scallion）；85mm 局部特寫加 extra people, extra faces。其他畫面瑕疵不新增 limit 項目；若原本的 limit 行裡有無效或反觸發的舊詞（例如 rising steam、upright ears），可以直接刪掉，只保留確定有效的項目（如 subtitles、blocky proxy figures、human voices）。
   中文「限制：」段落請刪掉。
   但技能規則要求的句子一定要保留，例如色塊與角色對應（例如 purple → <Subject 2>）、v2v 鏡頭的「人物走位依照 <Video 1>,鏡頭為<鏡位欄的景別與運鏡>.」（原本是英文的同義句也算）。
changes 用繁體中文逐條說明你改了什麼。
以下不算衝突，不要寫進 rule_conflicts：
  - 秒數：一律以分鏡表的秒數為準（程式允許 {MIN_SECONDS} 秒以上，不設上限），技能裡的秒數上限在這裡不適用。
  - 交付方式：你在這裡只負責改寫提示詞，技能裡「確認設定、建立 Google 試算表、交付表格」這類流程步驟不適用。
  - limit 行與畫風／任務標籤／人聲參考：limit 只在第 7 條列的情況新增、可刪除反觸發舊詞；原本已有的 Visual style 與 [reference generation] 可保留或交由程式自動補上；人聲參考只寫在 subject_definitions 即可，不必在 retention_analysis 重複。
rule_conflicts：如果技能規則與上面的修改規則互相矛盾，你已照修改規則處理，請用繁體中文逐條寫出「哪一條衝突：技能怎麼寫／程式怎麼要求」；沒有就留空陣列。"""


def apply_prompt_fix(shot, res, assets, sheet, by="codex", video=None):
    refresh_shot_from_storyboard(shot)            # 生成途中你改過 prompt → 以你改的版本為基礎來修
    imgs = [sheet] + [p for _, p in sorted(assets["pictures"].items())]
    if by == "codex" and FIX_BY == "agy":
        by = "agy"
    who = {"claude": "Claude", "agy": "Antigravity"}.get(by, "Codex")

    def ask(sh, extra=""):
        nonlocal who
        if by == "agy":
            head = ("【只改提示詞】只用 read_file 工具讀取下列檔案，嚴禁修改任何檔案、嚴禁執行任何終端機指令；修改後的提示詞只放在回傳的 JSON 裡。\n"
                    + (f"這版影片：{video}（請直接看動態、聽原音，確認審片提到的問題）\n" if video else "")
                    + "依序讀取下列圖片，「附圖 N」就是第 N 張（附圖 1 是這版影片的縮圖總表，其餘是參考圖）：\n"
                    + "\n".join(f"附圖 {i}：{p}" for i, p in enumerate(imgs, 1)) + "\n\n")
            rr, ee = run_agy(f"{shot['id']}_fix", head + fix_prompt_text(sh, res) + extra
                             + "\n只修改和審片問題有關的句子，其他句子一字不改。只輸出一個符合指定 JSON schema 的物件，不要任何其他文字。", FIX_SCHEMA)
            if rr is not None:
                return rr, ee
            print(f"  （Antigravity 改寫失敗：{str(ee)[:200]}）→ 改用 Codex")
            who = "Codex"
        if by == "claude":
            prev = "\n".join(f"- {x}" for x in (res.get("prev_fix_changes") or [])) or "（沒有）"
            prompt = ("請先用 Read 工具依序讀取下列圖片，「附圖 N」就是第 N 張（附圖 1 是這版影片的縮圖總表，其餘是參考圖）：\n"
                      + "\n".join(f"附圖 {i}：{p}" for i, p in enumerate(imgs, 1)) + "\n\n"
                      + fix_prompt_text(sh, res)
                      + f"\n\n【上一次別人改過但仍沒通過的修改】\n{prev}\n請換一個方向解決問題，不要重複同樣的改法。" + extra
                      + "\n只輸出一個 JSON 物件，不要任何其他文字，鍵為：" + "、".join(SECTION_ORDER)
                      + "（值皆為字串）、changes（字串陣列）、rule_conflicts（字串陣列）。")
            return _claude_json(prompt, [PROJECT])
        return run_codex(f"{shot['id']}_fix", fix_prompt_text(sh, res) + extra, imgs, FIX_SCHEMA)

    fix, err = ask(shot)
    if fix is None:
        print(f"  {who} 改寫提示詞失敗：{err}")
        return None
    new = {k: (fix.get(k) or "").strip() for k in SECTION_ORDER}
    if not new["summary"] or not new["detailed_description"]:
        print(f"  {who} 改寫結果不完整，不採用")
        return None
    issues = prompt_lint(shot, new, assets)
    if issues:
        print(f"  程式檢查發現問題，請 {who} 再修一次：\n" + "\n".join(f"    - {x}" for x in issues))
        fix2, err2 = ask(dict(shot, prompt=new), "\n\n【程式檢查發現的問題（必須修正，其他內容不要動）】\n"
                         + "\n".join(f"- {x}" for x in issues))
        if fix2:
            new2 = {k: (fix2.get(k) or "").strip() for k in SECTION_ORDER}
            if new2["summary"] and new2["detailed_description"]:
                fix = dict(fix2, changes=(fix.get("changes") or []) + (fix2.get("changes") or []))
                new = new2
        left = prompt_lint(shot, new, assets)
        if left:
            print("  ⚠ 修正後仍有問題（照用，請你留意）：\n" + "\n".join(f"    - {x}" for x in left))
    text = "\n\n".join(f"{k}:\n{new[k] or 'None'}" for k in SECTION_ORDER)
    if fix.get("rule_conflicts"):
        report_conflicts(runtime=fix["rule_conflicts"], source=f"{shot['id']} 改寫提示詞（{who}）")
    print(f"  提示詞修改（{who}）：")
    for c in fix.get("changes", []):
        print(f"    • {c}")
    sug = PROJECT / REVIEW_FOLDER / f"{shot['id']}_提示詞修改_{time.strftime('%Y%m%d_%H%M')}.txt"
    sug.write_text(text + "\n\n# 修改說明\n" + "\n".join(fix.get("changes", [])), encoding="utf-8")
    if PROMPT_FIX == "auto":
        if not write_prompt_to_storyboard(shot["id"], text):       # 先改電腦裡的分鏡表
            print(f"  本機分鏡表寫入失敗（可能正用 Excel 開著），本次先用新提示詞生成，建議檔：{sug}")
        cloud_queue_push(shot["id"], "prompt", text)                # 再上傳雲端（中斷的話下次啟動補傳）
    else:
        print(f"  建議檔：{sug}（PROMPT_FIX=suggest，不寫回分鏡表，也不採用）")
        return None
    try:
        exp_log_fix(shot, res, shot["prompt"], new, who)
    except Exception as e:
        print(f"  （修正經驗記錄失敗：{str(e)[:80]}）")
    return {"old": shot["prompt"].copy(), "new": new, "changes": fix.get("changes", []), "file": str(sug), "by": who}


def write_prompt_to_storyboard(shot_id, text):
    import openpyxl
    path = find_storyboard()
    try:
        bak = backup_path(path)
        shutil.copy2(path, bak)
        wb = openpyxl.load_workbook(path)
        ws = wb.worksheets[0]
        head = [str(c.value or "").strip() for c in ws[1]]
        c_shot = _shot_col(head)
        c_prompt = next(i for i, h in enumerate(head) if "prompt" in h)
        for row in ws.iter_rows(min_row=2):
            if norm_shot(row[c_shot].value) == shot_id:
                row[c_prompt].value = text
                wb.save(path)
                print(f"  已寫回分鏡表（備份：{bak.name}）")
                return True
    except Exception as e:
        print(f"  寫回分鏡表出錯：{e}")
    return False


def _storyboard_set_cell(shot_id, col_match, value):
    """改本機分鏡表某一鏡的某一欄（欄名包含 col_match）"""
    import openpyxl
    path = find_storyboard()
    try:
        wb = openpyxl.load_workbook(path)
        ws = wb.worksheets[0]
        head = [str(c.value or "").strip() for c in ws[1]]
        c_shot = _shot_col(head)
        c = next(i for i, h in enumerate(head) if col_match in h)
        for row in ws.iter_rows(min_row=2):
            if norm_shot(row[c_shot].value) == shot_id:
                row[c].value = value
                wb.save(path)
                return True
    except Exception as e:
        print(f"  寫回本機分鏡表（{col_match}）出錯：{str(e)[:200]}")
    return False


SYNC_PROMPT = True                 # 生成前把程式自動帶入的內容（風格、任務標籤、全域 limit、參考圖說明、角色補充、閉唇句、台詞時間調整）直接寫進分鏡表，分鏡表看到的就是實際送出的 prompt


def sync_prompt_to_storyboard(shot, assets, r=None):
    """分鏡表 prompt ≠ 實際送出的 prompt → 先寫回本機分鏡表，再上傳雲端（只傳有改的格子）。回傳是否有改"""
    if not SYNC_PROMPT:
        return False
    ep = effective_prompt(shot, assets)
    cur = shot.get("prompt") or {}
    norm = lambda x: re.sub(r"\s+", "", str(x or ""))
    if all(norm(ep.get(k)) == norm(cur.get(k)) for k in SECTION_ORDER):
        return False
    _, secs = dialogue_timing(shot)
    old_key, old_hash = _budget_key(shot), _prompt_hash(shot)
    text = "\n\n".join(f"{k}:\n{ep.get(k) or 'None'}" for k in SECTION_ORDER)
    if not write_prompt_to_storyboard(shot["id"], text):
        print(f"  {shot['id']}：自動內容沒寫進本機分鏡表（可能正用 Excel 開著），這次照樣生成")
    cloud_queue_push(shot["id"], "prompt", text)
    shot["prompt"] = {k: ep.get(k) or "" for k in SECTION_ORDER}
    if secs and secs != shot.get("seconds"):
        _storyboard_set_cell(shot["id"], "秒數", secs)
        cloud_queue_push(shot["id"], "header:秒數", secs)
        print(f"  {shot['id']}：台詞放不下，秒數 {shot.get('seconds')} → {secs}（已寫回分鏡表）"
              + (f"　⚠ 超過 {MAX_SECONDS} 秒 {secs - MAX_SECONDS} 秒" if secs > MAX_SECONDS else ""))
        shot["seconds"] = secs
    print(f"  {shot['id']}：程式自動帶入的內容已寫進分鏡表 prompt 欄")
    if r is not None:
        b = r.get("budget")
        if b and old_key in b.get("keys", []):          # py 自己寫的，不算你改過
            b["keys"] = (b["keys"] + [_budget_key(shot)])[-30:]
        if r.get("direct_720") == old_hash:
            r["direct_720"] = _prompt_hash(shot)
        if r.get("slim_key") == old_key:
            r["slim_key"] = _budget_key(shot)
    return True


def cmd_sync_prompts(shots, targets=None):
    """把（未定稿）鏡次的自動帶入內容一次寫進分鏡表"""
    st = load_state()
    n = 0
    for s in shots:
        if targets and s["id"] not in targets:
            continue
        r = st.get(s["id"], {})
        if not targets and r.get("status") == "定稿":
            continue
        a = resolve_assets(s)
        if a["missing"] or prompt_empty(s):
            continue
        n += sync_prompt_to_storyboard(s, a, r)
    save_state(st)
    print(f"完成：{n} 鏡的 prompt 已寫進分鏡表")


def _storyboard_set_pic1(shot_id, new_name):
    """把這鏡「需要用到的檔案」裡的 <Picture 1> 換成新檔名：先改本機分鏡表，再上傳雲端"""
    pat = re.compile(r"<Picture\s*1>[^\n]*")
    line = f"<Picture 1> {new_name}"
    ok, new = False, None
    try:
        import openpyxl
        path = find_storyboard()
        wb = openpyxl.load_workbook(path)
        ws = wb.worksheets[0]
        head = [str(c.value or "").strip() for c in ws[1]]
        c_shot = _shot_col(head)
        c_files = next(i for i, x in enumerate(head) if "需要用到的檔案" in x or "需要用到的圖片" in x)
        for row in ws.iter_rows(min_row=2):
            if norm_shot(row[c_shot].value) == shot_id:
                old = str(row[c_files].value or "")
                new = pat.sub(line, old, count=1) if pat.search(old) else (line + "\n" + old).strip()
                row[c_files].value = new
                wb.save(path)
                ok = True
                break
    except Exception as e:
        print(f"  場景圖寫回本機分鏡表失敗：{str(e)[:200]}")
    if new is not None:
        cloud_queue_push(shot_id, "files", new)
    return ok


def _storyboard_set_continuity(shot_id, lead="", continuity="獨立鏡", prev_shot_id=""):
    """把該鏡的「鏡頭主角」「承接方式」寫回分鏡表，並依承接方式自動在檔案欄增減 <首幀>"""
    ff_pat = re.compile(r"(?:^|\n)<首幀>[^\n]*")
    ok, new_files = False, None
    try:
        import openpyxl
        path = find_storyboard()
        wb = openpyxl.load_workbook(path)
        ws = wb.worksheets[0]
        head = [str(c.value or "").strip() for c in ws[1]]
        c_shot = _shot_col(head)
        c_files = next(i for i, x in enumerate(head) if "需要用到的檔案" in x or "需要用到的圖片" in x)

        def ensure_col(title):
            idx = next((i for i, x in enumerate(head) if title in x), None)
            if idx is None:
                idx = len(head)
                ws.cell(row=1, column=idx + 1, value=title)
                head.append(title)
            return idx

        c_lead = ensure_col("鏡頭主角")
        c_cont = ensure_col("承接方式")
        for r_idx in range(2, ws.max_row + 1):
            if norm_shot(ws.cell(row=r_idx, column=c_shot + 1).value) == shot_id:
                ws.cell(row=r_idx, column=c_lead + 1, value=lead)
                ws.cell(row=r_idx, column=c_cont + 1, value=continuity)
                old = str(ws.cell(row=r_idx, column=c_files + 1).value or "")
                cleaned = ff_pat.sub("", old).strip()
                if continuity == "首幀接續" and prev_shot_id:
                    new_files = (cleaned + f"\n<首幀> {prev_shot_id}").strip()
                else:
                    new_files = cleaned
                ws.cell(row=r_idx, column=c_files + 1, value=new_files)
                wb.save(path)
                ok = True
                break
    except Exception as e:
        print(f"  鏡頭主角與承接方式寫回分鏡表失敗：{str(e)[:200]}")
    if new_files is not None:
        cloud_queue_push(shot_id, "files", new_files)
    return ok


def best_usable(v):
    """這版影片最長的可用片段（沒有人物殘影等瑕疵）；沒有就回傳 None"""
    segs = [x for x in (v.get("usable_segments") or []) if float(x.get("end", 0)) - float(x.get("start", 0)) >= 0.5]
    return max(segs, key=lambda x: float(x["end"]) - float(x["start"])) if segs else None


def capture_scene(shot, assets, v, k):
    """從影片的可用片段中間截一張畫面，存成「原場景名_NN.png」，換成這鏡的 Picture 1；沒有可用片段就不截；回傳新的 assets 或 None"""
    pic1 = assets["pictures"].get(1)
    video = Path(v.get("file") or "")
    seg = best_usable(v)
    if not pic1 or not video.exists() or not seg:
        return None
    t = (float(seg["start"]) + float(seg["end"])) / 2
    base = re.sub(r"_\d{2}$", "", pic1.stem)
    n = 1
    while (pic1.parent / f"{base}_{n:02d}.png").exists():
        n += 1
    out = pic1.parent / f"{base}_{n:02d}.png"
    ff = shutil.which("ffmpeg")
    if not ff:
        return None
    subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", str(out)], check=False)
    if not out.exists():
        return None
    old_line = re.search(r"<Picture\s*1>[^\n]*", shot["pics_text"])
    new_line = f"<Picture 1> {out.name}"
    shot["pics_text"] = shot["pics_text"].replace(old_line.group(), new_line, 1) if old_line else (new_line + "\n" + shot["pics_text"])
    if "files_text" in shot and shot["files_text"]:
        m = re.search(r"<Picture\s*1>[^\n]*", shot["files_text"])
        if m:
            shot["files_text"] = shot["files_text"].replace(m.group(), new_line, 1)
    _storyboard_set_pic1(shot["id"], out.name)
    print(f"  📷 已從可用片段 {seg['start']}～{seg['end']} 秒的第 {t:.2f} 秒截圖，當這鏡的新場景圖：{out.name}（原本：{pic1.name}，舊圖保留）")
    return resolve_assets(shot)


_review_ctx = {"res": ""}


SPEAKER_RULE = ("對嘴：每句台詞只能有說話者本人張口；其他入鏡角色在別人說話時跟著張嘴、像在一起講話，判 redo（cause 為 prompt）。")


def _res_rule():
    if _review_ctx["res"] == "480p":
        return (SPEAKER_RULE + "這是 480P 試片：審表演、人物位置、台詞、角色外觀、動作，以及麻將牌桌（照上面的麻將牌桌規則）。"
                "背景輕微晃動或扭動、牌面字形看不清楚，因為 480P 解析度低，只記錄、不判 redo。")
    if _review_ctx["res"] == "720p":
        return (SPEAKER_RULE + "這是 720P 成片：除了上面的標準，整片背景或場景明顯扭曲、像水一樣流動、物件融化變形，要判 redo；"
                "麻將牌桌照上面的規則嚴格檢查。")
    return ""


def review_version(shot, assets, v, note="", by="codex", shots=None):
    _review_ctx["res"] = v.get("res") or ("720p" if "_720p" in v.get("file", "") else "480p" if "_480p" in v.get("file", "") else "")
    _review_ctx["strip"] = None
    _review_ctx["lip"] = None
    if Path(v.get("file") or "").exists():
        _review_ctx["lip"] = make_lip_sheet(Path(v["file"]), shot_as_generated(shot, v), v.get("ver", ""))
    if BG_CHECK and _review_ctx["res"] == "720p" and Path(v.get("file") or "").exists():
        print("  審片中：連續影格檢查（背景流動）…", flush=True)
        out = PROJECT / REVIEW_FOLDER / f"{shot['id']}_{v.get('ver', '')}_連續影格.jpg"
        try:
            _review_ctx["strip"] = motion_strip(Path(v["file"]), out)
        except Exception as e:
            _review_ctx["strip"] = (None, f"連續影格檢查失敗：{str(e)[:100]}")
        if not _review_ctx["strip"][0]:
            print(f"  （{_review_ctx['strip'][1]}）")
    video = Path(v["file"])
    print("  審片中：聲音檢查…", flush=True)
    audio = audio_check(video, shot)
    v["audio"] = audio
    if not v.get("sheet") or not Path(v["sheet"]).exists():
        sh = make_review_sheet(video, shot["id"], v["ver"])
        v["sheet"] = str(sh) if sh else ""
    if not v.get("sheet"):
        return None, "沒有縮圖總表，無法審片"
    shot = shot_as_generated(shot, v)
    if by == "claude":
        print("  審片中：交給 Claude…", flush=True)
        out = claude_review(shot, assets, v, shots or [shot], note)
    else:
        out = None
        if (FINAL_REVIEWER == "agy" and _review_ctx["res"] == "720p") or (REVIEW_480_BY == "agy" and _review_ctx["res"] == "480p"):
            print("  審片中：交給 Antigravity（直接看 mp4、聽原音）…", flush=True)
            out = agy_review(shot, assets, v, note)
            if not out[0]:
                print(f"  （Antigravity 審片失敗：{str(out[1])[:200]}）→ 改用 Codex 審")
                out = None
        if out is None:
            print("  審片中：交給 Codex…", flush=True)
            out = codex_review(Path(v["sheet"]), shot, assets, audio, note)
            if not out[0] and not (FINAL_REVIEWER == "agy" and _review_ctx["res"] == "720p") and REVIEW_480_BY != "agy":
                print(f"  （Codex 審片失敗：{str(out[1])[:200]}）→ 改用 Antigravity 審")
                out = agy_review(shot, assets, v, note)
    try:
        if out and out[0]:
            exp_resolve(shot["id"], out[0], v)
    except Exception as e:
        print(f"  （修正經驗回填失敗：{str(e)[:80]}）")
    return out


def print_review(res):
    tag = "通過" if res["verdict"] == "pass" else "重做"
    print(f"  審片結果：{tag}")
    for k, name in (("ghosting", "殘影"), ("position", "站位"), ("appearance", "外觀"),
                    ("storyboard", "分鏡"), ("forbidden", "禁止項目"), ("audio", "聲音")):
        print(f"    {name}：{res.get(k, '')}")
    for x in res.get("reasons", []):
        print(f"    {'✂' if res.get('verdict') == 'pass' and str(x).startswith('可剪') else '✗'} {x}")
    for x in res.get("layout_notes", []):
        print(f"    △ 鏡位：{x}")
    if res.get("cause") == "reference":
        print(f"    ◆ 參考圖問題：{res.get('ref_problem', '')}")
    for x in res.get("detail_notes") or []:
        print(f"    · 細節提醒：{x}")
    for g in res.get("usable_segments") or []:
        print(f"    ✂ 可用片段：{g.get('start', 0)}～{g.get('end', 0)}s（{g.get('note', '')}）")
    lims = res.get("limit_suggestions") or []
    if lims and AUTO_ADD_LIMITS:
        added = add_global_limits(lims)
        if added:
            print(f"    ＋ 已加入全域 limit（{GLOBAL_LIMIT_FILE}）：" + "、".join(added))
    sugg = res.get("character_suggestions") or []
    if sugg:
        f = PROJECT / REVIEW_FOLDER / "角色補充建議.txt"
        with open(f, "a", encoding="utf-8") as fh:
            for x in sugg:
                fh.write(x.strip() + "\n")
        for x in sugg:
            print(f"    ☆ 角色補充建議：{x}")
        print(f"      （確認後請自己複製到 {PROJECT / CHAR_SUPPLEMENT_FILE}，所有鏡次都會套用；建議也存在 {f.name}）")


# ---------------------------------------------------------------- 生成
def acquire_lock():
    """同一時間只讓一支 h3_batch 使用 ComfyUI（老王、小說等專案共用），避免互相重開 ComfyUI"""
    lock = COMFY / "user" / "h3_batch.lock"
    while lock.exists():
        try:
            pid = int(lock.read_text().split()[0])
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                               capture_output=True, text=True, errors="replace")
            if str(pid) not in r.stdout:
                break   # 上次沒正常結束，舊鎖作廢
        except Exception:
            break
        print("\r另一個專案正在用 ComfyUI 生成，等待中…", end="", flush=True)
        time.sleep(30)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(f"{os.getpid()} {PROJECT}")
    return lock


def release_lock(lock):
    try:
        if lock.exists() and lock.read_text().split()[0] == str(os.getpid()):
            lock.unlink()
    except Exception:
        pass


def keep_awake(on):
    """執行期間不讓 Windows 進入睡眠（螢幕可以關）"""
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass


_gpu = {"busy": 0.0, "last_end": None, "last_tag": None}


def gpu_temp():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15).stdout
        return max(int(x) for x in out.split() if x.strip().isdigit())
    except Exception:
        return None


GPU_REST_FILE = COMFY / "user" / "h3_gpu_rest.json"   # 顯卡累計工作時間存檔：排隊、多專案、重開程式都接著算


def _gpu_load():
    try:
        d = json.loads(GPU_REST_FILE.read_text(encoding="utf-8"))
        if _gpu["last_end"] is None or (d.get("last_end") or 0) > _gpu["last_end"]:
            _gpu.update(busy=float(d.get("busy") or 0), last_end=d.get("last_end"), last_tag=d.get("last_tag"))
    except Exception:
        pass


def gpu_note_done(tag, seconds):
    """一支生成完：累計顯卡工作時間（存檔，下一個程式接著算）"""
    _gpu_load()
    _gpu["busy"] += max(0.0, float(seconds or 0))
    _gpu["last_end"] = time.time()
    _gpu["last_tag"] = tag
    try:
        GPU_REST_FILE.write_text(json.dumps(_gpu), encoding="utf-8")
    except Exception:
        pass


def gpu_rest():
    """下一支開始前：依上一支是 480P／720P 休息；累計超過上限就長休息；最後等降溫"""
    _gpu_load()
    if _gpu["last_end"] is None:
        return
    base = REST_AFTER_720_MIN if _gpu["last_tag"] == "720p" else REST_AFTER_480_MIN
    idle = time.time() - _gpu["last_end"]
    if idle >= LONG_REST_MIN * 60:
        _gpu["busy"] = 0.0                      # 已經閒置夠久，算長休息過了
    long_rest = _gpu["busy"] >= LONG_RUN_LIMIT_MIN * 60
    minutes = max(base, LONG_REST_MIN) if long_rest else base
    left = int(minutes * 60 - idle)
    if long_rest:
        print(f"  顯卡已累計生成 {_gpu['busy'] / 60:.0f} 分鐘，長休息 {minutes} 分鐘")
    for t in range(left, 0, -1):
        print(f"\r  顯卡休息中：{t // 60:02d}:{t % 60:02d}", end="", flush=True)
        time.sleep(1)
    if left > 0:
        print()
    if long_rest:
        _gpu["busy"] = 0.0
        try:
            GPU_REST_FILE.write_text(json.dumps(_gpu), encoding="utf-8")
        except Exception:
            pass
    if GPU_TEMP_RESUME_C:
        t0 = time.time()
        temp = gpu_temp()
        while temp is not None and temp > GPU_TEMP_RESUME_C:
            waited = (time.time() - t0) / 60
            if waited >= GPU_TEMP_MAX_WAIT_MIN:
                print(f"\n  ⚠ 等了 {GPU_TEMP_MAX_WAIT_MIN} 分鐘顯卡仍有 {temp}°C，照樣繼續")
                break
            print(f"\r  等顯卡降溫：目前 {temp}°C（{GPU_TEMP_RESUME_C}°C 以下才繼續，已等 {waited:.0f} 分鐘）", end="", flush=True)
            time.sleep(30)
            temp = gpu_temp()
        else:
            if temp is not None:
                print(f"  顯卡溫度 {temp}°C，繼續")


def generate_version(conv, base, s, a, st, megapixels=None, tag="", seed=None, ab_limit=False):
    _LIMIT_AB["on"] = bool(ab_limit)
    try:
        return _generate_version(conv, base, s, a, st, megapixels, tag, seed, ab_limit)
    finally:
        _LIMIT_AB["on"] = False


def _generate_version(conv, base, s, a, st, megapixels=None, tag="", seed=None, ab_limit=False):
    r = st.setdefault(s["id"], {})
    vers = r.setdefault("versions", [])
    ver = f"v{len(vers) + 1}"
    seed = seed or random.randint(1, 2 ** 48)
    prefix = f"{OUTPUT_SUBFOLDER}/{project_label()}_{s['id']}_{ver}" + (f"_{tag}" if tag else "")
    if DIRECTOR_MODE:
        api = build_director_api(base, s, a, seed, prefix)
    else:
        api = conv.convert(build_ui_workflow(base, s, a, seed, prefix, megapixels))
    _sh, _sec = dialogue_timing(s)
    _p1 = a["pictures"].get(1)
    if _p1 and _sec > LONG_SHOT_WARN_SEC and any(k in _p1.name for k in LONG_SHOT_KEYWORDS):
        print(f"\n  ⚠ {s['id']} 實際 {_sec} 秒，超過 {LONG_SHOT_WARN_SEC} 秒，麻將桌鏡頭越長越容易走樣，建議之後拆鏡")
    print(f"\n▶ {s['id']} {ver} {tag}" + ("【對照組：加舊 limit】" if ab_limit else "") + f"  {_sec}秒" + (f"（分鏡表 {s['seconds']} 秒，台詞前後留白加長）" if _sec != s['seconds'] else "") + f"  seed={seed}  圖片槽={sorted(a['pictures'])}  影片槽={sorted(a['videos'])}")
    exp = expected_gen_seconds(st, tag, _sec, {x: y for x, y in _SHOT_SECS.items()})
    _slow.update(expect=exp, label=f" {_sec} 秒 {tag} ", warned=False)
    took = run_prompt(api)
    video = find_output(prefix)
    if not video:
        raise RuntimeError(f"生成完成但在 output\\{OUTPUT_SUBFOLDER} 找不到 {Path(prefix).name}*.mp4")
    sheet = make_review_sheet(video, s["id"], ver)
    v = {"ver": ver, "res": tag, "seed": seed, "file": str(video), "sheet": str(sheet) if sheet else "",
         "seconds_taken": int(took), "video_seconds": _sec, "time": time.strftime("%Y-%m-%d %H:%M"),
         "prompt_used": dict(s["prompt"])}          # 生成當時的提示詞：審片時拿它比對
    if OFFSCREEN_TTS and offscreen_lines(s):
        v["offscreen"] = [{k: x[k] for k in ("name", "source", "text", "start", "end")} for x in offscreen_lines(s)]
    if LIMIT_AB_TEST and tag == "480p":
        v["limit_ab"] = "有" if ab_limit else "無"
    try:
        ep = effective_prompt(s, a, send=True)
        full = PROJECT / REVIEW_FOLDER / f"{s['id']}_{ver}_實際prompt.txt"
        full.write_text("\n\n".join(f"{k}:\n{(ep.get(k) or '').strip() or 'None'}" for k in SECTION_ORDER), encoding="utf-8")
        v["prompt_full_file"] = str(full)
    except Exception as e:
        print(f"  （存實際 prompt 失敗：{str(e)[:80]}）")
    vers.append(v)
    r["status"] = "待審"
    save_state(st)
    slow = f"（比平常久 {took / exp:.1f} 倍）" if exp and took > exp * SLOW_WARN_RATIO else ""
    print(f"\n  完成，耗時 {int(took)} 秒{slow} → {video}")
    if slow:
        v["slow"] = round(took / exp, 1)
        save_state(st)
    return v


_SHOT_SECS = {}
BUDGET_480 = 9                     # 同一套做法（你沒改過素材或 prompt）下，480P 最多生成幾支（不管中間有沒有通過，都累計）
BUDGET_720 = 2                     # 同一套做法下，720P 最多生成幾支；任一額度用完就停下來，狀態改成「需換方法」
if DIRECTOR_MODE:
    BUDGET_720 = DIRECTOR_BUDGET_720


def _budget_key(shot, prompt=None):
    """分辨「你改過素材或 prompt」：prompt 六段＋檔案欄去掉空白後的雜湊；Codex 改的 prompt 會另外記下來，不算你改的"""
    pr = prompt if prompt is not None else shot.get("prompt", {})
    t = "".join(str(pr.get(k) or "") for k in SECTION_ORDER) + "|" + (shot.get("files_text") or shot.get("pics_text") or "")
    return _hash(re.sub(r"\s+", "", t))


def exp_note_manual(r, shot):
    """偵測到 py 以外的修改：AI 還沒有結果的修改結案（不算成敗），並把這次手動修改記進修正經驗"""
    data = _exp_load()
    for e in data:
        if e.get("project") == PROJECT.name and e.get("shot") == shot["id"] and e.get("result") is None:
            e["result"] = {"verdict": None, "fixed": [], "still": [], "ver": "", "superseded": "被手動修改取代"}
    _exp_save(data)
    vs = r.get("versions", [])
    old = next((v.get("prompt_used") for v in reversed(vs) if v.get("prompt_used")), None)
    last = next((v.get("review") for v in reversed(vs) if (v.get("review") or {}).get("verdict") == "redo"), None) or {}
    if old is None:
        return
    same_prompt = _hash(re.sub(r"\s+", "", json.dumps(old, ensure_ascii=False, sort_keys=True))) == \
        _hash(re.sub(r"\s+", "", json.dumps(shot.get("prompt", {}), ensure_ascii=False, sort_keys=True)))
    who = "手動修改（py 以外，檔案欄）" if same_prompt else "手動修改（py 以外）"
    exp_log_fix(shot, last, old, shot.get("prompt", {}), who)


def _exp_done(e):
    r = e.get("result")
    return bool(r) and not r.get("superseded")


def budget_of(r, shot):
    b = r.get("budget")
    k = _budget_key(shot)
    if not b or k not in b.get("keys", []):
        if b:
            print(f"  {shot['id']} 的素材或 prompt 有改過 → 生成額度重新計算（480P {BUDGET_480} 支、720P {BUDGET_720} 支）")
            try:
                exp_note_manual(r, shot)
                print("  已把這次手動修改記進修正經驗（下一版的審片結果會算在這次修改上）")
            except Exception as e:
                print(f"  （記錄手動修改失敗：{str(e)[:80]}）")
        b = {"keys": [k], "n480": 0, "n720": 0}
        r["budget"] = b
    return b


def budget_note_scene(r, shot):
    """py 自己截圖換掉 Picture 1：記下新的檔案欄版本，下次不會被當成你手動改的，也不重新計算額度"""
    if r.get("budget"):
        r["budget"]["keys"] = (r["budget"]["keys"] + [_budget_key(shot)])[-30:]


def budget_note_fix(r, shot, fixed):
    """Codex／Claude 改完 prompt：記下新版本，下次讀到它不會被當成你改的"""
    if fixed and r.get("budget"):
        r["budget"]["keys"] = (r["budget"]["keys"] + [_budget_key(shot, fixed.get("new") or {})])[-30:]


SLIM_ON_BUDGET = True              # 生成額度用完時，先讓 AI 幫 prompt 瘦身（刪重複、合併同義句），寫回分鏡表後重新給一份額度；同一版 prompt 只瘦身一次


def can_slim(r, shot):
    """額度用完的這版 prompt 還沒瘦身過"""
    return SLIM_ON_BUDGET and PROMPT_FIX == "auto" and r.get("slim_key") != _budget_key(shot)


def slim_prompt_text(shot, assets):
    skill = ""
    if SKILL_FILE and Path(SKILL_FILE).exists():
        skill = Path(SKILL_FILE).read_text(encoding="utf-8", errors="replace")
    cur = "\n\n".join(f"{k}:\n{shot['prompt'].get(k, '')}" for k in SECTION_ORDER)
    return f"""你是短劇分鏡的提示詞編修員。不要執行任何指令、不要修改任何檔案，只輸出瘦身後的提示詞。
這一鏡已經用同一份提示詞生成很多次都沒通過。提示詞太長、重複太多時，模型會忽略其中一部分，所以這次只做「瘦身」，不加新要求。
{('以下是撰寫提示詞的技能規則（shortstory-maker），格式與標點照它：' + chr(10) + skill + chr(10)) if skill else ''}
【分鏡 {shot['id']}】{shot['seconds']} 秒
動作說明（改寫 Prompt 必須完整對應，不能漏掉關鍵動作與道具狀態）：{shot['action']}{story_line(shot)}
對白：{shot['dialogue_raw']}
{os_prompt_note(shot)}
【程式會自動加上的內容（提示詞裡如果也寫了，就是重複，可以刪掉）】
專案畫面風格：{project_style() or '未設定'}
角色補充：
{chr(10).join(char_supplement_lines(assets)) or '無'}
全域 limit：{', '.join(global_limits()) or '無'}
動作參考圖、麻將牌面參考圖的說明句.

【瘦身規則】
1. 刪除重複：同一件事在不同段落或同一段落寫了好幾次，只留一次，放在最適合的段落（角色外觀在 subject_definitions、保持不變的東西在 retention_analysis、動作在 detailed_description）。
2. 合併同義句：好幾句在說同一件事（例如「全程靜止不動」「維持原位」「位置不變」），合併成一句最清楚的。
3. 刪掉和上面「程式會自動加上的內容」重複的句子。
4. 一定要保留、一字不改：台詞（<Subject X> (SX)：<d>…</d>. 整段）、時間軸的秒數區間（0-1s: 這類）、站位與左右關係、物件數量、色塊對應（例如 purple → <Subject 2>）、limit: 行、<Subject N>／<Picture N>／<Video N>／<Audio N> 標籤。
5. 每一個只出現一次的獨特資訊都要保留，不可以為了變短把它刪掉；不新增任何新的描述或要求。
6. 段落順序與標題不變：{'、'.join(SECTION_ORDER)}。

【目前的提示詞】
{cur}

changes 用繁體中文逐條寫出刪了或合併了什麼；rule_conflicts 沒有就給空陣列。"""


def slim_prompt(shot, assets):
    """額度用完時幫 prompt 瘦身：成功回傳 {"old","new","changes","file","by"}，失敗回傳 None"""
    text = slim_prompt_text(shot, assets)
    tail = "\n只輸出一個符合指定 JSON schema 的物件，不要任何其他文字。"
    fix, err, who = None, "", ""
    if FIX_BY == "agy":
        fix, err = run_agy(f"{shot['id']}_slim", "【只改提示詞】嚴禁修改任何檔案、嚴禁執行任何終端機指令；結果只放在回傳的 JSON 裡。\n\n" + text + tail, FIX_SCHEMA)
        who = "Antigravity"
        if fix is None:
            print(f"  （Antigravity 瘦身失敗：{str(err)[:200]}）→ 改用 Codex")
    if fix is None:
        fix, err = run_codex(f"{shot['id']}_slim", text, [], FIX_SCHEMA)
        who = "Codex"
    if fix is None:
        print(f"  {who} 瘦身失敗：{err}")
        return None
    new = {k: (fix.get(k) or "").strip() for k in SECTION_ORDER}
    old = shot["prompt"]
    if not new["summary"] or not new["detailed_description"]:
        print("  瘦身結果不完整，不採用")
        return None
    # 防呆：台詞、時間軸、limit 行都不能少
    olines = expected_lines({"dialogue_raw": old.get("detailed_description", "")})
    nlines = expected_lines({"dialogue_raw": new["detailed_description"]})
    if [x.strip() for x in olines] != [x.strip() for x in nlines]:
        print("  瘦身後台詞跟原本不一樣，不採用")
        return None
    ots = [m.group(0) for m in _TS.finditer(old.get("detailed_description", "") or "")]
    nts = [m.group(0) for m in _TS.finditer(new["detailed_description"])]
    if [re.sub(r"\s", "", x) for x in ots] != [re.sub(r"\s", "", x) for x in nts]:
        print("  瘦身後時間軸跟原本不一樣，不採用")
        return None
    olim = re.search(r"^\s*limit\s*:.*$", old.get("retention_analysis", "") or "", flags=re.M | re.I)
    if olim and olim.group(0).strip() not in new["retention_analysis"]:
        print("  瘦身後 limit 行不見了，不採用")
        return None
    olen = len("".join(str(old.get(k) or "") for k in SECTION_ORDER))
    nlen = len("".join(new.values()))
    if nlen >= olen:
        print(f"  瘦身後沒有變短（{olen} → {nlen} 字），不採用")
        return None
    issues = prompt_lint(shot, new, assets)
    if issues:
        print("  ⚠ 瘦身後程式檢查有問題（照用，請你留意）：\n" + "\n".join(f"    - {x}" for x in issues))
    out = "\n\n".join(f"{k}:\n{new[k] or 'None'}" for k in SECTION_ORDER)
    print(f"  提示詞瘦身（{who}）：{olen} → {nlen} 字")
    for c in fix.get("changes", []):
        print(f"    • {c}")
    sug = PROJECT / REVIEW_FOLDER / f"{shot['id']}_提示詞瘦身_{time.strftime('%Y%m%d_%H%M')}.txt"
    sug.write_text(out + "\n\n# 瘦身說明\n" + "\n".join(fix.get("changes", [])), encoding="utf-8")
    if not write_prompt_to_storyboard(shot["id"], out):          # 先改電腦裡的分鏡表
        print(f"  本機分鏡表寫入失敗（可能正用 Excel 開著），本次先用瘦身後的提示詞生成，建議檔：{sug}")
    cloud_queue_push(shot["id"], "prompt", out)                   # 再上傳雲端
    return {"old": dict(old), "new": new, "changes": fix.get("changes", []), "file": str(sug), "by": who}


def cmd_slim(shots, st, targets):
    """功能表 24：手動幫 prompt 瘦身（刪重複、合併同義句；台詞、時間軸、limit 行不動），寫回分鏡表，不生成"""
    for s in shots:
        if s["id"] not in targets:
            continue
        print(f"\n{s['id']}")
        if prompt_empty(s):
            print("  prompt 是空的，略過")
            continue
        old_key = _budget_key(s)
        res = slim_prompt(s, resolve_assets(s))
        if not res:
            continue
        s["prompt"] = res["new"]
        r = st.setdefault(s["id"], {})
        b = r.get("budget")
        if b and old_key in b.get("keys", []):            # py 改的，不算你手動改（額度不重算）
            b["keys"] = (b["keys"] + [_budget_key(s)])[-30:]
        if r.get("slim_key") == old_key:
            r["slim_key"] = _budget_key(s)
        r["slimmed"] = {"time": time.strftime("%Y-%m-%d %H:%M"), "by": res["by"], "file": res["file"]}
        save_state(st)
        print(f"  已寫回分鏡表（瘦身前後對照：{Path(res['file']).name}）")


def try_slim(r, s, a):
    """額度用完：瘦身成功就把新 prompt 套到這鏡、重新給一份額度，回傳 True"""
    if not can_slim(r, s):
        return False
    print(f"  {s['id']} 生成額度用完 → 先幫 prompt 瘦身（刪重複、合併同義句）…")
    res = slim_prompt(s, a)
    if not res:
        r["slim_key"] = _budget_key(s)            # 這版瘦身失敗，不再重試
        return False
    s["prompt"] = res["new"]
    k = _budget_key(s)
    r["budget"] = {"keys": [k], "n480": 0, "n720": 0}
    r["slim_key"] = k
    r.pop("closest", None)
    r.pop("direct_720", None)
    r["slimmed"] = {"time": time.strftime("%Y-%m-%d %H:%M"), "by": res["by"], "file": res["file"]}
    print(f"  已寫回分鏡表，重新給一份額度（480P {BUDGET_480} 支、720P {BUDGET_720} 支）")
    return True


FORCE_720 = {"on": False, "seed_ver": ""}   # 功能表 4 選「直接跑 720P」時設定
TEST_GEN = {"res": "480p", "n": 1}            # 功能表 20 試片：解析度與每鏡支數


def cmd_test_gen(shots, st, only, res="480p", n=1):
    """試片：只生成、不審片、不跑下一段、不算生成額度、不算 limit 對照；跑完狀態設為「待審」（定稿的鏡次維持定稿）"""
    base = director_base() if DIRECTOR_MODE else json.loads(Path(WORKFLOW_FILE).read_text(encoding="utf-8"))
    _SHOT_SECS.update({s["id"]: dialogue_timing(s)[1] for s in shots})
    todo = [s for s in shots if s["id"] in only]
    if not todo:
        print("分鏡表裡找不到這些鏡次。")
        return
    if not comfy_alive():
        sys.exit(f"連不到 ComfyUI（{COMFY_URL}），請先啟動 ComfyUI。")
    mp = PREVIEW_MEGAPIXELS if res == "480p" else FINAL_MEGAPIXELS
    print(f"試片（不審片、不算額度、不算 limit 對照）：{' '.join(s['id'] for s in todo)}，{res} 每鏡 {n} 支")
    lock = acquire_lock()
    keep_awake(True)
    first = True
    try:
        with (NoConverter() if DIRECTOR_MODE else Converter(base)) as conv:
            for s in todo:
                a = resolve_assets(s)
                if a["missing"] or not s["seconds"] or not (MIN_SECONDS <= s["seconds"]):
                    print(f"略過 {s['id']}：素材或秒數有問題（先跑功能 1 檢查素材）：{'、'.join(a['missing'])}")
                    continue
                if prompt_empty(s):
                    print(f"略過 {s['id']}：prompt 是空白")
                    continue
                r = st.setdefault(s["id"], {})
                before = r.get("status")
                made = []
                for _k in range(n):
                    gpu_rest()                     # 上一支（包括排隊中前一個動作）剛結束就先休息
                    first = False
                    try:
                        v = generate_version(conv, base, s, a, st, mp, res)
                    except VramError as e:
                        print(f"\n  ✗ {s['id']} {e}")
                        free_vram()
                        continue
                    v.pop("limit_ab", None)
                    v["manual_test"] = True
                    gpu_note_done(res, v.get("seconds_taken"))
                    made.append(v["ver"])
                r["status"] = "定稿" if before == "定稿" else ("待審" if made else before)
                save_state(st)
                if made:
                    print(f"  {s['id']} 試片完成：{'、'.join(made)}（狀態：{r['status']}；影片在 ComfyUI output\\{OUTPUT_SUBFOLDER}）")
    except Exception as e:
        print(f"\n試片中止：{str(e)[:300]}")
    finally:
        keep_awake(False)
        release_lock(lock)
    print("\n試片完成。看完可以：功能 8 交給 AI 審片、功能 9 直接定稿、或改 prompt 後再試。")


def cmd_generate(shots, st, only, redo, dry, review=True, ask_budget=True):
    base = director_base() if DIRECTOR_MODE else json.loads(Path(WORKFLOW_FILE).read_text(encoding="utf-8"))
    _SHOT_SECS.update({s["id"]: dialogue_timing(s)[1] for s in shots})
    for x in redo:
        st.setdefault(norm_shot(x), {})["status"] = "重生"
    todo = []
    for s in shots:
        r = st.get(s["id"], {})
        if only and s["id"] not in only:
            continue
        if s.get("hidden") or r.get("locked"):
            if only:
                print(f"略過 {s['id']}：{'隱藏鏡' if s.get('hidden') else '已鎖定（完全確定不再改）'}")
            continue
        if not only and r.get("status") in ("定稿", "待審", "需人工", "需改鏡位", "需換參考圖"):
            continue
        if not only and r.get("status") == "需換方法" and _budget_key(s) in (r.get("budget") or {}).get("keys", []) \
                and not can_slim(r, s):
            continue                       # 額度用完、瘦身過了、你也還沒改素材或 prompt → 不再自動生成
        todo.append(s)
    if not todo:
        print("沒有需要生成的鏡次。")
        return
    if not comfy_alive():
        sys.exit(f"連不到 ComfyUI（{COMFY_URL}），請先啟動 ComfyUI。")

    print(f"本次要生成：{' '.join(s['id'] for s in todo)}")
    lock = acquire_lock()
    first = True
    oom_in_row = 0
    failed = []
    layout_skip = []
    keep_awake(True)
    try:
      with (NoConverter() if DIRECTOR_MODE else Converter(base)) as conv:
          for s in todo:
              refresh_shot_from_storyboard(s)       # 前面幾鏡在生成時你改過這一鏡 → 用最新內容，不會被舊的蓋掉
              a = resolve_assets(s)
              if a["missing"] or not s["seconds"] or not (MIN_SECONDS <= s["seconds"]):
                  print(f"略過 {s['id']}：素材或秒數有問題（先跑 --check）")
                  continue
              if wait_prev(s, st):
                  print(f"略過 {s['id']}：{wait_prev(s, st)}")
                  continue
              if not dry:
                  apply_story_sync(s, a, st.get(s["id"]))      # 劇情欄改過 → prompt 跟著改（以劇情欄為準）
              if not dry and apply_fit_seconds(s, a, st.get(s["id"])):
                  save_state(st)
                  _SHOT_SECS[s["id"]] = dialogue_timing(s)[1]
              if not dry:
                  st.setdefault(s["id"], {})["story_src"] = story_src(s)   # 記下這次 prompt 對應的劇情與台詞
                  save_state(st)
              if prompt_empty(s):
                  if not PROMPT_WRITER or not claude_write_prompt(s, a, shots):
                      print(f"略過 {s['id']}：prompt 是空白，也沒有寫成")
                      continue
              if dry:
                  if DIRECTOR_MODE:
                      ui = api = build_director_api(base, s, a, 123, f"{OUTPUT_SUBFOLDER}/{project_label()}_{s['id']}_test")
                  else:
                      ui = build_ui_workflow(base, s, a, 123, f"{OUTPUT_SUBFOLDER}/{project_label()}_{s['id']}_test")
                      api = conv.convert(ui)
                  out = PROJECT / "_測試工作流"
                  out.mkdir(exist_ok=True)
                  (out / f"{s['id']}_UI.json").write_text(json.dumps(ui, ensure_ascii=False), encoding="utf-8")
                  (out / f"{s['id']}_API.json").write_text(json.dumps(api, ensure_ascii=False, indent=1), encoding="utf-8")
                  print(f"[測試] {s['id']} 已輸出到 {out}（API 節點數 {len(api)}）")
                  continue

              r = st.setdefault(s["id"], {})
              b = budget_of(r, s)
              if (b["n720"] >= BUDGET_720 or (not DIRECTOR_MODE and b["n480"] >= BUDGET_480 and not r.get("closest") and not FORCE_720["on"])) \
                      and try_slim(r, s, a):
                  save_state(st)
                  b = r["budget"]
              if b["n720"] >= BUDGET_720 or (not DIRECTOR_MODE and b["n480"] >= BUDGET_480 and not r.get("closest") and not FORCE_720["on"]):
                  ans = input(f"  {s['id']} 這套做法的生成額度已用完（480P {b['n480']}/{BUDGET_480}、720P {b['n720']}/{BUDGET_720}）。"
                              "要重新給一份額度嗎？(y/N)：").strip().lower() if (only and ask_budget) else ""
                  if ans != "y":
                      r["status"] = "需換方法"
                      save_state(st)
                      print(f"  略過 {s['id']}（狀態：需換方法）：請換關鍵畫面、簡化動作、自己改 prompt，或從可用片段裡挑；改過就會重新給額度")
                      continue
                  b.update(n480=0, n720=0)
                  r.pop("closest", None)
              if sync_prompt_to_storyboard(s, a, r):
                  save_state(st)

              def gen(megapixels, tag, seed=None, ab=False):
                  """生成一支；爆顯存就重開 ComfyUI 再試一次。失敗回傳 None（這鏡跳過）"""
                  nonlocal first, oom_in_row
                  gpu_rest()                       # 上一支（包括排隊中前一個動作）剛結束就先休息
                  first = False
                  try:
                      v = generate_version(conv, base, s, a, st, megapixels, tag, seed, ab)
                      oom_in_row = 0
                      gpu_note_done(tag, v.get("seconds_taken"))
                      r["budget"]["n480" if tag == "480p" else "n720"] += 1
                      return v
                  except VramError as e:
                      oom_in_row += 1
                      print(f"\n  ✗ {s['id']} {e}")
                      if AUTO_RESTART_COMFY:
                          restart_comfy("爆顯存")
                          conv.reload()
                      else:
                          free_vram()
                      try:
                          v = generate_version(conv, base, s, a, st, megapixels, tag, seed, ab)
                          oom_in_row = 0
                          gpu_note_done(tag, v.get("seconds_taken"))
                          r["budget"]["n480" if tag == "480p" else "n720"] += 1
                          return v
                      except VramError:
                          r["status"] = "爆顯存"
                          r["error"] = f"{tag} 顯存不足：請縮短秒數或降低解析度"
                          save_state(st)
                          failed.append(f"{s['id']}（{tag} 爆顯存）")
                          print(f"  ✗ {s['id']} 重開後仍然爆顯存，跳過這鏡")
                          if oom_in_row >= 2:
                              print("  連續兩鏡爆顯存，可能是其他程式佔用 GPU，整批先停止。")
                              raise
                          return None
                  except Exception as e:
                      r["status"] = "失敗"
                      r["error"] = str(e)[:800]
                      save_state(st)
                      failed.append(f"{s['id']}（{str(e)[:60]}）")
                      print(f"\n  ✗ {s['id']} 生成失敗，跳過：{str(e)[:300]}")
                      if not comfy_alive():
                          if AUTO_RESTART_COMFY:
                              restart_comfy("ComfyUI 沒有回應")
                              conv.reload()
                          else:
                              print("  ComfyUI 已經沒有回應，整批先停止。")
                              raise
                      return None

              last_changes = []
              # 上次 720P 只是隨機瑕疵、提示詞也沒改 → 這次跳過 480P，直接換 seed 生成 720P
              direct = r.get("direct_720") == _prompt_hash(s)
              if direct:
                  print("  上次 720P 只是隨機瑕疵、提示詞沒改 → 直接生成 720P（換 seed）")
              passed = {"seed": None, "ver": "直接720P"} if direct else None
              if DIRECTOR_MODE:
                  passed, direct = {"seed": None, "ver": "導演台"}, True
                  print(f"  導演台模式：直接生成 720P（這套做法已用 {b['n720']}/{BUDGET_720} 支）")
              if FORCE_720["on"] and not DIRECTOR_MODE:
                  sv = FORCE_720.get("seed_ver") or ""
                  pv = next((x for x in r.get("versions", []) if x["ver"] == sv), None) if sv else None
                  if sv and not (pv and pv.get("seed")):
                      print(f"  找不到 {s['id']} {sv} 的種子，改用新種子")
                  passed, direct = {"seed": pv.get("seed") if pv else None, "ver": f"指定{sv}" if pv else "直接720P"}, True
                  print(f"  你選了直接跑 720P" + (f"（用 {sv} 的種子 {pv['seed']}）" if pv and pv.get("seed") else "（新種子）"))
              if not direct:  # （導演台模式不會進來）
                  # 之前已經有 480P 通過、還沒拿去跑過 720P 的版本（而且提示詞沒改過）→ 直接用它的 seed 生成 720P
                  used = {x.get("from_preview") for x in r.get("versions", []) if x.get("res") == "720p"}
                  for pv in reversed(r.get("versions", [])):
                      if (pv.get("res") == "480p" and (pv.get("review") or {}).get("verdict") == "pass"
                              and pv.get("seed") and pv["ver"] not in used):
                          pu = pv.get("prompt_used")
                          if pu is None or _hash(json.dumps(pu, ensure_ascii=False, sort_keys=True)) == _prompt_hash(s):
                              passed, direct = pv, True
                              print(f"  {pv['ver']} 的 480P 之前已經通過 → 直接用它的 seed 生成 720P")
                              break
              if not direct and b["n480"] >= BUDGET_480:
                  cv = r.get("closest") or {}
                  print(f"  480P 額度已用完（{b['n480']}/{BUDGET_480}）→ 用最接近的 {cv.get('ver', '')} 的種子生成 720P")
                  passed, direct = {"seed": cv.get("seed"), "ver": cv.get("ver", "最接近版")}, True
              if not direct:
                  # ---- 第一段：480P 一次生成 PREVIEW_BATCH 支候選（不同 seed），合併審一次，挑最好的一支 ----
                  cands = []
                  _ab_k = random.randrange(PREVIEW_BATCH) if (LIMIT_AB_TEST and PREVIEW_BATCH >= 2 and limit_ab_items()) else -1
                  for _k in range(PREVIEW_BATCH):
                      v = gen(PREVIEW_MEGAPIXELS, "480p", ab=(_k == _ab_k))
                      if v is None:
                          break
                      cands.append(v)
                  if cands and not review:
                      passed = cands[0]
                  elif cands:
                      res, v, err = multi_review(s, a, cands, shots)
                      if res is None:
                          print(f"  無法自動審片：{err}\n  → 留給你看（狀態：待審）")
                          r["status"] = "待審"
                          save_state(st)
                      else:
                          res["reviewer"] = res.get("reviewer") or "Codex（合併審片）"
                          print_review(res)
                          _p1 = a["pictures"].get(1)
                          # 480P 通過：每次都從挑中那支的可用片段重新截圖給 720P 用；沒通過：只在這鏡第一次審片時截
                          if (SCENE_CAPTURE and (res.get("best") or (not r.get("scene_captured") and int(res.get("scene_frame") or 0) > 0))
                                  and not (_p1 and _p1.stem.startswith("背景_"))):   # 已經有同角度的空場景背景圖就不截
                              na = capture_scene(s, a, v, res.get("scene_frame"))
                              if na:
                                  a = na
                                  r["scene_captured"] = na["pictures"][1].name
                                  budget_note_scene(r, s)
                          if res.get("layout_notes"):
                              r["layout_notes"] = res["layout_notes"]
                              if s["id"] not in layout_skip:
                                  layout_skip.append(s["id"])
                          else:
                              r.pop("layout_notes", None)
                          if res.get("best"):
                              passed = v
                              note_improve(r, v, res)
                              print(f"  480P 挑中 {v['ver']} → 接著生成 720P")
                          elif ghost_escalate(s, a, r, res) == "reference":
                              ref_problem_report(s, a, r, res)
                          else:
                              # 隨機或固定問題由 py 依各支候選統計：同一類問題只出現在 1 支＝隨機；2 支以上（2 支一批時＝兩支都有）＝固定會出現
                              cnt = {}
                              cs = [c for c in res.get("candidates", []) if c.get("verdict") == "redo"]
                              for c in cs:
                                  for k in set(x for t in c.get("reasons", []) for x in issue_cats(t)):
                                      cnt[k] = cnt.get(k, 0) + 1
                              steady = sorted(k for k, n in cnt.items() if n >= 2)
                              if len(cs) >= 2 and res.get("cause") != "reference":
                                  old = res.get("cause")
                                  res["cause"] = "prompt" if steady else "random"
                                  res["steady_cats"] = steady
                                  if old != res["cause"]:
                                      print(f"  py 依 {len(cs)} 支候選統計：{'固定出現的問題：' + '、'.join(steady) if steady else '每支的問題都不同'}"
                                            f" → 原因由「{old}」改判為「{res['cause']}」")
                                  if steady:
                                      keep = [t for t in res.get("reasons", []) if set(issue_cats(t)) & set(steady)]
                                      res["reasons"] = keep or res.get("reasons", [])
                              r["status"] = "需重生成"
                              r["closest"] = {"ver": v["ver"], "seed": v.get("seed")}
                              if r["budget"]["n480"] >= BUDGET_480:
                                  print(f"  480P 額度用完（{r['budget']['n480']}/{BUDGET_480}）→ 下次用最接近的 {v['ver']} 直接生成 720P")
                              if PROMPT_FIX != "off" and (PROMPT_FIX_WHEN == "always" or res.get("cause") == "prompt"):
                                  print("  480P 候選都沒通過，交給 Codex 依審片結果改寫提示詞（供下次生成使用）…")
                                  fixed = fix_or_stop(r, s, res, a, Path(v["sheet"]), "codex", video=v.get("file"))
                                  if fixed:
                                      v["prompt_fix"] = fixed
                                      budget_note_fix(r, s, fixed)
                              print("  480P 候選都沒通過，跳到下一鏡（狀態：需重生成）。")
                          save_state(st)
              if not passed:
                  continue

              # ---- 第二段：720P，第一次沿用通過的 seed；隨機瑕疵才換 seed 再跑，最多 FINAL_TRIES 次 ----
              r.pop("direct_720", None)
              for ftry in range(1, FINAL_TRIES + 1):
                  if r["budget"]["n720"] >= BUDGET_720:
                      r["status"] = "需換方法"
                      save_state(st)
                      print(f"  720P 額度已用完（{r['budget']['n720']}/{BUDGET_720}）→ 停下來（狀態：需換方法）")
                      break
                  final = gen(FINAL_MEGAPIXELS, "720p", seed=passed["seed"] if ftry == 1 else None)
                  if final is None:
                      r["status"] = "720P失敗"
                      save_state(st)
                      break
                  final["from_preview"] = passed["ver"]
                  if not review:
                      move_to_approved(s["id"], final, r)
                      save_state(st)
                      break
                  res, err = review_version(s, a, final)
                  if res is None:
                      print(f"  720P 無法自動審片：{err}\n  → 留給你看（狀態：待審）")
                      final["review_error"] = err
                      r["status"] = "待審"
                      save_state(st)
                      break
                  res["reviewer"] = res.get("reviewer") or "Codex"
                  final["review"] = res
                  final["usable_segments"] = res.get("usable_segments") or []
                  print_review(res)
                  if res.get("layout_notes"):
                      r["layout_notes"] = res["layout_notes"]
                      if s["id"] not in layout_skip:
                          layout_skip.append(s["id"])
                  if res["verdict"] == "pass":
                      print("  720P 審片通過 → 定稿")
                      move_to_approved(s["id"], final, r)
                      save_state(st)
                      break
                  move_failed_720(final)
                  save_state(st)                   # 影片搬走後馬上存新路徑與審片結果（後面改 prompt 時被中斷也不會找不到影片）
                  if ghost_escalate(s, a, r, res) == "reference":
                      ref_problem_report(s, a, r, res)
                      save_state(st)
                      break
                  na = capture_scene(s, a, final, res.get("scene_frame")) if CAPTURE_720 else None
                  if na:
                      a = na
                  if res.get("cause") == "random" and ftry < FINAL_TRIES:
                      print(f"  720P 是隨機瑕疵 → 換 seed 再跑一次 720P（第 {ftry + 1}/{FINAL_TRIES} 次）")
                      save_state(st)
                      continue
                  r["status"] = "需重生成"
                  if res.get("cause") == "random":
                      r["direct_720"] = _prompt_hash(s)
                      print("  720P 隨機瑕疵仍沒過 → 提示詞不改，下次直接生成 720P")
                  elif PROMPT_FIX != "off":
                      print("  720P 沒通過，交給 Codex 依審片結果改寫提示詞（下次從 480P 開始）…")
                      fixed = fix_or_stop(r, s, dict(res, prev_fix_changes=last_changes,
                                                       improve_notes=(r.get("improve_notes") or {}).get("notes") or []),
                                               a, Path(final["sheet"]), "codex",
                                               video=final.get("file"))
                      if fixed:
                          final["prompt_fix"] = fixed
                          budget_note_fix(r, s, fixed)
                  if r["budget"]["n720"] >= BUDGET_720:
                      r["status"] = "需換方法"
                      print(f"  720P 額度用完（{r['budget']['n720']}/{BUDGET_720}）→ 這鏡停下來（狀態：需換方法）：請換關鍵畫面、簡化動作、自己改 prompt，或從可用片段裡挑")
                  else:
                      print("  720P 沒通過，跳到下一鏡（狀態：需重生成）。")
                  save_state(st)
                  break

    except VramError:
        pass
    except Exception as e:
        print(f"\n整批中止：{str(e)[:300]}")
    finally:
        keep_awake(False)
        release_lock(lock)
    if failed:
        print("\n失敗的鏡次：" + "、".join(failed))
    if layout_skip:
        print("\n審片有提出鏡位問題的鏡次（不影響通過與否，供你修改鏡位圖或木偶人影片參考）：")
        for sid in layout_skip:
            print(f"  {sid}：" + "；".join(st.get(sid, {}).get("layout_notes", [])))
    print("\n全部完成。用功能表 2 看每鏡結果；「需重生成」的鏡次下次選「生成全部」會再做。")
    write_effect_sheet_safe(st)


def cmd_fix(shots, st, targets):
    """依最新一版的審片結果，請 Codex 改寫提示詞（不生成影片）"""
    for s in shots:
        if s["id"] not in targets:
            continue
        r = st.get(s["id"], {})
        v = (r.get("versions") or [None])[-1]
        if not v or not v.get("review") or not v.get("sheet"):
            print(f"{s['id']}：沒有審片結果可用")
            continue
        print(f"\n{s['id']} 依 {v['ver']} 的審片結果改寫提示詞")
        fixed = apply_prompt_fix(s, v["review"], resolve_assets(s), Path(v["sheet"]))
        if fixed:
            v["prompt_fix"] = fixed
            save_state(st)


REJECT_FIX = {"on": False}         # 退回／重做時：依使用者寫的問題先讓 AI 改 prompt


def cmd_reject(shots, st, targets, note="", fix=False):
    """退回（不生成、不審片）：定稿的先移出待剪接；狀態改成需重生成；有寫問題就記下來，勾了就依問題請 AI 改 prompt"""
    for s in shots:
        if s["id"] not in targets:
            continue
        sid = s["id"]
        r = st.setdefault(sid, {})
        vs = r.get("versions") or []
        v = next((x for x in vs if x.get("ver") == r.get("approved")), None) if r.get("approved") else (vs[-1] if vs else None)
        print(f"\n{sid}（原本：{r.get('status') or '未生成'}）")
        if r.get("status") == "定稿" and v and v.get("file") and Path(v["file"]).exists() \
                and Path(v["file"]).parent == PROJECT / APPROVED_FOLDER:
            src = Path(v["file"])
            dst = PROJECT / REVIEW_FOLDER / f"{sid}_{v['ver']}_退回{src.suffix}"
            shutil.move(str(src), str(dst))
            v["file"] = str(dst)
            print(f"  已從待剪接移出 → {dst.name}")
        r.pop("approved", None)
        r.pop("stuck", None)
        r["status"] = "需重生成"
        _storyboard_set_approved(sid, "未定稿")
        if note:
            if v:
                v["user_reject_note"] = note
                log_user_verdict(sid, v, "使用者退回", note)
            print(f"  記下問題：{note}")
        save_state(st)
        print("  → 狀態：需重生成（不生成、不審片）")
        if fix and note:
            sheet = Path(v["sheet"]) if v and v.get("sheet") and Path(v["sheet"]).exists() else None
            if not sheet and v and v.get("file") and Path(v["file"]).exists():
                sheet = make_review_sheet(Path(v["file"]), sid, v["ver"])
            a = resolve_assets(s)
            if not sheet:
                sheet = next(iter(sorted(a["pictures"].items())), (None, None))[1]
            if not sheet:
                print("  沒有影片也沒有參考圖可以給 AI 看，先不改 prompt")
                continue
            print("  依你寫的問題請 AI 改寫 prompt（不生成）…")
            res = {"verdict": "redo", "cause": "prompt", "reasons": [note], "user_note": note}
            fixed = apply_prompt_fix(s, res, a, Path(sheet), "codex", video=v.get("file") if v else None)
            if fixed and v:
                v["prompt_fix"] = fixed
            save_state(st)


def cmd_adopt(shots, st, targets):
    """把 output 裡已生成、但沒被記錄的影片補登進紀錄，並審片"""
    folder = COMFY / "output" / OUTPUT_SUBFOLDER
    known = {Path(v.get("file", "")).name for r in st.values() for v in r.get("versions", [])}
    for s in shots:
        if s["id"] not in targets:
            continue
        pats = [f"{project_label()}_{s['id']}_v*.mp4", f"{s['id']}_v*.mp4"]
        hits = sorted({p for pat in pats for p in folder.glob(pat) if p.name not in known},
                      key=lambda p: p.stat().st_mtime)
        if not hits:
            print(f"{s['id']}：{folder} 裡沒有未記錄的影片")
            continue
        r = st.setdefault(s["id"], {})
        for video in hits:
            vers = r.setdefault("versions", [])
            ver = f"v{len(vers) + 1}"
            v = {"ver": ver, "seed": None, "file": str(video), "sheet": "", "adopted": True,
                 "time": time.strftime("%Y-%m-%d %H:%M")}
            vers.append(v)
            r["status"] = "待審"
            print(f"補登 {s['id']} {ver} ← {video.name}")
        save_state(st)
        if AUTO_REVIEW:
            v = r["versions"][-1]
            res, err = review_version(s, resolve_assets(s), v)
            if res is None:
                print(f"  無法審片：{err}")
            else:
                v["review"] = res
                print_review(res)
                if res["verdict"] == "pass":
                    move_to_approved(s["id"], v, r)
                else:
                    r["status"] = "需重生成"
                    print("  → 狀態：需重生成（選「生成全部」或「重做」都會重新生成）")
            save_state(st)


def cmd_review(shots, st, targets, note=""):
    for s in shots:
        if targets and s["id"] not in targets:
            continue
        r = st.get(s["id"], {})
        if not r.get("versions"):
            continue
        v = r["versions"][-1]
        if not locate_video(v):
            print(f"{s['id']}：找不到影片檔")
            continue
        save_state(st)
        # 480P 試片：把最近一輪還沒審的候選（最多 PREVIEW_BATCH 支）一起合併審；通過的不定稿，下次生成直接用它的 seed 跑 720P
        if v.get("res") == "480p":
            batch = []
            for x in reversed(r["versions"]):
                if x.get("res") != "480p" or x.get("review") or len(batch) >= PREVIEW_BATCH:
                    break
                if x.get("file") and Path(x["file"]).exists():
                    batch.insert(0, x)
            batch = batch or [v]
            print(f"\n{s['id']} 480P 候選 {'、'.join(x['ver'] for x in batch)} 重新審片")
            a = resolve_assets(s)
            res, pick, err = multi_review(s, a, batch, shots)
            if res is None:
                print(f"  無法審片：{err}")
                continue
            print_review(res)
            if res.get("best"):
                r["status"] = "需重生成"
                note_improve(r, pick, res)
                _p1 = a["pictures"].get(1)
                if SCENE_CAPTURE and not (_p1 and _p1.stem.startswith("背景_")):
                    na = capture_scene(s, a, pick, res.get("scene_frame"))
                    if na:
                        r["scene_captured"] = na["pictures"][1].name
                        budget_note_scene(r, s)
                print(f"  {pick['ver']} 的 480P 通過 → 下次生成這鏡時，會直接用它的 seed 跑 720P")
            elif ghost_escalate(s, a, r, res) == "reference":
                ref_problem_report(s, a, r, res)
            else:
                r["status"] = "需重生成"
                r["closest"] = {"ver": pick["ver"], "seed": pick.get("seed")}
                if PROMPT_FIX != "off" and (PROMPT_FIX_WHEN == "always" or res.get("cause") == "prompt"):
                    fixed = fix_or_stop(r, s, res, a, Path(pick["sheet"]), "codex", video=pick.get("file"))
                    if fixed:
                        pick["prompt_fix"] = fixed
                        budget_note_fix(r, s, fixed)
                print("  480P 候選都沒通過 → 狀態：需重生成")
            save_state(st)
            continue
        print(f"\n{s['id']} {v['ver']}" + (f"（你指出的問題：{note}）" if note else ""))
        if note and (v.get("review") or {}).get("verdict") == "pass":
            log_user_verdict(s["id"], v, "審片通過，使用者打回", note)
        res, err = review_version(s, resolve_assets(s), v, note)
        if res is None:
            print(f"  無法審片：{err}")
            continue
        if note:
            res["user_note"] = note
        v["review"] = res
        print_review(res)
        if res.get("layout_notes"):
            r["layout_notes"] = res["layout_notes"]
        if res["verdict"] == "pass":
            if Path(v["file"]).parent == PROJECT / APPROVED_FOLDER:
                r["status"] = "定稿"
                r["approved"] = v["ver"]
                print(f"  {s['id']} {v['ver']} 仍是定稿（已在待剪接）")
            else:
                move_to_approved(s["id"], v, r)
        else:
            src = Path(v["file"])
            if src.parent == PROJECT / APPROVED_FOLDER:      # 已定稿的片重審不過 → 移出待剪接
                dst = PROJECT / REVIEW_FOLDER / f"{s['id']}_{v['ver']}_退回{src.suffix}"
                shutil.move(str(src), str(dst))
                v["file"] = str(dst)
                print(f"  已從待剪接移出 → {dst}")
            r.pop("approved", None)
            r["status"] = "需重生成"
            _storyboard_set_approved(s["id"], "未定稿")
            save_state(st)
            if ghost_escalate(s, None, r, res) == "reference":
                ref_problem_report(s, resolve_assets(s), r, res)
                save_state(st)
                continue
            if PROMPT_FIX != "off" and Path(v.get("sheet") or "").exists():
                print("  交給 Codex 依審片結果改寫提示詞…")
                fixed = fix_or_stop(r, s, res, resolve_assets(s), Path(v["sheet"]))
                if fixed:
                    v["prompt_fix"] = fixed
            print("  → 狀態：需重生成（選「生成全部」或「重做」都會重新生成）")
        save_state(st)


def set_project(path):
    global PROJECT, STATE_FILE
    PROJECT = Path(path)
    STATE_FILE = PROJECT / "生成紀錄.json"
    _cloud.update({"sheet_id": None, "title": None})


def list_projects():
    """本機專案資料夾＋雲端專案資料夾＋舊放法的雲端分鏡表，回傳 [(名稱, 本機資料夾, 說明)]"""
    root = Path(PROJECTS_ROOT)
    skip = {REVIEW_FOLDER, APPROVED_FOLDER, "_測試工作流", "skills", "__pycache__"}
    local = {d.name: d for d in sorted(root.iterdir())
             if d.is_dir() and d.name not in skip and not d.name.startswith((".", "_"))}
    cloud_dirs, cloud_sheets = [], []
    if CLOUD_SYNC:
        try:
            cloud_dirs = [f["name"] for f in cloud_project_folders()]
            cloud_sheets = [f["name"] for f in drive_list(
                f"'{DRIVE_FOLDER_ID}' in parents and trashed = false and mimeType = '{SHEET_MIME}' "
                f"and name contains '{STORYBOARD_KEYWORD}'", fields="files(name)")]
        except Exception as e:
            print(f"（讀不到雲端清單：{str(e)[:80]}）")

    def done_count(d):
        try:
            st = json.loads((d / "生成紀錄.json").read_text(encoding="utf-8"))
            return sum(1 for r in st.values() if r.get("status") == "定稿")
        except Exception:
            return 0

    items = []
    for name in sorted(set(local) | set(cloud_dirs)):
        d = local.get(name, root / name)
        if name in cloud_dirs:
            note = "雲端專案資料夾" + ("" if name in local else "（第一次會自動下載素材）")
        else:
            sheets = [c for c in cloud_sheets if name in c]
            note = ("雲端分鏡表：" + "、".join(sheets)) if sheets else "只有本機"
        items.append((name, d, f"{note}｜已定稿 {done_count(d)} 鏡"))
    for c in cloud_sheets:
        if not any(n in c for n in set(local) | set(cloud_dirs)):
            items.append((c, None, "只有雲端分鏡表，沒有素材資料夾（請在雲端 短劇 底下建專案資料夾）"))
    return items


def cmd_multi_all(names):
    """照順序一個專案一個專案跑「生成全部還沒完成的鏡次」（每鏡做一輪）"""
    if not names:
        print("沒有選專案")
        return
    keep = PROJECT
    done = []
    try:
        for i, name in enumerate(names, 1):
            d = Path(PROJECTS_ROOT) / name
            print(f"\n==================== 專案 {i}/{len(names)}：{name} ====================", flush=True)
            if not d.is_dir():
                print(f"找不到專案資料夾：{d}，跳過")
                continue
            try:
                set_project(d)
                if CLOUD_SYNC:
                    try:
                        cloud_sync_all()
                    except Exception as e:
                        print(f"⚠ 雲端同步失敗，改用本機分鏡表：{e}")
                sb, shots = read_shots()
                print(f"分鏡表：{sb.name}（{len(shots)} 鏡）", flush=True)
                run("all", [], load_state(), shots)
                st = load_state()
                left = [s["id"] for s in shots if st.get(s["id"], {}).get("status") != "定稿" and not s.get("hidden")]
                done.append(f"{name}：還沒定稿 {len(left)} 鏡")
            except SystemExit as e:
                print(f"{name} 中止：{e}")
                done.append(f"{name}：中止（{str(e)[:60]}）")
                if not comfy_alive():
                    print("ComfyUI 連不到，後面的專案也不跑了。")
                    break
            except Exception as e:
                print(f"{name} 出錯：{str(e)[:300]}，接著跑下一個專案")
                done.append(f"{name}：出錯")
    finally:
        set_project(keep)
    print("\n==================== 所有專案跑完 ====================")
    for x in done:
        print("  " + x)


def choose_project():
    items = list_projects()
    print("\n---------- 選擇專案 ----------")
    for i, (name, d, note) in enumerate(items, 1):
        mark = "＊" if d and Path(d).resolve() == PROJECT.resolve() else "  "
        print(f" {mark}{i:>2}. {name}　{note}")
    raw = input("請輸入專案編號（直接按 Enter 不切換）：").strip()
    if not raw:
        return
    if not raw.isdigit() or not (1 <= int(raw) <= len(items)):
        print("沒有這個編號")
        return
    name, d, _ = items[int(raw) - 1]
    if d is None:
        print(f"「{name}」沒有專案資料夾。請在雲端「短劇」底下建一個專案資料夾，把分鏡表和素材放進去。")
        return
    set_project(d)
    print(f"已切換到：{PROJECT}")


# ---------------------------------------------------------------- 人聲範例
VOICE_SHEET_NAME = "角色設定"       # 雲端「短劇」資料夾裡的角色設定試算表（A 角色名稱、F 聲音描述、G TTS 聲音提示詞、H 聲音範例試聽台詞）


def voice_from_character_sheet():
    """回傳 {角色: {"desc": ..., "text": ...}}，讀雲端「角色設定」試算表"""
    out = {}
    if not CLOUD_SYNC:
        return out
    try:
        files = drive_list(f"'{DRIVE_FOLDER_ID}' in parents and trashed = false and mimeType = '{SHEET_MIME}' "
                           f"and name = '{VOICE_SHEET_NAME}'", fields="files(id,name)")
        if not files:
            return out
        import io
        import openpyxl
        drive, _ = cloud_services()
        data = drive.files().export(fileId=files[0]["id"], mimeType=XLSX_MIME).execute()
        ws = openpyxl.load_workbook(io.BytesIO(data), data_only=True).worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
        head = [str(h or "") for h in rows[0]]

        def ci(*keys, default=None):
            return next((i for i, h in enumerate(head) if any(k in h for k in keys)), default)
        c_name, c_desc = ci("角色名稱", "角色", default=0), ci("聲音描述", default=5)
        c_tts, c_text = ci("TTS", default=6), ci("試聽台詞", "範例", default=7)
        for r in rows[1:]:
            if not r or not r[c_name]:
                continue
            get = lambda i: str(r[i]).strip() if i is not None and i < len(r) and r[i] else ""
            desc = get(c_tts) or get(c_desc)     # 優先用 TTS 聲音提示詞（英文），沒有再用中文聲音描述
            if desc:
                out[str(r[c_name]).strip()] = {"desc": desc, "text": get(c_text)}
    except Exception as e:
        print(f"（讀不到雲端「{VOICE_SHEET_NAME}」試算表：{str(e)[:100]}）")
    return out


def voice_descriptions():
    """角色聲音描述：雲端「角色設定」試算表 → 分鏡表裡名稱含「聲音」的工作表 → 專案資料夾的 角色聲音設定.txt
    回傳 {角色: 描述}；範例台詞另存在 _voice_text"""
    out = {}
    for k, v in voice_from_character_sheet().items():
        out[k] = v["desc"]
        if v["text"]:
            _voice_text[k] = v["text"]
    try:
        import openpyxl
        wb = openpyxl.load_workbook(find_storyboard(), data_only=True)
        for ws in wb.worksheets[1:]:
            if "聲音" not in ws.title:
                continue
            rows = [r for r in ws.iter_rows(values_only=True) if any(r)]
            if not rows:
                continue
            head = [str(h or "") for h in rows[0]]
            ci = next((i for i, h in enumerate(head) if "角色" in h), 0)
            di = next((i for i, h in enumerate(head) if "描述" in h or "音色" in h or "聲音" in h), 1)
            for r in rows[1:]:
                if r[ci] and len(r) > di and r[di]:
                    out[str(r[ci]).strip()] = str(r[di]).strip()
    except Exception:
        pass
    f = PROJECT / VOICE_DESC_FILE
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*([^#:：]+?)\s*[:：]\s*(.+)$", line)
            if m:
                out[m.group(1).strip()] = m.group(2).strip()
    return out


def voice_needed(shots):
    """分鏡表有用到、但還沒有 角色名_人聲 檔的角色"""
    need = []
    for s in shots:
        for m in re.finditer(r"<Audio\s*\d+>\s*([^\n]*)", s.get("audio_text", "")):
            token = re.split(r"[（(\s]", m.group(1).strip(), maxsplit=1)[0]
            stem = Path(token).stem if Path(token).suffix.lower() in AUD_EXT else token
            name = stem[:-len(VOICE_SUFFIX)] if stem.endswith(VOICE_SUFFIX) else stem
            if name and name not in need and not find_file(lambda p, st=name + VOICE_SUFFIX: p.stem == st, AUD_EXT):
                need.append(name)
        for x in os_lines(s):
            if x["name"] and x["name"] not in need and x["name"] not in OS_NO_VOICE \
                    and not find_file(lambda p, st=x["name"] + VOICE_SUFFIX: p.stem == st, AUD_EXT):
                need.append(x["name"])
        for x in (offscreen_lines(s) if OFFSCREEN_TTS else []):
            if x["name"] not in need and not find_file(lambda p, st=x["name"] + VOICE_SUFFIX: p.stem == st, AUD_EXT):
                need.append(x["name"])
    return need


_voice_text = {}
OS_NO_VOICE = {"旁白"}          # 旁白／OS 欄裡不用做人聲範例的說話者（旁白另外指定聲音）


def _tts_once(wf_base, name, desc, idx, seed):
    wf = deepcopy(wf_base)
    node = next(v for v in wf.values() if v["class_type"].startswith("FB_Qwen3TTS"))
    node["inputs"].update({"text": _voice_text.get(name) or VOICE_SAMPLE_TEXT, "instruct": desc, "seed": seed})
    save = next(v for v in wf.values() if v["class_type"] == "SaveAudio")
    prefix = f"TTS通用/{project_label()}_{name}_候選{idx}_{seed}"
    save["inputs"]["filename_prefix"] = prefix
    run_prompt(wf)
    folder = COMFY / "output" / Path(prefix).parent
    hits = sorted(folder.glob(Path(prefix).name + "*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not hits:
        raise RuntimeError(f"TTS 完成但找不到輸出：{prefix}")
    dst_dir = PROJECT / VOICE_CANDIDATE_FOLDER
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / f"{name}_候選{idx}.wav"
    ff = find_ffmpeg()
    if ff:
        tmp = hits[0].with_name(hits[0].stem + "_轉檔.wav")       # 先轉到 ComfyUI 輸出資料夾，再換名搬過來
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(hits[0]), str(tmp)], check=True)
    else:
        dst = dst.with_suffix(hits[0].suffix)
        tmp = hits[0].with_name(hits[0].stem + "_複製" + hits[0].suffix)
        shutil.copy2(hits[0], tmp)
    try:
        os.replace(str(tmp), str(dst))
    except PermissionError:                                          # 原檔正被播放器開著 → 改存成下一個沒用到的號碼
        k = idx + 1
        while (dst_dir / f"{name}_候選{k}{dst.suffix}").exists():
            k += 1
        alt = dst_dir / f"{name}_候選{k}{dst.suffix}"
        shutil.move(str(tmp), str(alt))
        print(f"  （{dst.name} 正被其他程式開著，這次改存成 {alt.name}）")
        dst = alt
    return dst


def cmd_voice_make(shots, names):
    if not Path(VOICE_WORKFLOW).exists():
        print(f"找不到 TTS 工作流：{VOICE_WORKFLOW}")
        return
    names = names or voice_needed(shots)
    if not names:
        print("分鏡表用到的角色都已經有人聲範例了。要重做某個角色，請輸入角色名。")
        return
    desc = voice_descriptions()
    nodesc = [n for n in names if n not in desc]
    if nodesc:
        print("這些角色沒有聲音描述，先略過：" + "、".join(nodesc))
        print(f"  請在分鏡表加一個名稱含「聲音」的工作表（欄位：角色、聲音描述），或在 {PROJECT / VOICE_DESC_FILE} 寫「角色名: 描述」。")
        names = [n for n in names if n in desc]
    if not names:
        return
    if not comfy_alive():
        print(f"連不到 ComfyUI（{COMFY_URL}），請先啟動 ComfyUI。")
        return
    wf_base = json.loads(Path(VOICE_WORKFLOW).read_text(encoding="utf-8"))
    # 先用 /object_info 核對 ComfyUI 裡有沒有這些節點
    for ct in {v["class_type"] for v in wf_base.values()}:
        try:
            info = http(f"/object_info/{ct}")
        except Exception:
            info = {}
        if ct not in info:
            print(f"ComfyUI 裡找不到節點「{ct}」，請確認 Qwen-TTS 自訂節點已安裝並重開 ComfyUI。")
            return
    test_ok = (PROJECT / VOICE_CANDIDATE_FOLDER / "_TTS測試通過").exists()
    lock = acquire_lock()
    try:
        if not test_ok:
            print("第一次使用：先用一小句做測試…")
            try:
                t = _tts_once(wf_base, "_測試", "自然清楚的國語，語速適中。", 0, 12345)
            except Exception as e:
                print(f"TTS 測試失敗，先不批量製作：{str(e)[:500]}")
                return
            print(f"測試成功：{t}（{(media_seconds(t) or 0):.1f} 秒），請先聽一下確認聲音正常。")
            (PROJECT / VOICE_CANDIDATE_FOLDER / "_TTS測試通過").write_text("ok", encoding="utf-8")
            if input("聲音正常，要繼續製作候選嗎？(y/n)：").strip().lower() != "y":
                return
        for name in names:
            print(f"\n▶ {name}：{desc[name]}\n  試聽台詞：{_voice_text.get(name) or VOICE_SAMPLE_TEXT}")
            for idx in range(1, VOICE_CANDIDATES + 1):
                seed = random.randint(1, 2 ** 31)
                try:
                    f = _tts_once(wf_base, name, desc[name], idx, seed)
                except Exception as e:
                    print(f"  ✗ 製作失敗，停止：{str(e)[:300]}")
                    return
                print(f"  候選{idx}：{f.name}（{(media_seconds(f) or 0):.1f} 秒，seed {seed}）")
        print(f"\n候選都在 {PROJECT / VOICE_CANDIDATE_FOLDER}")
        release_lock(lock)
        lock = None
        if input("現在就試聽並挑選嗎？(y/n)：").strip().lower() == "y":
            cmd_voice_pick(names)
        else:
            print("之後可以用功能表 13 試聽並挑選。")
    finally:
        if lock:
            release_lock(lock)


VOICE_HINTS = [   # 功能表 13 按 r 重做時的快捷調整（不用 AI：直接把英文句子接在原本的聲音提示詞後面）
    ("更低沉", "a lower, deeper pitch"),
    ("更高亮", "a higher, brighter pitch"),
    ("更慢", "a slower, more relaxed pace"),
    ("更快", "a slightly faster pace"),
    ("更溫柔", "a softer, gentler and warmer tone"),
    ("更有精神", "a more energetic and lively delivery"),
    ("更沙啞、更有年紀", "a slightly husky voice with more aged texture"),
    ("更年輕", "a younger-sounding voice"),
    ("更平淡、不誇張", "a flatter, calmer, less theatrical delivery"),
    ("更台灣腔", "a natural everyday Taiwanese Mandarin accent"),
]


def _voice_hint_instruct(base):
    """問使用者想怎麼調；回傳新的聲音提示詞（照原描述重做就回傳 base）"""
    print("想要怎樣的聲音？可以輸入快捷編號（可多個，例如 1 5），也可以直接打中文描述，兩種一起寫也行：")
    print("  " + "　".join(f"{i}.{zh}" for i, (zh, _) in enumerate(VOICE_HINTS, 1)))
    ans = input("（Enter＝照原本的描述重做）：").strip()
    if not ans:
        return base
    picks = [VOICE_HINTS[int(n) - 1][1] for n in re.findall(r"\d+", ans) if 1 <= int(n) <= len(VOICE_HINTS)]
    free = re.sub(r"[\d\s,，、]+", " ", ans).strip()
    extra = ""
    if picks:
        extra += " Adjust the voice to have " + ", ".join(picks) + "."
    if free:
        extra += " " + free + ("" if re.search(r"[。.!！]$", free) else "。")
    return (base.rstrip() + extra).strip()


def _voice_regen(name, instruct):
    """r 重做：舊候選移到 人聲候選\\_舊候選，用新的提示詞重新產生候選；成功回傳 True"""
    if not Path(VOICE_WORKFLOW).exists():
        print(f"找不到 TTS 工作流：{VOICE_WORKFLOW}")
        return False
    if not comfy_alive():
        print(f"連不到 ComfyUI（{COMFY_URL}），請先啟動 ComfyUI。")
        return False
    cdir = PROJECT / VOICE_CANDIDATE_FOLDER
    old_dir = cdir / "_舊候選"
    old_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    for p in sorted(cdir.glob(f"{name}_候選*.*")):
        try:
            shutil.move(str(p), str(old_dir / f"{p.stem}_{stamp}{p.suffix}"))
        except Exception:
            print(f"  （{p.name} 正被其他程式開著，先不移走）")
    wf_base = json.loads(Path(VOICE_WORKFLOW).read_text(encoding="utf-8"))
    print(f"\n▶ 重做 {name}\n  這次的聲音提示詞：{instruct}")
    lock = acquire_lock()
    try:
        for idx in range(1, VOICE_CANDIDATES + 1):
            seed = random.randint(1, 2 ** 31)
            try:
                f = _tts_once(wf_base, name, instruct, idx, seed)
            except Exception as e:
                print(f"  ✗ 製作失敗：{str(e)[:300]}")
                return False
            print(f"  候選{idx}：{f.name}（{(media_seconds(f) or 0):.1f} 秒，seed {seed}）")
    finally:
        release_lock(lock)
    try:
        (cdir / f"_{name}_這次的聲音提示詞.txt").write_text(instruct, encoding="utf-8")
    except Exception:
        pass
    print("  喜歡這次的聲音的話，可以把上面的提示詞貼回雲端「角色設定」G 欄，下次就照這個做。")
    return True


def cmd_voice_pick(names):
    cdir = PROJECT / VOICE_CANDIDATE_FOLDER
    cands = {}
    for p in sorted(cdir.glob("*_候選*.*")) if cdir.exists() else []:
        name = p.stem.split("_候選")[0]
        cands.setdefault(name, []).append(p)
    names = names or list(cands)
    if not names:
        print("沒有候選人聲，請先用功能表 12 製作。")
        return
    for name in names:
        lst = cands.get(name, [])
        if not lst:
            print(f"{name}：沒有候選")
            continue
        while True:
            print(f"\n---- {name} ----")
            for i, p in enumerate(lst, 1):
                print(f"  {i}. {p.name}（{(media_seconds(p) or 0):.1f} 秒）")
            ans = input("輸入 編號 選定（例如 3）、r 重新製作、Enter 略過（試聽請用網頁下方的播放器）：").strip().lower()
            # 寬鬆解讀：「3 選定」「候選3」「編號3選定」都當成選 3
            _m = re.search(r"\d+", ans)
            if _m and ans not in ("r",):
                ans = _m.group()
            if not ans:
                break
            if ans == "r":
                base = voice_descriptions().get(name, "")
                if not base:
                    print(f"{name} 沒有聲音描述，無法重做（請先在雲端「角色設定」填 F／G 欄）")
                    break
                if _voice_regen(name, _voice_hint_instruct(base)):
                    lst = sorted(cdir.glob(f"{name}_候選*.*"))
                    continue
                break
            if ans.isdigit() and 1 <= int(ans) <= len(lst):
                src = lst[int(ans) - 1]
                ddir = PROJECT / VOICE_FINAL_FOLDER
                ddir.mkdir(parents=True, exist_ok=True)
                for old in [p for p in project_files() if p.stem == name + VOICE_SUFFIX and p.suffix.lower() in AUD_EXT]:
                    bak = PROJECT / "_舊人聲"
                    bak.mkdir(exist_ok=True)
                    shutil.move(str(old), str(bak / f"{old.stem}_{time.strftime('%Y%m%d_%H%M%S')}{old.suffix}"))
                    print(f"  舊範例已移到 _舊人聲\\{old.name}")
                dst = ddir / f"{name}{VOICE_SUFFIX}{src.suffix}"
                shutil.copy2(src, dst)
                try:
                    if name not in _voice_text:
                        voice_descriptions()
                    dst.with_suffix(".txt").write_text(_voice_text.get(name) or VOICE_SAMPLE_TEXT, encoding="utf-8")
                except Exception:
                    pass
                print(f"  已選定 → {dst}")
                break
            print("看不懂這個輸入")


MENU = [
    ("1", "檢查素材（每鏡缺什麼、有沒有色塊顏色詞）", "check", False),
    ("2", "查看每鏡狀態", "status", False),
    ("3", "生成全部還沒完成的鏡次", "all", False),
    ("4", "生成指定鏡次", "only", True),
    ("5", "重做指定鏡次（換 seed 重新生成，可先寫問題）", "redo", True),
    ("6", "依審片結果改寫提示詞（不生成）", "fix", True),
    ("7", "補登已生成但沒記錄的影片並審片", "adopt", True),
    ("8", "重新審片（最新版本，可附上你看到的問題）", "review", True),
    ("9", "定稿：移到「待剪接」（可寫 鏡02_1:v2 指定版本）", "approve", True),
    ("10", "測試轉換，不生成", "dry", True),
    ("11", "切換專案（有多個分鏡表時選擇要跑哪一個）", "switch", False),
    ("12", "製作人聲範例候選（TTS）", "voice_make", False),
    ("13", "試聽並挑選人聲範例", "voice_pick", False),
    ("14", "立即檢查 skill 與程式規則衝突", "rule_check", False),
    ("15", "清除指定鏡次的生成紀錄（變回「未生成」，影片檔不刪）", "forget", True),
    ("16", f"全部生成到定稿為止（最多 {UNTIL_ROUNDS} 輪，每輪沒過的鏡次下一輪再做）", "until", False),
    ("17", "列出重複出現的問題（進入專案時也會自動列出）", "issues", False),
    ("18", "修正經驗統計（哪類問題用哪種寫法最有效）", "exp", False),
    ("19", "列出還沒定稿的鏡次（含原因與下一步）", "unfinished", False),
    ("20", "試片：只生成不審片（可選 480P／720P 與支數，不算額度）", "testgen", True),
    ("21", "所有專案：生成還沒定稿的鏡次（勾選專案與順序，每鏡做一輪）", "multi_all", False),
    ("22", "補做畫外音（已定稿的鏡次，用 TTS 配上手機／錄音聲音）", "offscreen", True),
    ("23", "退回（不生成、不審片；可寫問題、可順便讓 AI 改 prompt）", "reject", True),
    ("24", "提示詞瘦身（刪重複、合併同義句；台詞與時間軸不動，不生成）", "slim", True),
    ("25", "匯出 CapCut（已定稿的依分鏡表順序排好，隱藏鏡不放）", "export_capcut", False),
    ("26", "2K 放大最新的匯出資料夾（FlashVSR+；剪完再換檔，原 720P 移到 720P備份）", "upscale_2k", False),
    ("27", "Claude 照最新規則重寫 prompt（不生成；定稿的鏡次不動）", "cwrite", True),
    ("28", "OS 全部生成（旁白／OS 欄每句一個音檔，含隱藏鏡；自己排位置）", "os_all", False),
    ("29", "OS 指定鏡次重新生成（存到 後製\\OS重做）", "os_shot", True),
    ("30", "成片字幕 SRT（後製\\字幕 放剪好的片；文字用分鏡表的，CapCut 可匯入、可改）", "srt", False),
    ("0", "離開", "quit", False),
]


def _key(x):
    x = norm_shot(x).replace("鏡", "")
    return re.sub(r"\d+", lambda m: str(int(m.group())), x)


def resolve_targets(targets, shots):
    """使用者輸入 4-1、04-1、鏡4-1 都對到分鏡表的「鏡4-1」；可帶 :v2"""
    keys = {_key(s["id"]): s["id"] for s in shots}
    exact = {norm_shot(s["id"]).replace("鏡", ""): s["id"] for s in shots}
    out, bad = [], []
    for t in targets:
        base, sep, ver = norm_shot(t).partition(":")
        if not sep:                                  # 也接受「03_1_v40」「鏡03_1_v40」這種寫法
            m = re.match(r"^(.+?)_(v\d+)$", base, re.I)
            if m and (exact.get(norm_shot(m.group(1)).replace("鏡", "")) or keys.get(_key(m.group(1)))):
                base, sep, ver = m.group(1), ":", m.group(2).lower()
        sid = exact.get(norm_shot(base).replace("鏡", "")) or keys.get(_key(base))   # 先找完全一樣的（鏡00_1 和 鏡00_01 是不同鏡）
        if sid:
            out.append(sid + (sep + ver if sep else ""))
        else:
            bad.append(t)
    if bad:
        print(f"分鏡表裡找不到：{'、'.join(bad)}（現有：{' '.join(s['id'] for s in shots)}）")
    return out


_UNTIL_SKIP = ("定稿", "待審", "需人工", "需改鏡位", "爆顯存", "需換參考圖")


def cmd_until(shots):
    """一輪 = 照「生成全部」跑一次（480P 最多 3 次、720P 一次）；沒定稿的下一輪再做，最多 UNTIL_ROUNDS 輪"""
    skipped = {}
    for rnd in range(1, UNTIL_ROUNDS + 1):
        st = load_state()
        check_deleted_approved(st)
        todo = []
        for s in shots:
            r = st.get(s["id"], {})
            if s.get("hidden") or r.get("locked"):
                continue
            if r.get("status") == "需換方法" and _budget_key(s) in (r.get("budget") or {}).get("keys", []) \
                    and not can_slim(r, s):
                skipped[s["id"]] = ("需換方法（" + "、".join((r.get("stuck") or {}).get("cats") or []) + " 連續改不好）") if r.get("stuck") else "需換方法（生成額度用完，瘦身過了）"
                continue
            if r.get("status") in _UNTIL_SKIP:
                if r.get("status") != "定稿":
                    skipped[s["id"]] = r.get("status")
                continue
            a = resolve_assets(s)
            if a["missing"] or not s["seconds"] or not (MIN_SECONDS <= s["seconds"]):
                skipped[s["id"]] = "缺素材或秒數不符（" + "、".join(a["missing"]) + "）" if a["missing"] else "秒數不符"
                continue
            if wait_prev(s, st):
                skipped[s["id"]] = wait_prev(s, st)
                continue
            todo.append(s)
        if not todo:
            break
        print(f"\n========== 第 {rnd}/{UNTIL_ROUNDS} 輪：{' '.join(s['id'] for s in todo)} ==========")
        before = sum(len(st.get(s["id"], {}).get("versions", [])) for s in todo)
        cmd_generate(shots, st, [s["id"] for s in todo], [], False, ask_budget=False)
        st = load_state()
        after = sum(len(st.get(s["id"], {}).get("versions", [])) for s in todo)
        if after == before:
            print("\n這一輪沒有生成任何影片（可能 ComfyUI 沒開或整批中止），停止。")
            break
    st = load_state()
    left = [(s["id"], st.get(s["id"], {}).get("status", "未生成")) for s in shots
            if st.get(s["id"], {}).get("status") != "定稿" and not s.get("hidden")]
    print("\n========== 結果 ==========")
    if not left:
        print("全部鏡次都已定稿。")
        return
    for sid, stt in left:
        why = skipped.get(sid, "")
        print(f"  {sid}：{stt}" + (f"（{why}）" if why and why != stt else ""))
    print(f"以上鏡次沒有定稿：跑滿 {UNTIL_ROUNDS} 輪還沒過的，可能是提示詞或素材本身有問題，需要你看一下。")


def cmd_forget(targets, st):
    """把指定鏡次從生成紀錄移除 → 狀態變回「未生成」，下次用 3 會一起生成；影片檔與審片檔都不刪"""
    sids = [norm_shot(t).partition(":")[0] for t in targets]
    have = [s for s in sids if s in st]
    if not have:
        print("這些鏡次沒有生成紀錄：" + "、".join(sids))
        return
    for s in have:
        r = st[s]
        print(f"  {s}：狀態 {r.get('status', '—')}，{len(r.get('versions', []))} 個版本")
    if input("確定清除以上紀錄嗎？影片檔不會刪除 (y/n)：").strip().lower() != "y":
        print("已取消")
        return
    bak = backup_path(STATE_FILE, f"生成紀錄_備份_{time.strftime('%Y%m%d_%H%M%S')}.json")
    shutil.copy2(STATE_FILE, bak)
    for s in have:
        del st[s]
    save_state(st)
    print(f"已清除：{'、'.join(have)}（舊紀錄備份在 {bak.name}）")


def check_deleted_approved(st):
    """待剪接裡的定稿影片被你刪掉 → 那一鏡改成「需重生成」"""
    changed = []
    for sid, r in st.items():
        if r.get("status") != "定稿":
            continue
        v = next((x for x in r.get("versions", []) if x["ver"] == r.get("approved")), None)
        if v and v.get("file") and not Path(v["file"]).exists():
            r["status"] = "需重生成"
            r["deleted_approved"] = v["ver"]
            changed.append(f"{sid}（{v['ver']}）")
    if changed:
        save_state(st)
        print("待剪接裡被刪除的定稿 → 改成需重生成：" + "、".join(changed))


NEXT_STEP = {
    "需重生成": "下次「生成全部」會自動再跑",
    "待審": "自動審片沒成功 → 功能表 8 重新審片，或你自己看完用 9 定稿",
    "需換方法": "生成額度用完 → 下次生成時 py 會先幫 prompt 瘦身一次並重新給額度；瘦身過還是用完，就換關鍵畫面、簡化動作、自己改 prompt（改過就會重新給額度）",
    "需換參考圖": "參考圖有問題 → 看審片資料夾的「需換參考圖_鏡xx.txt」，請 Gemini 寫生圖提示詞後重畫",
    "需改鏡位": "鏡位圖或木偶影片有問題 → 修改後再生成",
    "需人工": "需要你判斷",
    "爆顯存": "顯存不足 → 縮短秒數或降低解析度",
    "失敗": "生成失敗 → 看錯誤訊息",
    "720P失敗": "720P 生成失敗 → 看錯誤訊息",
}


def cmd_unfinished(shots, st):
    """依分鏡表順序列出還沒定稿的鏡次：狀態、最新版本、額度、原因、下一步"""
    hid = [s["id"] for s in shots if s.get("hidden")]
    if hid:
        print("\n隱藏鏡（不生成、不匯出）：" + "、".join(hid))
    rows = [s for s in shots if st.get(s["id"], {}).get("status") != "定稿" and not s.get("hidden")]
    miss = [s["id"] + "（缺 " + "、".join(st[s["id"]]["offscreen_missing"]) + f"{VOICE_SUFFIX}）" for s in shots
            if st.get(s["id"], {}).get("status") == "定稿" and st[s["id"]].get("offscreen_missing")]
    if miss:
        print("\n⚠ 已定稿但畫外音還沒配上（功能表 12、13 做人聲參考，再用 22 補做）：" + "、".join(miss))
    if not rows:
        print("\n全部都定稿了。")
        return
    print(f"\n========== 還沒定稿：{len(rows)} 鏡（依分鏡表順序）==========")
    for s in rows:
        r = st.get(s["id"], {})
        status = r.get("status") or "未生成"
        vs = r.get("versions", [])
        b = r.get("budget") or {}
        print(f"\n■ {s['id']}　{status}　（{s.get('theme', '')}）")
        if vs:
            v = vs[-1]
            rv = v.get("review") or {}
            verdict = {"pass": "通過", "redo": "打回"}.get(rv.get("verdict"), "還沒審")
            print(f"  最新：{v['ver']} {v.get('res') or ''}　{verdict}" + (f"（{rv.get('reviewer')}）" if rv.get("reviewer") else "")
                  + f"　共 {len(vs)} 版")
        if b:
            print(f"  這套做法的額度：480P {b.get('n480', 0)}/{BUDGET_480}、720P {b.get('n720', 0)}/{BUDGET_720}")
        reasons = []
        if status == "需換參考圖" and r.get("ref_problem"):
            reasons = [r["ref_problem"].get("problem", "")]
        elif r.get("error") and status in ("失敗", "720P失敗", "爆顯存"):
            reasons = [r["error"]]
        else:
            last = next((x for x in reversed(vs) if (x.get("review") or {}).get("verdict") == "redo"), None)
            if last:
                reasons = [f"（{last['ver']}）{x}" for x in (last["review"].get("reasons") or [])]
                c = last["review"].get("cause")
                if c:
                    print(f"  原因類型：{ {'prompt': '提示詞問題', 'random': '隨機瑕疵', 'reference': '參考圖問題'}.get(c, c) }")
        if not reasons and not vs:
            reasons = ["還沒生成過"]
        for x in reasons[:4]:
            print(f"  ✗ {x[:220]}")
        imp = r.get("improve_notes") or {}
        for x in (imp.get("notes") or [])[:4]:
            print(f"  △ 可加強（{imp.get('ver', '')} 通過時記下）：{x[:200]}")
        print(f"  → 下一步：{NEXT_STEP.get(status, '—')}")


LOCK_BLOCK = {"only", "redo", "testgen", "reject", "slim", "fix", "adopt", "review", "approve", "forget", "offscreen"}
HIDE_BLOCK = {"only", "redo", "testgen"}


def blocked_filter(action, targets, st, shots):
    """鎖定的鏡次：會改到它的功能都略過；隱藏鏡：生成類功能略過"""
    hid = {s["id"] for s in shots if s.get("hidden")}
    out = []
    for t in targets:
        sid = norm_shot(t).partition(":")[0]
        if action in LOCK_BLOCK and (st.get(sid) or {}).get("locked"):
            print(f"略過 {sid}：已鎖定（完全確定不再改），要改請先在網頁按「解鎖」")
            continue
        if action in HIDE_BLOCK and sid in hid:
            print(f"略過 {sid}：隱藏鏡，生成時不跑（要生成請先取消隱藏）")
            continue
        out.append(t)
    return out


def set_locked(st, sid, on):
    """鎖定＝完全確定這一鏡不再改（只有定稿的鏡次能鎖）"""
    r = st.get(sid) or {}
    if on and r.get("status") != "定稿":
        return f"{sid} 還沒定稿，不能鎖定"
    if on:
        r["locked"] = time.strftime("%Y-%m-%d %H:%M")
    else:
        r.pop("locked", None)
    st[sid] = r
    save_state(st)
    return ""


def set_hidden(shot_id, on):
    """隱藏／取消隱藏：改本機分鏡表「鏡次」欄（前面加或拿掉 (隱藏)），再上傳雲端那一格"""
    import openpyxl
    path = find_storyboard()
    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    head = [str(c.value or "").strip() for c in ws[1]]
    c_shot = _shot_col(head)
    for row in ws.iter_rows(min_row=2):
        if norm_shot(row[c_shot].value) == shot_id:
            new = (HIDE_MARK + shot_id) if on else shot_id
            if str(row[c_shot].value or "") == new:
                return new, False
            bak = backup_path(path, f"{path.stem}_備份_{time.strftime('%Y%m%d_%H%M%S')}_{'隱藏' if on else '取消隱藏'}{shot_id}前{path.suffix}")
            shutil.copy2(path, bak)
            row[c_shot].value = new
            wb.save(path)
            return new, True
    raise ValueError(f"分鏡表裡找不到 {shot_id}")


EXPORT_FOLDER = "匯出CapCut"


def _ff_info(ff, path):
    r = subprocess.run([ff, "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = r.stderr or ""
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", t)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    vm = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", t)
    fm = re.search(r"([\d.]+)\s*fps", t) or re.search(r"([\d.]+)\s*tbr", t)
    am = re.search(r"Audio:.*?(\d+)\s*Hz", t)
    return {"dur": dur, "w": int(vm.group(1)) if vm else 1280, "h": int(vm.group(2)) if vm else 720,
            "fps": float(fm.group(1)) if fm else 24.0, "audio": bool(am), "rate": int(am.group(1)) if am else 48000}


def _fps_rational(f):
    for a, b in ((24000, 1001), (30000, 1001), (60000, 1001)):
        if abs(f - a / b) < 0.01:
            return a, b
    return int(round(f)), 1


def cmd_export_capcut(shots, st):
    """依分鏡表順序把已定稿的影片排成 CapCut 可匯入的 FCPXML（隱藏鏡不放）；另外照順序編號放一份影片（備案：直接全選拖進 CapCut）"""
    from xml.sax.saxutils import quoteattr
    ff = find_ffmpeg()
    if not ff:
        print("找不到 ffmpeg，無法讀影片長度")
        return
    items, missing, hid = [], [], []
    for s in shots:
        if s.get("hidden"):
            hid.append(s["id"])
            continue
        r = st.get(s["id"]) or {}
        v = next((x for x in r.get("versions", []) if x.get("ver") == r.get("approved")), None) if r.get("status") == "定稿" else None
        if v and v.get("file") and Path(v["file"]).exists():
            items.append((s, v))
        else:
            missing.append(s["id"])
    if not items:
        print("還沒有任何定稿影片可以匯出")
        return
    out = PROJECT / EXPORT_FOLDER / time.strftime("%Y%m%d_%H%M")
    out.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, (s, v) in enumerate(items, 1):
        src = Path(v["file"])
        dst = out / f"{i:03d}_{s['id']}_{v['ver']}{src.suffix}"
        if not dst.exists():
            try:
                os.link(src, dst)                    # 同一顆硬碟用硬連結，不多佔空間
            except Exception:
                shutil.copy2(src, dst)
        info = _ff_info(ff, dst)
        if not info["dur"]:
            print(f"  ⚠ 讀不到 {dst.name} 的長度，略過")
            missing.append(s["id"])
            continue
        clips.append((s, v, dst, info))
    num, den = _fps_rational(clips[0][3]["fps"])     # 時間軸用第一支的格式
    w, hgt = clips[0][3]["w"], clips[0][3]["h"]
    def t(frames):
        return f"{frames * den}/{num}s" if den != 1 else f"{frames}/{num}s"
    res, spine, off = [], [], 0
    res.append(f'    <format id="r1" name="FFVideoFormat{hgt}p{num // den}" frameDuration="{den}/{num}s" width="{w}" height="{hgt}"/>')
    for k, (s, v, dst, info) in enumerate(clips, 2):
        n = max(1, int(round(info["dur"] * num / den)))
        aud = f' hasAudio="1" audioSources="1" audioChannels="2" audioRate="{info["rate"]}"' if info["audio"] else ""
        name = f"{s['id']}_{v['ver']}"
        res.append(f'    <asset id="r{k}" name={quoteattr(name)} start="0s" duration="{t(n)}" hasVideo="1" format="r1"{aud}>\n'
                   f'      <media-rep kind="original-media" src={quoteattr(dst.resolve().as_uri())}/>\n    </asset>')
        spine.append(f'          <asset-clip ref="r{k}" offset="{t(off)}" name={quoteattr(name)} start="0s" duration="{t(n)}" format="r1" tcFormat="NDF"/>')
        off += n
    title = f"{PROJECT.name}_{out.name}"
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n<fcpxml version="1.9">\n  <resources>\n'
           + "\n".join(res) + "\n  </resources>\n  <library>\n"
           + f'    <event name={quoteattr(PROJECT.name)}>\n      <project name={quoteattr(title)}>\n'
           + f'        <sequence format="r1" duration="{t(off)}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">\n          <spine>\n'
           + "\n".join(spine) + "\n          </spine>\n        </sequence>\n      </project>\n    </event>\n  </library>\n</fcpxml>\n")
    xf = out / f"{title}.fcpxml"
    xf.write_text(xml, encoding="utf-8")
    print(f"已匯出 {len(clips)} 鏡（總長 {off * den / num:.1f} 秒）→ {out}")
    print(f"  CapCut：左邊「匯入 → 時間軸」，把 {xf.name} 拖進去，影片就照分鏡表順序排好")
    print("  備案：資料夾裡的影片已照順序編號（001_、002_…），全選拖到 CapCut 時間軸也是照順序")
    if hid:
        print("  隱藏鏡（沒放）：" + "、".join(hid))
    if missing:
        print("  ⚠ 還沒定稿或找不到影片（沒放）：" + "、".join(missing))


# ---------------------------------------------------------------- 2K 放大（FlashVSR+，給 CapCut 剪完再換檔用）
VSR_MODEL = {"dit": "turbo_dit_plus.safetensors", "lq_proj": "lq_proj_in_plus_turbo.safetensors",
             "prompt_embed": "posi_prompt_plus.pth", "version": "plus_turbo", "tcd": "TCDecoder_plus.ckpt"}
VSR_SCALE = 2                      # 放大倍數（1280x704 → 2560x1408）
VSR_OFFLOAD = False                # 爆顯存時改 True
VSR_CHUNK = 240                    # 超過幾格就分段放大（每段之間重疊 VSR_OVERLAP 格，避免接縫）
VSR_OVERLAP = 16
VSR_BACKUP = "720P備份"


def _vsr_frames(ff, path):
    r = subprocess.run([ff, "-hide_banner", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.findall(r"frame=\s*(\d+)", r.stderr or "")
    return int(m[-1]) if m else 0


def _vsr_api(name_in, w, h, prefix):
    return {
        "1": {"class_type": "LoadVideo", "inputs": {"file": name_in}},
        "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
        "3": {"class_type": "FlashVSR_SM_Model", "inputs": {"dit": VSR_MODEL["dit"], "lq_proj": VSR_MODEL["lq_proj"],
                                                            "prompt_embed": VSR_MODEL["prompt_embed"], "version": VSR_MODEL["version"]}},
        "4": {"class_type": "FlashVSR_SM_Sampler", "inputs": {"model": ["3", 0], "image": ["2", 0], "width": w, "height": h,
                                                              "seed": 0, "scale": VSR_SCALE, "kv_ratio": 3.5, "local_range": 11,
                                                              "sparse_ratio": 2.0, "offload": VSR_OFFLOAD, "chunk_q": 0, "long_mode": False}},
        "5": {"class_type": "FlashVSR_SM_Vae", "inputs": {"vae": "none", "tcd_encoder": VSR_MODEL["tcd"]}},
        "6": {"class_type": "FlashVSR_SM_Decoder", "inputs": {"latent": ["4", 0], "vae": ["5", 0], "tiled": True, "tile_size": 64,
                                                              "overlap": 16, "temporal_size": 64, "temporal_overlap": 8,
                                                              "color_fix": True, "fix_method": "wavelet"}},
        "7": {"class_type": "CreateVideo", "inputs": {"images": ["6", 0], "fps": ["2", 2], "bit_depth": 8, "color_space": "sRGB",
                                                      "chroma_subsampling": "auto", "codec": "none"}},
        "8": {"class_type": "SaveVideo", "inputs": {"video": ["7", 0], "filename_prefix": prefix, "format": "mp4",
                                                    "format.codec": "h264", "format.codec.encoding": "auto", "codec": "auto"}},
    }


def _vsr_one_segment(ff, src, start, count, tmp, tag):
    """src 的第 start 格起 count 格：補到 64 的倍數（邊緣延伸）、尾端多補 8 格 → FlashVSR → 裁回原尺寸 ×VSR_SCALE、剛好 count 格"""
    info = _ff_info(ff, src)
    w, h = info["w"], info["h"]
    W, H = -(-w // 64) * 64, -(-h // 64) * 64
    px, py = (W - w) // 2, (H - h) // 2
    name_in = f"_vsr_{uuid.uuid4().hex[:8]}.mp4"
    inp = COMFY / "input" / name_in
    vf = (f"select='between(n\\,{start}\\,{start + count - 1})',setpts=N/24/TB,"
          f"pad={W}:{H}:{px}:{py},fillborders=left={px}:right={W - w - px}:top={py}:bottom={H - h - py}:mode=smear,"
          f"tpad=stop_mode=clone:stop=8")
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(src), "-vf", vf, "-an", "-r", "24", "-c:v", "libx264", "-crf", "8",
                    "-pix_fmt", "yuv420p", str(inp)], check=True)
    prefix = f"FlashVSR2K/{tag}_{uuid.uuid4().hex[:6]}"
    try:
        sec = run_prompt(_vsr_api(name_in, W, H, prefix))
    finally:
        try:
            inp.unlink()
        except Exception:
            pass
    out = find_output(prefix)
    if not out:
        raise RuntimeError("ComfyUI 沒有產生放大後的影片")
    S = VSR_SCALE
    seg = tmp / f"seg_{start:06d}.mp4"
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(out), "-vf", f"crop={w * S}:{h * S}:{px * S}:{py * S}",
                    "-frames:v", str(count), "-an", "-c:v", "libx264", "-crf", "12", "-preset", "slow", "-pix_fmt", "yuv420p",
                    str(seg)], check=True)
    got = _vsr_frames(ff, seg)
    if got != count:
        raise RuntimeError(f"放大後格數不對：要 {count} 格，得到 {got} 格")
    try:
        out.unlink()
    except Exception:
        pass
    return seg, sec


def vsr_upscale_file(ff, src, dst):
    """整支影片放大成 dst：格數、fps、聲音都跟原片一樣（聲音直接沿用原片）"""
    import tempfile
    n = _vsr_frames(ff, src)
    if n <= 0:
        raise RuntimeError("讀不到影片格數")
    tmp = Path(tempfile.mkdtemp(prefix="vsr_"))
    try:
        segs, total = [], 0.0
        if n <= VSR_CHUNK:
            seg, sec = _vsr_one_segment(ff, src, 0, n, tmp, src.stem)
            segs.append((seg, 0, n)); total += sec
        else:
            # 分段：每段前面多帶 VSR_OVERLAP 格當接續，放大後把那幾格丟掉
            start = 0
            while start < n:
                cnt = min(VSR_CHUNK, n - start)
                pre = min(VSR_OVERLAP, start)
                seg, sec = _vsr_one_segment(ff, src, start - pre, cnt + pre, tmp, f"{src.stem}_{start}")
                segs.append((seg, pre, cnt)); total += sec
                print(f"\n    分段 {start}～{start + cnt - 1} 完成", flush=True)
                start += cnt
        parts = []
        for i, (seg, pre, cnt) in enumerate(segs):
            if pre:
                cut = tmp / f"cut_{i:03d}.mp4"
                subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(seg), "-vf", f"select='gte(n\\,{pre})',setpts=N/24/TB",
                                "-r", "24", "-c:v", "libx264", "-crf", "12", "-preset", "slow", "-pix_fmt", "yuv420p", str(cut)], check=True)
                seg = cut
            parts.append(seg)
        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
        video = tmp / "video.mp4"
        subprocess.run([ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(video)], check=True)
        has_a = _has_audio(ff, src)
        cmd = [ff, "-y", "-loglevel", "error", "-i", str(video)] + (["-i", str(src), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "copy"] if has_a else []) \
              + ["-c:v", "copy", "-r", "24", str(dst)]
        subprocess.run(cmd, check=True)
        got = _vsr_frames(ff, dst)
        if got != n:
            raise RuntimeError(f"合併後格數不對：原片 {n} 格，放大後 {got} 格")
        return total
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_upscale_export(folder=None):
    """把「匯出CapCut」資料夾裡的影片用 FlashVSR+ 放大成 2K，檔名、位置、格數、聲音都不變；原本的 720P 移到 720P備份\\
    （資料夾裡的影片是待剪接定稿的硬連結：先把舊檔移走、再寫新檔，待剪接裡的定稿不受影響）"""
    ff = find_ffmpeg()
    if not ff:
        print("找不到 ffmpeg")
        return
    root = PROJECT / EXPORT_FOLDER
    if folder:
        d = Path(folder)
    else:
        cands = sorted([x for x in root.iterdir() if x.is_dir()], key=lambda x: x.name) if root.is_dir() else []
        if not cands:
            print(f"{root} 裡沒有匯出過的資料夾，先用「匯出 CapCut」")
            return
        d = cands[-1]
    vids = sorted(p for p in d.glob("*.mp4") if re.match(r"^\d{3}_", p.name))
    if not vids:
        print(f"{d} 裡沒有編號影片")
        return
    if not comfy_alive():
        sys.exit(f"連不到 ComfyUI（{COMFY_URL}），請先啟動 ComfyUI。")
    bak = d / VSR_BACKUP
    bak.mkdir(exist_ok=True)
    print(f"放大資料夾：{d}（{len(vids)} 支，放大 {VSR_SCALE} 倍；原本的影片移到 {VSR_BACKUP}\\）", flush=True)
    lock = acquire_lock()
    keep_awake(True)
    done, skipped, failed = [], [], []
    try:
        for i, v in enumerate(vids, 1):
            info = _ff_info(ff, v)
            if (bak / v.name).exists() and info["w"] > 1500:
                skipped.append(v.name)
                continue
            print(f"\n[{i}/{len(vids)}] {v.name}（{info['w']}x{info['h']}）", flush=True)
            new = v.with_name(v.stem + "_2K放大中.mp4")
            try:
                sec = vsr_upscale_file(ff, v, new)
            except Exception as e:
                failed.append(v.name)
                print(f"\n  ✗ 放大失敗：{str(e)[:300]}", flush=True)
                try:
                    new.unlink()
                except Exception:
                    pass
                if isinstance(e, VramError) or not comfy_alive():
                    print("  顯存不足或 ComfyUI 沒回應，停止（之後再按一次會從沒放大的繼續）")
                    break
                continue
            os.replace(str(v), str(bak / v.name))          # 舊檔（硬連結）移到備份，待剪接的定稿不變
            os.replace(str(new), str(v))                   # 新檔放回原本的檔名與位置
            ni = _ff_info(ff, v)
            done.append(v.name)
            print(f"\n  ✓ {ni['w']}x{ni['h']}，用了 {int(sec)} 秒", flush=True)
    finally:
        keep_awake(False)
        release_lock(lock)
    print(f"\n========== 完成 ==========\n放大 {len(done)} 支" + (f"，已經放大過而略過 {len(skipped)} 支" if skipped else "")
          + (f"，失敗 {len(failed)} 支：{'、'.join(failed)}" if failed else ""))
    print("CapCut：重新打開專案，影片會讀到同路徑的 2K 版本；輸出時選 2K。要換回 720P，把 720P備份 裡的檔案移回來即可。")


def run(action, targets, st, shots, no_review=False, note=""):
    check_deleted_approved(st)
    if action == "rule_check":
        check_rule_conflicts(force=True)
        return
    if action in ("voice_make", "voice_pick"):
        names = [t.replace(VOICE_SUFFIX, "") for t in targets]
        (cmd_voice_make(shots, names) if action == "voice_make" else cmd_voice_pick(names))
        return
    if targets:
        targets = resolve_targets(targets, shots)
        if not targets:
            return
        targets = blocked_filter(action, targets, st, shots)
        if not targets:
            return
    if action == "check":
        cmd_check(shots)
    elif action == "export_capcut":
        cmd_export_capcut(shots, st)
    elif action == "os_all":
        cmd_os_all(shots)
    elif action == "srt":
        cmd_srt(shots)
    elif action == "os_shot":
        cmd_os_all(shots, [norm_shot(x) for x in targets])
    elif action == "upscale_2k":
        cmd_upscale_export()
    elif action == "unfinished":
        cmd_unfinished(shots, st)
    elif action == "testgen":
        cmd_test_gen(shots, st, [norm_shot(x) for x in targets], TEST_GEN["res"], TEST_GEN["n"])
    elif action == "status":
        cmd_status(shots, st)
    elif action == "forget":
        cmd_forget(targets, st)
    elif action == "approve":
        cmd_approve(targets, st)
    elif action == "slim":
        cmd_slim(shots, st, [norm_shot(x) for x in targets])
    elif action == "cwrite":
        cmd_cwrite(shots, st, [norm_shot(x) for x in targets])
    elif action == "reject":
        cmd_reject(shots, st, [norm_shot(x) for x in targets], note, REJECT_FIX["on"])
    elif action == "offscreen":
        cmd_offscreen([norm_shot(x) for x in targets], st)
    elif action == "fix":
        cmd_fix(shots, st, [norm_shot(x) for x in targets])
    elif action == "adopt":
        cmd_adopt(shots, st, [norm_shot(x) for x in targets])
    elif action == "review":
        cmd_review(shots, st, [norm_shot(x) for x in targets], note)
    elif action == "until":
        cmd_until(shots)
    elif action in ("all", "only", "redo", "dry"):
        only = [norm_shot(x) for x in targets]
        if action == "redo" and note:              # 重做前先記下問題（勾了就先改 prompt），改過 prompt 要重讀分鏡表
            cmd_reject(shots, st, only, note, REJECT_FIX["on"])
            if REJECT_FIX["on"]:
                shots = read_shots()[1]
                st = load_state()
        cmd_generate(shots, st, only, targets if action == "redo" else [], action == "dry",
                     review=AUTO_REVIEW and not no_review)


# ---------------------------------------------------------------- 參考圖問題
def story_outline(cur=None):
    """整部片每一鏡的主題與劇情，給審片判斷場景、道具應有的狀態"""
    try:
        shots = read_shots()[1]
    except Exception:
        return "（讀不到分鏡表）"
    out = []
    for x in shots:
        mark = "　← 這一鏡" if cur and x["id"] == cur["id"] else ""
        out.append(f"- {x['id']}｜{x.get('theme', '')}｜{x.get('camera', '')}｜{(x.get('story') or x['action'])[:120]}{mark}")
    return "\n".join(out)


LISTENER_LIMITS = ["non-speaker lip movement", "listener mouth opening", "lip-syncing listener"]   # 有台詞的雙人鏡自動加進 limit
GHOST_AUTO_EVERY = 0  # 0＝不自動截圖（2026-12-15 你決定不要 py 自己截圖）；改成 3＝每抓到 3 次殘影就自動從可用片段截一張換 <Picture 1>
GHOST_LIMIT = 9       # 累計 9 次就停下來，要求你改 <Picture 1>（從你最後一次換圖後算起；自動截的圖不重算次數）
_GHOST_PAT = re.compile(r"半透明|殘影人|人影|多出.{0,8}(人|男子|女子|路人|名|身影|沈澈|蘇清寒)|分身|第二個(沈澈|蘇清寒|人)|第三名|額外人物|多餘路人")


def ghost_escalate(s, a, r, res):
    """殘影次數：每 GHOST_AUTO_EVERY 次自動截可用畫面換 <Picture 1>；累計 GHOST_LIMIT 次改判參考圖問題（需換參考圖）。回傳最後的 cause"""
    try:
        if not res or res.get("verdict") == "pass" or res.get("best") or res.get("cause") == "reference":
            return (res or {}).get("cause")
        a0 = a if a is not None else resolve_assets(s)
        p1 = a0.get("pictures", {}).get(1)
        auto = r.get("ghost_auto") or []
        if p1 and p1.name in auto:                     # 目前的圖是自動截的 → 次數接著算
            since = r.get("ghost_since", "")
        else:                                          # 你換過圖（或第一次統計）→ 從這張圖更新的時間重新算
            since = time.strftime("%Y-%m-%d %H:%M", time.localtime(p1.stat().st_mtime)) if p1 and p1.exists() else ""
            auto = []
            r["ghost_auto"], r["ghost_since"] = auto, since
        n = 0
        for v in r.get("versions", []):
            rv = v.get("review") or {}
            if (v.get("time") or "") < since or rv.get("verdict") == "pass":
                continue
            if _GHOST_PAT.search(str(rv.get("reasons", "")) + str(rv.get("position", ""))):
                n += 1
        if n >= GHOST_LIMIT:
            name = p1.name if p1 else "場景圖"
            res["cause"] = "reference"
            res["ref_problem"] = f"已經 {n} 次審片抓到殘影／多出人物（目前 <Picture 1>：{name}），自動截圖換場景圖也沒改善"
            res["ref_fix"] = ("在網頁播放器上方按「📸 截這格當 <Picture 1> 場景圖」，挑一格沒有殘影的畫面截下來，"
                              "用修圖把殘影、多餘人物去掉後，存回同一個檔名覆蓋，再把狀態改回需重生成")
            print(f"  ◆ {s['id']} 殘影已出現 {n} 次 → 停下來，請改 <Picture 1> 場景圖")
        elif GHOST_AUTO_EVERY and n >= GHOST_AUTO_EVERY * (len(auto) + 1) and p1:
            vs = [v for v in reversed(r.get("versions", [])) if best_usable(v) and Path(v.get("file") or "").exists()]
            na = capture_scene(s, a0, vs[0], 0) if vs else None
            if na:
                auto.append(na["pictures"][1].name)
                r["ghost_auto"] = auto
                if a is not None:                      # 呼叫端接下來重跑時直接用新的場景圖
                    a.clear(); a.update(na)
                print(f"  📷 {s['id']} 殘影已出現 {n} 次 → 自動截可用畫面換成 <Picture 1>（第 {len(auto)} 次；滿 {GHOST_LIMIT} 次會停下來請你改圖）")
            else:
                print(f"  {s['id']} 殘影已出現 {n} 次，但沒有可用片段可以截圖")
        return res.get("cause")
    except Exception as e:
        print(f"  （殘影次數統計失敗：{e}）")
        return (res or {}).get("cause")


def ref_problem_report(s, a, r, res):
    """審片判定參考圖有問題：不改 prompt、不重跑，存一份資料給你拿去請 Gemini 寫生圖提示詞"""
    r["status"] = "需換參考圖"
    r["ref_problem"] = {"problem": res.get("ref_problem", ""), "fix": res.get("ref_fix", ""),
                        "time": time.strftime("%Y-%m-%d %H:%M")}
    _storyboard_set_refdone(s["id"], False)
    pics = "\n".join(f"  Picture {n}：{p.name}" for n, p in sorted(a.get("pictures", {}).items()))
    vids = "\n".join(f"  Video {n}：{p.name}" for n, p in sorted(a.get("videos", {}).items()))
    text = f"""【需換參考圖】{s['id']}（{s['seconds']} 秒）　{time.strftime('%Y-%m-%d %H:%M')}

問題：{res.get('ref_problem', '')}
正確的參考圖應該畫出：{res.get('ref_fix', '')}

這一鏡用到的參考檔：
{pics}
{vids}

審片看到的問題：
""" + "\n".join(f"  - {x}" for x in res.get("reasons", [])) + f"""

========== 以下整段可以直接貼給 Gemini ==========
請幫我寫一段英文的生圖提示詞，用來重畫短劇「{PROJECT.name}」{s['id']} 的參考圖。

這張參考圖目前的問題：{res.get('ref_problem', '')}
重畫後應該呈現：{res.get('ref_fix', '')}

專案畫面風格：{project_style() or '未設定'}
這一鏡的主題：{s.get('theme', '')}
這一鏡的動作說明：{s['action']}{story_line(s)}
這一鏡的對白：{s['dialogue_raw'] or '無'}
這一鏡的畫面描述（影片提示詞 summary）：{s['prompt'].get('summary', '')}

整部片的分鏡劇情（讓你知道前後進度）：
{story_outline(s)}

要求：只寫這一張靜態參考圖的提示詞；保持跟專案風格一致；不要出現字幕或浮水印。
=================================================

生好圖後：可以用同一個檔名覆蓋原圖，或存成新檔名再改分鏡表的檔案欄；換好後用功能表 4 指定 {s['id']} 重新生成。
"""
    f = PROJECT / REVIEW_FOLDER / f"需換參考圖_{s['id']}.txt"
    try:
        f.write_text(text, encoding="utf-8")
    except Exception as e:
        print(f"  （存檔失敗：{e}）")
    print(f"  ◆ 參考圖有問題，不改提示詞、不重跑（狀態：需換參考圖）")
    print(f"    問題：{res.get('ref_problem', '')}")
    print(f"    給 Gemini 的資料：{f}")


def ref_problem_list(st=None, show=True):
    st = st if st is not None else load_state()
    lines = [f"  {sid}：{(r.get('ref_problem') or {}).get('problem', '')}（資料：{REVIEW_FOLDER}\\需換參考圖_{sid}.txt）"
             for sid, r in st.items() if r.get("status") == "需換參考圖"]
    if lines and show:
        print("\n◆ 需要換參考圖的鏡次（換好後用功能表 4 指定鏡次重新生成）：\n" + "\n".join(lines))
    return lines


ISSUE_CATS = [
    ("老王耳朵", r"耳", "模型的老王耳朵不穩：可考慮補幾張「抬頭、轉頭時耳朵仍貼頭」的參考圖，或照 YT分析\\老王LoRA訓練教學.md 做 LoRA"),
    ("台詞或人聲", r"台詞|語音|人聲|漏說|辨識|對嘴|張嘴|張口|閉唇", "先聽原片確認是不是辨識誤判；真的漏說就考慮縮短台詞或拆鏡"),
    ("背景流動變形", r"背景|扭曲|流動|融化|晃", "確認這鏡有場景圖（Picture 1）；運鏡太快或窗外景色的鏡頭最容易出事"),
    ("麻將牌", r"麻將|牌面|牌列|手牌|推倒|排列", "確認 Picture 1 用的是對應階段的牌桌狀態圖；鏡頭太長也容易讓牌走樣"),
    ("站位座位", r"站位|座位|對調|左右|位置", "檢查鏡位圖或木偶人影片的色塊位置是否正確"),
    ("表情", r"笑|表情", "看角色補充的表情描述，或分鏡的情緒描寫是否太誇張"),
    ("殘影肢體", r"殘影|重影|多手|肢體|手指|腳踝", "動作太多太快容易出現，考慮簡化動作或拆鏡"),
    ("外觀", r"服裝|髮|衣|外觀|瞳孔|眼睛|毛色", "確認設定圖清楚、角色補充的外觀描述正確"),
]
# ---------------------------------------------------------------- 修正經驗（記下改了什麼、下一版有沒有解決）
EXP_FILE = Path(__file__).resolve().parent / "修正經驗.json"   # 所有專案共用，經驗可以帶到下一部片
EXP_MIN_OK = 3                     # 同一句寫法成功幾次以上才標「多次有效」


def issue_cats(text):
    cats = [name for name, pat, _ in ISSUE_CATS if re.search(pat, text or "")]
    return cats or ["其他"]


def _exp_load():
    try:
        return json.loads(EXP_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _exp_save(data):
    EXP_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _sentences(t):
    parts = re.split(r"(?<=[.!?。！？])\s+|\n+", t or "")
    return [x.strip() for x in parts if len(x.strip()) > 3]


EXP_IGNORE = {"none", "null", "無", "n/a"}     # 每支 prompt 都一樣的固定內容（例如 non_diegetic_music 的 None），不算修改寫法


def _exp_real(x):
    return str(x).strip().strip(".。").lower() not in EXP_IGNORE


def exp_log_fix(shot, res, old, new, who):
    """改完提示詞時記一筆：哪類問題、哪個欄位加了／刪了哪些句子"""
    reasons = res.get("reasons", [])
    added, removed = {}, {}
    for k in SECTION_ORDER:
        o, n = _sentences(old.get(k, "")), _sentences(new.get(k, ""))
        a = [x for x in n if x not in o and _exp_real(x)]
        r = [x for x in o if x not in n and _exp_real(x)]
        if a:
            added[k] = a
        if r:
            removed[k] = r
    data = _exp_load()
    data.append({"time": time.time(), "when": time.strftime("%Y-%m-%d %H:%M"), "project": PROJECT.name,
                 "shot": shot["id"], "by": who, "cats": issue_cats(" ".join(reasons) + " " + (res.get("user_note") or "")),
                 "reasons": reasons[:6], "added": added, "removed": removed, "result": None})
    _exp_save(data)


def exp_resolve(sid, res, v):
    """改完提示詞後生成的下一版審片結果，回填到最近一筆還沒有結果的紀錄"""
    data = _exp_load()
    f = Path(v["file"]) if v.get("file") else None
    vt = f.stat().st_mtime if f and f.is_file() else 0
    for e in reversed(data):
        if e["project"] != PROJECT.name or e["shot"] != sid or e.get("result") is not None:
            continue
        if vt and vt < e["time"]:
            return                         # 這版是改 prompt 之前生成的，不算
        txt = " ".join(x for x in res.get("reasons", []) if not (res.get("verdict") == "pass" and str(x).startswith("可剪")))
        still = [c for c in e["cats"] if c != "其他" and re.search(dict((n, p) for n, p, _ in ISSUE_CATS)[c], txt)]
        if "其他" in e["cats"] and res.get("verdict") != "pass":
            still.append("其他")
        e["result"] = {"verdict": res.get("verdict"), "fixed": [c for c in e["cats"] if c not in still],
                       "still": still, "ver": v.get("ver", "")}
        _exp_save(data)
        return


def exp_stats():
    """每類問題：每句加上的寫法 → 成功／失敗次數"""
    stats = {}
    for e in _exp_load():
        r = e.get("result")
        if not r or r.get("superseded"):
            continue
        for c in e["cats"]:
            ok = c in r["fixed"]
            for k, ss in e.get("added", {}).items():
                for x in ss:
                    if not _exp_real(x):
                        continue
                    d = stats.setdefault(c, {}).setdefault((k, x), [0, 0])
                    d[0 if ok else 1] += 1
    return stats


def exp_hints(cats, ok_n=5, bad_n=4):
    """給改 prompt 的 AI 看：同類問題過去哪些寫法有效、哪些試過沒用"""
    data = [e for e in _exp_load() if _exp_done(e)]
    if not data:
        return ""
    st = exp_stats()
    out = []
    for c in cats:
        es = [e for e in data if c in e["cats"]]
        if not es:
            continue
        good = [e for e in es if c in e["result"]["fixed"]][-ok_n:]
        bad = [e for e in es if c in e["result"]["still"]][-bad_n:]
        many = [(k, x, d[0]) for (k, x), d in st.get(c, {}).items() if d[0] >= EXP_MIN_OK and d[0] > d[1] and k != "subject_definitions"]
        out.append(f"〔{c}〕過去 {len(es)} 次修改，{sum(c in e['result']['fixed'] for e in es)} 次在下一版解決")
        for k, x, n in many[:5]:
            out.append(f"  多次有效（{n} 次）[{k}] {x[:200]}")
        for e in good:
            out.append(f"  有效（{e['project']} {e['shot']}）：" + "；".join(f"[{k}] {x[:160]}" for k, ss in e["added"].items() if k != "subject_definitions" for x in [y for y in ss if _exp_real(y)][:2]))
        for e in bad:
            out.append(f"  試過沒用（{e['project']} {e['shot']}）：" + "；".join(f"[{k}] {x[:160]}" for k, ss in e["added"].items() if k != "subject_definitions" for x in [y for y in ss if _exp_real(y)][:2]))
    if not out:
        return ""
    return ("\n【過去修正經驗】（下一版審片的結果；生成有隨機性，只有一次成功不代表一定有效，請當參考，"
            "優先用「多次有效」的寫法，避免重複「試過沒用」的寫法）\n" + "\n".join(out) + "\n")


FIX_SAME_MAX = 3                   # 同一鏡、同一類問題連續改 prompt 幾次下一版都還在，就停下來（狀態：需換方法），請你換參考圖、拿掉要求或自己改


def fix_streaks(sid, cats):
    """這一鏡每類問題：最近連續幾次改 prompt 後下一版仍出現（中間改好過、或你手動改過就重新算）"""
    es = [e for e in _exp_load() if e.get("project") == PROJECT.name and e.get("shot") == sid and _exp_done(e)]
    out = {}
    for c in cats:
        if c == "其他":
            continue
        tries = []
        for e in reversed(es):
            if c not in e.get("cats", []):
                continue
            if str(e.get("by", "")).startswith("手動") or c not in e["result"].get("still", []):
                break
            tries.append(e)
        if tries:
            out[c] = list(reversed(tries))
    return out


def fix_history_text(sid, res):
    """給改 prompt 的 AI：這一鏡同樣的問題之前怎麼改、改了還是沒好 → 這次要換方法"""
    st_ = fix_streaks(sid, issue_cats(" ".join(res.get("reasons", [])) + " " + (res.get("user_note") or "")))
    if not st_:
        return ""
    out = ["\n【這一鏡同樣的問題之前已經改過，下一版還是出現】"]
    for c, tries in st_.items():
        out.append(f"〔{c}〕連續 {len(tries)} 次改了沒用：")
        for i, e in enumerate(tries[-3:], max(1, len(tries) - 2)):      # 只列最近 3 次，避免提示詞太長
            add = "；".join([f"[{k}] {x[:150]}" for k, ss in (e.get("added") or {}).items() for x in ss][:3]) or "（沒有新增句子）"
            rem = "；".join([f"[{k}] {x[:100]}" for k, ss in (e.get("removed") or {}).items() for x in ss][:2])
            out.append(f"  第 {i} 次（{e.get('when', '')} {e.get('by', '')}，結果 {e['result'].get('ver', '')} 仍有問題）加了：{add}" + (f"；刪了：{rem}" if rem else ""))
    n = max(len(t) for t in st_.values())
    out.append("上面這些改法已經證明沒用：這次必須換一個方向，不可以只是換句話說、加強語氣、或再多寫一句同樣意思的描述。可以考慮：")
    out.append("  - 讓這個細節不需要被看清楚：改成側臉、低頭、轉身、被手或道具擋住、拉遠一點、縮短它出現的時間")
    out.append("  - 刪掉跟它有關、可能反而害模型畫錯的描述（描述越多越容易畫錯）")
    out.append("  - 把動作拆簡單，或改成比較容易畫對的動作")
    out.append("  - 改用參考圖本身表達（例如寫「照 <Picture N> 的樣子」），不要用一長串文字形容外觀")
    if n >= 2:
        out.append("這個問題已經連續失敗 2 次以上，很可能是模型畫不出來：優先選「讓它不需要被看清楚」或「拿掉這個要求」。")
    out.append("changes 第一條請寫「換方法：」說明這次換了什麼方向、為什麼跟之前不同。")
    return "\n".join(out) + "\n"


def refresh_shot_from_storyboard(shot):
    """生成或改寫前，重新讀一次分鏡表：你（或網頁）在生成途中改過這一鏡，就改用最新內容，避免用舊的 prompt 蓋掉你的修改"""
    try:
        old = dict(shot.get("prompt") or {})
        _, fresh = read_shots()
        new = next((x for x in fresh if x["id"] == shot["id"]), None)
        if not new:
            return False
        norm = lambda d: {k: re.sub(r"\s+", "", str(v or "")) for k, v in (d or {}).items()}
        changed = norm(new["prompt"]) != norm(old) or new.get("dialogue_raw") != shot.get("dialogue_raw") \
            or new.get("seconds") != shot.get("seconds") or new.get("files_text") != shot.get("files_text")
        for k in ("prompt", "dialogue_raw", "seconds", "action", "camera", "files_text", "pics_text", "audio_text",
                  "model_text", "lead", "continuity", "first_frame", "hidden"):
            if k in new:
                shot[k] = new[k]
        if changed:
            print(f"  {shot['id']}：分鏡表在執行途中被改過，改用最新的內容")
        return changed
    except SystemExit:
        return False
    except Exception as e:
        print(f"  （重新讀分鏡表失敗，照原本的內容：{str(e)[:100]}）")
        return False


def fix_or_stop(r, shot, res, *args, **kw):
    """同一類問題連續改了 FIX_SAME_MAX 次都沒好 → 不再改 prompt、不再自動生成，狀態改成「需換方法」"""
    st_ = fix_streaks(shot["id"], issue_cats(" ".join(res.get("reasons", [])) + " " + (res.get("user_note") or "")))
    stuck = [c for c, t in st_.items() if len(t) >= FIX_SAME_MAX]
    if not stuck:
        return apply_prompt_fix(shot, res, *args, **kw)
    k = _budget_key(shot)
    b = r.setdefault("budget", {"keys": [], "n480": 0, "n720": 0})
    if k not in b.setdefault("keys", []):
        b["keys"].append(k)
    r["slim_key"] = k                       # 這不是 prompt 太長的問題，不用瘦身
    r["status"] = "需換方法"
    r["stuck"] = {"cats": stuck, "when": time.strftime("%Y-%m-%d %H:%M")}
    print(f"  ⛔ {shot['id']} 的「{'、'.join(stuck)}」已經連續改了 {FIX_SAME_MAX} 次 prompt，下一版都還在，可能是模型畫不出來。")
    print("     → 停下來不再自動生成（狀態：需換方法）。建議：換參考圖、拿掉這個要求、讓它不需要被看清楚（側臉、遮擋、拉遠），或自己改 prompt；改過就會重新開始。")
    return None


def cmd_exp_report():
    data = _exp_load()
    done = [e for e in data if _exp_done(e)]
    lines = [f"修正經驗：共 {len(data)} 筆修改，{len(done)} 筆已有下一版審片結果"]
    for c, d in sorted(exp_stats().items()):
        es = [e for e in done if c in e["cats"]]
        ok = sum(c in e["result"]["fixed"] for e in es)
        lines.append(f"\n〔{c}〕{ok}/{len(es)} 次修改後解決")
        for (k, x), (a, b) in sorted(d.items(), key=lambda t: (-t[1][0], t[1][1]))[:8]:
            tag = "多次有效" if a >= EXP_MIN_OK and a > b else ""
            lines.append(f"  成功 {a}／失敗 {b} {tag} [{k}] {x[:150]}")
    text = "\n".join(lines)
    print(text)
    try:
        (PROJECT / REVIEW_FOLDER / "修正經驗統計.txt").write_text(time.strftime("%Y-%m-%d %H:%M\n") + text, encoding="utf-8")
        print(f"\n已存：{PROJECT / REVIEW_FOLDER / '修正經驗統計.txt'}")
    except Exception:
        pass


EFFECT_SHEET_ID = _cfg.get("effect_sheet_id")   # 雲端「短劇」裡的「提示詞效果紀錄」試算表
CALIB_N = 25                       # 「審片校正」分頁列幾支影片給你標可用／不可用


def _calib_rows(st):
    """挑已審過的影片給你校正：每鏡輪流各挑最新的通過版、打回版，檔案還在的才列"""
    pools = []
    for sid, r in st.items():
        vs = [v for v in r.get("versions", []) if (v.get("review") or {}).get("verdict") in ("pass", "redo")
              and v.get("file") and Path(v["file"]).is_file()]
        ps = [v for v in vs if v["review"]["verdict"] == "pass"][::-1]
        rs = [v for v in vs if v["review"]["verdict"] == "redo"][::-1]
        pools.append((sid, [x for pair in zip(rs, ps) for x in pair] + rs[len(ps):] + ps[len(rs):]))
    out, i = [], 0
    while len(out) < CALIB_N and any(p for _, p in pools):
        for sid, p in pools:
            if p and len(out) < CALIB_N:
                v = p.pop(0)
                rv = v["review"]
                out.append([len(out) + 1, sid, v.get("ver", ""), v.get("res", ""), v.get("file", ""), v.get("sheet", ""),
                            "通過" if rv["verdict"] == "pass" else "打回", "\n".join(rv.get("reasons", []))[:3000], "", ""])
    return out


def improve_rows(st):
    """通過的版本裡，審片記下的細節提醒（可加強處）：統整時用來找常出現的小毛病"""
    rows = [["鏡次", "版本", "解析度", "時間", "問題類別", "可加強處"]]
    for sid, rr in st.items():
        if not isinstance(rr, dict):
            continue
        for v in reversed(rr.get("versions", [])):
            rv = v.get("review") or {}
            if rv.get("verdict") == "pass":
                for x in rv.get("detail_notes") or []:
                    rows.append([sid, v.get("ver", ""), v.get("res", ""), v.get("time", ""), "、".join(issue_cats(str(x))), str(x)[:4000]])
    return rows


def limit_ab_rows():
    """limit 對照測試：有／無舊全域 limit 的 480P 候選，各自的通過率與各類問題比例（所有專案合計）"""
    grp = {"有": [], "無": []}
    for f in Path(PROJECTS_ROOT).glob("*/生成紀錄.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for sid, rr in data.items():
            if not isinstance(rr, dict):
                continue
            for v in rr.get("versions", []):
                rv = v.get("review") or {}
                if v.get("limit_ab") in grp and rv.get("verdict") in ("pass", "redo"):
                    grp[v["limit_ab"]].append(rv)
    cats = [c for c, _, _ in ISSUE_CATS] + ["其他"]
    rows = [["項目", "有 limit", "無 limit"],
            ["支數", len(grp["有"]), len(grp["無"])]]
    pct = lambda k, xs: f"{k}/{len(xs)}（{k * 100 // len(xs)}%）" if xs else "-"
    rows.append(["通過", pct(sum(r["verdict"] == "pass" for r in grp["有"]), grp["有"]),
                 pct(sum(r["verdict"] == "pass" for r in grp["無"]), grp["無"])])
    for c in cats:
        cnt = {g: sum(1 for r in xs if r["verdict"] == "redo" and c in issue_cats("\n".join(r.get("reasons") or [])))
               for g, xs in grp.items()}
        rows.append([f"問題：{c}", pct(cnt["有"], grp["有"]), pct(cnt["無"], grp["無"])])
    rows.append(["說明", "每批 480P 隨機 1 支加舊全域 limit（" + LIMIT_AB_FILE + "），其他不加；各累積 20～30 支以上再判斷", ""])
    return rows


def write_effect_sheet(st=None):
    """把修正經驗整理到雲端「提示詞效果紀錄」：提示詞效果、統計每次重寫；審片校正只在第一次建立（不覆蓋你填的）"""
    st = st if st is not None else load_state()
    _, sheets = cloud_services()
    ss = sheets.spreadsheets()
    meta = ss.get(spreadsheetId=EFFECT_SHEET_ID, fields="sheets.properties").execute()
    have = {x["properties"]["title"]: x["properties"]["sheetId"] for x in meta["sheets"]}
    tabs = ["提示詞效果", "統計", "審片校正", "可用片段", "limit對照", "可加強"]
    reqs = [{"addSheet": {"properties": {"title": t, "gridProperties": {"frozenRowCount": 1}}}} for t in tabs if t not in have]
    new_calib = "審片校正" not in have
    if reqs:
        ss.batchUpdate(spreadsheetId=EFFECT_SHEET_ID, body={"requests": reqs}).execute()
        meta = ss.get(spreadsheetId=EFFECT_SHEET_ID, fields="sheets.properties").execute()
        have = {x["properties"]["title"]: x["properties"]["sheetId"] for x in meta["sheets"]}
        junk = [sid for t, sid in have.items() if t not in tabs and t in ("工作表1", "Sheet1")]
        if junk:
            ss.batchUpdate(spreadsheetId=EFFECT_SHEET_ID, body={"requests": [{"deleteSheet": {"sheetId": j}} for j in junk]}).execute()
    cut = lambda t: (t or "")[:4000]
    data = _exp_load()
    # 1. 提示詞效果：每次修改一列
    rows = [["時間", "專案", "鏡次", "修改者", "問題類別", "打回理由", "改了哪幾段", "新增的寫法", "刪掉的寫法",
             "下一版", "下一版審片", "已解決", "沒解決"]]
    for e in reversed(data):
        r = e.get("result") or {}
        rows.append([e.get("when", ""), e.get("project", ""), e.get("shot", ""), e.get("by", ""), "、".join(e.get("cats", [])),
                     cut("\n".join(e.get("reasons", []))),
                     "、".join(sorted(set(e.get("added", {})) | set(e.get("removed", {})))),
                     cut("\n".join(f"[{k}] {x}" for k, xs in e.get("added", {}).items() for x in xs)),
                     cut("\n".join(f"[{k}] {x}" for k, xs in e.get("removed", {}).items() for x in xs)),
                     ("（" + r["superseded"] + "）") if r.get("superseded") else (r.get("ver", "") if r else "（還沒有下一版）"),
                     {"pass": "通過", "redo": "打回"}.get(r.get("verdict"), "") if r else "",
                     "、".join(r.get("fixed", [])), "、".join(r.get("still", []))])
    # 2. 統計
    done = [e for e in data if _exp_done(e)]
    secs = list(SECTION_ORDER)
    stat = [["說明：生成有隨機性，只成功一次不代表一定有效；一次改好幾句時，無法確定是哪一句起作用，單句效果只當參考，看「問題類別 × 段落」比較準。"],
            [],
            ["問題類別", "修改次數", "下一版解決", "解決率"] + [f"{k}（解決／改到）" for k in secs]]
    for c in [n for n, _, _ in ISSUE_CATS] + ["其他"]:
        es = [e for e in done if c in e["cats"]]
        if not es:
            continue
        ok = [e for e in es if c in e["result"]["fixed"]]
        cells = []
        for k in secs:
            t = [e for e in es if k in e.get("added", {}) or k in e.get("removed", {})]
            cells.append(f"{sum(e in ok for e in t)}／{len(t)}" if t else "")
        stat.append([c, len(es), len(ok), f"{len(ok) * 100 // len(es)}%"] + cells)
    stat += [[], ["有效寫法（成功 2 次以上、而且成功多於失敗）"], ["問題類別", "段落", "寫法", "成功", "失敗"]]
    for c, d in sorted(exp_stats().items()):
        for (k, x), (a, b) in sorted(d.items(), key=lambda t: (-t[1][0], t[1][1])):
            if a >= 2 and a > b:
                stat.append([c, k, cut(x), a, b])
    seg_rows = [["鏡次", "版本", "解析度", "審片結果", "開始（秒）", "結束（秒）", "說明", "影片檔"]]
    for sid, rr in st.items():
        for v in reversed(rr.get("versions", [])):
            for g in v.get("usable_segments") or (v.get("review") or {}).get("usable_segments") or []:
                seg_rows.append([sid, v.get("ver", ""), v.get("res", ""),
                                 {"pass": "通過", "redo": "打回"}.get((v.get("review") or {}).get("verdict"), ""),
                                 g.get("start", ""), g.get("end", ""), cut(g.get("note", "")), v.get("file", "")])
    vals = [("提示詞效果", rows), ("統計", stat), ("可用片段", seg_rows), ("limit對照", limit_ab_rows()), ("可加強", improve_rows(st))]
    if new_calib:
        vals.append(("審片校正", [["編號", "鏡次", "版本", "解析度", "影片檔", "審片截圖", "Codex 判斷", "Codex 理由",
                                  "你的判斷（可用／不可用）", "你的理由"]] + _calib_rows(st)))
    for t, v in vals:
        if t != "審片校正":
            ss.values().clear(spreadsheetId=EFFECT_SHEET_ID, range=f"'{t}'").execute()
        ss.values().update(spreadsheetId=EFFECT_SHEET_ID, range=f"'{t}'!A1", valueInputOption="RAW", body={"values": v}).execute()
    if new_calib:
        ss.batchUpdate(spreadsheetId=EFFECT_SHEET_ID, body={"requests": [{"setDataValidation": {
            "range": {"sheetId": have["審片校正"], "startRowIndex": 1, "endRowIndex": CALIB_N + 1, "startColumnIndex": 8, "endColumnIndex": 9},
            "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": "可用"}, {"userEnteredValue": "不可用"}]},
                     "showCustomUi": True}}}]}).execute()
    print(f"已更新雲端「提示詞效果紀錄」：{len(rows) - 1} 筆修改" + ("，並建立審片校正清單" if new_calib else ""))


def write_effect_sheet_safe(st=None):
    try:
        write_effect_sheet(st)
    except Exception as e:
        print(f"（更新「提示詞效果紀錄」試算表失敗：{str(e)[:150]}）")


ISSUE_REPEAT = 3                   # 同一鏡最近 6 個版本裡，同一類問題出現幾次以上就提醒


def recurring_issues(st=None, show=True):
    """讀生成紀錄，找出「同一類問題一再出現」的鏡次，列給你看，也存成 審片\\重複問題.txt"""
    st = st if st is not None else load_state()
    refs = ref_problem_list(st, show)
    per_shot = {}
    for sid, r in st.items():
        if r.get("status") == "定稿":
            continue
        vs = [v for v in r.get("versions", []) if (v.get("review") or {}).get("verdict") == "redo"][-6:]
        hits = {}
        for v in vs:
            txt = " ".join((v.get("review") or {}).get("reasons", []))
            for name, pat, _ in ISSUE_CATS:
                if re.search(pat, txt):
                    hits[name] = hits.get(name, 0) + 1
        rep = {k: n for k, n in hits.items() if n >= ISSUE_REPEAT}
        if rep:
            per_shot[sid] = (rep, len(vs), (vs[-1].get("review") or {}).get("reasons", []))
    if not per_shot:
        return []
    lines = ["⚠ 重複出現的問題（同一鏡最近幾個沒過的版本裡，同一類問題出現 %d 次以上）：" % ISSUE_REPEAT]
    cats = {}
    for sid, (rep, n, last) in per_shot.items():
        lines.append(f"  {sid}：" + "、".join(f"{k} {c}/{n} 次" for k, c in rep.items()))
        for k in rep:
            cats.setdefault(k, []).append(sid)
    lines.append("  建議：")
    for name, _, tip in ISSUE_CATS:
        if name in cats:
            lines.append(f"   ・{name}（{'、'.join(cats[name])}）：{tip}")
    lines.append("  這些問題一直改 prompt 通常沒用，建議先處理素材或分鏡，再用功能表 5 重做。")
    try:
        (PROJECT / REVIEW_FOLDER / "重複問題.txt").write_text(time.strftime("%Y-%m-%d %H:%M\n") + "\n".join(lines), encoding="utf-8")
    except Exception:
        pass
    if show:
        print("\n" + "\n".join(lines))
    return lines


def menu():
    if len(list_projects()) > 1:
        choose_project()
    try:
        recurring_issues()
    except Exception as e:
        print(f"（讀重複問題失敗：{str(e)[:100]}）")
    while True:
        print("\n========== H3 分鏡批次生成 功能表 ==========")
        print(f"專案：{PROJECT}")
        for k, label, _, _ in MENU:
            print(f"  {k:>2}. {label}")
        choice = input("請輸入編號：").strip()
        item = next((m for m in MENU if m[0] == choice), None)
        if not item:
            print("沒有這個選項")
            continue
        _, label, action, need = item
        if action == "quit":
            return
        if action == "switch":
            choose_project()
            try:
                recurring_issues()
            except Exception:
                pass
            continue
        if action == "exp":
            cmd_exp_report()
            write_effect_sheet_safe()
            continue
        if action == "issues":
            if not recurring_issues():
                print("目前沒有重複出現的問題。")
            continue
        if action == "multi_all":
            items = [(n, d) for n, d, _ in list_projects() if d is not None and Path(d).is_dir()]
            for i, (n, _) in enumerate(items, 1):
                print(f"  {i:>2}. {n}")
            raw = input("要跑哪些專案？照想跑的順序輸入編號，用空白隔開（例如 2 1）：").replace("，", " ").replace(",", " ").split()
            names = [items[int(x) - 1][0] for x in raw if x.isdigit() and 1 <= int(x) <= len(items)]
            try:
                cmd_multi_all(names)
            except KeyboardInterrupt:
                print("\n已中斷。")
            continue
        targets = []
        if action in ("voice_make", "voice_pick"):
            need_now = voice_needed(read_shots()[1]) if action == "voice_make" else []
            hint = f"（Enter＝{'、'.join(need_now) or '全部'}）" if action == "voice_make" else "（Enter＝全部有候選的角色）"
            targets = input(f"角色名，多個用空白隔開{hint}：").replace("，", " ").split()
        if need:
            raw = input("鏡次（多個用空白隔開，例如 鏡00 鏡02_1）：").strip()
            targets = raw.replace("，", " ").replace(",", " ").split()
            if not targets:
                print("沒有輸入鏡次")
                continue
        FORCE_720.update(on=False, seed_ver="")
        if action == "only":
            if input("要跳過 480P、直接跑 720P 嗎？(y/N)：").strip().lower() == "y":
                sv = input("用哪一版的種子？（例如 v26；Enter＝新種子）：").strip().lower()
                FORCE_720.update(on=True, seed_ver=(sv if sv.startswith("v") else (f"v{sv}" if sv else "")))
        if action == "testgen":
            rs = input("解析度：1＝480P、2＝720P（Enter＝480P）：").strip()
            nn = input("每鏡幾支？（Enter＝1）：").strip()
            TEST_GEN.update(res="720p" if rs == "2" else "480p", n=int(nn) if nn.isdigit() and int(nn) > 0 else 1)
        note = ""
        if action == "review":
            note = input("想讓審片特別檢查的問題（直接 Enter＝一般重審）：").strip()
        if action in ("reject", "redo"):
            note = input("你看到的問題（直接 Enter＝不寫）：").strip()
            REJECT_FIX["on"] = bool(note) and input("要依這個問題讓 AI 先改 prompt 嗎？(y/N)：").strip().lower() == "y"
        if CLOUD_SYNC and action not in ("status", "approve"):
            try:
                cloud_sync_all()
            except Exception as e:
                print(f"⚠ 雲端同步失敗，改用本機分鏡表：{e}")
        sb, shots = read_shots()
        print(f"分鏡表：{sb.name}（{len(shots)} 鏡）")
        try:
            run(action, targets, load_state(), shots, note=note)
        except KeyboardInterrupt:
            print("\n已中斷這個動作。")


def web_run(cfg):
    """網頁功能表用：照功能表的流程執行一個動作，原本要用鍵盤回答的選項由 cfg 帶進來"""
    if cfg.get("project"):
        set_project(Path(PROJECTS_ROOT) / cfg["project"])
    action = cfg.get("action", "")
    targets = [str(x) for x in (cfg.get("targets") or [])]
    label = next((m[1] for m in MENU if m[2] == action), action)
    print(f"專案：{PROJECT}\n執行：{label}" + (f"　鏡次：{' '.join(targets)}" if targets else ""), flush=True)
    if action == "exp":
        cmd_exp_report()
        write_effect_sheet_safe()
        return
    if action == "issues":
        if not recurring_issues():
            print("目前沒有重複出現的問題。")
        return
    if action == "multi_all":
        print("順序：" + " → ".join(targets), flush=True)
        cmd_multi_all(targets)
        return
    FORCE_720.update(on=bool(cfg.get("force720")), seed_ver=str(cfg.get("seed_ver") or ""))
    if action == "testgen":
        n = cfg.get("test_n") or 1
        TEST_GEN.update(res="720p" if str(cfg.get("test_res")) == "720p" else "480p", n=max(1, int(n)))
    if CLOUD_SYNC and action not in ("status", "approve"):
        try:
            cloud_sync_all()
        except Exception as e:
            print(f"⚠ 雲端同步失敗，改用本機分鏡表：{e}")
    sb, shots = read_shots()
    print(f"分鏡表：{sb.name}（{len(shots)} 鏡）", flush=True)
    REJECT_FIX["on"] = bool(cfg.get("fix_first"))
    run(action, targets, load_state(), shots, note=str(cfg.get("note") or ""))


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--web":
        import base64
        try:
            web_run(json.loads(base64.b64decode(sys.argv[2]).decode("utf-8")))
        except KeyboardInterrupt:
            print("\n已中斷這個動作。")
        sys.stdout.flush()
        os._exit(0)
    if len(sys.argv) == 1:
        try:
            menu()
        except KeyboardInterrupt:
            pass
        # 選 0 離開：直接結束，不讓背景瀏覽器（Playwright）收尾時印出警告
        sys.stdout.flush()
        os._exit(0)
    ap = argparse.ArgumentParser(description="H3 分鏡批次生成影片（不加參數執行會出現功能表）")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", nargs="*", default=None)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--redo", nargs="*", default=None)
    ap.add_argument("--approve", nargs="*", default=None)
    ap.add_argument("--review", nargs="*", default=None)
    ap.add_argument("--fix", nargs="*", default=None)
    ap.add_argument("--adopt", nargs="*", default=None)
    ap.add_argument("--no-review", action="store_true")
    ap.add_argument("--project", default=None, help="專案資料夾名稱或完整路徑")
    a = ap.parse_args()
    if a.project:
        pp = Path(a.project)
        set_project(pp if pp.is_absolute() else Path(PROJECTS_ROOT) / a.project)

    if CLOUD_SYNC and not (a.status or a.approve is not None):
        try:
            cloud_sync_all()
        except Exception as e:
            print(f"⚠ 雲端同步失敗，改用本機分鏡表：{e}")
    sb, shots = read_shots()
    print(f"分鏡表：{sb.name}（{len(shots)} 鏡）")
    st = load_state()
    for action, val in (("check", a.check), ("status", a.status), ("approve", a.approve), ("fix", a.fix),
                        ("adopt", a.adopt), ("review", a.review), ("redo", a.redo),
                        ("dry", a.dry_run), ("only", a.only), ("all", a.all)):
        if val is True or (val is not None and val is not False):
            targets = val if isinstance(val, list) else []
            if action == "dry" and not targets:
                targets = []
            run(action, targets, st, shots, no_review=a.no_review)
            return
    ap.print_help()


if __name__ == "__main__":
    main()
