"""短劇後製模組：成片／FCPXML 掃描、補配音（Qwen3-TTS）、去貓叫／底噪、AI 配樂（ACE-Step）與混音／CapCut 對位輸出"""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import quoteattr

import h3_batch as h

POST_WHISPER_SCRIPT = r"""
import sys, json, wave
import numpy as np
from faster_whisper import WhisperModel
wav, model, hint = sys.argv[1], sys.argv[2], sys.argv[3] or None
with wave.open(wav, "rb") as w:
    pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
m = WhisperModel(model, device="cpu", compute_type="int8")
segs, _ = m.transcribe(pcm, language="zh", initial_prompt=hint, vad_filter=True)
items = [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()} for s in segs]
print(json.dumps({"segments": items, "text": "".join(x["text"] for x in items)}, ensure_ascii=False))
"""

# 自動貓叫偵測（PANNs 聲音事件模型）：用 ComfyUI 內建的 python 跑（那邊有 torch）
# 第一次用要先裝套件：<ComfyUI_windows_portable>\python_embeded\python.exe -m pip install --no-deps panns-inference torchlibrosa
# 模型檔（約 300MB）第一次執行時自動下載到 使用者資料夾\panns_data\
CAT_DETECT = True
CAT_THRESHOLD = 0.15            # 每 0.5 秒窗格的貓叫機率超過這個值就列出
CAT_SED_SCRIPT = r"""
import sys, json, wave, urllib.request
from pathlib import Path
import numpy as np
import importlib.util                                   # 先確認套件有裝，沒裝就馬上結束（不要先下載 300MB 模型）
if not importlib.util.find_spec("panns_inference") or not importlib.util.find_spec("torchlibrosa"):
    print("No module named 'panns_inference'", file=sys.stderr)
    sys.exit(3)
wav = sys.argv[1]
d = Path.home() / "panns_data"
d.mkdir(exist_ok=True)
csv = d / "class_labels_indices.csv"
ck = d / "Cnn14_DecisionLevelMax_mAP=0.385.pth"
def get(url, dst):
    tmp = dst.with_name(dst.name + ".download")
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(dst)
if not csv.exists():
    get("http://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv", csv)
if not ck.exists() or ck.stat().st_size < 3e8:
    print("下載 PANNs 模型（約 300MB，只有第一次）…", file=sys.stderr, flush=True)
    get("https://zenodo.org/record/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth?download=1", ck)
from panns_inference import SoundEventDetection, labels
with wave.open(wav, "rb") as w:
    pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
sed = SoundEventDetection(checkpoint_path=str(ck), device="cpu")
fw = sed.inference(pcm[None, :])[0]                     # (幀數, 527)，每秒 100 幀
idx = [i for i, n in enumerate(labels) if n in ("Cat", "Meow", "Purr", "Hiss", "Caterwaul")]
p = fw[:, idx].max(axis=1)
thr = float(sys.argv[2])
segs = []
for k in range(0, len(p), 50):                          # 每 0.5 秒一格
    v = float(p[k:k + 50].max())
    if v >= thr:
        a, b = k / 100, min(len(p), k + 50) / 100
        if segs and a <= segs[-1]["end"] + 0.01:
            segs[-1]["end"] = b
            segs[-1]["prob"] = max(segs[-1]["prob"], round(v, 2))
        else:
            segs.append({"start": a, "end": b, "prob": round(v, 2)})
print(json.dumps(segs))
"""


def detect_cat_sounds(video_path, out_dir):
    """回傳 (貓叫區段 list, 說明文字)；套件沒裝或失敗時 list 是 None"""
    if not CAT_DETECT:
        return None, ""
    py = Path(h.COMFY).parent / "python_embeded" / "python.exe"
    if not py.exists():
        return None, f"（找不到 ComfyUI 的 python：{py}，略過貓叫偵測）"
    ff = h.find_ffmpeg()
    wav32 = Path(out_dir) / "_tmp_cat32k.wav"
    try:
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "32000", str(wav32)], check=True)
        r = subprocess.run([str(py), "-c", CAT_SED_SCRIPT, str(wav32), str(CAT_THRESHOLD)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=1800,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8", KMP_DUPLICATE_LIB_OK="TRUE"))
        out = (r.stdout or "").strip().splitlines()
        if r.returncode != 0 or not out:
            err = (r.stderr or "")[-300:]
            if "No module named 'panns_inference'" in err or "torchlibrosa" in err:
                return None, f"（貓叫偵測未安裝：請執行 \"{py}\" -m pip install --no-deps panns-inference torchlibrosa）"
            return None, f"（貓叫偵測失敗：{err}）"
        return json.loads(out[-1]), ""
    except Exception as e:
        return None, f"（貓叫偵測失敗：{str(e)[:200]}）"
    finally:
        try:
            wav32.unlink()
        except Exception:
            pass


ACE_CHECKPOINT = "ace_step_v1_3.5b.safetensors"

POST_ANALYSIS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "dubbing", "bgm"],
    "properties": {
        "summary": {"type": "string"},
        "dubbing": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "start", "end", "shot_id", "kind", "character", "original_text", "new_text", "voice_fx", "reason", "enabled"],
                "properties": {
                    "id": {"type": "string"},
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "shot_id": {"type": "string"},
                    "kind": {"type": "string", "enum": ["dub", "os", "clean_cat", "mute_roomtone"]},
                    "voice_fx": {"type": "string", "enum": ["clean", "inner", "door", "phone"]},
                    "character": {"type": "string"},
                    "original_text": {"type": "string"},
                    "new_text": {"type": "string"},
                    "reason": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
            },
        },
        "bgm": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "start", "end", "mood", "tags_en", "reason", "enabled"],
                "properties": {
                    "id": {"type": "string"},
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "mood": {"type": "string"},
                    "tags_en": {"type": "string"},
                    "reason": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
            },
        },
    },
}

POST_CHAT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["reply", "dubbing", "bgm"],
    "properties": {
        "reply": {"type": "string"},
        "dubbing": POST_ANALYSIS_SCHEMA["properties"]["dubbing"],
        "bgm": POST_ANALYSIS_SCHEMA["properties"]["bgm"],
    },
}


def proj_root(project):
    return Path(h.PROJECTS_ROOT) / project


def post_dir(project):
    d = proj_root(project) / "後製"
    (d / "配音").mkdir(parents=True, exist_ok=True)
    (d / "配樂").mkdir(parents=True, exist_ok=True)
    return d


def bgm_lib_dir():
    d = Path(h.PROJECTS_ROOT) / "_配樂收藏庫"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_bgm_library():
    p = bgm_lib_dir() / "library.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def save_to_bgm_library(project, item):
    src = Path(item.get("output_file") or "")
    if not src.exists():
        raise RuntimeError("請先生成這段配樂，再收藏進配樂庫")
    lib_dir = bgm_lib_dir()
    lib = list_bgm_library()
    fid = f"fav_{int(time.time())}"
    dst = lib_dir / f"{fid}_{_safe_name(item.get('mood') or 'BGM')}{src.suffix}"
    shutil.copy2(src, dst)
    entry = {
        "id": fid,
        "name": f"{project}｜{item.get('mood') or '配樂'}",
        "mood": item.get("mood") or "",
        "tags_en": item.get("tags_en") or "",
        "seed": item.get("seed"),
        "file": str(dst),
        "from_project": project,
        "saved_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    lib.insert(0, entry)
    (lib_dir / "library.json").write_text(json.dumps(lib, ensure_ascii=False, indent=2), encoding="utf-8")
    return lib


def plan_file(project):
    return post_dir(project) / "post_plan.json"


def load_plan(project):
    p = plan_file(project)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return None


def save_plan(project, plan):
    p = plan_file(project)
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return plan


def find_voice_refs(project):
    """掃描專案內可用的 角色名_人聲.wav"""
    root = proj_root(project)
    found = {}
    for sub in (root, root / "人聲", root / "人物設定", root / "角色設定"):
        if not sub.is_dir():
            continue
        for f in sorted(sub.glob("*_人聲.*")):
            if f.suffix.lower() in (".wav", ".flac", ".mp3", ".m4a"):
                name = re.sub(r"_人聲$", "", f.stem)
                found.setdefault(name, str(f))
    return found


def sfx_lib_dir():
    d = Path(h.SFX_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def dub_lib_dir(project):
    d = post_dir(project) / "配音庫"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bgm_file_lib_dir(project):
    d = post_dir(project) / "配樂庫"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _list_audio_library(main_dir, main_label, project_sub="", project="", skip_prefixes=()):
    """共用掃描音檔庫 helper：回傳共用庫與專案資料夾內的音檔清單"""
    exts = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}
    dirs = [(main_dir, main_label)]
    if project and project_sub:
        dirs.append((post_dir(project) / project_sub, "本專案"))
    out = []
    seen = set()
    for folder, src_label in dirs:
        if not folder.exists():
            continue
        for f in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not f.is_file() or f.suffix.lower() not in exts:
                continue
            if skip_prefixes and any(f.name.startswith(px) for px in skip_prefixes):
                continue
            rp = str(f.resolve())
            if rp in seen:
                continue
            seen.add(rp)
            out.append({"name": f.stem, "filename": f.name, "path": str(f), "source": src_label})
    return out


def list_sfx_library(project=""):
    """列出共用音效庫與專案「後製/音效」內已存的音效檔"""
    return _list_audio_library(sfx_lib_dir(), "音效庫", "音效", project)


def list_dub_library(project=""):
    """列出專案「後製/配音庫」與「後製/配音」內已存的配音檔"""
    if not project:
        return []
    return _list_audio_library(dub_lib_dir(project), "已存配音", "配音", project, skip_prefixes=("_raw_", "_trim_", "真實環境音底噪"))


def list_bgm_file_library(project=""):
    """列出專案「後製/配樂庫」與「後製/配樂」內已存的配樂檔"""
    if not project:
        return []
    return _list_audio_library(bgm_file_lib_dir(project), "已存配樂", "配樂", project)


def list_sources(project):
    """列出專案後製資料夾的成片 mp4、CapCut fcpxml、已生成成品與可用人聲"""
    d = post_dir(project)
    root = proj_root(project)
    videos = []
    mixed_outputs = []
    for f in sorted(d.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if f.is_file() and f.suffix.lower() in (".mp4", ".mov", ".mkv"):
            item = {"name": f.name, "path": str(f), "size_mb": round(f.stat().st_size / 1048576, 1)}
            if "_後製混音" in f.stem:
                mixed_outputs.append(item)
            else:
                videos.append(item)
    fcpxmls = []
    exp = root / h.EXPORT_FOLDER
    for folder in (d, exp):
        if not folder.exists():
            continue
        for f in sorted(folder.rglob("*.fcpxml"), key=lambda x: x.stat().st_mtime, reverse=True):
            fcpxmls.append({"name": f.name, "path": str(f), "rel": str(f.relative_to(root))})
    return {
        "videos": videos,
        "mixed_outputs": mixed_outputs,
        "fcpxmls": fcpxmls,
        "voices": find_voice_refs(project),
        "bgm_lib": list_bgm_library(),
        "sfx_lib": list_sfx_library(project),
        "dub_lib": list_dub_library(project),
        "bgm_file_lib": list_bgm_file_library(project),
        "plan": load_plan(project),
    }


def _parse_fcpxml_clips(fcpxml_path):
    """解析 fcpxml 內每支影片在時間軸上的起訖秒數"""
    if not fcpxml_path or not Path(fcpxml_path).exists():
        return []
    def parse_time(s):
        if not s:
            return 0.0
        s = s.strip().rstrip("s")
        if "/" in s:
            a, b = s.split("/", 1)
            return float(a) / float(b)
        return float(s)
    try:
        tree = ET.parse(str(fcpxml_path))
        root = tree.getroot()
        clips = []
        for ac in root.findall(".//spine/asset-clip"):
            off = parse_time(ac.get("offset"))
            dur = parse_time(ac.get("duration"))
            clips.append({
                "name": ac.get("name", ""),
                "start": round(off, 2),
                "end": round(off + dur, 2),
                "duration": round(dur, 2),
            })
        return clips
    except Exception:
        return []


def _make_post_sheet(ff, video_path, total_dur, out_jpg):
    """把整支成片濃縮成 1 張 6x4 縮圖總表（約 24 格），讓 AI 看懂全片畫面又不爆檔"""
    step = max(2.0, total_dur / 24.0)
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(video_path),
         "-vf", f"fps=1/{step:.3f},scale=320:-1,tile=6x4", "-frames:v", "1", "-q:v", "4", str(out_jpg)],
        check=False,
    )
    return out_jpg if out_jpg.exists() else None


def _audio_activity_summary(wav_path):
    """用 Python 計算每秒音量（dBFS），找出明顯有聲音的秒數區間給 AI 輔助判斷"""
    import math
    import struct
    import wave
    try:
        with wave.open(str(wav_path), "rb") as w:
            sr = w.getframerate()
            n = w.getnframes()
            raw = w.readframes(n)
        samples = struct.unpack(f"<{len(raw)//2}h", raw)
        loud_secs = []
        for sec in range(0, len(samples) // sr):
            chunk = samples[sec * sr:(sec + 1) * sr]
            if not chunk:
                continue
            rms = math.sqrt(sum(x * x for x in chunk) / len(chunk)) / 32768.0
            db = 20 * math.log10(rms) if rms > 1e-6 else -90.0
            if db > -42.0:
                loud_secs.append(f"{sec}-{sec+1}s({db:.0f}dB)")
        return ", ".join(loud_secs[:100])
    except Exception:
        return ""


def _extract_real_roomtone(ff, wav_path, total_dur, whisper_json, out_wav):
    """從成片裡自動找出沒有人講話、音量最平穩安靜的 2~3 秒，抽成真實環境音底噪素材"""
    import math
    import struct
    import wave
    try:
        segs = json.loads(whisper_json).get("segments", []) if whisper_json.startswith("{") else []
    except Exception:
        segs = []
    try:
        with wave.open(str(wav_path), "rb") as w:
            sr = w.getframerate()
            raw = w.readframes(w.getnframes())
        samples = struct.unpack(f"<{len(raw)//2}h", raw)
        best_sec, best_db = None, 0.0
        for sec in range(0, max(0, int(total_dur) - 2)):
            if any(not (s["end"] <= sec or s["start"] >= sec + 2.0) for s in segs):
                continue
            chunk = samples[sec * sr:(sec + 2) * sr]
            if not chunk:
                continue
            rms = math.sqrt(sum(x * x for x in chunk) / len(chunk)) / 32768.0
            db = 20 * math.log10(rms) if rms > 1e-6 else -90.0
            if -62.0 <= db <= -38.0 and (best_sec is None or db < best_db):
                best_sec, best_db = sec, db
        if best_sec is not None:
            subprocess.run(
                [ff, "-y", "-loglevel", "error", "-ss", f"{best_sec}", "-t", "2.0", "-i", str(wav_path),
                 "-af", "afade=t=in:st=0:d=0.05,afade=t=out:st=1.95:d=0.05",
                 "-ac", "2", "-ar", "48000", str(out_wav)],
                check=True,
            )
            return str(out_wav)
    except Exception:
        pass
    return ""


def _extract_audio_16k(video_path, out_wav):
    ff = h.find_ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", str(out_wav)],
        check=True,
    )
    return out_wav


def analyze_post(project, video_path, fcpxml_path=None):
    """讀入成片 mp4（及可選 fcpxml），用 ffmpeg + Whisper + 縮圖總表 + agy 分析聲音問題與配樂分段"""
    h.set_project(proj_root(project))
    vp = Path(video_path)
    if not vp.exists():
        raise RuntimeError(f"找不到成片檔案：{vp}")
    ff = h.find_ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    info = h._ff_info(ff, vp)
    total_dur = round(float(info.get("dur") or 0), 2)
    if total_dur <= 0:
        raise RuntimeError("無法讀取成片長度")

    d = post_dir(project)
    tmp_wav = d / "_tmp_analyze.wav"
    whisper_txt = ""
    loud_txt = ""
    if info.get("audio"):
        _extract_audio_16k(vp, tmp_wav)
        loud_txt = _audio_activity_summary(tmp_wav)
        env = dict(os.environ, KMP_DUPLICATE_LIB_OK="TRUE", PYTHONIOENCODING="utf-8")
        try:
            wr = subprocess.run(
                [sys.executable, "-c", POST_WHISPER_SCRIPT, str(tmp_wav), getattr(h, "WHISPER_MODEL", "medium"), ""],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=900,
            )
            wout = (wr.stdout or "").strip().splitlines()
            whisper_txt = wout[-1] if wr.returncode == 0 and wout else f"(Whisper 未辨識：{wr.stderr[-200:]})"
            _extract_real_roomtone(ff, tmp_wav, total_dur, whisper_txt, d / "配音" / "真實環境音底噪.wav")
        except Exception as e:
            whisper_txt = f"(Whisper 執行失敗：{e})"
    else:
        whisper_txt = "(成片沒有音軌)"

    sheet_jpg = _make_post_sheet(ff, vp, total_dur, d / "_analyze_sheet.jpg")
    cat_segs, cat_note = detect_cat_sounds(vp, d) if info.get("audio") else (None, "")
    if cat_note:
        print(cat_note, flush=True)
    cat_txt = ", ".join(f"{x['start']:g}-{x['end']:g}s(機率{x['prob']:.2f})" for x in cat_segs) if cat_segs else ("（沒有偵測到貓叫）" if cat_segs == [] else "")
    clips = _parse_fcpxml_clips(fcpxml_path) if fcpxml_path else []
    sb_lines = []
    try:
        _, shots = h.read_shots()
        for s in shots:
            if s.get("hidden"):
                continue
            dlg = (s.get("dialogue") or "").strip()
            act = (s.get("action") or "").strip()
            osr = (s.get("os_raw") or "").strip().replace("\n", "／")
            sb_lines.append(f"- {s['id']}（{s.get('seconds', '')}s）劇情：{act}｜台詞：{dlg or '無'}" + (f"｜旁白／OS：{osr}" if osr else ""))
    except Exception:
        pass

    voices = list(find_voice_refs(project).keys())
    clean_notes = []                                   # 審片判通過、但標了「需後製清音」的鏡次（秒數是那支定稿影片裡的時間）
    try:
        for sid, r in (h.load_state() or {}).items():
            v = next((x for x in r.get("versions", []) if x.get("ver") == r.get("approved")), None)
            if r.get("status") == "定稿" and v:
                for m in re.findall(r"需後製清音[：:]\s*([^，。\"\n]+)", json.dumps(v.get("review") or {}, ensure_ascii=False)):
                    clean_notes.append(f"{sid}（定稿影片內）{m}")
    except Exception:
        pass
    prompt = (
        f"你是專業的短劇後製聲音與配樂總監。請檢視成片 {vp.name}（總長 {total_dur} 秒）的縮圖總表"
        + (f"（{sheet_jpg.name}）" if sheet_jpg else "")
        + "並結合以下時間軸與音訊偵測資料，產出「補配音／旁白 OS／去貓叫清理清單」與「AI 純配樂分段規劃」：\n\n"
        f"【專案可用角色人聲參考】\n{', '.join(voices) if voices else '（目前尚無角色_人聲.wav）'}\n\n"
        f"【Whisper 語音辨識時間軸】\n{whisper_txt[:6000]}\n\n"
        + (f"【明顯音量區間（若不在 Whisper 語音內，高機率是貓叫或雜音）】\n{loud_txt}\n\n" if loud_txt else "")
        + (f"【自動貓叫偵測（PANNs 聲音模型，每 0.5 秒判斷一次）】\n{cat_txt}\n\n" if cat_txt else "")
        + (f"【審片標記需要後製清音的段落（秒數是各鏡定稿影片內的時間，請對照 FCPXML 換算到成片時間，列成 kind=mute_roomtone，enabled 設為 true）】\n" + "\n".join(clean_notes) + "\n\n" if clean_notes else "")
        + (f"【FCPXML 時間軸各鏡位置】\n{json.dumps(clips, ensure_ascii=False)}\n\n" if clips else "")
        + (f"【分鏡表台詞與劇情參考】\n" + "\n".join(sb_lines[:50]) + "\n\n" if sb_lines else "")
        + "【分析規則】\n"
        "1. dubbing（列出可能需要處理的區段，時間範圍必須落在 0 ～ 總長秒數內）：\n"
        "   - 重要：Whisper 只會辨識說話文字，不會辨識笑聲、嘆氣、驚呼、麻將牌碰撞聲、開門聲或正常動作音效！若該鏡分鏡表劇情包含笑聲（如憋笑、大笑）、情緒反應或正常動作音效，絕對不可標為雜音靜音。\n"
        "   - 貓叫：貓角色的叫聲，除非分鏡表的台詞或劇情明確寫了要貓叫，否則一律視為不該出現，要標 kind=clean_cat（就算貓在畫面裡也一樣，貓入鏡不代表要有叫聲）。【自動貓叫偵測】列出的區段要逐一判斷，機率高的優先；區段跟 Whisper 台詞重疊時不要標 clean_cat（會把台詞一起切掉），改在 reason 說明「貓叫與台詞重疊，建議補配音」並標成 kind=dub、character 填說話者、new_text 填那句台詞、enabled 設為 false。\n"
        "   - 僅在確定為不該出現的突發貓叫／明顯雜音時才標 kind=clean_cat（或 mute_roomtone），且起訖時間必須與前後 Whisper 台詞保留至少 0.5 秒緩衝以免切到尾音；clean_cat 預設 enabled 設為 false（讓使用者確認後再勾選）。\n"
        "   - 唸錯字、漏字、破音、對嘴錯位、或 Whisper 辨識與分鏡表台詞明顯不符建議重配：kind 填 dub，character 填說話角色名，original_text 填原聽到的字，new_text 填正確台詞，enabled 設為 true。\n"
        "   - 旁白／OS：分鏡表「旁白／OS」欄的每一句（內心話、畫外音、門外的人、旁白）原片都沒有聲音，全部要列成 kind=os，character 填說話者，original_text 填分鏡表原句，new_text 先填同一句，enabled 設為 true。\n"
        "     · 成片是剪過的，比分鏡短，不要照分鏡表的秒數放。請看縮圖總表、FCPXML 各鏡位置與 Whisper 台詞，替每句 OS 找最合適的位置：要落在說話者入鏡或相關畫面附近，可以跨鏡、可以從前一顆特寫鏡頭就先開始帶進下一鏡，但不能蓋到畫面裡的人開口說的台詞（Whisper 時段前後各留 0.3 秒）。\n"
        "     · 依每秒約 4 個字（標點也算）估算唸完要幾秒；找不到放得下的位置時，new_text 改寫成較短但意思不變的版本，reason 寫清楚原本要幾秒、可用幾秒、怎麼縮的，讓使用者決定。\n"
        "     · voice_fx：內心話填 inner，門外／遠處的人填 door，手機／電話／廣播填 phone，旁白填 clean；其他種類（dub、clean_cat、mute_roomtone）一律填 clean。\n"
        "2. bgm（規劃整部片的純音樂配樂段落，總長不超過成片長度）：\n"
        "   - 短劇配樂要「極簡、留白、不搶戲」：預設使用少數樂器（如單鋼琴、輕撥弦 pizzicato、柔和暖底墊 soft warm pad），避免熱鬧大編制與密集鼓點（加註 no drums, minimal, sparse, gentle underscore）。\n"
        "   - 依劇情節奏決定何時進音樂、何時留白（例如關鍵對白或安靜反轉前可留白 2~5 秒不放音樂）。\n"
        "   - 每段 15~120 秒（ACE-Step 最長 240 秒），tags_en 用逗號分隔的英文音樂風格標籤（曲風、樂器、情緒、BPM），絕對不要包含 singing/vocals。\n"
        "   - 全部輸出繁體中文（tags_en 除外）。\n"
    )
    res, err = h.run_agy("post_analyze", prompt, POST_ANALYSIS_SCHEMA, must_read=[sheet_jpg] if sheet_jpg else None)
    if not res:
        raise RuntimeError(f"AI 成片分析失敗：{err}")

    plan = {
        "project": project,
        "video_path": str(vp),
        "fcpxml_path": str(fcpxml_path) if fcpxml_path else "",
        "duration": total_dur,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": res.get("summary", ""),
        "dubbing": res.get("dubbing", []),
        "bgm": res.get("bgm", []),
    }
    return save_plan(project, plan)


def chat_post_plan(project, message):
    """在網頁內用文字跟 AI 溝通，微調補配音與配樂時間軸規劃"""
    plan = load_plan(project)
    if not plan:
        raise RuntimeError("尚未建立後製分析規劃，請先執行成片分析")
    h.set_project(proj_root(project))
    voices = list(find_voice_refs(project).keys())
    prompt = (
        f"使用者正在調整短劇「{project}」（總長 {plan.get('duration', 0)} 秒）的後製配音與配樂規劃。\n"
        f"可用角色人聲：{', '.join(voices) if voices else '無'}\n\n"
        f"【目前的規劃 JSON】\n{json.dumps({'dubbing': plan.get('dubbing', []), 'bgm': plan.get('bgm', [])}, ensure_ascii=False, indent=1)}\n\n"
        f"【使用者的修改要求】\n{message}\n\n"
        "請依使用者的要求更新 dubbing 與 bgm 清單（保留原有的 output_file 等已完成欄位若沒被修改；"
        "若某段配樂被改動則重設或更新 tags_en/start/end/mood），並在 reply 用親切簡潔的繁體中文回覆修改重點。"
    )
    res, err = h.run_agy("post_chat", prompt, POST_CHAT_SCHEMA)
    if not res:
        raise RuntimeError(f"AI 調整失敗：{err}")
    old_dub = {x.get("id"): x for x in plan.get("dubbing", [])}
    old_bgm = {x.get("id"): x for x in plan.get("bgm", [])}
    for x in res.get("dubbing", []):
        prev = old_dub.get(x.get("id"))
        if prev and prev.get("output_file") and prev.get("new_text") == x.get("new_text"):
            x["output_file"] = prev["output_file"]
    for x in res.get("bgm", []):
        prev = old_bgm.get(x.get("id"))
        if prev and prev.get("output_file") and prev.get("tags_en") == x.get("tags_en") and prev.get("start") == x.get("start") and prev.get("end") == x.get("end"):
            x["output_file"] = prev["output_file"]
            x["seed"] = prev.get("seed")
    plan["dubbing"] = res["dubbing"]
    plan["bgm"] = res["bgm"]
    plan["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_plan(project, plan)
    return {"reply": res.get("reply", "已依你的要求更新規劃。"), "plan": plan}


def _safe_name(s):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(s or "").strip()).strip("_") or "clip"


OS_FX = {   # 旁白／OS 的聲音效果（ffmpeg 濾鏡）
    "inner": "aecho=0.8:0.5:40|80:0.18|0.09,volume=0.95",                     # 內心話：原聲＋一點空間感
    "clean": "volume=1.0",                                                      # 旁白：乾淨原聲
    "door": "lowpass=f=1800,aecho=0.8:0.6:40:0.3,volume=0.6",                  # 門外、遠處
    "phone": "highpass=f=350,lowpass=f=3400,acompressor=threshold=-20dB:ratio=4,volume=0.85",   # 手機、電話、廣播
}


def generate_dub_item(project, item, front=False):
    """生成單筆補配音（Qwen3-TTS + 空間殘響 + 語速對齊）或乾淨室內底噪"""
    if not front:
        h.set_project(proj_root(project))
    ff = h.find_ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    d = post_dir(project) / "配音"
    start = float(item.get("start") or 0)
    end = float(item.get("end") or 0)
    dur = max(0.3, end - start)
    label = _safe_name(item.get("shot_id") or item.get("id") or f"{start:.1f}s")
    kind = item.get("kind", "dub")
    text = (item.get("new_text") or "").strip()

    if kind in ("clean_cat", "mute_roomtone"):
        out_wav = d / f"{label}_清理音軌_{int(time.time())}.wav"
        real_rt = d / "真實環境音底噪.wav"
        if real_rt.exists():
            subprocess.run(
                [ff, "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(real_rt),
                 "-t", f"{dur:.3f}",
                 "-af", f"afade=t=in:st=0:d=0.05,afade=t=out:st={max(0, dur - 0.05):.3f}:d=0.05",
                 "-ac", "2", "-ar", "48000", str(out_wav)],
                check=True,
            )
        else:
            subprocess.run(
                [ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"anoisesrc=d={dur:.3f}:c=pink:r=48000:a=0.0015",
                 "-af", "lowpass=f=350,afade=t=in:st=0:d=0.05,afade=t=out:st=" + f"{max(0, dur - 0.05):.3f}:d=0.05",
                 "-ac", "2", "-ar", "48000", str(out_wav)],
                check=True,
            )
        return str(out_wav)

    if kind == "sfx":
        sfx_dir = post_dir(project) / "音效"
        sfx_dir.mkdir(parents=True, exist_ok=True)
        shared_sfx_dir = Path(h.SFX_DIR)
        # 若有現成同名音效檔（專案「後製/音效」或共用「音效庫」）就直接裁切套用；否則用 MMAudio 生成
        src_sfx = next(
            (p for p in list(sfx_dir.glob("*")) + (list(shared_sfx_dir.glob("*")) if shared_sfx_dir.exists() else [])
             if p.is_file() and text and text in p.stem),
            None,
        )
        out_wav = d / f"{label}_音效_{int(time.time())}.wav"
        if src_sfx:
            subprocess.run(
                [ff, "-y", "-loglevel", "error", "-i", str(src_sfx), "-t", f"{dur:.3f}",
                 "-af", f"afade=t=in:st=0:d=0.03,afade=t=out:st={max(0, dur - 0.05):.3f}:d=0.05",
                 "-ac", "2", "-ar", "48000", str(out_wav)],
                check=True,
            )
            return str(out_wav)
        if not h.comfy_alive():
            raise RuntimeError("ComfyUI 尚未啟動，無法生成音效")
        try:
            if not h.http("/object_info/MMAudioSampler"):
                raise RuntimeError("ComfyUI 尚未載入 MMAudioSampler 節點，請先重開 ComfyUI")
        except RuntimeError:
            raise
        except Exception:
            pass
        gen_sec = round(max(1.0, min(30.0, dur)), 2)
        raw_tag = (text or "crisp mahjong tile clack sound effect, dry foley").strip()
        if not any(k in raw_tag.lower() for k in ("sound effect", "sfx", "foley", "whoosh")):
            tags = f"{raw_tag}, isolated crisp foley sound effect, close-mic dry audio"
        else:
            tags = f"{raw_tag}, close-mic dry audio"
        prefix = f"PostSFX/{project}_{label}_{int(time.time())}"
        plan = load_plan(project)
        vpath = plan.get("video_path") or ""
        clip_rel = None
        if vpath and Path(vpath).exists():
            in_dir = Path(h.COMFY) / "input" / "PostSFX"
            in_dir.mkdir(parents=True, exist_ok=True)
            clip_name = f"{_safe_name(project)}_{label}_{int(time.time())}.mp4"
            clip_dst = in_dir / clip_name
            subprocess.run(
                [ff, "-y", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", str(vpath),
                 "-t", f"{dur:.3f}", "-an", "-r", "25", "-vf", "scale='min(512,iw)':-2",
                 "-c:v", "libx264", "-preset", "fast", "-crf", "20", str(clip_dst)],
                check=False,
            )
            if clip_dst.exists() and clip_dst.stat().st_size > 0:
                clip_rel = f"PostSFX/{clip_name}"
        wf = {
            "1": {"class_type": "MMAudioModelLoader", "inputs": {
                "mmaudio_model": "mmaudio_large_44k_v2_fp16.safetensors",
                "base_precision": "fp16",
            }},
            "2": {"class_type": "MMAudioFeatureUtilsLoader", "inputs": {
                "vae_model": "mmaudio_vae_44k_fp16.safetensors",
                "synchformer_model": "mmaudio_synchformer_fp16.safetensors",
                "clip_model": "apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors",
                "mode": "44k",
                "precision": "fp16",
            }},
            "4": {"class_type": "MMAudioSampler", "inputs": {
                "mmaudio_model": ["1", 0],
                "feature_utils": ["2", 0],
                "duration": gen_sec,
                "steps": 25,
                "cfg": max(1.0, min(15.0, float(item.get("cfg") or 6.0))),
                "seed": random.randint(1, 2 ** 32 - 1),
                "prompt": tags,
                "negative_prompt": "music, background music, melody, singing, vocals, speech, ambient noise, room tone, background hum, guitar, piano, drums",
                "mask_away_clip": False,
                "force_offload": True,
            }},
            "5": {"class_type": "SaveAudio", "inputs": {"filename_prefix": prefix, "audio": ["4", 0]}},
        }
        if clip_rel:
            wf["3"] = {"class_type": "VHS_LoadVideo", "inputs": {
                "video": clip_rel,
                "force_rate": 25,
                "custom_width": 0,
                "custom_height": 0,
                "frame_load_cap": 0,
                "skip_first_frames": 0,
                "select_every_nth": 1,
            }}
            wf["4"]["inputs"]["images"] = ["3", 0]
        h.run_prompt(wf, front=front)
        folder = Path(h.COMFY) / "output" / "PostSFX"
        hits = sorted(folder.glob(Path(prefix).name + "*"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not hits:
            raise RuntimeError(f"音效生成完成但找不到輸出：{prefix}")
        subprocess.run(
            [ff, "-y", "-loglevel", "error", "-i", str(hits[0]), "-t", f"{dur:.3f}",
             "-af", f"loudnorm=I=-16:TP=-1.5:LRA=11,afade=t=in:st=0:d=0.03,afade=t=out:st={max(0, dur - 0.05):.3f}:d=0.05",
             "-ac", "2", "-ar", "48000", str(out_wav)],
            check=True,
        )
        return str(out_wav)

    char = (item.get("character") or "").strip()
    if not char or not text:
        raise RuntimeError("補配音／OS 需要指定角色名稱與台詞")
    voices = find_voice_refs(project)
    ref_path = voices.get(char)
    if not ref_path:
        raise RuntimeError(f"找不到「{char}_人聲.wav」，請先用網頁「生成人聲參考」或從定稿影片擷取 3~8 秒補齊")

    raw_wav = d / f"_raw_{label}_{int(time.time())}.wav"
    h._tts_clone(char, text, Path(ref_path), raw_wav)

    trimmed_wav = d / f"_trim_{label}_{int(time.time())}.wav"
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(raw_wav),
         "-af", "silenceremove=start_periods=1:start_silence=0.15:start_threshold=-62dB,areverse,silenceremove=start_periods=1:start_silence=0.15:start_threshold=-62dB,areverse,apad=pad_dur=0.10",
         str(trimmed_wav)],
        check=True,
    )
    raw_dur = float(h._ff_info(ff, trimmed_wav).get("dur") or 0) or float(h._ff_info(ff, raw_wav).get("dur") or dur)
    tempo = 1.0
    if raw_dur > dur + 0.08:
        tempo = min(1.35, raw_dur / dur)

    out_wav = d / f"{label}_{_safe_name(char)}_{'OS' if kind == 'os' else '補配音'}_{int(time.time())}.wav"
    af_parts = ["highpass=f=80", "lowpass=f=14000"]
    if tempo > 1.01:
        af_parts.append(f"atempo={tempo:.3f}")
    if kind == "os":
        af_parts.append(OS_FX.get(item.get("voice_fx") or "inner", OS_FX["inner"]))
    else:
        af_parts.append("aecho=0.8:0.88:35|70:0.15|0.08")
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(trimmed_wav),
         "-af", ",".join(af_parts), "-ac", "2", "-ar", "48000", str(out_wav)],
        check=True,
    )
    for p in (raw_wav, trimmed_wav):
        try:
            p.unlink()
        except Exception:
            pass
    return str(out_wav)


def generate_bgm_item(project, item, idx=1, seed=None, front=False):
    """用 ComfyUI ACE-Step v1 3.5B 生成單段純配樂（強制加 [inst] 防人聲）"""
    if not front:
        h.set_project(proj_root(project))
    ff = h.find_ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    if not h.comfy_alive():
        raise RuntimeError("ComfyUI 尚未啟動，請先開啟 ComfyUI")

    start = float(item.get("start") or 0)
    end = float(item.get("end") or 0)
    dur = max(5.0, min(240.0, end - start))
    tags = (item.get("tags_en") or "warm acoustic background music, gentle strings, instrumental").strip()
    mood = _safe_name(item.get("mood") or f"段{idx}")
    use_seed = int(seed) if seed else random.randint(1, 2 ** 48)
    prefix = f"PostBGM/{project}_BGM{idx:02d}_{int(time.time())}"

    wf = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ACE_CHECKPOINT}},
        "2": {"class_type": "ModelSamplingSD3", "inputs": {"shift": 5.0, "model": ["1", 0]}},
        "3": {"class_type": "TextEncodeAceStepAudio", "inputs": {
            "clip": ["1", 1], "tags": tags,
            "lyrics": "[inst]", "lyrics_strength": 0.99}},
        "4": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["3", 0]}},
        "5": {"class_type": "EmptyAceStepLatentAudio", "inputs": {"seconds": round(dur, 1), "batch_size": 1}},
        "6": {"class_type": "KSampler", "inputs": {
            "seed": use_seed, "steps": 45, "cfg": 5.0, "sampler_name": "euler", "scheduler": "simple",
            "denoise": 1.0, "model": ["2", 0], "positive": ["3", 0], "negative": ["4", 0], "latent_image": ["5", 0]}},
        "7": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["6", 0], "vae": ["1", 2]}},
        "8": {"class_type": "SaveAudio", "inputs": {"filename_prefix": prefix, "audio": ["7", 0]}},
    }
    h.run_prompt(wf, front=front)
    folder = Path(h.COMFY) / "output" / "PostBGM"
    hits = sorted(folder.glob(Path(prefix).name + "*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not hits:
        raise RuntimeError(f"ACE-Step 完成但找不到輸出：{prefix}")

    d = post_dir(project) / "配樂"
    out_wav = d / f"BGM_{idx:02d}_{mood}_{int(round(dur))}s.wav"
    fade_out_st = max(0.5, dur - 1.5)
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(hits[0]), "-t", f"{dur:.3f}",
         "-af", f"afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_st:.3f}:d=1.5",
         "-ac", "2", "-ar", "48000", str(out_wav)],
        check=True,
    )
    return str(out_wav), use_seed


def _env_volume_filter(pts, default_pct=100.0):
    """把時間軸結點 [[t, pct], ...] 轉成 ffmpeg 的逐格線性內插 volume 濾鏡"""
    if not pts:
        return f"volume={default_pct / 100.0:.3f}"
    clean = sorted([(float(p[0]), max(0.0, min(2.0, float(p[1]) / 100.0))) for p in pts], key=lambda x: x[0])
    if len(clean) == 1 or all(abs(v - clean[0][1]) < 1e-4 for _, v in clean):
        return f"volume={clean[0][1]:.3f}"
    expr = f"{clean[-1][1]:.4f}"
    for i in range(len(clean) - 2, -1, -1):
        t0, v0 = clean[i]
        t1, v1 = clean[i + 1]
        if abs(t1 - t0) < 1e-4:
            seg = f"{v1:.4f}"
        elif abs(v1 - v0) < 1e-4:
            seg = f"{v0:.4f}"
        else:
            seg = f"({v0:.4f}+({v1 - v0:.4f})*(t-{t0:.3f})/{t1 - t0:.3f})"
        expr = f"if(lt(t,{t1:.3f}),{seg},{expr})"
    return f"volume='{expr}':eval=frame"


OVERLAY_KINDS = ("sfx", "os")     # 直接疊在原聲上、不把原聲那段靜音的種類（音效、旁白／OS）


def export_post(project, plan=None):
    """執行最終混音（原片區段靜音＋補配音＋Auto-Ducking 配樂＋-14 LUFS 防爆音）與產出新版 FCPXML"""
    plan = plan or load_plan(project)
    if not plan:
        raise RuntimeError("找不到後製規劃")
    ff = h.find_ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    vp = Path(plan["video_path"])
    if not vp.exists():
        raise RuntimeError(f"找不到成片：{vp}")

    info = h._ff_info(ff, vp)
    total_dur = float(info.get("dur") or plan.get("duration") or 0)
    all_dub_sfx = (plan.get("dubbing") or []) + (plan.get("sfx") or [])
    dub_items = [x for x in all_dub_sfx if x.get("enabled") and x.get("kind") not in OVERLAY_KINDS and x.get("output_file") and Path(x["output_file"]).exists()]
    sfx_items = [x for x in all_dub_sfx if x.get("enabled") and x.get("kind") in OVERLAY_KINDS and x.get("output_file") and Path(x["output_file"]).exists()]
    bgm_items = [x for x in plan.get("bgm", []) if x.get("enabled") and x.get("output_file") and Path(x["output_file"]).exists()]
    if not dub_items and not sfx_items and not bgm_items:
        raise RuntimeError("請先至少生成一筆已勾選的補配音／清理音軌、音效或配樂")

    d = post_dir(project)
    real_rt = d / "配音" / "真實環境音底噪.wav"
    if not real_rt.exists() and info.get("audio"):
        tmp_rt = d / "_tmp_rt.wav"
        _extract_audio_16k(vp, tmp_rt)
        _extract_real_roomtone(ff, tmp_rt, total_dur, "", real_rt)
        try:
            tmp_rt.unlink()
        except Exception:
            pass

    stamp = time.strftime("%Y%m%d_%H%M")
    out_mp4 = d / f"{project}_後製混音_{stamp}.mp4"
    out_wav = d / f"{project}_後製混音總軌_{stamp}.wav"

    # 1. 原片音軌：把有補配音或去貓叫的區段設為靜音，並套用原聲軌結點音量
    envs = plan.get("envelopes") or {}
    cmd = [ff, "-y", "-loglevel", "error", "-i", str(vp)]
    for x in dub_items:
        cmd += ["-i", x["output_file"]]
    for x in sfx_items:
        cmd += ["-i", x["output_file"]]
    for x in bgm_items:
        cmd += ["-i", x["output_file"]]
    rt_idx = None
    if real_rt.exists():
        rt_idx = 1 + len(dub_items) + len(sfx_items) + len(bgm_items)
        cmd += ["-stream_loop", "-1", "-i", str(real_rt)]

    fc = []
    # 原片基準音軌（只把補配音/去貓叫區段靜音，sfx 音效直接疊加不靜音原聲）
    if info.get("audio"):
        mute_expr = "+".join(f"between(t,{float(x['start']):.3f},{float(x['end']):.3f})" for x in dub_items)
        base_f = "[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        if mute_expr:
            base_f += f",volume=enable='{mute_expr}':volume=0"
        if envs.get("orig"):
            base_f += "," + _env_volume_filter(envs["orig"], 100.0)
        fc.append(base_f + "[orig_a]")
    else:
        fc.append(f"anullsrc=r=48000:cl=stereo:d={total_dur:.3f}[orig_a]")

    # 補配音／清理音軌（套用補聲軌結點音量）＋ 獨立音效軌（套用音效軌結點音量）＋ 全片環境音底床
    vox_labels = ["[orig_a]"]
    idx = 1
    dub_labels = []
    for x in dub_items:
        ms = max(0, int(round(float(x["start"]) * 1000)))
        lbl = f"[dub{idx}]"
        fc.append(f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,adelay={ms}|{ms}{lbl}")
        dub_labels.append(lbl)
        idx += 1
    if dub_labels:
        fc.append(f"{''.join(dub_labels)}amix=inputs={len(dub_labels)}:normalize=0:duration=longest[dub_mix]" if len(dub_labels) > 1 else f"{dub_labels[0]}acopy[dub_mix]")
        fc.append(f"[dub_mix]{_env_volume_filter(envs.get('dub'), 100.0)}[dub_bus]")
        vox_labels.append("[dub_bus]")

    sfx_labels = []
    for x in sfx_items:
        ms = max(0, int(round(float(x["start"]) * 1000)))
        lbl = f"[sfx{idx}]"
        fc.append(f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,adelay={ms}|{ms}{lbl}")
        sfx_labels.append(lbl)
        idx += 1
    if sfx_labels:
        fc.append(f"{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:normalize=0:duration=longest[sfx_mix]" if len(sfx_labels) > 1 else f"{sfx_labels[0]}acopy[sfx_mix]")
        fc.append(f"[sfx_mix]{_env_volume_filter(envs.get('sfx'), 100.0)}[sfx_bus]")
        vox_labels.append("[sfx_bus]")

    if rt_idx is not None:
        fc.append(f"[{rt_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,atrim=0:{total_dur:.3f},volume=0.85[rt_bed]")
        vox_labels.append("[rt_bed]")

    if len(vox_labels) > 1:
        fc.append(f"{''.join(vox_labels)}amix=inputs={len(vox_labels)}:normalize=0:duration=first[vox_raw]")
    else:
        fc.append("[orig_a]acopy[vox_raw]")
    fc.append("[vox_raw]loudnorm=I=-16:TP=-2.0:LRA=11[vox_bus]")

    # 配樂軌合併＋套用配樂軌結點音量＋Auto-Ducking（人聲講話時自動壓低 BGM）
    if bgm_items:
        bgm_labels = []
        for x in bgm_items:
            ms = max(0, int(round(float(x["start"]) * 1000)))
            vol = max(0.0, min(2.0, float(x.get("volume", 50)) / 100.0))
            lbl = f"[bgm{idx}]"
            fc.append(f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume={vol:.2f},adelay={ms}|{ms}{lbl}")
            bgm_labels.append(lbl)
            idx += 1
        if len(bgm_labels) > 1:
            fc.append(f"{''.join(bgm_labels)}amix=inputs={len(bgm_labels)}:normalize=0:duration=longest[bgm_raw]")
        else:
            fc.append(f"{bgm_labels[0]}acopy[bgm_raw]")
        bgm_env = _env_volume_filter(envs.get("bgm"), 100.0) if envs.get("bgm") else "acopy"
        fc.append(f"[bgm_raw]apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f},{bgm_env}[bgm_bus]")
        fc.append("[vox_bus]asplit=2[sc][vox_out]")
        fc.append("[bgm_bus][sc]sidechaincompress=threshold=0.03:ratio=4:attack=20:release=500:makeup=1[bgm_duck]")
        fc.append("[vox_out][bgm_duck]amix=inputs=2:normalize=0:duration=first[pre_master]")
    else:
        fc.append("[vox_bus]acopy[pre_master]")

    fc.append("[pre_master]alimiter=limit=0.95[master]")
    filter_str = ";".join(fc)

    # 先輸出混音總軌 wav，再直接合成混音 mp4
    subprocess.run(cmd + ["-filter_complex", filter_str, "-map", "[master]", "-ac", "2", "-ar", "48000", str(out_wav)], check=True)
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(vp), "-i", str(out_wav),
         "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out_mp4)],
        check=True,
    )

    rt_item = [{"start": 0, "end": total_dur, "output_file": str(real_rt)}] if real_rt.exists() else []
    out_fcpxml = _write_post_fcpxml(project, plan.get("fcpxml_path") or "", dub_items, bgm_items, d / f"{project}_後製對位_{stamp}.fcpxml", rt_item=rt_item, video_path=vp, info=info, sfx_items=sfx_items)

    return {"mp4": str(out_mp4), "wav": str(out_wav), "fcpxml": out_fcpxml}


def export_fcpxml_only(project, plan=None):
    """只產出 CapCut 對位 .fcpxml（不重跑 ffmpeg 混音），即使沒選來源 fcpxml 也能直接從成片建立"""
    plan = plan or load_plan(project)
    if not plan:
        raise RuntimeError("找不到後製規劃")
    ff = h.find_ffmpeg()
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    vp = Path(plan["video_path"])
    if not vp.exists():
        raise RuntimeError(f"找不到成片：{vp}")
    info = h._ff_info(ff, vp)
    total_dur = float(info.get("dur") or plan.get("duration") or 0)
    all_dub_sfx = (plan.get("dubbing") or []) + (plan.get("sfx") or [])
    dub_items = [x for x in all_dub_sfx if x.get("enabled") and x.get("kind") not in OVERLAY_KINDS and x.get("output_file") and Path(x["output_file"]).exists()]
    sfx_items = [x for x in all_dub_sfx if x.get("enabled") and x.get("kind") in OVERLAY_KINDS and x.get("output_file") and Path(x["output_file"]).exists()]
    bgm_items = [x for x in plan.get("bgm", []) if x.get("enabled") and x.get("output_file") and Path(x["output_file"]).exists()]
    d = post_dir(project)
    real_rt = d / "配音" / "真實環境音底噪.wav"
    rt_item = [{"start": 0, "end": total_dur, "output_file": str(real_rt)}] if real_rt.exists() else []
    stamp = time.strftime("%Y%m%d_%H%M")
    out_xml = _write_post_fcpxml(project, plan.get("fcpxml_path") or "", dub_items, bgm_items, d / f"{project}_後製對位_{stamp}.fcpxml", rt_item=rt_item, video_path=vp, info=info, sfx_items=sfx_items)
    return {"fcpxml": out_xml}


def _write_post_fcpxml(project, src_xml, dub_items, bgm_items, dst_xml, rt_item=None, video_path=None, info=None, sfx_items=None):
    """在既有 CapCut FCPXML（或直接從成片建立新時間軸）上加入補配音/音效（lane=1）、配樂（lane=-1）與環境音底床（lane=-2）"""
    if src_xml and Path(src_xml).exists():
        tree = ET.parse(str(src_xml))
        root = tree.getroot()
        res_el = root.find("resources")
        spine = root.find(".//spine")
        if res_el is None or spine is None:
            return ""
    else:
        vp = Path(video_path)
        info = info or {}
        dur = float(info.get("dur") or 0)
        num, den = h._fps_rational(info.get("fps") or 24)
        w, hgt = int(info.get("w") or 1280), int(info.get("h") or 720)
        n_frames = max(1, int(round(dur * num / den)))
        def vt(fr):
            return f"{fr * den}/{num}s" if den != 1 else f"{fr}/{num}s"
        root = ET.Element("fcpxml", {"version": "1.9"})
        res_el = ET.SubElement(root, "resources")
        ET.SubElement(res_el, "format", {"id": "r1", "name": f"FFVideoFormat{hgt}p{num // den}", "frameDuration": f"{den}/{num}s", "width": str(w), "height": str(hgt)})
        aud_attrs = {"hasAudio": "1", "audioSources": "1", "audioChannels": "2", "audioRate": str(info.get("rate") or 48000)} if info.get("audio") else {}
        a2 = ET.SubElement(res_el, "asset", {"id": "r2", "name": vp.stem, "start": "0s", "duration": vt(n_frames), "hasVideo": "1", "format": "r1", **aud_attrs})
        ET.SubElement(a2, "media-rep", {"kind": "original-media", "src": vp.resolve().as_uri()})
        lib = ET.SubElement(root, "library")
        ev = ET.SubElement(lib, "event", {"name": project})
        pr = ET.SubElement(ev, "project", {"name": f"{project}_後製對位"})
        seq = ET.SubElement(pr, "sequence", {"format": "r1", "duration": vt(n_frames), "tcStart": "0s", "tcFormat": "NDF", "audioLayout": "stereo", "audioRate": "48k"})
        spine = ET.SubElement(seq, "spine")
        ET.SubElement(spine, "asset-clip", {"ref": "r2", "offset": "0s", "name": vp.stem, "start": "0s", "duration": vt(n_frames), "format": "r1", "tcFormat": "NDF"})
        tree = ET.ElementTree(root)

    # 找出現有最大 rN 編號
    max_r = 1
    for el in res_el:
        m = re.match(r"r(\d+)", el.get("id", ""))
        if m:
            max_r = max(max_r, int(m.group(1)))

    def parse_t(s):
        s = (s or "0s").strip().rstrip("s")
        if "/" in s:
            a, b = s.split("/", 1)
            return float(a) / float(b)
        return float(s)

    def fmt_t(sec):
        frames = max(1, int(round(float(sec) * 24)))
        return f"{frames}/24s"

    # 將時間範圍有重疊補配音（不含 sfx 疊加音效）的原片音軌靜音（僅對有來源多段 fcpxml 才靜音整段）
    mute_items = [x for x in dub_items if x.get("kind", "dub") != "sfx"]
    if src_xml and Path(src_xml).exists():
        for ac in spine.findall("asset-clip"):
            off = parse_t(ac.get("offset"))
            dur = parse_t(ac.get("duration"))
            if any(not (float(x["end"]) <= off + 0.05 or float(x["start"]) >= off + dur - 0.05) for x in mute_items):
                if ac.find("adjust-volume") is None:
                    adj = ET.SubElement(ac, "adjust-volume")
                    adj.set("amount", "-96dB")

    # 加上補配音（lane=1）、配樂（lane=-1）與全片環境音底床（lane=-2）
    all_tracks = [(x, 1, "補配音") for x in dub_items] + [(x, 2, "旁白OS" if x.get("kind") == "os" else "音效") for x in (sfx_items or [])] + [(x, -1, "配樂") for x in bgm_items] + [(x, -2, "環境音底床") for x in (rt_item or [])]
    for item, lane, prefix in all_tracks:
        p = Path(item["output_file"])
        dur = max(0.3, float(item["end"]) - float(item["start"]))
        max_r += 1
        rid = f"r{max_r}"
        asset = ET.SubElement(res_el, "asset", {
            "id": rid, "name": p.stem, "start": "0s", "duration": fmt_t(dur),
            "hasAudio": "1", "audioSources": "1", "audioChannels": "2", "audioRate": "48000",
        })
        ET.SubElement(asset, "media-rep", {"kind": "original-media", "src": p.resolve().as_uri()})
        clip = ET.SubElement(spine, "asset-clip", {
            "ref": rid, "lane": str(lane), "offset": fmt_t(item["start"]),
            "name": f"{prefix}_{p.stem}", "start": "0s", "duration": fmt_t(dur), "tcFormat": "NDF",
        })
        if lane == -1:
            import math
            vpct = max(0.0, float(item.get("volume", 50)))
            db = -96.0 if vpct <= 0.1 else round(20.0 * math.log10(vpct / 100.0), 1)
            ET.SubElement(clip, "adjust-volume", {"amount": f"{db}dB"})

    tree.write(str(dst_xml), encoding="utf-8", xml_declaration=True)
    return str(dst_xml)
