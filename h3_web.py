# -*- coding: utf-8 -*-
"""H3 網頁功能表：把 h3_batch.py 的功能表做成網頁，電腦與手機都能操作。

啟動：雙擊「h3_web_menu.bat」，或在這個資料夾執行  python h3_web.py
電腦：http://localhost:8765
手機（同一個 Wi-Fi）：開啟啟動時顯示的「手機網址」（含通行碼，第一次開過之後會記住）
只用 Python 內建模組，不用另外安裝套件。
"""
import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import h3_batch as h  # noqa: E402
import postprod  # noqa: E402

PORT = int(os.environ.get("H3_WEB_PORT", "8765"))
COMFY_SETTLE_SEC = 60                 # py 自動開 ComfyUI 後，就緒了再多等幾秒才開始執行
PAGE = HERE / "h3_web" / "index.html"
TOKEN_FILE = HERE / "_web_token.txt"
ROOTS = [Path(h.PROJECTS_ROOT), Path(h.COMFY_DIR) / "output", Path(h.FAILED_720_DIR)]

# 動作設定：need＝要選鏡次；ask＝網頁要先問的選項（對應原本功能表的鍵盤輸入）
ACTIONS = {
    "check": {"need": False}, "status": {"need": False}, "all": {"need": False},
    "only": {"need": True, "ask": "force720"}, "redo": {"need": True, "ask": "redo"}, "reject": {"need": True, "ask": "reject"}, "slim": {"need": True}, "cwrite": {"need": True}, "fix": {"need": True},
    "adopt": {"need": True}, "review": {"need": True, "ask": "note"}, "approve": {"need": True, "ask": "version"},
    "dry": {"need": True}, "voice_make": {"need": False, "ask": "names"}, "voice_pick": {"need": False, "ask": "names"},
    "rule_check": {"need": False}, "forget": {"need": True, "ask": "confirm"}, "until": {"need": False},
    "issues": {"need": False}, "exp": {"need": False}, "unfinished": {"need": False},
    "testgen": {"need": True, "ask": "testgen"},
    "multi_all": {"need": False, "ask": "projects"},
    "offscreen": {"need": True},
    "export_capcut": {"need": False},
    "upscale_2k": {"need": False},
    "os_all": {"need": False},
    "os_shot": {"need": True},
    "srt": {"need": False},
}


def token():
    if TOKEN_FILE.exists():
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    t = secrets.token_urlsafe(12)
    TOKEN_FILE.write_text(t, encoding="utf-8")
    return t


TOKEN = token()


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "電腦的IP"


AUTO_COMFY = {"close_after": False}


# ---------------------------------------------------------------- 執行中的工作（同一時間只跑一個）
class Job:
    def __init__(self, cfg):
        self.cfg = cfg
        self.text = ""
        self.lock = threading.Lock()
        self.started = time.time()
        self.last_out = time.time()
        self.code = None
        self.proc = None
        self._cancelled = False
        if slot_of(cfg.get("action")) == "gpu":
            if cfg.get("action") in ("all", "only", "redo", "until", "multi_all", "testgen"):
                AUTO_COMFY["close_after"] = True
            if not h.comfy_alive() or comfy_status().get("busy"):
                threading.Thread(target=self._boot_and_run, daemon=True).start()
                return
        self._start_proc()

    def _start_proc(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        arg = base64.b64encode(json.dumps(self.cfg, ensure_ascii=False).encode("utf-8")).decode("ascii")
        self.proc = subprocess.Popen([sys.executable, "-u", str(HERE / "h3_batch.py"), "--web", arg],
                                     cwd=str(HERE), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, creationflags=0)
        threading.Thread(target=self._read, daemon=True).start()

    def _boot_and_run(self):
        if not h.comfy_alive():
            res = comfy_start()
            if res.get("error"):
                with self.lock:
                    self.text += f"✗ 無法自動開啟 ComfyUI：{res['error']}\n—— 結束（失敗）——\n"
                self.code = 1
                return
            with self.lock:
                self.text += "正在自動開啟 ComfyUI，等待載入完成…\n"
                self.last_out = time.time()
            t0 = time.time()
            last_log = t0
            while not h.comfy_alive():
                if self._cancelled:
                    with self.lock:
                        self.text += "已取消啟動。\n—— 結束（中斷）——\n"
                    self.code = -1
                    return
                if time.time() - t0 > 900:
                    with self.lock:
                        self.text += "✗ ComfyUI 啟動超過 15 分鐘仍無回應。\n—— 結束（超時）——\n"
                    self.code = 1
                    return
                if time.time() - last_log >= 15:
                    with self.lock:
                        self.text += f"  …ComfyUI 載入中（已等 {int(time.time() - t0)} 秒）\n"
                        self.last_out = time.time()
                    last_log = time.time()
                time.sleep(2)
            with self.lock:                          # 剛開好的 ComfyUI 還在背景載入節點清單、掃描模型：多等 1 分鐘再開始
                self.text += f"ComfyUI 已開好，再等 {COMFY_SETTLE_SEC} 秒讓它載入完成…\n"
                self.last_out = time.time()
            for i in range(COMFY_SETTLE_SEC):
                if self._cancelled:
                    with self.lock:
                        self.text += "已取消。\n—— 結束（中斷）——\n"
                    self.code = -1
                    return
                if i and i % 15 == 0:
                    with self.lock:
                        self.text += f"  …還剩 {COMFY_SETTLE_SEC - i} 秒\n"
                        self.last_out = time.time()
                time.sleep(1)
        if comfy_status().get("busy"):
            with self.lock:
                self.text += "偵測到 ComfyUI 目前正在運行其他任務，自動排隊等待完成…\n"
                self.last_out = time.time()
            t0 = time.time()
            last_log = t0
            while comfy_status().get("busy"):
                if self._cancelled:
                    with self.lock:
                        self.text += "已取消排隊等待。\n—— 結束（中斷）——\n"
                    self.code = -1
                    return
                if time.time() - last_log >= 30:
                    with self.lock:
                        self.text += f"  …等待 ComfyUI 目前任務完成中（已等 {int(time.time() - t0)} 秒）\n"
                        self.last_out = time.time()
                    last_log = time.time()
                time.sleep(3)
            time.sleep(2)
        with self.lock:
            self.text += "ComfyUI 已就緒，開始執行生成！\n\n"
            self.last_out = time.time()
        self._start_proc()

    def _read(self):
        buf = b""
        while True:
            chunk = self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(1)
            if not chunk:
                break
            buf += chunk
            try:
                s = buf.decode("utf-8")
                buf = b""
            except UnicodeDecodeError as e:          # 中文字被切在兩段之間：先送完整的部分
                s = buf[:e.start].decode("utf-8", "replace")
                buf = buf[e.start:]
            s = s.replace("\r\n", "\n")
            with self.lock:
                self.text += s
                if len(self.text) > 400000:
                    self.text = self.text[-300000:]
                self.last_out = time.time()
        self.code = self.proc.wait()
        with self.lock:
            self.text += f"\n—— 結束（{'完成' if self.code == 0 else f'代碼 {self.code}'}）——\n"

    @property
    def running(self):
        return self.code is None

    def waiting(self):
        """最後輸出停在問句（沒有換行）超過 0.8 秒 → 程式在等你回答"""
        if not self.running:
            return False
        with self.lock:
            tail = self.text[-200:]
        last = tail.split("\n")[-1]
        return bool(last.strip()) and time.time() - self.last_out > 0.8 and bool(re.search(r"[：:?？)）]\s*$", last))

    def send(self, line):
        if self.running and self.proc.stdin:
            self.proc.stdin.write((line + "\n").encode("utf-8"))
            self.proc.stdin.flush()
            with self.lock:
                self.text += line + "\n"
                self.last_out = time.time()

    def stop(self):
        self._cancelled = True
        if self.running and self.proc:
            self.proc.terminate()


class PostAnalyzeJob:
    """在背景執行成片掃描分析（使用 side 插槽，不擋生成、可關掉後製視窗）"""
    def __init__(self, project, video_path, fcpxml_path):
        self.project = project
        self.cfg = {"action": "post_analyze", "project": project}
        self.text = f"專案：{project}\n執行：AI 成片掃描分析（{Path(video_path).name}）\n\n"
        self.lock = threading.Lock()
        self.started = time.time()
        self.last_out = time.time()
        self.code = None
        self.outputs = []
        threading.Thread(target=self._run, args=(video_path, fcpxml_path), daemon=True).start()

    @property
    def running(self):
        return self.code is None

    def waiting(self):
        return False

    def send(self, line):
        pass

    def stop(self):
        pass

    def _log(self, msg):
        with self.lock:
            self.text += msg + "\n"
            self.last_out = time.time()

    def _run(self, video_path, fcpxml_path):
        try:
            self._log("▶ 抽取音軌與 Whisper 語音時間軸＋縮圖總表，交由 AI 分析中…")
            plan = postprod.analyze_post(self.project, video_path, fcpxml_path)
            self._log(f"✓ 分析完成：抓出 {len(plan.get('dubbing', []))} 筆音軌處理建議、{len(plan.get('bgm', []))} 段配樂規劃。")
            self._log("請點上方「🎵 後製配音/配樂」查看與勾選！\n\n—— 結束（完成）——")
            self.code = 0
        except Exception as e:
            self._log(f"\n✗ 分析失敗：{e}\n—— 結束（失敗）——")
            self.code = 1


class PostJob:
    """在背景執行後製補配音／去貓叫／AI 配樂（自動開關 ComfyUI 與排隊避讓）"""
    def __init__(self, project, plan, only_id="", reroll=False, label="", front=False):
        self.project = project
        self.plan = plan
        self.only_id = only_id
        self.reroll = reroll
        self.front = bool(front)
        self.label = label or ("全部已勾選音訊" if not only_id else only_id)
        self.cfg = {"action": "postprod", "project": project, "only_id": only_id, "reroll": reroll, "label": self.label}
        self.text = f"專案：{project}\n執行：後製音訊生成（{self.label}）\n"
        if self.front:
            self.text += "⚡ 插隊模式：ComfyUI 跑完目前這 1 鏡後會優先執行本音訊任務！\n"
        self.text += "\n"
        self.lock = threading.Lock()
        self.started = time.time()
        self.last_out = time.time()
        self.code = None
        self.outputs = []
        self._cancelled = False
        threading.Thread(target=self._run, daemon=True).start()

    @property
    def running(self):
        return self.code is None

    def waiting(self):
        return False

    def send(self, line):
        pass

    def stop(self):
        self._cancelled = True

    def _log(self, msg):
        with self.lock:
            self.text += msg + "\n"
            self.last_out = time.time()

    def _ensure_comfy(self):
        if not h.comfy_alive():
            res = comfy_start()
            if res.get("error"):
                raise RuntimeError(res["error"])
            self._log("正在自動開啟 ComfyUI，等待載入完成…")
            t0 = time.time()
            while not h.comfy_alive():
                if self._cancelled:
                    return False
                if time.time() - t0 > 900:
                    raise RuntimeError("ComfyUI 啟動超過 15 分鐘仍無回應")
                time.sleep(2)
            time.sleep(5)
        if comfy_status().get("busy"):
            self._log("偵測到 ComfyUI 目前正在運行其他任務，自動排隊等待完成…")
            while comfy_status().get("busy"):
                if self._cancelled:
                    return False
                time.sleep(3)
            time.sleep(2)
        return True

    def _run(self):
        try:
            dub_list = [x for x in (self.plan.get("dubbing", []) + self.plan.get("sfx", [])) if x.get("enabled") and (not self.only_id or x.get("id") == self.only_id)]
            bgm_list = [x for x in self.plan.get("bgm", []) if x.get("enabled") and (not self.only_id or x.get("id") == self.only_id)]
            need_comfy = any(x.get("kind", "dub") in ("dub", "sfx") for x in dub_list) or bool(bgm_list)
            if need_comfy and not self._ensure_comfy():
                self._log("已取消。\n—— 結束（中斷）——")
                self.code = -1
                return
            for i, item in enumerate(dub_list, 1):
                if self._cancelled:
                    break
                self._log(f"▶ [{i}/{len(dub_list)}] 處理音軌：{item.get('shot_id') or item.get('id')}（{item.get('start')}s–{item.get('end')}s）…")
                out = postprod.generate_dub_item(self.project, item, front=self.front)
                item["output_file"] = out
                latest = postprod.load_plan(self.project) or self.plan
                for grp in ("dubbing", "sfx"):
                    for x in latest.get(grp, []) or []:
                        if x.get("id") == item.get("id"):
                            x["output_file"] = out
                postprod.save_plan(self.project, latest)
                self._log(f"  ✓ 完成 → {Path(out).name}")
            for i, item in enumerate(bgm_list, 1):
                if self._cancelled:
                    break
                self._log(f"▶ [{i}/{len(bgm_list)}] 生成配樂：{item.get('mood')}（{item.get('start')}s–{item.get('end')}s）…")
                use_seed = None if (self.reroll or item.get("output_file")) else item.get("seed")
                out, seed = postprod.generate_bgm_item(self.project, item, idx=i, seed=use_seed, front=self.front)
                item["output_file"] = out
                item["seed"] = seed
                latest = postprod.load_plan(self.project) or self.plan
                for x in latest.get("bgm", []) or []:
                    if x.get("id") == item.get("id"):
                        x["output_file"] = out
                        x["seed"] = seed
                postprod.save_plan(self.project, latest)
                self._log(f"  ✓ 完成 → {Path(out).name}（Seed {seed}）")
            self._log("\n—— 結束（完成）——")
            self.code = 0
        except Exception as e:
            self._log(f"\n✗ 失敗：{e}\n—— 結束（失敗）——")
            self.code = 1


class DirectorJob:
    """追蹤直接送進 ComfyUI 的導演台任務，算完後自動切回單鏡補登進生成紀錄並回傳影片播放清單"""
    def __init__(self, prompt_id, project, seg_meta, total_frames, fps, seed):
        self.prompt_id = prompt_id
        self.project = project
        self.seg_meta = seg_meta
        self.total_frames = total_frames
        self.fps = fps
        self.seed = seed
        targets = [m["id"] for m in seg_meta]
        self.cfg = {"action": "only", "targets": targets, "project": project}
        self.lock = threading.Lock()
        self.started = time.time()
        self.last_out = time.time()
        self.code = None
        self.outputs = []
        self.text = (f"專案：{project}\n"
                     f"執行：導演台聯合生成（{' → '.join(targets)}，共 {total_frames} 格，Seed {seed}）\n"
                     f"Prompt ID：{prompt_id}\n"
                     f"已送進 ComfyUI，等待／運算中…\n")
        threading.Thread(target=self._watch, daemon=True).start()

    def _split_and_adopt(self, mp4_paths):
        """把合併影片依段數時間軸切回單鏡（若只單鏡則直接補登），並更新生成紀錄.json"""
        ff = h.find_ffmpeg()
        out_dir = Path(h.COMFY_DIR) / "output" / h.OUTPUT_SUBFOLDER
        out_dir.mkdir(parents=True, exist_ok=True)
        combo_label = "+".join(m["id"] for m in self.seg_meta)
        items = [{"label": f"整支合併（{combo_label}）" if len(self.seg_meta) > 1 else self.seg_meta[0]["id"],
                  "url": f"/file?p={quote(str(mp4_paths[0]))}", "path": str(mp4_paths[0])}]
        with SHEET_LOCK:
            h.set_project(Path(h.PROJECTS_ROOT) / self.project)
            st = h.load_state()
            for idx, m in enumerate(self.seg_meta):
                sid = m["id"]
                r = st.setdefault(sid, {})
                vers = r.setdefault("versions", [])
                ver = f"v{len(vers) + 1}"
                if len(mp4_paths) == len(self.seg_meta):
                    clip = mp4_paths[idx]
                elif len(self.seg_meta) == 1:
                    clip = mp4_paths[0]
                else:
                    clip = out_dir / f"{self.project}_{sid}_{ver}_director.mp4"
                    t0 = m["start"] / self.fps
                    dur = m["length"] / self.fps
                    if ff:
                        subprocess.run([ff, "-y", "-ss", f"{t0:.3f}", "-i", str(mp4_paths[0]),
                                        "-t", f"{dur:.3f}", "-c:v", "libx264", "-crf", "16", "-c:a", "aac", str(clip)],
                                       capture_output=True)
                    if not clip.exists():
                        continue
                clip = h.normalize_video_size(clip)          # 統一成 1280x720
                sh = h.make_review_sheet(clip, sid, ver)
                v = {"ver": ver, "seed": self.seed, "res": "720p", "file": str(clip),
                     "sheet": str(sh) if sh else "", "adopted": True,
                     "director_combo": combo_label if len(self.seg_meta) > 1 else "",
                     "time": time.strftime("%Y-%m-%d %H:%M")}
                vers.append(v)
                r["status"] = "待審"
                if len(self.seg_meta) > 1:
                    items.append({"label": f"{sid} ({ver} 待審)", "url": f"/file?p={quote(str(clip))}", "path": str(clip)})
            h.save_state(st)
        return items

    def _watch(self):
        last_log = 0.0
        while self.code is None:
            time.sleep(3)
            try:
                hist = h.http(f"/history/{self.prompt_id}")
                if self.prompt_id in hist:
                    entry = hist[self.prompt_id]
                    st = entry.get("status") or {}
                    if st.get("status_str") == "error":
                        msgs = [m for m in st.get("messages", []) if m[0] == "execution_error"]
                        with self.lock:
                            self.text += "\n✗ ComfyUI 執行失敗：" + json.dumps(msgs, ensure_ascii=False)[:800]
                        self.code = 1
                        break
                    mp4s = []
                    for node_out in (entry.get("outputs") or {}).values():
                        for v in (node_out.get("videos") or node_out.get("gifs") or node_out.get("images") or []):
                            fn = v.get("filename")
                            sub = v.get("subfolder") or ""
                            if fn and fn.endswith(".mp4"):
                                p = Path(h.COMFY_DIR) / "output" / (sub or "") / fn
                                if p.exists():
                                    mp4s.append(p)
                    sec = int(time.time() - self.started)
                    items = []
                    if mp4s:
                        try:
                            items = self._split_and_adopt(mp4s)
                        except Exception as e:
                            with self.lock:
                                self.text += f"\n⚠ 自動切分／補登時出錯：{e}\n"
                    with self.lock:
                        self.outputs = items
                        self.text += f"\n✓ 生成完成（耗時 {sec} 秒）"
                        if items:
                            self.text += "\n已自動切分並補登進各鏡「待審」版本：\n" + "\n".join(f"  • {it['label']}：{it['path']}" for it in items)
                        self.text += "\n\n—— 結束（完成）——\n"
                    self.code = 0
                    break
            except Exception:
                pass
            now = time.time()
            if now - last_log >= 15:
                last_log = now
                sec = int(now - self.started)
                with self.lock:
                    self.text += f"運算中… 已經過 {sec} 秒\n"
                    self.last_out = now

    @property
    def running(self):
        return self.code is None

    def waiting(self):
        return False

    def send(self, line):
        pass

    def stop(self):
        if self.running:
            try:
                h.http("/interrupt", {})
            except Exception:
                pass
            with self.lock:
                self.text += "\n已送出中斷請求給 ComfyUI。\n—— 結束（中斷）——\n"
            self.code = 1


JOB = {"gpu": None, "side": None, "history": []}
# 會用到顯示卡（ComfyUI）的動作：一次只跑一個，其他排隊；其餘動作（加鏡、改狀態、檢查、審片、改 prompt、定稿…）可以同時做
GPU_ACTIONS = {"all", "only", "redo", "until", "multi_all", "testgen", "voice_make", "offscreen", "upscale_2k", "os_all", "os_shot"}
QUEUE_FILE = HERE / "_web_queue.json"
QUEUE = {"items": [], "paused": False, "next_at": 0}
QUEUE_LOCK = threading.Lock()


def slot_of(action):
    return "gpu" if action in GPU_ACTIONS else "side"


def job_running(slot=None):
    if slot:
        j = JOB.get(slot)
        return bool(j and j.running)
    return job_running("gpu") or job_running("side")


def _queue_save():
    try:
        QUEUE_FILE.write_text(json.dumps(QUEUE["items"], ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _queue_load():
    try:
        QUEUE["items"] = json.loads(QUEUE_FILE.read_text(encoding="utf-8")) if QUEUE_FILE.exists() else []
    except Exception:
        QUEUE["items"] = []
    QUEUE["paused"] = bool(QUEUE["items"])          # 重開網頁後先暫停，等你按「繼續排隊」


def current_gen_shot():
    """正在生成的是哪個專案的哪一鏡（從生成的執行紀錄最後一個「▶ 鏡xx」判斷）"""
    j = JOB.get("gpu")
    if not j or not j.running:
        return None, None
    with j.lock:
        txt = j.text[-20000:]
    m = list(re.finditer(r"▶\s*(鏡[^\s　]+)", txt))
    proj = list(re.finditer(r"專案(?:\s*\d+/\d+)?[：:]\s*([^\n=]+)", txt))
    pname = Path(proj[-1].group(1).strip().rstrip("=").strip()).name if proj else (j.cfg.get("project") or "")
    return pname, (m[-1].group(1) if m else None)


def clear_stale_minimax_cache(project):
    """影片生成 >=3 次未過且改過 Prompt，且 ComfyUI 已關閉時，直接刪除 minimax_seg_cache（此快取例外不留 _to_delete）"""
    cache_dir = Path(h.COMFY_DIR) / "output" / "minimax_seg_cache"
    if not cache_dir.exists() or h.comfy_alive() or not project:
        return ""
    try:
        with SHEET_LOCK:
            h.set_project(Path(h.PROJECTS_ROOT) / project)
            st = h.load_state()
        triggered = False
        for sid, r in st.items():
            if r.get("status") == "定稿":
                continue
            vs = r.get("versions") or []
            if len(vs) < 3:
                continue
            prompts = {json.dumps(v.get("prompt_used"), sort_keys=True, ensure_ascii=False)
                       for v in vs if v.get("prompt_used")}
            if len(prompts) >= 2 or any(v.get("prompt_fix") for v in vs):
                triggered = True
                break
        if not triggered:
            return ""
        import shutil
        shutil.rmtree(cache_dir, ignore_errors=True)
        return "偵測到有鏡次生成 ≥3 次未過且已改過 Prompt，已直接清除 ComfyUI 段落快取（minimax_seg_cache）"
    except Exception as e:
        return f"清理 ComfyUI 快取失敗：{e}"


def queue_worker():
    """生成動作排隊：前一個生成結束 10 秒後，自動開始下一個；全部結束後自動關閉 ComfyUI"""
    was = False
    while True:
        time.sleep(3)
        try:
            run_now = job_running("gpu")
            if was and not run_now:
                QUEUE["next_at"] = time.time() + 10
                if AUTO_COMFY["close_after"] and not QUEUE["items"]:
                    AUTO_COMFY["close_after"] = False
                    res = comfy_stop()
                    j = JOB.get("gpu")
                    proj = (j.cfg.get("project") if j and isinstance(getattr(j, "cfg", None), dict) else "") or ""
                    cmsg = clear_stale_minimax_cache(proj)
                    if j:
                        with j.lock:
                            j.text += f"\n{res.get('msg') or res.get('error') or '已自動關閉 ComfyUI'}\n"
                            if cmsg:
                                j.text += cmsg + "\n"
            was = run_now
            if run_now or QUEUE["paused"] or not QUEUE["items"] or time.time() < QUEUE["next_at"]:
                continue
            if comfy_status().get("busy"):
                continue
            with QUEUE_LOCK:
                cfg = QUEUE["items"].pop(0)
                _queue_save()
            if cfg.get("action") == "post_gen":
                p_plan = postprod.load_plan(cfg.get("project", "")) or {}
                JOB["gpu"] = PostJob(
                    cfg.get("project", ""),
                    p_plan,
                    cfg.get("only_id") or "",
                    bool(cfg.get("reroll")),
                    cfg.get("label") or "",
                )
            else:
                JOB["gpu"] = Job(cfg)
            was = True
        except Exception:
            pass


# ---------------------------------------------------------------- 讀資料
_CLOUD_PROJ = {"t": 0.0, "names": None}


def cloud_project_names():
    """雲端「短劇」裡的專案：專案資料夾＋「<專案名>_完整分鏡表」試算表（副本不算）。5 分鐘內用快取；讀不到雲端回傳 None"""
    if not getattr(h, "CLOUD_SYNC", False):
        return None
    if _CLOUD_PROJ["names"] is not None and time.time() - _CLOUD_PROJ["t"] < 300:
        return _CLOUD_PROJ["names"]
    try:
        names = {f["name"] for f in h.cloud_project_folders()}
        for f in h.drive_list(f"'{h.DRIVE_FOLDER_ID}' in parents and trashed = false and "
                              f"mimeType = '{h.SHEET_MIME}' and name contains '{h.STORYBOARD_KEYWORD}'", fields="files(name)"):
            if "副本" in f["name"]:
                continue
            n = f["name"].split(h.STORYBOARD_KEYWORD)[0].strip(" _")
            if n:
                names.add(n)
        _CLOUD_PROJ.update({"t": time.time(), "names": sorted(names)})
    except Exception as e:
        print(f"（讀不到雲端專案清單，先用本機的：{str(e)[:100]}）")
    return _CLOUD_PROJ["names"]


def _local_has_sheet(d):
    return d.is_dir() and any(h.STORYBOARD_KEYWORD in p.name and p.suffix == ".xlsx" and "_備份_" not in p.name
                              and not p.name.startswith("~$") for p in d.iterdir())


def projects():
    """以雲端為主：雲端「短劇」有的專案都列出來（本機還沒有的，打開時自動下載分鏡表）；再補上本機才有的專案"""
    root = Path(h.PROJECTS_ROOT)
    out = set(cloud_project_names() or [])
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")) or d.name in (h.REVIEW_FOLDER, h.APPROVED_FOLDER, "skills", "__pycache__", "h3_web"):
            continue
        if (d / "生成紀錄.json").exists() or _local_has_sheet(d):
            out.add(d.name)
    return sorted(out)


def file_url(p):
    return "/file?p=" + quote(str(p)) if p else ""


def board(project):
    h.set_project(Path(h.PROJECTS_ROOT) / project)
    if not _local_has_sheet(h.PROJECT) and getattr(h, "CLOUD_SYNC", False):     # 本機還沒有分鏡表 → 從雲端抓下來
        try:
            h.PROJECT.mkdir(parents=True, exist_ok=True)
            h.cloud_download()
        except Exception as e:
            return {"error": f"本機沒有分鏡表，從雲端下載也失敗：{str(e)[:200]}", "shots": []}
    try:
        _, shots = h.read_shots()
    except SystemExit as e:
        return {"error": str(e), "shots": []}
    st = h.load_state()
    rows = []
    for s in shots:
        r = st.get(s["id"], {})
        vs = r.get("versions", [])
        status = r.get("status") or "未生成"
        b = r.get("budget") or {}
        vers = []
        for v in reversed(vs):
            rv = v.get("review") or {}
            f = Path(v.get("file") or "")
            if v.get("file") and not f.exists():            # 影片被移過但紀錄沒更新（例如移到 720p 資料夾後中斷）→ 照檔名找
                f = relocate(v["file"]) or f
            vers.append({"ver": v.get("ver"), "res": v.get("res") or "", "time": v.get("time", ""),
                         "verdict": {"pass": "通過", "redo": "打回"}.get(rv.get("verdict"), "未審"),
                         "considering": bool(v.get("considering")),
                         "reviewer": rv.get("reviewer", ""), "reasons": (rv.get("reasons") or [])[:6],
                         "usable_segments": v.get("usable_segments") or rv.get("usable_segments") or [],
                         "sheet": file_url(v.get("sheet")) if v.get("sheet") and Path(v["sheet"]).exists() else "",
                         "video": file_url(f) if v.get("file") and f.exists() else ""})
        reasons = []
        if status == "需換參考圖" and r.get("ref_problem"):
            reasons = [r["ref_problem"].get("problem", "")]
        elif r.get("error") and status in ("失敗", "720P失敗", "爆顯存"):
            reasons = [r["error"]]
        else:
            last = next((x for x in reversed(vs) if (x.get("review") or {}).get("verdict") == "redo"), None)
            if last:
                reasons = (last["review"].get("reasons") or [])[:4]
        nxt = h.NEXT_STEP.get(status, "")
        if status == "定稿" and r.get("offscreen_missing"):
            reasons = [f"畫外音還沒配上：缺 {'、'.join(r['offscreen_missing'])}{h.VOICE_SUFFIX}"]
            nxt = "用功能 12、13 做人聲參考，再用功能 22 補做畫外音"
        thumb = next((x["sheet"] for x in vers if x["sheet"]), "")
        need_sec = s.get("seconds") or 0          # 台詞照語速放不下時 py 會自動加長：卡片顯示加長後的秒數
        try:
            need_sec = max(need_sec, h.fit_dialogue_seconds(s)[1] or 0, h.dialogue_timing(s)[1] or 0)
        except Exception:
            pass
        rows.append({"id": s["id"], "theme": s.get("theme", ""), "seconds": s.get("seconds"), "camera": s.get("camera", ""),
                     "need_sec": need_sec, "max_sec": h.MAX_SECONDS, "has_os": bool(s.get("os_raw")),
                     "action": (s.get("action") or "")[:300], "status": status, "nver": len(vs),
                     "approved": r.get("approved", ""), "reasons": [x[:300] for x in reasons if x],
                     "improve": ((r.get("improve_notes") or {}).get("notes") or [])[:4],
                     "budget": {"n480": b.get("n480", 0), "max480": h.BUDGET_480, "n720": b.get("n720", 0), "max720": h.BUDGET_720},
                     "next": nxt, "thumb": thumb, "versions": vers,
                     "lead": s.get("lead", ""), "continuity": s.get("continuity", "獨立鏡"), "first_frame": s.get("first_frame", ""),
                     "hidden": bool(s.get("hidden")), "locked": r.get("locked", ""), "review_note": r.get("review_note", "")})
    chars = []
    cdir = Path(h.PROJECTS_ROOT) / project / "人物設定"
    if cdir.exists():
        for f in sorted(cdir.iterdir()):
            if f.is_file() and f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                nm = re.sub(r"(?:設定搞|設定檔|設定圖|動作參考|_.*$)", "", f.stem).strip()
                if nm and nm not in chars:
                    chars.append(nm)
    for x in rows:
        if x["lead"] and x["lead"] not in chars:
            chars.append(x["lead"])
    done = sum(1 for x in rows if x["status"] == "定稿")
    return {"project": project, "shots": rows, "done": done, "total": len(rows), "characters": chars, "director": bool(getattr(h, "DIRECTOR_MODE", False))}


def version_consider(project, shot, ver, on):
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        st = h.load_state()
        r = st.get(shot) or {}
        v = next((x for x in r.get("versions", []) if x.get("ver") == ver), None)
        if not v:
            return {"error": f"找不到 {shot} {ver}"}
        if on:
            v["considering"] = True
        else:
            v.pop("considering", None)
        h.save_state(st)
    return {"ok": True, "considering": bool(on)}


def capture_shot_frame(project, shot, video_url, time_sec):
    """從網頁播放器目前畫面截圖，存成新場景圖並自動帶入該鏡 <Picture 1>"""
    p_str = parse_qs(urlparse(video_url or "").query).get("p", [""])[0]
    vp = Path(p_str)
    if not vp.exists():
        vp = relocate(p_str) or vp
    if not vp.exists():
        return {"error": f"找不到影片檔：{vp}"}
    ff = h.find_ffmpeg()
    if not ff:
        return {"error": "找不到 ffmpeg"}
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        _, shots = h.read_shots()
        s = next((x for x in shots if x["id"] == shot), None)
        if not s:
            return {"error": f"找不到鏡次 {shot}"}
        assets = h.resolve_assets(s)
        pic1 = assets["pictures"].get(1)
        if pic1:
            base = re.sub(r"_\d{2}$", "", pic1.stem)
            out_dir = pic1.parent
        else:
            base = f"{shot}_場景"
            out_dir = Path(h.PROJECTS_ROOT) / project / "場景設定"
            out_dir.mkdir(parents=True, exist_ok=True)
        n = 1
        while (out_dir / f"{base}_{n:02d}.png").exists():
            n += 1
        out = out_dir / f"{base}_{n:02d}.png"
        t = max(0.0, float(time_sec or 0))
        dur = float((h._ff_info(ff, vp) or {}).get("dur") or 0)
        if dur > 0.05 and t >= dur - 0.04:
            t = max(0.0, dur - 0.05)
        subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{t:.3f}",
                        "-i", str(vp), "-frames:v", "1", str(out)], check=True)
        if not out.exists():
            subprocess.run([ff, "-y", "-loglevel", "error", "-sseof", "-0.1",
                            "-i", str(vp), "-frames:v", "1", str(out)], check=False)
        if not out.exists():
            return {"error": "截圖失敗"}
        h._storyboard_set_pic1(shot, out.name)
    return {"ok": True, "file": out.name, "msg": f"已截圖並自動帶入 <Picture 1>：{out.name}"}


MEMO_FILE = "_我的備註.txt"     # 鏡次頁右上角便利貼（只存本機、AI 不讀）


def _memo_path(project):
    project = str(project or "").strip()
    if not project or project in (".", "..") or any(c in project for c in '\\/:*?"<>|'):
        raise ValueError("專案名稱不正確")
    return Path(h.PROJECTS_ROOT) / project / MEMO_FILE


def memo_get(project):
    f = _memo_path(project)
    return {"text": f.read_text(encoding="utf-8") if f.exists() else ""}


def memo_set(project, text):
    f = _memo_path(project)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(str(text or ""), encoding="utf-8")
    tmp.replace(f)
    return {"ok": True}


def set_review_note(project, shot, note):
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        st = h.load_state()
        r = st.setdefault(shot, {})
        note = str(note or "").strip()
        if note:
            r["review_note"] = note
        else:
            r.pop("review_note", None)
        h.save_state(st)
    return {"ok": True, "review_note": note}


def set_shot_continuity(project, shot, lead, continuity, prev_shot):
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        st = h.load_state()
        if (st.get(shot) or {}).get("locked"):
            return {"error": f"{shot} 已鎖定，先解鎖再改"}
        ok = h._storyboard_set_continuity(shot, str(lead or "").strip(), str(continuity or "獨立鏡").strip(), str(prev_shot or "").strip())
        if not ok:
            return {"error": f"寫回分鏡表失敗，找不到 {shot}"}
    return {"ok": True, "lead": lead, "continuity": continuity, "prev_shot": prev_shot,
            "msg": f"{shot} 已更新：主角「{lead or '未指定'}」｜{continuity}" + (f"（<首幀> {prev_shot}）" if continuity == "首幀接續" and prev_shot else "")}


STATUS_CHOICES = ["需重生成", "待審", "需人工"]     # 網頁上可以直接改的狀態（定稿請用「定稿」功能）


_TR_LOCK = threading.Lock()


def _tr_cache_path():
    return Path(__file__).resolve().parent / "h3_web" / "_翻譯快取.json"


def translate_prompt(text, cache_only=False):
    """英文 prompt 翻成中文給人對照看（Claude CLI；翻過的存快取，prompt 沒變就直接用）"""
    import hashlib
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return {"zh": ""}
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()
    with _TR_LOCK:
        try:
            cache = json.loads(_tr_cache_path().read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    if key in cache:
        return {"zh": cache[key], "cached": True}
    if cache_only:
        return {"zh": "", "missing": True}
    prompt = ("把下面這段 MiniMax H3 影片提示詞翻譯成自然、好讀的繁體中文，給人對照閱讀用，不要修改內容。\n"
              "保持原樣不翻：段落標題（subject_definitions、summary 等）、時間軸（例如 0-1.5s:）、<Subject N>／<Picture N>／<Audio N> 標籤、"
              "(S1) 說話者編號、<d>…</d> 整段、limit: 那一行、色塊對應（例如 red → <Subject 1>）。其他英文描述逐句翻成中文，換行位置照原文。\n"
              "只輸出一個 JSON 物件：{\"zh\": \"翻譯結果\"}\n\n" + text)
    res, err = h._claude_json(prompt, [])
    if not res or not isinstance(res.get("zh"), str):
        return {"error": err or "翻譯失敗"}
    with _TR_LOCK:
        try:
            cache = json.loads(_tr_cache_path().read_text(encoding="utf-8"))
        except Exception:
            cache = {}
        cache[key] = res["zh"]
        if len(cache) > 3000:
            cache = dict(list(cache.items())[-2000:])
        _tr_cache_path().write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return {"zh": res["zh"]}


def set_status(project, shot, status):
    """直接改一鏡的狀態（先備份生成紀錄）"""
    import shutil
    if status not in STATUS_CHOICES:
        return {"error": "不能改成這個狀態"}
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        st = h.load_state()
        r = st.setdefault(shot, {})
        old = r.get("status") or "未生成"
        if r.get("locked"):
            return {"error": "這鏡已鎖定，要改請先解鎖"}
        if old == "定稿":
            return {"error": "這鏡已經定稿，要重做請用「清除生成紀錄」或「重做」"}
        if h.STATE_FILE.exists():
            shutil.copy2(h.STATE_FILE, h.backup_path(h.STATE_FILE, f"生成紀錄_備份_改狀態_{time.strftime('%Y%m%d_%H%M%S')}.json"))
        r["status"] = status
        if status == "需重生成":
            r.pop("stuck", None)
        h.save_state(st)
    return {"ok": True, "old": old, "status": status}


# ---------------------------------------------------------------- 分鏡表（讀、改、存：先存本機，再只上傳改到的那幾格）
SHEET_LOCK = threading.RLock()      # 所有用到 h3_batch 全域專案設定的地方都排隊，避免兩個請求互相切換專案
_SHEET_ID = {}


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return v
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _open_sheet(project):
    import openpyxl
    h.set_project(Path(h.PROJECTS_ROOT) / project)
    path = h.find_storyboard()
    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    head = [str(c.value or "").strip() for c in ws[1]]
    return path, wb, ws, head


def _find_row(ws, head, shot):
    c_shot = h._shot_col(head)
    for row in ws.iter_rows(min_row=2):
        if h.norm_shot(row[c_shot].value) == shot:
            return row
    return None


def sheet_get(project, shot):
    path, wb, ws, head = _open_sheet(project)
    row = _find_row(ws, head, shot)
    if row is None:
        return {"error": f"分鏡表裡找不到 {shot}"}
    locked = (h.load_state().get(shot) or {}).get("locked", "")
    fields = []
    for i, name in enumerate(head):
        if not name:
            continue
        v = _cell(row[i].value) if i < len(row) else ""
        kind = "bool" if (name == h.REF_DONE_HEADER or isinstance(v, bool)) else ("long" if len(str(v)) > 60 or "\n" in str(v) or name in ("prompt", "手動測試") or "劇情" in name or "檔案" in name or "台詞" in name or "旁白" in name else "short")
        if kind == "bool" and not isinstance(v, bool):
            v = str(v).strip().upper() in ("TRUE", "1", "Y", "V", "✓")
        fields.append({"name": name, "value": v, "kind": kind, "readonly": i == h._shot_col(head) or locked})
    return {"file": path.name, "fields": fields, "assets": shot_assets(project, shot), "locked": locked}


def shot_assets(project, shot):
    """需要用到的檔案：py 實際會用到的圖片、影片、聲音（含自動加上的動作參考、牌面參考）"""
    try:
        _, shots = h.read_shots()
        s = next((x for x in shots if x["id"] == shot), None)
        if not s:
            return {}
        a = h.resolve_assets(s)
    except SystemExit as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": f"讀取素材失敗：{e}"}
    auto = set((a.get("pose_refs") or {}).keys()) | ({a["tile_ref"]} if a.get("tile_ref") else set())
    def item(kind, n, p):
        return {"tag": f"<{kind} {n}>", "name": Path(p).name, "url": file_url(p), "auto": kind == "Picture" and n in auto}
    return {"pictures": [item("Picture", n, p) for n, p in sorted(a.get("pictures", {}).items())],
            "videos": [item("Video", n, p) for n, p in sorted(a.get("videos", {}).items())],
            "audios": [item("Audio", n, p) for n, p in sorted(a.get("audios", {}).items())],
            "missing": a.get("missing", [])}


def sheet_save(project, shot, changes):
    """changes: {欄名: {"old": 打開時的值, "new": 新值}}；本機那格已被別人改過就不存，避免蓋掉"""
    with SHEET_LOCK:
        path, wb, ws, head = _open_sheet(project)
        row = _find_row(ws, head, shot)
        if row is None:
            return {"error": f"分鏡表裡找不到 {shot}"}
        if (h.load_state().get(shot) or {}).get("locked"):
            return {"error": f"{shot} 已鎖定，要改請先解鎖"}
        todo = []
        for name, ch in changes.items():
            if name not in head:
                return {"error": f"分鏡表沒有「{name}」這一欄"}
            c = row[head.index(name)]
            cur = _cell(c.value)
            old, new = ch.get("old"), ch.get("new")
            if isinstance(old, bool) or isinstance(new, bool):
                cur_b = cur if isinstance(cur, bool) else str(cur).strip().upper() in ("TRUE", "1", "Y", "V", "✓")
                if cur_b != bool(old):
                    return {"error": f"「{name}」在你打開之後被改過了（可能是雲端同步或 py 改的），請關掉這鏡重新打開再改"}
                todo.append((c, name, bool(new)))
            else:
                if str(cur).replace("\r\n", "\n").strip() != str(old or "").replace("\r\n", "\n").strip():
                    return {"error": f"「{name}」在你打開之後被改過了（可能是雲端同步或 py 改的），請關掉這鏡重新打開再改"}
                todo.append((c, name, str(new)))
        if not todo:
            return {"ok": True, "msg": "沒有改動"}
        bak = h.backup_path(path)
        import shutil
        shutil.copy2(path, bak)
        for c, name, v in todo:
            c.value = v
        try:
            wb.save(path)
        except PermissionError:
            return {"error": "本機分鏡表存不進去：可能正用 Excel 開著，請關掉 Excel 再存"}
        msg = [f"已存本機分鏡表（備份：{bak.name}）"]
        if h.CLOUD_SYNC:
            try:
                if project not in _SHEET_ID:
                    f = h.cloud_find_sheet()
                    _SHEET_ID[project] = f["id"] if f else None
                sid = _SHEET_ID[project]
                if not sid:
                    msg.append("⚠ 雲端找不到這個專案的分鏡表，只存了本機")
                else:
                    h._cloud["sheet_id"] = sid
                    for c, name, v in todo:
                        h.cloud_queue_push(shot, "header:" + name, v)
                    left = [x for x in h._pending_load() if x["shot"] == shot]
                    msg.append("已上傳雲端（只改這幾格）" if not left else
                               "⚠ 雲端還沒上傳成功，已排進待上傳清單，下次 py 執行前會先補上傳")
            except Exception as e:
                msg.append(f"⚠ 上傳雲端失敗：{str(e)[:120]}（已存本機；下次 py 執行前會先補上傳）")
        return {"ok": True, "msg": "；".join(msg)}


_FILE_TOKEN = re.compile(r"<(?:Picture|Video|Audio)\s*\d+>\s*([^\s（(<]+\.(?:png|jpe?g|webp|mkv|mp4|mov|wav|mp3|flac))", re.I)


def shot_delete(project, shot):
    """刪掉分鏡表的這一鏡（整列）：先備份本機分鏡表再刪，再刪雲端那一列；生成紀錄與影片檔都保留"""
    import shutil
    gp, gs = current_gen_shot()
    if gs and gp == project and gs == shot:
        return {"error": f"{shot} 正在生成，等它跑完再刪"}
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        if (h.load_state().get(shot) or {}).get("locked"):
            return {"error": f"{shot} 已鎖定，要刪請先解鎖"}
        path, wb, ws, head = _open_sheet(project)
        row = _find_row(ws, head, shot)
        if row is None:
            return {"error": f"分鏡表裡找不到 {shot}"}
        bak = h.backup_path(path, f"{path.stem}_備份_{time.strftime('%Y%m%d_%H%M%S')}_刪除{shot}前{path.suffix}")
        shutil.copy2(path, bak)
        ws.delete_rows(row[0].row, 1)
        try:
            wb.save(path)
        except PermissionError:
            return {"error": "本機分鏡表存不進去：可能正用 Excel 開著，請關掉 Excel 再刪"}
        st = h.load_state()
        if shot in st:
            st[shot]["deleted_from_sheet"] = time.strftime("%Y-%m-%d %H:%M")
            h.save_state(st)
        msg = [f"已從本機分鏡表刪掉 {shot}（備份：{bak.name}；生成紀錄和影片都還在）"]
        with QUEUE_LOCK:                              # 排隊裡指定這一鏡的生成也拿掉
            for c in QUEUE["items"]:
                if c.get("project") == project and shot in (c.get("targets") or []):
                    c["targets"] = [x for x in c["targets"] if x != shot]
            QUEUE["items"] = [c for c in QUEUE["items"] if c.get("targets") or c.get("action") in ("all", "until", "multi_all")]
            _queue_save()
        if h.CLOUD_SYNC:
            try:
                if project not in _SHEET_ID:
                    f = h.cloud_find_sheet()
                    _SHEET_ID[project] = f["id"] if f else None
                sid = _SHEET_ID[project]
                if sid:
                    h._cloud["sheet_id"] = sid
                    h.cloud_queue_delete(shot)
                    left = [x for x in h._pending_load() if x.get("op") == "delete" and x["shot"] == shot]
                    msg.append("雲端那一列也刪了" if not left else "⚠ 雲端還沒刪成功，已排進待上傳清單，下次 py 執行前會先補做")
                else:
                    msg.append("⚠ 雲端找不到這個專案的分鏡表，只刪了本機")
            except Exception as e:
                msg.append(f"⚠ 雲端刪除失敗：{str(e)[:120]}（下次 py 執行前會再試）")
    return {"ok": True, "msg": "；".join(msg)}


def shot_hide(project, shot, on):
    """隱藏／取消隱藏：分鏡表鏡次欄前面加或拿掉 (隱藏)（本機先備份），再只上傳雲端那一格；影片與紀錄都不動"""
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        if (h.load_state().get(shot) or {}).get("locked"):
            return {"error": f"{shot} 已鎖定，要改請先解鎖"}
        try:
            new, changed = h.set_hidden(shot, bool(on))
        except PermissionError:
            return {"error": "本機分鏡表存不進去：可能正用 Excel 開著，請關掉 Excel 再改"}
        except ValueError as e:
            return {"error": str(e)}
        msg = [f"{shot} 已{'隱藏（生成時略過、不匯出 CapCut）' if on else '取消隱藏'}" if changed else "本機分鏡表本來就是這樣"]
        if h.CLOUD_SYNC:                              # 本機沒改動也照樣上傳，確保雲端一致（不然下次同步會被雲端蓋回去）
            try:
                head = _open_sheet(project)[3]        # 注意：_open_sheet 會切換專案、清掉 sheet_id，所以要先開，再設 sheet_id
                if project not in _SHEET_ID:
                    f = h.cloud_find_sheet()
                    _SHEET_ID[project] = f["id"] if f else None
                sid0 = _SHEET_ID[project]
                if sid0:
                    h._cloud["sheet_id"] = sid0
                    h.cloud_queue_push(shot, "header:" + head[h._shot_col(head)], new)
                    left = [x for x in h._pending_load() if x["shot"] == shot]
                    msg.append("雲端也改了" if not left else "⚠ 雲端還沒上傳成功，已排進待上傳清單")
                else:
                    msg.append("⚠ 雲端找不到這個專案的分鏡表，只改了本機")
            except Exception as e:
                msg.append(f"⚠ 上傳雲端失敗：{str(e)[:120]}（下次 py 執行前會先補上傳）")
        if on:
            with QUEUE_LOCK:                          # 排隊裡指定這一鏡的生成也拿掉
                for c in QUEUE["items"]:
                    if c.get("project") == project and c.get("action") in ("only", "redo", "testgen") and shot in (c.get("targets") or []):
                        c["targets"] = [x for x in c["targets"] if x != shot]
                QUEUE["items"] = [c for c in QUEUE["items"] if c.get("targets") or c.get("action") not in ("only", "redo", "testgen")]
                _queue_save()
        return {"ok": True, "msg": "；".join(msg)}


def shot_lock(project, shot, on):
    with SHEET_LOCK:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
        st = h.load_state()
        err = h.set_locked(st, shot, bool(on))
        if err:
            return {"error": err}
    return {"ok": True, "msg": f"{shot} 已{'鎖定：生成、退回、重做、瘦身、改內容、換定稿版本都會略過' if on else '解鎖'}"}


def image_list(project):
    """一鍵換圖：檔案欄用到的每個檔名 → 哪些鏡次；另外列出專案資料夾裡的圖片／影片檔名給你選"""
    with SHEET_LOCK:
        path, wb, ws, head = _open_sheet(project)
        fc = _files_col(head)
        c_shot = h._shot_col(head)
        st = h.load_state()
        used = {}
        for row in ws.iter_rows(min_row=2):
            sid = h.norm_shot(row[c_shot].value)
            if not sid or not fc:
                continue
            for m in _FILE_TOKEN.finditer(_cell(row[head.index(fc)].value) or ""):
                used.setdefault(m.group(1), [])
                if sid not in used[m.group(1)]:
                    used[m.group(1)].append(sid)
        exts = h.IMG_EXT | {".mkv", ".mp4", ".mov"} | h.AUD_EXT
        skip = {h.REVIEW_FOLDER, h.APPROVED_FOLDER, h.VOICE_CANDIDATE_FOLDER, "_舊人聲", "_測試工作流", "首幀", "模型動畫"}
        files = sorted({p.name for p in h.project_files() if p.suffix.lower() in exts and "備份" not in p.name
                        and not (set(p.relative_to(h.PROJECT).parts[:-1]) & skip)})
        return {"used": [{"name": k, "shots": v, "done": [x for x in v if (st.get(x) or {}).get("status") == "定稿"]}
                         for k, v in sorted(used.items())], "files": files}


def image_replace(project, old, new, skip_done=False, other_cols=True):
    """把所有用到 old 的鏡次換成 new：檔案欄一定換；other_cols＝鏡位、劇情、prompt 欄裡出現的同名文字也換。先存本機（先備份），再只上傳改到的格子"""
    import shutil
    old, new = (old or "").strip(), (new or "").strip()
    if not old or not new or old == new:
        return {"error": "請選要換掉的圖，並填新的檔名"}
    if Path(new).suffix.lower() != Path(old).suffix.lower() and not Path(new).suffix:
        return {"error": "新的檔名要包含副檔名，例如 廚房客廳.png"}
    with SHEET_LOCK:
        path, wb, ws, head = _open_sheet(project)
        fc = _files_col(head)
        c_shot = h._shot_col(head)
        st = h.load_state()
        pat = re.compile(r"(?<=>)(\s*)" + re.escape(old) + r"(?=$|[\s（(<])", re.M)
        cols = [fc] + ([x for x in head if x in ("鏡位", "劇情與動作說明", "動作說明", "劇情") or "prompt" in x] if other_cols else [])
        todo, skipped, locked_skip = [], [], []
        for row in ws.iter_rows(min_row=2):
            sid = h.norm_shot(row[c_shot].value)
            if not sid:
                continue
            uses = bool(pat.search(_cell(row[head.index(fc)].value) or "")) if fc else False
            if not uses:
                continue
            if (st.get(sid) or {}).get("locked"):
                locked_skip.append(sid)
                continue
            if skip_done and (st.get(sid) or {}).get("status") == "定稿":
                skipped.append(sid)
                continue
            for name in cols:
                c = row[head.index(name)]
                cur = _cell(c.value) or ""
                nv = pat.sub(lambda m: m.group(1) + new, cur) if name == fc else cur.replace(old, new)
                if nv != cur:
                    todo.append((sid, name, c, nv))
        if not todo:
            return {"error": f"沒有鏡次的檔案欄用到 {old}" + (f"（已定稿而略過：{'、'.join(skipped)}）" if skipped else "")
                    + (f"（已鎖定而略過：{'、'.join(locked_skip)}）" if locked_skip else "")}
        bak = h.backup_path(path, f"{path.stem}_備份_{time.strftime('%Y%m%d_%H%M%S')}_換圖前{path.suffix}")
        shutil.copy2(path, bak)
        for sid, name, c, nv in todo:
            c.value = nv
        try:
            wb.save(path)
        except PermissionError:
            return {"error": "本機分鏡表存不進去：可能正用 Excel 開著，請關掉 Excel 再換"}
        shots = sorted({x[0] for x in todo}, key=lambda x: [r[0] for r in todo].index(x))
        msg = [f"已在本機把 {old} 換成 {new}：{'、'.join(shots)}（{len(todo)} 格；備份：{bak.name}）"]
        if skipped:
            msg.append("已定稿而略過：" + "、".join(skipped))
        if locked_skip:
            msg.append("已鎖定而略過：" + "、".join(locked_skip))
        exts = h.IMG_EXT | {".mkv", ".mp4", ".mov"} | h.AUD_EXT
        if not h.find_file(lambda p, n=new: p.name == n, exts):
            msg.append(f"⚠ 專案資料夾裡還找不到 {new}，這些鏡次要等檔案放進去才會生成")
        if h.CLOUD_SYNC:
            try:
                if project not in _SHEET_ID:
                    f = h.cloud_find_sheet()
                    _SHEET_ID[project] = f["id"] if f else None
                sid0 = _SHEET_ID[project]
                if sid0:
                    h._cloud["sheet_id"] = sid0
                    for sid, name, c, nv in todo:
                        h.cloud_queue_push(sid, "header:" + name, nv)
                    left = [x for x in h._pending_load() if x["shot"] in shots]
                    msg.append("雲端也改好了（只改這幾格）" if not left else "⚠ 雲端還沒上傳完，已排進待上傳清單，下次 py 執行前會先補上傳")
                else:
                    msg.append("⚠ 雲端找不到這個專案的分鏡表，只改了本機")
            except Exception as e:
                msg.append(f"⚠ 上傳雲端失敗：{str(e)[:120]}（已存本機；下次 py 執行前會先補上傳）")
        return {"ok": True, "msg": "；".join(msg), "shots": shots}


def _ids(ws, head):
    c = h._shot_col(head)
    return [h.norm_shot(r[c].value) for r in ws.iter_rows(min_row=2) if r[c].value not in (None, "")]


def _files_col(head):
    return next((x for x in head if "需要用到的檔案" in x or "需要用到的圖片" in x), "")


def shot_suggest(project, after):
    """加鏡：建議的鏡次名稱，並帶入 after 那一鏡的主題與需要用到的檔案"""
    with SHEET_LOCK:
        path, wb, ws, head = _open_sheet(project)
        ids = _ids(ws, head)
        if after not in ids:
            after = ids[-1] if ids else ""
        row = _find_row(ws, head, after) if after else None
        get = lambda n: _cell(row[head.index(n)].value) if row is not None and n in head else ""
        m = re.match(r"^(.*?)(?:_(\d+))?$", after or "鏡")
        base, k = m.group(1), int(m.group(2) or 0) + 1
        while f"{base}_{k}" in ids:
            k += 1
        name = f"{base}_{k}"
        files = get(_files_col(head))
        if after:                                   # 鏡位圖／木偶人影片的檔名換成新鏡次（要用別鏡的再自己改）
            files = re.sub(r"_" + re.escape(after) + r"(?=\.(?:png|jpe?g|mkv|mp4)\b)", "_" + name, files, flags=re.I)
        return {"after": after, "ids": ids, "name": name, "theme": get("主題"),
                "files": files, "story": get("故事")}


def shot_add(project, after, name, theme, files):
    """加鏡：插在 after 下面。先插本機（先備份），再插雲端；雲端沒成功會排進待上傳清單，下次同步前先補做"""
    import shutil
    from copy import copy
    name = h.norm_shot(name or "")
    if not name.startswith("鏡") or len(name) < 2:
        return {"error": "鏡次名稱要以「鏡」開頭，例如 鏡10_1"}
    with SHEET_LOCK:
        path, wb, ws, head = _open_sheet(project)
        ids = _ids(ws, head)
        if name in ids:
            return {"error": f"分鏡表已經有 {name}"}
        row = _find_row(ws, head, after)
        if row is None:
            return {"error": f"分鏡表裡找不到 {after}"}
        sid = None
        if h.CLOUD_SYNC:                              # 先確認雲端也對得上，避免本機和雲端插的位置不一樣
            try:
                if project not in _SHEET_ID:
                    f = h.cloud_find_sheet()
                    _SHEET_ID[project] = f["id"] if f else None
                sid = _SHEET_ID[project]
            except Exception as e:
                return {"error": f"連不到雲端分鏡表：{str(e)[:120]}（沒有加鏡，請稍後再試）"}
            if sid:
                _, sheets = h.cloud_services()
                meta = sheets.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties.title").execute()
                tab = meta["sheets"][0]["properties"]["title"]
                crow = sheets.spreadsheets().values().get(spreadsheetId=sid, range=f"'{tab}'!A1:Z1000").execute().get("values", [])
                ch = [str(x).strip() for x in crow[0]]
                cc = h._shot_col(ch)
                cids = [h.norm_shot(r[cc]) if len(r) > cc else "" for r in crow[1:]]
                if name in cids:
                    return {"error": f"雲端分鏡表已經有 {name}（本機還沒同步到），請先執行一次「檢查素材」同步後再加"}
                if after not in cids:
                    return {"error": f"雲端分鏡表找不到 {after}（本機和雲端不一致），請先執行一次「檢查素材」同步後再加"}
        story = _cell(row[head.index("故事")].value) if "故事" in head else ""
        values = {head[h._shot_col(head)]: name}
        if "故事" in head and story:
            values["故事"] = story
        if "主題" in head:
            values["主題"] = theme or ""
        fc = _files_col(head)
        if fc:
            values[fc] = files or ""
        bak = h.backup_path(path)
        shutil.copy2(path, bak)
        r0 = row[0].row
        ws.insert_rows(r0 + 1)
        for i in range(1, ws.max_column + 1):         # 沿用上一列的格式
            src, dst = ws.cell(r0, i), ws.cell(r0 + 1, i)
            if src.has_style:
                dst._style = copy(src._style)
        if ws.row_dimensions[r0].height:
            ws.row_dimensions[r0 + 1].height = ws.row_dimensions[r0].height
        for k, v in values.items():
            ws.cell(r0 + 1, head.index(k) + 1).value = v
        try:
            wb.save(path)
        except PermissionError:
            return {"error": "本機分鏡表存不進去：可能正用 Excel 開著，請關掉 Excel 再加"}
        msg = [f"已在本機分鏡表 {after} 下面加上 {name}（備份：{bak.name}）"]
        if sid:
            h._cloud["sheet_id"] = sid
            try:
                h.cloud_queue_insert(after, name, values)
            except Exception as e:
                msg.append(f"⚠ 雲端失敗：{str(e)[:120]}")
            left = [x for x in h._pending_load() if x.get("op") == "insert" and x["shot"] == name]
            msg.append("雲端也加好了" if not left else "⚠ 雲端還沒加成功，已排進待上傳清單，下次 py 同步前會先補做（不會被雲端舊表蓋掉）")
        elif h.CLOUD_SYNC:
            msg.append("⚠ 雲端找不到這個專案的分鏡表，只加在本機")
    return {"ok": True, "shot": name, "msg": "；".join(msg)}


def own_videos(project):
    """定稿用：資料夾裡還沒登記到生成紀錄的影片（自己生成、檔名不照規則的也列出來），新到舊"""
    h.set_project(Path(h.PROJECTS_ROOT) / project)
    st = h.load_state()
    known = {str(Path(v.get("file") or "")).lower() for r in st.values() for v in r.get("versions", [])}
    out = []
    for d in h.approve_search_dirs():
        try:
            if not d.is_dir():
                continue
            for f in d.iterdir():
                if f.is_file() and f.suffix.lower() in h.VID_EXT and str(f).lower() not in known:
                    out.append((f.stat().st_mtime, f))
        except Exception:
            continue
    out.sort(reverse=True)
    return [{"name": f.name, "dir": f.parent.name, "time": time.strftime("%m-%d %H:%M", time.localtime(t)), "url": file_url(f)}
            for t, f in out[:60]]


# ---------------------------------------------------------------- 導演台設定（API 範本）：網頁上改、存檔、從 ComfyUI 匯入
SKIP_KEYS = {"timeline_data", "global_prompt", "minimax_director_ui", "task_type", "seed", "total_frames",
             "PowerLoraLoaderHeaderWidget", "➕ Add Lora", "filename_prefix"}
SKIP_CLASSES = {"PreviewAny", "SaveVideo", "CreateVideo"}
_OBJ_INFO = {}


def comfy_get(path, timeout=5):
    import urllib.request
    with urllib.request.urlopen(h.COMFY_URL + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def node_spec(cls):
    """ComfyUI 有開的話，讀節點的選項（模型清單、採樣器清單等）"""
    if cls in _OBJ_INFO:
        return _OBJ_INFO[cls]
    spec = {}
    try:
        info = comfy_get("/object_info/" + quote(cls)).get(cls, {})
        for part in ("required", "optional"):
            for k, v in (info.get("input", {}).get(part) or {}).items():
                spec[k] = v
    except Exception:
        spec = None
    if spec is not None:
        _OBJ_INFO[cls] = spec
    return spec or {}


def _options(spec_v):
    if isinstance(spec_v, list) and spec_v:
        if isinstance(spec_v[0], list):
            return [str(x) for x in spec_v[0]]
        if spec_v[0] == "COMBO" and len(spec_v) > 1 and isinstance(spec_v[1], dict):
            return [str(x) for x in spec_v[1].get("options", [])]
    return None


def director_get():
    f = Path(h.DIRECTOR_TEMPLATE)
    if not f.exists():
        return {"error": f"找不到導演台範本：{f}"}
    api = json.loads(f.read_text(encoding="utf-8"))
    comfy = True
    nodes = []
    for nid, n in sorted(api.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
        cls = n.get("class_type", "")
        if cls in SKIP_CLASSES:
            continue
        spec = node_spec(cls)
        if not spec:
            comfy = False
        fields = []
        for k, v in n.get("inputs", {}).items():
            if k in SKIP_KEYS or k.startswith("bd_grp_") or isinstance(v, list):
                continue
            if isinstance(v, dict) and {"on", "lora", "strength"} <= set(v):
                loras = None
                try:
                    loras = comfy_get("/models/loras") if comfy else None
                except Exception:
                    loras = None
                fields.append({"key": k, "kind": "lora", "value": v, "options": loras})
                continue
            if isinstance(v, dict):
                continue
            opts = _options(spec.get(k)) if spec else None
            kind = "bool" if isinstance(v, bool) else ("enum" if opts else ("int" if isinstance(v, int) else ("float" if isinstance(v, float) else "str")))
            if kind == "str" and len(str(v)) > 300:
                continue
            fields.append({"key": k, "kind": kind, "value": v, "options": opts})
        if fields:
            nodes.append({"id": nid, "cls": cls, "title": (n.get("_meta") or {}).get("title") or cls, "fields": fields})
    st = f.stat()
    return {"file": f.name, "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
            "comfy": comfy, "nodes": nodes, "mode": "導演台" if getattr(h, "DIRECTOR_MODE", False) else "舊工作流（v4）"}


def _backup_template():
    import shutil
    f = Path(h.DIRECTOR_TEMPLATE)
    bak = h.backup_path(f)
    shutil.copy2(f, bak)
    return bak


def director_save(changes):
    f = Path(h.DIRECTOR_TEMPLATE)
    api = json.loads(f.read_text(encoding="utf-8"))
    n_changed = 0
    for nid, kv in (changes or {}).items():
        if nid not in api:
            return {"error": f"範本裡沒有節點 {nid}"}
        ins = api[nid]["inputs"]
        for k, v in kv.items():
            if k not in ins or isinstance(ins[k], list):
                return {"error": f"節點 {nid} 沒有可改的「{k}」"}
            old = ins[k]
            try:
                if isinstance(old, bool):
                    v = bool(v)
                elif isinstance(old, int):
                    v = int(float(v))
                elif isinstance(old, float):
                    v = float(v)
                elif isinstance(old, dict):
                    v = {**old, **{a: b for a, b in (v or {}).items() if a in ("on", "lora", "strength")}}
                    v["on"] = bool(v.get("on"))
                    v["strength"] = float(v.get("strength") or 0)
                else:
                    v = str(v)
            except Exception:
                return {"error": f"「{k}」的值不對：{v}"}
            if v != old:
                ins[k] = v
                n_changed += 1
    if not n_changed:
        return {"ok": True, "msg": "沒有改動"}
    bak = _backup_template()
    f.write_text(json.dumps(api, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "msg": f"已存導演台設定（改了 {n_changed} 項，備份：{bak.name}）"}


def _ffmeta_prompt(video):
    ff = h.find_ffmpeg()
    if not ff:
        return None
    r = subprocess.run([ff, "-v", "error", "-i", str(video), "-f", "ffmetadata", "-"], capture_output=True)
    txt = r.stdout.decode("utf-8", "replace")
    m = re.search(r"^prompt=((?:.|\n)*?)(?=^\w[\w.-]*=|\Z)", txt, flags=re.M)
    if not m:
        return None
    raw = re.sub(r"\\(.)", r"\1", m.group(1).replace("\\\n", "\n")).strip()
    try:
        return json.loads(raw)
    except Exception:
        return None


def director_import(source):
    """從 ComfyUI 最近一次執行（或最新一支導演台影片）把導演台的設定抓回來當範本"""
    api, where = None, ""
    if source in ("history", "auto"):
        try:
            hist = comfy_get("/history?max_items=64", timeout=10)
            best = None
            for pid, e in hist.items():
                pr = e.get("prompt") or []
                if len(pr) >= 3 and any(n.get("class_type") == "MiniMaxH3Director" for n in pr[2].values()):
                    if best is None or pr[0] > best[0]:
                        best = pr
            if best:
                api, where = best[2], "ComfyUI 最近一次執行的導演台"
        except Exception:
            pass
    if api is None and source in ("video", "auto"):
        root = Path(h.COMFY_DIR) / "output"
        vids = sorted([p for d in (root / "video", root) if d.is_dir() for p in d.glob("*.mp4")],
                      key=lambda p: p.stat().st_mtime, reverse=True)[:30]
        for v in vids:
            pr = _ffmeta_prompt(v)
            if pr and any(n.get("class_type") == "MiniMaxH3Director" for n in pr.values()):
                api, where = pr, f"影片 {v.name}"
                break
    if api is None:
        return {"error": "找不到導演台的執行紀錄：請先在 ComfyUI 用導演台跑過一次（ComfyUI 重開後紀錄會清空，就改從影片找）"}
    if not any(n.get("class_type") == "SaveVideo" for n in api.values()):
        return {"error": f"{where} 沒有「儲存影片」節點，不能當範本"}
    bak = _backup_template() if Path(h.DIRECTOR_TEMPLATE).exists() else None
    Path(h.DIRECTOR_TEMPLATE).write_text(json.dumps(api, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "msg": f"已從{where}匯入導演台設定" + (f"（舊的備份：{bak.name}）" if bak else "")}


def director_preview(project, shot_ids=None):
    """把分鏡表的 Prompt、圖片、音訊、灰模自動導入成導演台多段預覽"""
    f = Path(h.DIRECTOR_TEMPLATE)
    if not f.exists():
        return {"error": f"找不到導演台範本：{f}"}
    api = json.loads(f.read_text(encoding="utf-8"))
    did = next((k for k, n in api.items() if n.get("class_type") == "MiniMaxH3Director"), None)
    if not did:
        return {"error": "導演台範本裡找不到 MiniMaxH3Director 節點"}
    fps = float(api[did]["inputs"].get("frame_rate") or 24)
    if project:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
    _, shots = h.read_shots()
    by_id = {s["id"]: s for s in shots}
    want = [h.norm_shot(x) for x in (shot_ids or []) if h.norm_shot(x) in by_id]
    if not want:
        st = h.load_state()
        want = [s["id"] for s in shots if st.get(s["id"], {}).get("status") != "定稿"][:1] or ([shots[0]["id"]] if shots else [])
    segs = []
    for sid in want:
        s = by_id[sid]
        a = h.resolve_assets(s)
        secs = h.dialogue_timing(s)[1]
        frames = h._grid_frames(secs, fps)
        ep = h.effective_prompt(s, a, send=True)
        text = "\n\n".join(f"{k}:\n{(ep.get(k) or '').strip() or 'None'}" for k in h.SECTION_ORDER)
        pics = [{"slot": n, "name": p.name, "url": f"/file?p={quote(str(p))}"} for n, p in sorted(a["pictures"].items())]
        vids = [{"slot": n, "name": p.name} for n, p in sorted(a.get("videos", {}).items())]
        auds = [{"slot": n, "name": p.name} for n, p in sorted(a.get("audios", {}).items())]
        segs.append({"id": sid, "theme": s.get("theme", ""), "seconds": secs, "frames": frames,
                     "prompt": text, "missing": a.get("missing", []),
                     "pictures": pics, "videos": vids, "audios": auds})
    return {"ok": True, "project": h.project_label(), "fps": fps, "segments": segs}


def director_build(project, seg_inputs, mode="run", continuity=False, seed=None):
    """將多段分鏡自動導入圖片與 Prompt，組出完整導演台 API JSON 並送出 ComfyUI 或匯出下載"""
    import random, uuid
    if not seg_inputs:
        return {"error": "請至少選取一個鏡次"}
    f = Path(h.DIRECTOR_TEMPLATE)
    if not f.exists():
        return {"error": f"找不到導演台範本：{f}"}
    if project:
        h.set_project(Path(h.PROJECTS_ROOT) / project)
    _, shot_list = h.read_shots()
    shots = {s["id"]: s for s in shot_list}
    api = h.director_base()
    did = next(k for k, n in api.items() if n.get("class_type") == "MiniMaxH3Director")
    d = api[did]["inputs"]
    fps = float(d.get("frame_rate") or 24)
    try:
        old = json.loads(d.get("timeline_data") or "{}")
    except Exception:
        old = {}
    out = dict(old.get("output") or {})
    out.update(exportMode="all", audioMode="generate", continuityEnabled=bool(continuity and len(seg_inputs) > 1),
               width=d.get("width"), height=d.get("height"))
    task = d.get("task_type") or "r2v — 参考主体生视频(Reference to Video)"

    built_segs = []
    cur_start = 0
    ids_label = []
    for idx, item in enumerate(seg_inputs):
        sid = h.norm_shot(item.get("id") or "")
        s = shots.get(sid)
        if not s:
            return {"error": f"分鏡表找不到 {sid}"}
        a = h.resolve_assets(s)
        if a.get("missing"):
            return {"error": f"{sid} 缺少素材：" + "、".join(a["missing"])}
        secs = float(item.get("seconds") or h.dialogue_timing(s)[1] or 5)
        frames = h._grid_frames(secs, fps)
        prompt_text = (item.get("prompt") or "").strip()
        if not prompt_text:
            ep = h.effective_prompt(s, a, send=True)
            prompt_text = "\n\n".join(f"{k}:\n{(ep.get(k) or '').strip() or 'None'}" for k in h.SECTION_ORDER)
        refs = [{"index": n - 1, "imageFile": h.stage_to_input(p), "fileName": "", "type": "input", "subfolder": ""}
                for n, p in sorted(a["pictures"].items())]
        auds = []
        for n, p in sorted(a.get("audios", {}).items()):
            name = h.stage_to_input(p)
            auds.append({"index": n - 1, "audioFile": name, "fileName": Path(name).name, "type": "input", "subfolder": "",
                         "durationSec": h.media_seconds(p) or 0})
        vids = [{"index": n - 1, "videoFile": h.stage_to_input(p), "fileName": "", "type": "input", "subfolder": ""}
                for n, p in sorted(a.get("videos", {}).items())]
        built_segs.append({
            "id": f"h3web_{sid}_{idx}", "start": cur_start, "length": frames, "frameCount": frames,
            "durationSec": secs, "prompt": prompt_text, "negativePrompt": "", "taskType": "",
            "refs": refs, "refAudios": auds, "refVideos": vids,
            "genImage": {"imageFile": "", "fileName": ""}, "startImage": None, "endImage": None,
            "continuityFromPrev": bool(continuity and idx > 0),
            "refImageSize": out.get("refImageSize", "match"), "loras": [],
            "referenceVideo": {"videoFile": "", "fileName": "", "type": "input", "subfolder": ""},
        })
        cur_start += frames
        ids_label.append(sid)

    use_seed = int(seed) if str(seed or "").strip().isdigit() else random.randint(1, 2**50)
    prefix = f"{h.OUTPUT_SUBFOLDER}/{h.project_label()}_{'_'.join(ids_label[:3])}_director"
    tl = {
        "version": old.get("version", 5), "editMode": "segment", "timelineMode": "prompt_batch",
        "totalFrames": cur_start, "frameRate": fps, "width": d.get("width"), "height": d.get("height"),
        "refMaxSize": d.get("ref_max_size"), "output": out, "runSelectEnabled": False, "runSelection": [],
        "gen": {"defaultFrameCount": built_segs[0]["frameCount"]},
        "global": {"taskType": task, "prompt": "", "refs": [], "refAudios": [], "refVideos": [],
                   "commonEnabled": False, "commonCollapsed": True,
                   "referenceVideo": {"videoFile": "", "fileName": "", "type": "input", "subfolder": ""},
                   "continuousReference": bool(continuity and len(built_segs) > 1), "genImage": {"imageFile": ""}},
        "segments": built_segs,
    }
    d.update(timeline_data=json.dumps(tl, ensure_ascii=False), global_prompt="", seed=use_seed, total_frames=cur_start)
    for n in api.values():
        if n.get("class_type") == "SaveVideo":
            n["inputs"]["filename_prefix"] = prefix

    if mode == "download":
        fname = f"{h.project_label()}_導演台_{'_'.join(ids_label[:4])}.json"
        return {"ok": True, "filename": fname, "workflow": api}

    if not h.comfy_alive():
        return {"error": f"連不到 ComfyUI（{h.COMFY_URL}），請先開啟 ComfyUI（或改按「下載工作流 JSON」）"}
    if job_running("gpu"):
        return {"error": "目前已有生成任務在執行，請等它完成再送出"}
    res = h.http("/prompt", {"prompt": api, "client_id": str(uuid.uuid4())})
    if res.get("node_errors"):
        return {"error": "ComfyUI 節點錯誤：" + json.dumps(res["node_errors"], ensure_ascii=False)[:400]}
    pid = res.get("prompt_id", "")
    seg_meta = [{"id": ids_label[i], "start": built_segs[i]["start"], "length": built_segs[i]["length"]}
                for i in range(len(built_segs))]
    JOB["gpu"] = DirectorJob(pid, h.project_label(), seg_meta, cur_start, fps, use_seed)
    return {"ok": True, "prompt_id": pid,
            "msg": f"已送進 ComfyUI 導演台生成（{len(built_segs)} 段，共 {cur_start} 格，Seed {use_seed}）"}


# ---------------------------------------------------------------- ComfyUI 開／關
COMFY_STATE = {"starting": 0.0}


def comfy_status():
    alive = h.comfy_alive()
    if alive:
        COMFY_STATE["starting"] = 0.0
    busy = False
    if alive:
        try:
            q = comfy_get("/queue", timeout=3)
            busy = bool(q.get("queue_running") or q.get("queue_pending"))
        except Exception:
            pass
    starting = (not alive) and COMFY_STATE["starting"] and time.time() - COMFY_STATE["starting"] < 900
    return {"alive": alive, "busy": busy, "starting": bool(starting),
            "since": int(time.time() - COMFY_STATE["starting"]) if starting else 0}


def comfy_start():
    if h.comfy_alive():
        return {"ok": True, "msg": "ComfyUI 已經開著"}
    bat = Path(h.COMFY_START_BAT)
    if not bat.exists():
        return {"error": f"找不到 ComfyUI 啟動檔：{bat}"}
    subprocess.Popen(f'start "ComfyUI" cmd /k "{bat.name}"', shell=True, cwd=str(bat.parent))
    COMFY_STATE["starting"] = time.time()
    return {"ok": True, "msg": "已送出啟動，ComfyUI 載入要一點時間，狀態會自己更新"}


def comfy_stop(force=False):
    if job_running("gpu"):
        return {"error": "網頁功能表正在執行動作（會用到 ComfyUI），請先停止那個動作再關 ComfyUI"}
    st = comfy_status()
    if not st["alive"]:
        return {"ok": True, "msg": "ComfyUI 本來就沒開"}
    if st["busy"] and not force:
        return {"error": "ComfyUI 佇列裡還有任務在跑（可能是你在 ComfyUI 畫面或其他程式送的），確定要關請按「強制關閉」", "busy": True}
    n = 0
    for pid in h._comfy_pids():
        parent = h._parent_pid(pid)
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
        n += 1
        if parent and parent.isdigit():   # 一併關掉 ComfyUI 的黑色視窗
            r = subprocess.run(["tasklist", "/FI", f"PID eq {parent}", "/FO", "CSV", "/NH"],
                               capture_output=True, text=True, errors="replace")
            if "cmd.exe" in r.stdout.lower():
                subprocess.run(["taskkill", "/PID", parent, "/T", "/F"], capture_output=True)
    COMFY_STATE["starting"] = 0.0
    return {"ok": True, "msg": f"已關閉 ComfyUI（{n} 個程序）" if n else "找不到 ComfyUI 的程序，可能已經關了"}


def relocate(p):
    """照檔名到 py 會搬去的幾個資料夾找同名檔（只在允許的範圍內）"""
    name = Path(str(p).replace("\\", "/")).name
    if not name:
        return None
    dirs = [Path(h.COMFY) / "output" / h.OUTPUT_SUBFOLDER, Path(h.FAILED_720_DIR), Path(h.COMFY) / "output" / "video"]
    try:
        root = Path(h.PROJECTS_ROOT)
        dirs += [d / sub for d in root.iterdir() if d.is_dir() for sub in (h.REVIEW_FOLDER, h.APPROVED_FOLDER)]
    except Exception:
        pass
    for d in dirs:
        f = d / name
        if f.is_file() and allowed(f):
            return f
    return None


def voice_cands(cfg):
    """執行「製作人聲候選／試聽挑選」時，列出這個專案 人聲候選 資料夾裡的音檔，給執行頁面直接播放"""
    try:
        if not isinstance(cfg, dict) or cfg.get("action") not in ("voice_make", "voice_pick"):
            return []
        proj = cfg.get("project") or Path(h.PROJECT_DIR).name
        d = Path(h.PROJECTS_ROOT) / proj / h.VOICE_CANDIDATE_FOLDER
        if not d.is_dir():
            return []
        out = []
        for p in sorted(d.glob("*_候選*.*")):
            if p.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg", ".m4a") and not p.name.startswith("_"):
                out.append({"label": p.stem, "url": file_url(p) + f"&t={int(p.stat().st_mtime)}"})
        return out
    except Exception:
        return []


def allowed(p):
    try:
        rp = p.resolve()
    except Exception:
        return False
    return any(str(rp).lower().startswith(str(r.resolve()).lower()) for r in ROOTS) and rp.is_file()


# ---------------------------------------------------------------- HTTP
CLIENTS_SEEN = {}
LOCAL_PING = {"seen": 0.0, "bye": 0.0}


def _check_local_bye(bye_ts):
    """本機瀏覽器關閉後等 5 秒：若沒重新整理回來且沒有生成任務在跑，就自動關閉伺服器與黑窗"""
    if LOCAL_PING["seen"] > bye_ts or job_running("gpu"):
        return
    print(f"[{time.strftime('%H:%M:%S')}] 本機網頁視窗已關閉，自動結束網頁伺服器…", flush=True)
    srv = SERVER_REF.get("srv")
    if srv:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
    os._exit(0)


class H(BaseHTTPRequestHandler):
    server_version = "H3Web/1.0"

    def log_message(self, fmt, *a):
        """每個請求記一行到 _web_log.txt（找連線問題用；只記路徑，不記通行碼）"""
        try:
            line = fmt % a
            line = re.sub(r"([?&]t=)[^&\s\"]+", r"\1***", line)
            with open(HERE / "_web_log.txt", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%m-%d %H:%M:%S')} {self.client_address[0]} {line}\n")
        except Exception:
            pass

    def _authed(self):
        if self.client_address[0] in ("127.0.0.1", "::1"):
            return True
        q = parse_qs(urlparse(self.path).query)
        if q.get("t", [""])[0] == TOKEN:
            return True
        c = self.headers.get("Cookie") or ""
        return f"h3t={TOKEN}" in c

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else (json.dumps(body, ensure_ascii=False) if not isinstance(body, str) else body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._authed():
            return self._send(401, "<meta charset=utf-8><p style='font:18px sans-serif;padding:24px'>需要通行碼：請用電腦上啟動視窗顯示的「手機網址」開啟。</p>", "text/html; charset=utf-8")
        ip = self.client_address[0]
        now = time.time()
        if ip in ("127.0.0.1", "::1") and not u.path.startswith("/api/client/"):
            LOCAL_PING["seen"] = now
        if ip not in CLIENTS_SEEN or now - CLIENTS_SEEN[ip] > 60 or u.path in ("/", "/index.html"):
            pass
        CLIENTS_SEEN[ip] = now
        extra = {"Set-Cookie": f"h3t={TOKEN}; Max-Age=31536000; Path=/; SameSite=Lax"} if q.get("t") else None
        if u.path in ("/", "/index.html"):
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8", extra)
        if u.path == "/api/init":
            menu = [{"key": k, "label": lab, "action": act, "need": need, "ask": ACTIONS.get(act, {}).get("ask", "")}
                    for k, lab, act, need in h.MENU if act not in ("quit", "switch")]
            return self._send(200, {"projects": projects(), "default": Path(h.PROJECT_DIR).name, "menu": menu})
        if u.path == "/api/memo":
            try:
                return self._send(200, memo_get(q.get("project", [""])[0]))
            except Exception as e:
                return self._send(200, {"error": f"讀取便利貼失敗：{e}"})
        if u.path == "/api/projects":          # 「搜尋新專案」：清掉雲端專案清單快取，重新讀一次
            _CLOUD_PROJ.update({"t": 0, "names": None})
            try:
                return self._send(200, {"projects": projects()})
            except Exception as e:
                return self._send(200, {"error": f"搜尋專案失敗：{e}"})
        if u.path == "/api/board":
            try:
                with SHEET_LOCK:
                    return self._send(200, board(q.get("project", [Path(h.PROJECT_DIR).name])[0]))
            except Exception as e:
                return self._send(200, {"error": f"讀取失敗：{e}", "shots": []})
        if u.path == "/api/job":
            slot = q.get("slot", ["gpu"])[0]
            j = JOB.get(slot)
            info = {"queue": QUEUE["items"], "paused": QUEUE["paused"],
                    "gpu_running": job_running("gpu"), "side_running": job_running("side"),
                    "gpu_waiting": bool(JOB.get("gpu") and JOB["gpu"].waiting()),
                    "side_waiting": bool(JOB.get("side") and JOB["side"].waiting())}
            if not j:
                return self._send(200, dict(info, running=False, text="", len=0))
            since = int(q.get("since", ["0"])[0] or 0)
            with j.lock:
                txt = j.text
            if since > len(txt):
                since = 0
            return self._send(200, dict(info, running=j.running, waiting=j.waiting(), text=txt[since:], len=len(txt),
                                        reset=since == 0, cfg=j.cfg, started=j.started, code=getattr(j, "code", None),
                                        outputs=getattr(j, "outputs", []), voices=voice_cands(j.cfg)))
        if u.path == "/api/images":
            try:
                return self._send(200, image_list(q.get("project", [""])[0]))
            except Exception as e:
                return self._send(200, {"error": f"讀不到分鏡表：{e}"})
        if u.path == "/api/shot/suggest":
            try:
                return self._send(200, shot_suggest(q.get("project", [""])[0], q.get("after", [""])[0]))
            except SystemExit as e:
                return self._send(200, {"error": str(e)})
            except Exception as e:
                return self._send(200, {"error": f"讀不到分鏡表：{e}"})
        if u.path == "/api/sheet":
            try:
                with SHEET_LOCK:
                    return self._send(200, sheet_get(q.get("project", [""])[0], q.get("shot", [""])[0]))
            except SystemExit as e:
                return self._send(200, {"error": str(e)})
            except Exception as e:
                return self._send(200, {"error": f"讀取分鏡表失敗：{e}"})
        if u.path == "/api/comfy":
            return self._send(200, comfy_status())
        if u.path == "/api/director":
            try:
                return self._send(200, director_get())
            except Exception as e:
                return self._send(200, {"error": f"讀取導演台設定失敗：{e}"})
        if u.path == "/api/post":
            try:
                return self._send(200, postprod.list_sources(q.get("project", [""])[0]))
            except Exception as e:
                return self._send(200, {"error": f"讀取後製資料失敗：{e}"})
        if u.path == "/api/videos":
            with SHEET_LOCK:
                try:
                    return self._send(200, {"videos": own_videos(q.get("project", [""])[0])})
                except Exception as e:
                    return self._send(200, {"videos": [], "error": str(e)})
        if u.path == "/file":
            p = Path(q.get("p", [""])[0])
            if not allowed(p):
                p = relocate(p)                  # 影片被 py 搬走了（例如 720P 沒過移到 720p 資料夾、定稿移到待剪接）→ 照檔名找
                if not p:
                    return self._send(404, {"error": "找不到檔案"})
            return self._file(p)
        return self._send(404, {"error": "not found"})

    def _file(self, p):
        size = p.stat().st_size
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
        length = end - start + 1
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "max-age=60")
        self.end_headers()
        if size <= (32 << 20):                 # 小檔（音檔、圖片）先整個讀進記憶體、立刻放掉檔案，播放中也不會鎖住檔案
            with open(p, "rb") as f:
                f.seek(start)
                data = f.read(length)
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return
        with open(p, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
                left -= len(chunk)

    def do_POST(self):
        if not self._authed():
            return self._send(401, {"error": "需要通行碼"})
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
        if u.path == "/api/run":
            act = body.get("action")
            if act not in ACTIONS:
                return self._send(400, {"error": "沒有這個動作"})
            if ACTIONS[act]["need"] and not body.get("targets"):
                return self._send(400, {"error": "這個動作要先選鏡次"})
            cfg = {k: body.get(k) for k in ("action", "targets", "project", "force720", "seed_ver", "test_res", "test_n", "note", "fix_first")}
            slot = slot_of(act)
            if job_running(slot):
                if slot == "gpu":                        # 生成中 → 排隊
                    with QUEUE_LOCK:
                        cfg["queued_at"] = time.strftime("%m-%d %H:%M")
                        QUEUE["items"].append(cfg)
                        _queue_save()
                    return self._send(200, {"ok": True, "queued": len(QUEUE["items"]), "slot": slot})
                return self._send(409, {"error": "另一個（生成以外的）動作還在跑，等它結束或先停止"})
            JOB[slot] = Job(cfg)
            return self._send(200, {"ok": True, "slot": slot})
        if u.path == "/api/queue":
            op, i = body.get("op"), int(body.get("idx") or 0)
            with QUEUE_LOCK:
                it = QUEUE["items"]
                if op == "remove" and 0 <= i < len(it):
                    it.pop(i)
                elif op == "up" and 0 < i < len(it):
                    it[i - 1], it[i] = it[i], it[i - 1]
                elif op == "pause":
                    QUEUE["paused"] = True
                elif op == "resume":
                    QUEUE["paused"] = False
                elif op == "clear":
                    it.clear()
                _queue_save()
            return self._send(200, {"ok": True, "queue": QUEUE["items"], "paused": QUEUE["paused"]})
        if u.path == "/api/sheet":
            try:
                return self._send(200, sheet_save(body.get("project", ""), body.get("shot", ""), body.get("changes") or {}))
            except SystemExit as e:
                return self._send(200, {"error": str(e)})
            except Exception as e:
                return self._send(200, {"error": f"存檔失敗：{e}"})
        if u.path == "/api/shot/delete":
            conf = re.sub(r"\s+", "", body.get("confirm") or "")
            if conf and not conf.startswith("鏡"):
                conf = "鏡" + conf
            if conf != body.get("shot"):
                return self._send(200, {"error": "確認的鏡次名稱不對，沒有刪除"})
            try:
                return self._send(200, shot_delete(body.get("project", ""), body.get("shot", "")))
            except Exception as e:
                return self._send(200, {"error": f"刪鏡失敗：{e}"})
        if u.path == "/api/images/replace":
            try:
                return self._send(200, image_replace(body.get("project", ""), body.get("old", ""), body.get("new", ""),
                                                     bool(body.get("skip_done")), body.get("other_cols", True) is not False))
            except Exception as e:
                return self._send(200, {"error": f"換圖失敗：{e}"})
        if u.path == "/api/shot/add":
            try:
                return self._send(200, shot_add(body.get("project", ""), body.get("after", ""), body.get("name", ""),
                                                body.get("theme", ""), body.get("files", "")))
            except Exception as e:
                return self._send(200, {"error": f"加鏡失敗：{e}"})
        if u.path in ("/api/shot/hide", "/api/shot/lock"):
            gp, gs = current_gen_shot()
            if u.path.endswith("hide") and body.get("on") and gs and gp == body.get("project") and gs == body.get("shot"):
                return self._send(409, {"error": f"{gs} 正在生成，等它這一支跑完再隱藏"})
            try:
                fn = shot_hide if u.path.endswith("hide") else shot_lock
                return self._send(200, fn(body.get("project", ""), body.get("shot", ""), bool(body.get("on"))))
            except Exception as e:
                return self._send(200, {"error": f"失敗：{e}"})
        if u.path == "/api/status":
            gp, gs = current_gen_shot()
            if gs and gp == body.get("project") and gs == body.get("shot"):
                return self._send(409, {"error": f"{gs} 正在生成，等它這一支跑完再改狀態"})
            try:
                return self._send(200, set_status(body.get("project", ""), body.get("shot", ""), body.get("status", "")))
            except Exception as e:
                return self._send(200, {"error": f"改狀態失敗：{e}"})
        if u.path == "/api/translate":
            try:
                return self._send(200, translate_prompt(body.get("text", ""), bool(body.get("cache_only"))))
            except Exception as e:
                return self._send(200, {"error": f"翻譯失敗：{e}"})
        if u.path == "/api/memo":
            try:
                return self._send(200, memo_set(body.get("project", ""), body.get("text", "")))
            except Exception as e:
                return self._send(200, {"error": f"儲存便利貼失敗：{e}"})
        if u.path == "/api/shot/review_note":
            try:
                return self._send(200, set_review_note(body.get("project", ""), body.get("shot", ""), body.get("note", "")))
            except Exception as e:
                return self._send(200, {"error": f"儲存審片交代失敗：{e}"})
        if u.path == "/api/shot/continuity":
            try:
                return self._send(200, set_shot_continuity(body.get("project", ""), body.get("shot", ""),
                                                           body.get("lead", ""), body.get("continuity", "獨立鏡"),
                                                           body.get("prev_shot", "")))
            except Exception as e:
                return self._send(200, {"error": f"更新承接設定失敗：{e}"})
        if u.path == "/api/shot/capture_frame":
            try:
                return self._send(200, capture_shot_frame(body.get("project", ""), body.get("shot", ""),
                                                          body.get("video_url", ""), body.get("time_sec", 0)))
            except Exception as e:
                return self._send(200, {"error": f"截圖失敗：{e}"})
        if u.path == "/api/version/consider":
            try:
                return self._send(200, version_consider(body.get("project", ""), body.get("shot", ""),
                                                        body.get("ver", ""), bool(body.get("on"))))
            except Exception as e:
                return self._send(200, {"error": f"標記失敗：{e}"})
        if u.path in ("/api/comfy/start", "/api/comfy/stop"):
            try:
                return self._send(200, comfy_start() if u.path.endswith("start") else comfy_stop(bool(body.get("force"))))
            except Exception as e:
                return self._send(200, {"error": f"失敗：{e}"})
        if u.path in ("/api/director", "/api/director/import"):
            try:
                return self._send(200, director_save(body.get("changes")) if u.path == "/api/director"
                                  else director_import(body.get("source") or "auto"))
            except Exception as e:
                return self._send(200, {"error": f"失敗：{e}"})
        if u.path == "/api/director/preview":
            try:
                with SHEET_LOCK:
                    return self._send(200, director_preview(body.get("project", ""), body.get("shots") or []))
            except Exception as e:
                return self._send(200, {"error": f"讀取鏡次失敗：{e}"})
        if u.path == "/api/director/build":
            try:
                with SHEET_LOCK:
                    return self._send(200, director_build(body.get("project", ""), body.get("segments") or [],
                                                          body.get("mode") or "run", bool(body.get("continuity")),
                                                          body.get("seed")))
            except Exception as e:
                return self._send(200, {"error": f"建立導演台工作流失敗：{e}"})
        if u.path == "/api/post/analyze":
            if job_running("side"):
                return self._send(409, {"error": "其他（生成以外的）動作還在跑，等它結束再分析"})
            JOB["side"] = PostAnalyzeJob(body.get("project", ""), body.get("video_path", ""), body.get("fcpxml_path") or None)
            return self._send(200, {"ok": True, "slot": "side"})
        if u.path == "/api/post/save":
            try:
                return self._send(200, {"ok": True, "plan": postprod.save_plan(body.get("project", ""), body.get("plan") or {})})
            except Exception as e:
                return self._send(200, {"error": str(e)})
        if u.path == "/api/post/chat":
            try:
                return self._send(200, dict(ok=True, **postprod.chat_post_plan(body.get("project", ""), body.get("message", ""))))
            except Exception as e:
                return self._send(200, {"error": str(e)})
        if u.path == "/api/post/run":
            proj = body.get("project", "")
            plan = body.get("plan") or postprod.load_plan(proj)
            if not plan:
                return self._send(400, {"error": "尚未建立後製規劃"})
            postprod.save_plan(proj, plan)
            only_id = body.get("only_id") or ""
            reroll = bool(body.get("reroll"))
            label = body.get("label") or ("全部已勾選音訊" if not only_id else only_id)
            if job_running("gpu") or QUEUE["items"] or comfy_status().get("busy"):
                if not job_running("side"):
                    JOB["side"] = PostJob(proj, plan, only_id, reroll, label, front=True)
                    return self._send(200, {"ok": True, "slot": "side", "queued": False, "cut_in": True})
                with QUEUE_LOCK:
                    QUEUE["items"].insert(0, {
                        "action": "post_gen",
                        "project": proj,
                        "only_id": only_id,
                        "reroll": reroll,
                        "label": label,
                        "queued_at": time.strftime("%H:%M:%S"),
                    })
                    _queue_save()
                return self._send(200, {"ok": True, "slot": "gpu", "queued": True, "pos": 1})
            JOB["gpu"] = PostJob(proj, plan, only_id, reroll, label)
            return self._send(200, {"ok": True, "slot": "gpu", "queued": False})
        if u.path == "/api/post/export":
            try:
                proj = body.get("project", "")
                plan = body.get("plan") or postprod.load_plan(proj)
                if plan:
                    postprod.save_plan(proj, plan)
                res = postprod.export_post(proj, plan)
                return self._send(200, {"ok": True, "result": res})
            except Exception as e:
                return self._send(200, {"error": str(e)})
        if u.path == "/api/post/fcpxml":
            try:
                proj = body.get("project", "")
                plan = body.get("plan") or postprod.load_plan(proj)
                if plan:
                    postprod.save_plan(proj, plan)
                res = postprod.export_fcpxml_only(proj, plan)
                return self._send(200, {"ok": True, "result": res})
            except Exception as e:
                return self._send(200, {"error": str(e)})
        if u.path == "/api/post/bgm_fav":
            try:
                return self._send(200, {"ok": True, "bgm_lib": postprod.save_to_bgm_library(body.get("project", ""), body.get("item") or {})})
            except Exception as e:
                return self._send(200, {"error": str(e)})
        if u.path in ("/api/post/sfx_save", "/api/post/audio_save"):
            try:
                src = Path(body.get("src", ""))
                if not src.exists() or not allowed(src):
                    return self._send(404, {"error": "找不到來源音訊檔"})
                proj = body.get("project", "")
                kind = (body.get("kind") or "sfx").strip()
                if kind == "dub":
                    dst_dir = postprod.dub_lib_dir(proj)
                elif kind == "bgm":
                    dst_dir = postprod.bgm_file_lib_dir(proj)
                else:
                    dst_dir = postprod.sfx_lib_dir()
                raw_name = (body.get("name") or src.stem).strip()
                safe = postprod._safe_name(raw_name) or src.stem
                dst = dst_dir / f"{safe}{src.suffix or '.wav'}"
                if dst.resolve() != src.resolve():
                    shutil.copy2(src, dst)
                return self._send(200, {"ok": True, "path": str(dst), "name": dst.name, "dir": str(dst_dir)})
            except Exception as e:
                return self._send(200, {"error": str(e)})
        if u.path == "/api/client/bye":
            if self.client_address[0] in ("127.0.0.1", "::1"):
                ts = time.time()
                LOCAL_PING["bye"] = ts
                threading.Timer(5.0, _check_local_bye, args=(ts,)).start()
            return self._send(200, {"ok": True})
        if u.path == "/api/server/restart":
            if job_running("gpu") and not body.get("force"):
                return self._send(200, {"error": "目前有生成任務正在跑，確定要強制重啟請再按一次", "busy": True})
            threading.Timer(0.5, _restart_server).start()
            return self._send(200, {"ok": True, "msg": "正在完全重啟網頁伺服器，約 4 秒後自動重連…"})
        if u.path == "/api/input":
            j = JOB.get(body.get("slot") or "gpu")
            if not j or not j.running:
                return self._send(409, {"error": "沒有在執行的動作"})
            j.send(str(body.get("text", "")))
            return self._send(200, {"ok": True})
        if u.path == "/api/stop":
            j = JOB.get(body.get("slot") or "gpu")
            if j:
                j.stop()
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})


PORT_FILE = HERE / "_web_port.txt"


class QuietHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        err = sys.exc_info()[1]
        if isinstance(err, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            ip = client_address[0] if isinstance(client_address, tuple) else client_address
            CLIENTS_SEEN.pop(ip, None)
            print(f"[{time.strftime('%H:%M:%S')}] 連線中斷（{ip}）：{type(err).__name__}", flush=True)
            return
        super().handle_error(request, client_address)


def bind_server():
    """Windows 會保留一些連接埠（Hyper-V／WSL），綁不上就換下一個；成功的連接埠記下來，手機網址才不會一直變"""
    global PORT
    tries = []
    try:
        tries.append(int(PORT_FILE.read_text(encoding="utf-8").strip()))
    except Exception:
        pass
    tries += [PORT, 18765, 28765, 38765, 48765, 5173, 7860, 9876]
    for p in dict.fromkeys(tries):
        try:
            srv = QuietHTTPServer(("0.0.0.0", p), H)
        except OSError as e:
            print(f"（連接埠 {p} 不能用：{e.strerror or e}，換下一個）")
            continue
        PORT = p
        try:
            PORT_FILE.write_text(str(p), encoding="utf-8")
        except Exception:
            pass
        return srv
    raise SystemExit("找不到可用的連接埠，請把這個視窗截圖給 Claude")


SERVER_REF = {"srv": None}


def _restart_server():
    print(f"[{time.strftime('%H:%M:%S')}] 收到遠端重啟指令，正在完全重啟網頁伺服器…", flush=True)
    srv = SERVER_REF.get("srv")
    if srv:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
    subprocess.Popen(
        [sys.executable, str(HERE / "h3_web.py")],
        cwd=str(HERE),
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
    )
    os._exit(0)


def main():
    _queue_load()
    threading.Thread(target=queue_worker, daemon=True).start()
    srv = bind_server()
    SERVER_REF["srv"] = srv
    print("H3 網頁功能表已啟動（這個視窗不要關）", flush=True)
    if "--open" in sys.argv:                     # 用 Edge 的 App 視窗開（像桌面程式），沒有 Edge 就用預設瀏覽器
        def _open():
            url = f"http://localhost:{PORT}"
            try:
                subprocess.Popen(["cmd", "/c", "start", "", "msedge", f"--app={url}"])
            except Exception:
                import webbrowser
                webbrowser.open(url)
        threading.Timer(1.2, _open).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
