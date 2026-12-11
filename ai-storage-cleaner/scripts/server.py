#!/usr/bin/env python3
"""Serve the storage report with a guarded one-click safe-clean API (macOS + Windows) — v1.3.0.

Starts on 127.0.0.1 + a random port + a random per-session token, serves the
interactive report, exposes POST /action to move allowlisted paths to Trash,
open paths in Finder/Explorer, or open Trash/Recycle Bin, and exposes GET /disk
for live disk-space refresh. Stop with Ctrl+C.

Usage:
    server.py <analysis.json|storage-report.html>
    server.py --no-open <analysis.json|storage-report.html>

SAFETY MODEL — read before changing:
- Allowlist: only paths listed in this report's green/yellow items
  `trash_paths` are accepted for Trash/Recycling. Every request path is
  realpath-resolved and must exactly match the report allowlist. System roots
  and aggregate Library roots are unconditionally rejected.
- Bound to 127.0.0.1 only; every POST requires the session token; Host header
  must be 127.0.0.1 or localhost (blocks DNS-rebinding from malicious pages).
- Safety mode is always on by default: destructive actions are "trash" only
  (Finder / Recycle Bin, reversible). Hard delete is intentionally not exposed.
  The browser confirms each action before sending.
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "assets", "report_template.html")
HOME = os.path.realpath(os.path.expanduser("~"))
TOKEN = secrets.token_urlsafe(24)

DATA = {}
TPL = ""
TRASH_ALLOW = set()
OPEN_ALLOW = set()
LOG_PATH = ""

PROTECTED_TRASH_ROOTS = {
    "/", "/System", "/Library", "/usr", "/bin", "/sbin", "/private", "/Applications",
    HOME,
    os.path.realpath(os.path.join(HOME, "Library")),
    os.path.realpath(os.path.join(HOME, "Library", "Caches")),
    os.path.realpath(os.path.join(HOME, "Library", "Application Support")),
    os.path.realpath(os.path.join(HOME, "Library", "Containers")),
    os.path.realpath(os.path.join(HOME, "Library", "Group Containers")),
    os.path.realpath(os.path.join(HOME, ".cache")),
}


def expand(p):
    return os.path.realpath(os.path.expanduser(p))


def human_bytes(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit not in ("B", "KB") else f"{int(n)} {unit}"
        n /= 1024


def read_report_data(src):
    with open(src, encoding="utf-8") as f:
        text = f.read()

    stripped = text.lstrip()
    if stripped.startswith("{"):
        return json.loads(stripped)

    marker = "const DATA ="
    idx = text.find(marker)
    if idx < 0:
        raise ValueError("找不到分析数据：请传入 analysis.json，或包含 `const DATA = ...;` 的报告 HTML")
    payload = text[idx + len(marker):].lstrip()
    data, _ = json.JSONDecoder().raw_decode(payload)
    return data


def load(src):
    data = read_report_data(src)
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    trash_allow, open_allow = set(), set()
    for it in data.get("green", []):
        for p in (it.get("trash_paths") or []):
            rp = expand(p)
            if rp not in PROTECTED_TRASH_ROOTS and not rp.startswith("/Library/"):
                trash_allow.add(rp)
            open_allow.add(rp)
    for it in data.get("yellow", []):
        for p in (it.get("trash_paths") or []):
            rp = expand(p)
            if rp not in PROTECTED_TRASH_ROOTS and not rp.startswith("/Library/"):
                trash_allow.add(rp)
            open_allow.add(rp)
        if it.get("path"):
            rp = expand(it["path"])
            if os.path.exists(rp):
                open_allow.add(rp)
    for it in data.get("red", []):
        for p in (it.get("app_paths") or []):
            rp = expand(p)
            if os.path.exists(rp):
                open_allow.add(rp)
    for it in data.get("big_files", []):
        if it.get("path"):
            rp = expand(it["path"])
            if os.path.exists(rp):
                open_allow.add(rp)
    for g in data.get("duplicates", []):
        for p in (g.get("paths") or []):
            rp = expand(p)
            if os.path.exists(rp):
                open_allow.add(rp)
    for it in data.get("applications", []):
        if it.get("path"):
            rp = expand(it["path"])
            if os.path.exists(rp):
                open_allow.add(rp)
        for rel in (it.get("related_paths") or []):
            p = rel.get("path") if isinstance(rel, dict) else rel
            if p:
                rp = expand(p)
                if os.path.exists(rp):
                    open_allow.add(rp)
    return data, tpl, trash_allow, open_allow


def move_to_trash(path):
    if sys.platform == "darwin":
        _trash_macos(path)
    elif sys.platform.startswith("win"):
        _trash_windows(path)
    else:
        raise OSError("移到废纸篓仅支持 macOS / Windows")


def _trash_macos(path):
    script = 'tell application "Finder" to delete (POSIX file %s as alias)' % json.dumps(path)
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        dest = os.path.join(HOME, ".Trash",
                            os.path.basename(path.rstrip("/")) + "." + time.strftime("%H%M%S"))
        shutil.move(path, dest)


def _trash_windows(path):
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + "\x00\x00"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0:
        raise OSError("SHFileOperation failed (code %d)" % rc)


def open_trash_window():
    """Non-destructive: open Finder Trash / Windows Recycle Bin for user review."""
    if sys.platform == "darwin":
        script = 'tell application "Finder"\nopen trash\nactivate\nend tell'
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        if r.returncode != 0:
            r2 = subprocess.run(["open", os.path.join(HOME, ".Trash")], capture_output=True, text=True)
            if r2.returncode != 0:
                raise OSError((r.stderr or r2.stderr or "打开废纸篓失败").strip())
    elif sys.platform.startswith("win"):
        subprocess.run(["explorer", "shell:RecycleBinFolder"])
    else:
        raise OSError("打开废纸篓仅支持 macOS / Windows")


def live_disk_status():
    """Read-only live disk usage snapshot for the Refresh button."""
    root = (os.environ.get("SystemDrive", "C:") + "\\") if sys.platform.startswith("win") else "/"
    t, u, f = shutil.disk_usage(root)
    disks = []
    for d in (DATA.get("system", {}).get("disks") or []):
        mp = d.get("mount")
        if mp and os.path.exists(mp):
            try:
                dt, du, df = shutil.disk_usage(mp)
                disks.append({
                    "name": d.get("name"),
                    "mount": mp,
                    "total": human_bytes(dt),
                    "used": human_bytes(du),
                    "free": human_bytes(df),
                    "external": bool(d.get("external")),
                })
                continue
            except OSError:
                pass
        disks.append(d)
    return {
        "ok": True,
        "disk_total": human_bytes(t),
        "disk_used": human_bytes(u),
        "disk_free": human_bytes(f),
        "free_gb": round(f / (1024 ** 3), 2),
        "used_gb": round(u / (1024 ** 3), 2),
        "total_gb": round(t / (1024 ** 3), 2),
        "disks": disks,
        "checked_at": time.strftime("%H:%M:%S"),
    }


def init_log(src):
    base = os.path.splitext(os.path.basename(src))[0] or "storage_cleanup"
    return os.path.join("/tmp", "%s_%s_log.json" % (base, time.strftime("%Y%m%d")))


def append_log(mode, done):
    if not LOG_PATH or not done:
        return
    payload = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "actions": []}
    if os.path.exists(LOG_PATH):
        try:
            with open(LOG_PATH, encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            pass
    payload.setdefault("actions", [])
    for p in done:
        payload["actions"].append({
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": mode,
            "path": p
        })
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def read_log():
    if not LOG_PATH or not os.path.exists(LOG_PATH):
        return {"actions": []}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"actions": []}


def open_in_file_manager(path):
    target = path if os.path.isdir(path) else os.path.dirname(path)
    if sys.platform == "darwin":
        if target.rstrip("/").endswith(".app"):
            r = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r.returncode != 0:
                raise OSError((r.stderr or "open -R 失败").strip())
            return
        r = subprocess.run(["open", target], capture_output=True, text=True)
        if r.returncode != 0:
            r2 = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r2.returncode != 0:
                raise OSError((r.stderr or r2.stderr or "open 失败").strip())
    elif sys.platform.startswith("win"):
        subprocess.run(["explorer", target])
    else:
        raise OSError("打开文件夹仅支持 macOS / Windows")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _check_host(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._check_host():
            self._send(403, json.dumps({"ok": False, "error": "host 不被允许"}))
            return
        if self.path in ("/", "/index.html"):
            blob = json.dumps(DATA, ensure_ascii=False)
            cfg = json.dumps({
                "token": TOKEN,
                "endpoint": "/action",
                "logEndpoint": "/log",
                "diskEndpoint": "/disk",
                "safeMode": True,
            })
            html = TPL.replace("__REPORT_DATA__", blob).replace("__DELETE_CONFIG__", cfg)
            self._send(200, html, "text/html; charset=utf-8")
        elif self.path == "/log":
            self._send(200, json.dumps(read_log(), ensure_ascii=False))
        elif self.path == "/disk":
            try:
                self._send(200, json.dumps(live_disk_status(), ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        else:
            self._send(404, "not found", "text/plain")

    def do_POST(self):
        if self.path != "/action":
            self._send(404, json.dumps({"ok": False, "error": "not found"}))
            return
        if not self._check_host():
            self._send(403, json.dumps({"ok": False, "error": "host 不被允许"}))
            return
        n = int(self.headers.get("Content-Length", 0))
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            self._send(400, json.dumps({"ok": False, "error": "请求格式错误"}))
            return
        if req.get("token") != TOKEN:
            self._send(403, json.dumps({"ok": False, "error": "token 校验失败"}))
            return
        mode = req.get("mode")
        if mode == "open_trash":
            try:
                open_trash_window()
                self._send(200, json.dumps({"ok": True}))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}))
            return
        allow = {"trash": TRASH_ALLOW, "open": OPEN_ALLOW}.get(mode)
        if allow is None:
            self._send(400, json.dumps({"ok": False, "error": "安全模式只支持移到废纸篓/回收站或打开文件夹"}))
            return
        done = []
        for p in (req.get("paths") or []):
            rp = expand(p)
            if rp not in allow:
                self._send(403, json.dumps({"ok": False, "error": "路径不在白名单：%s" % p}))
                return
            if mode == "trash" and (rp in PROTECTED_TRASH_ROOTS or rp.startswith("/Library/")):
                self._send(403, json.dumps({"ok": False, "error": "拒绝处理系统或聚合根目录：%s" % p}))
                return
            try:
                if mode == "open":
                    open_in_file_manager(rp)
                elif not os.path.exists(rp):
                    pass
                else:
                    move_to_trash(rp)
                done.append(p)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)}))
                return
        if mode == "trash":
            append_log(mode, done)
        self._send(200, json.dumps({"ok": True, "done": done, "log": read_log()}))


def main():
    no_open = "--no-open" in sys.argv[1:]
    args = [a for a in sys.argv[1:] if a != "--no-open"]
    if not args:
        print(__doc__)
        sys.exit(1)
    global DATA, TPL, TRASH_ALLOW, OPEN_ALLOW, LOG_PATH
    src = args[0]
    DATA, TPL, TRASH_ALLOW, OPEN_ALLOW = load(src)
    LOG_PATH = init_log(src)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    print("报告服务已启动：" + url)
    print("安全清理模式：所有清理动作只会移到废纸篓/回收站，不直接删除")
    print("可移废纸篓/回收站 %d 项 | 清理日志：%s" % (len(TRASH_ALLOW), LOG_PATH))
    print("用完按 Ctrl+C 停止服务（服务关掉后按钮即失效）")
    if not no_open:
        threading.Thread(target=lambda: webbrowser.open(url), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。")


if __name__ == "__main__":
    main()
