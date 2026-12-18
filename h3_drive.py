# -*- coding: utf-8 -*-
"""
把素材上傳到雲端「短劇」資料夾，依專案、分類放好。每次上傳都要你在畫面上輸入 y 確認。

用法（在 cmd 裡）：
    python h3_drive.py new 老王麻將桌                     建立專案資料夾（含 角色/場景/鏡位）
    python h3_drive.py list 老王麻將桌                    列出雲端專案裡的檔案
    python h3_drive.py upload 老王麻將桌 角色 老王設定搞.jpg 小雯設定搞.jpg
    python h3_drive.py upload 老王麻將桌 鏡位 老王麻將桌_鏡02.png 老王麻將桌_鏡00.mkv

檔名規則（h3_batch.py 依檔名找素材）：
    角色：人名＋設定搞，例如 老王設定搞.jpg
    場景：檔名含「場景」，例如 麻將桌場景風格圖.png
    鏡位：專案資料夾名_鏡編號，例如 老王麻將桌_鏡02_1.png、老王麻將桌_鏡00.mkv

第一次使用前：
    pip install google-auth-oauthlib
並依說明在 GCP 建立 OAuth 用戶端，存成 OAUTH_CLIENT_FILE。第一次執行會開瀏覽器請你登入授權。
"""

# ==================== 設定區 ====================
import h3_config as _cfg
DRIVE_FOLDER_ID = _cfg.get("drive_folder_id")     # 雲端「短劇」資料夾
OAUTH_CLIENT_FILE = _cfg.get_path("oauth_client_file")
OAUTH_TOKEN_FILE = _cfg.get_path("oauth_token_file")
CATEGORIES = ["角色", "場景", "鏡位"]
# ===============================================

import mimetypes
import re
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

FOLDER_MIME = "application/vnd.google-apps.folder"
SCOPES = ["https://www.googleapis.com/auth/drive"]


def service():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    creds = None
    tok = Path(OAUTH_TOKEN_FILE)
    if tok.exists():
        creds = Credentials.from_authorized_user_file(str(tok), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        if not creds or not creds.valid:
            if not Path(OAUTH_CLIENT_FILE).exists():
                sys.exit(f"找不到 OAuth 用戶端檔案：{OAUTH_CLIENT_FILE}")
            from google_auth_oauthlib.flow import InstalledAppFlow
            print("會開啟瀏覽器，請用你的 Google 帳號登入並允許存取雲端硬碟。")
            creds = InstalledAppFlow.from_client_secrets_file(OAUTH_CLIENT_FILE, SCOPES).run_local_server(port=0)
        tok.write_text(creds.to_json(), encoding="utf-8")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def q_escape(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


def find_child(drv, parent, name, folder=None):
    q = f"'{parent}' in parents and trashed = false and name = '{q_escape(name)}'"
    if folder is True:
        q += f" and mimeType = '{FOLDER_MIME}'"
    elif folder is False:
        q += f" and mimeType != '{FOLDER_MIME}'"
    r = drv.files().list(q=q, fields="files(id,name,mimeType,size,modifiedTime)").execute().get("files", [])
    return r[0] if r else None


def ensure_folder(drv, parent, name):
    f = find_child(drv, parent, name, folder=True)
    if f:
        return f["id"], False
    f = drv.files().create(body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]},
                           fields="id").execute()
    return f["id"], True


def confirm(msg):
    if not sys.stdin.isatty():
        sys.exit("上傳需要你在畫面上親自確認，不能在背景自動執行。")
    return input(msg + "（輸入 y 確認，其他鍵取消）：").strip().lower() == "y"


def name_warning(cat, p):
    if cat == "角色" and not re.search(r"設定[搞稿檔]", p.stem):
        return "角色圖檔名建議是「人名設定搞」，例如 老王設定搞.jpg"
    if cat == "場景" and "場景" not in p.stem:
        return "場景圖檔名要含「場景」"
    if cat == "鏡位" and not re.fullmatch(r".+_鏡[\w\-]+", p.stem):
        return "鏡位檔名要是「專案資料夾名_鏡編號」，例如 老王麻將桌_鏡02_1.png、老王麻將桌_鏡00.mkv"
    return ""


def cmd_new(project):
    drv = service()
    print(f"將在雲端「短劇」建立：{project}/ " + " ".join(f"{c}/" for c in CATEGORIES))
    if not confirm("確定建立嗎？"):
        return
    pid, made = ensure_folder(drv, DRIVE_FOLDER_ID, project)
    print(("已建立 " if made else "已存在 ") + project)
    for c in CATEGORIES:
        _, made = ensure_folder(drv, pid, c)
        print(("  已建立 " if made else "  已存在 ") + c)


def cmd_list(project):
    drv = service()
    pf = find_child(drv, DRIVE_FOLDER_ID, project, folder=True)
    if not pf:
        sys.exit(f"雲端「短劇」裡沒有「{project}」")
    items = drv.files().list(q=f"'{pf['id']}' in parents and trashed = false",
                             fields="files(id,name,mimeType)", pageSize=200).execute().get("files", [])
    for f in sorted(items, key=lambda x: (x["mimeType"] != FOLDER_MIME, x["name"])):
        if f["mimeType"] == FOLDER_MIME:
            print(f"{f['name']}/")
            sub = drv.files().list(q=f"'{f['id']}' in parents and trashed = false",
                                   fields="files(name,size)", pageSize=500).execute().get("files", [])
            for x in sorted(sub, key=lambda x: x["name"]):
                print(f"   {x['name']}")
        else:
            print(f["name"])


def cmd_upload(project, cat, paths):
    from googleapiclient.http import MediaFileUpload
    files = [Path(p) for p in paths]
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        sys.exit("找不到檔案：" + "、".join(missing))
    if cat not in CATEGORIES:
        print(f"⚠ 分類「{cat}」不在預設分類 {CATEGORIES} 裡，會另外建立這個子資料夾。")
    drv = service()
    pf = find_child(drv, DRIVE_FOLDER_ID, project, folder=True)
    print(f"\n目的地：短劇/{project}/{cat}/" + ("" if pf else "（專案資料夾不存在，會一併建立）"))
    plan = []
    cat_id = None
    if pf:
        cf = find_child(drv, pf["id"], cat, folder=True)
        cat_id = cf["id"] if cf else None
    for p in files:
        exist = find_child(drv, cat_id, p.name, folder=False) if cat_id else None
        warn = name_warning(cat, p)
        plan.append((p, exist))
        size = p.stat().st_size / 1024 / 1024
        print(f"  {'覆蓋' if exist else '新增'}  {p.name}（{size:.1f} MB）" + (f"  ⚠ {warn}" if warn else ""))
    if not confirm(f"確定上傳這 {len(plan)} 個檔案嗎？"):
        print("已取消，沒有上傳任何檔案。")
        return
    if not pf:
        pid, _ = ensure_folder(drv, DRIVE_FOLDER_ID, project)
    else:
        pid = pf["id"]
    if not cat_id:
        cat_id, _ = ensure_folder(drv, pid, cat)
    for p, exist in plan:
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        media = MediaFileUpload(str(p), mimetype=mime, resumable=True, chunksize=16 << 20)
        if exist:
            drv.files().update(fileId=exist["id"], media_body=media).execute()
        else:
            drv.files().create(body={"name": p.name, "parents": [cat_id]}, media_body=media, fields="id").execute()
        print(f"  ✓ {p.name}")
    print("上傳完成。")


def main():
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] == "new":
        cmd_new(a[1])
    elif len(a) >= 2 and a[0] == "list":
        cmd_list(a[1])
    elif len(a) >= 4 and a[0] == "upload":
        cmd_upload(a[1], a[2], a[3:])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
