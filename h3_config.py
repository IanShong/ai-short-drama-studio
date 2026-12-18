# -*- coding: utf-8 -*-
"""讀取 config.json（路徑、雲端 ID、金鑰位置）。

第一次使用：把 config.example.json 複製一份改名成 config.json，填入自己電腦的路徑。
config.json 已列在 .gitignore，不會被上傳。
相對路徑一律以這支程式所在的資料夾為基準。
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load():
    for name in ("config.json", "config.example.json"):
        f = HERE / name
        if f.is_file():
            return json.loads(f.read_text(encoding="utf-8"))
    return {}


CFG = _load()


def path(value):
    """把設定裡的路徑轉成絕對路徑字串；空值回傳空字串"""
    if not value:
        return ""
    p = Path(value).expanduser()
    return str(p if p.is_absolute() else HERE / p)


def get_path(key, default=""):
    return path(CFG.get(key) or default)


def get(key, default=""):
    v = CFG.get(key)
    return default if v in (None, "") else v
