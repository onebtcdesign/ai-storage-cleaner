#!/usr/bin/env python3
"""Read-only storage scanner (macOS + Windows) — v1.3.0.

Collects disk usage, system info, per-directory size breakdowns, app metadata
(last-used date, bundle ID, associated data), uninstalled orphan leftovers,
big single files, and duplicate candidates. Auto-detects the OS and emits one
JSON blob to stdout for AI analysis.

STRICTLY READ-ONLY: only sizes/lists/reads metadata. Never creates, moves, or
deletes anything.

Usage:
    python3 scripts/scan.py > /tmp/storage_scan.json
    python3 scripts/scan.py --quick > /tmp/storage_scan.json
    python3 scripts/scan.py --no-external > /tmp/storage_scan.json

Flags:
    --quick        Fast system-disk scan (skips external volume deep scans and
                   full-disk big-file / duplicate walks).
    --no-external  Skip scanning external volumes / non-system drives.
    --quiet        Suppress stage progress logs on stderr.
"""
import argparse
import datetime
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
QUIET = False


def log_step(msg):
    if not QUIET:
        print(f"[scan] {msg}", file=sys.stderr, flush=True)


def human(kb):
    """KB number -> human string like '12.3 GB'."""
    n = float(kb) * 1024
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit not in ("B", "KB") else f"{int(n)} {unit}"
        n /= 1024


def safe_key(name):
    return "".join(ch if ch.isalnum() else "_" for ch in name).strip("_") or "volume"


# ======================================================================
# macOS
# ======================================================================
def run(cmd, timeout=180):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def du_kb(path, timeout=180):
    """Return total size of a path in KB (macOS), or 0 on failure."""
    if not path or not os.path.exists(path):
        return 0
    out = run(["du", "-sk", path], timeout=timeout)
    m = re.match(r"\s*(\d+)", out)
    return int(m.group(1)) if m else 0


def du_children(path, min_kb=51200, limit=40):
    """Size every immediate child of `path`, sorted desc. macOS.

    One `du -k -d 1` call sizes all direct children at once (much faster than
    spawning du per child). The parent's own line is dropped; symlinked
    children are skipped.
    """
    if not os.path.isdir(path):
        return []
    try:
        os.listdir(path)
    except PermissionError:
        return [{"name": "(permission denied)", "path": path,
                 "size_kb": 0, "size_h": "?", "denied": True}]
    out = run(["du", "-k", "-d", "1", path], timeout=600)
    root = os.path.realpath(path)
    results = []
    for line in out.splitlines():
        m = re.match(r"\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        kb = int(m.group(1))
        child = m.group(2)
        if os.path.realpath(child) == root:
            continue
        if os.path.dirname(child.rstrip("/")) != path.rstrip("/"):
            continue
        if os.path.islink(child):
            continue
        if kb < min_kb:
            continue
        results.append({"name": os.path.basename(child.rstrip("/")), "path": child,
                        "size_kb": kb, "size_h": human(kb)})
    results.sort(key=lambda r: r["size_kb"], reverse=True)
    return results[:limit]


MAC_TARGETS = [
    ("home", HOME, 102400),
    ("library", os.path.join(HOME, "Library"), 51200),
    ("caches", os.path.join(HOME, "Library/Caches"), 51200),
    ("dot_cache", os.path.join(HOME, ".cache"), 51200),
    ("containers", os.path.join(HOME, "Library/Containers"), 51200),
    ("group_containers", os.path.join(HOME, "Library/Group Containers"), 51200),
    ("app_support", os.path.join(HOME, "Library/Application Support"), 51200),
    ("system_developer", "/Library/Developer", 51200),
    ("system_app_support", "/Library/Application Support", 51200),
    ("system_caches", "/Library/Caches", 51200),
    ("applications", "/Applications", 81920),
    ("downloads", os.path.join(HOME, "Downloads"), 51200),
    ("dev_caches", None, 51200),
]

# Specific, safe-to-inspect developer cache locations (avoids catching whole
# ~/.cache or ~/Library/pnpm which may contain custom runtimes or global bins).
MAC_DEV_CACHE_PATHS = [
    "~/Library/Caches/pip",
    "~/Library/Caches/uv",
    "~/.cargo/registry",
    "~/.npm",
    "~/.pnpm-store",
    "~/Library/pnpm/store",
    "~/.gradle/caches",
    "~/.m2/repository",
    "~/Library/Developer/Xcode/DerivedData",
    "~/Library/Developer/CoreSimulator",
    "~/Library/Developer/Xcode/iOS DeviceSupport",
    "~/Library/Application Support/Cursor/CachedData",
    "~/Library/Application Support/Cursor/User/globalStorage/anysphere.cursor-agent-worker",
    "~/.local/share/cursor-agent",
    "~/go/pkg",
    "~/.docker",
]


def dev_caches_macos():
    results = []
    for p in MAC_DEV_CACHE_PATHS:
        path = os.path.expanduser(p)
        if not os.path.isdir(path):
            continue
        kb = du_kb(path, timeout=180)
        if kb < 51200:
            continue
        results.append({"name": os.path.basename(path.rstrip("/")) or path,
                        "path": path, "size_kb": kb, "size_h": human(kb)})
    results.sort(key=lambda r: r["size_kb"], reverse=True)
    return results


def _read_app_plist_macos(app_path):
    """Read Info.plist for a .app bundle (or nested .app inside a folder)."""
    candidates = [os.path.join(app_path, "Contents", "Info.plist")]
    if os.path.isdir(app_path) and not app_path.endswith(".app"):
        try:
            for child in os.listdir(app_path):
                if child.endswith(".app"):
                    candidates.append(os.path.join(app_path, child, "Contents", "Info.plist"))
        except OSError:
            pass
    for plist_path in candidates:
        if os.path.isfile(plist_path):
            try:
                with open(plist_path, "rb") as f:
                    pl = plistlib.load(f)
                return {
                    "bundle_id": str(pl.get("CFBundleIdentifier") or ""),
                    "bundle_name": str(pl.get("CFBundleName") or ""),
                    "display_name": str(pl.get("CFBundleDisplayName") or pl.get("CFBundleName") or ""),
                    "version": str(pl.get("CFBundleShortVersionString") or ""),
                }
            except Exception:
                continue
    return {"bundle_id": "", "bundle_name": "", "display_name": "", "version": ""}


def _parse_last_used_macos(app_path):
    """Read kMDItemLastUsedDate via mdls -> (YYYY-MM-DD or None, days_unused or None)."""
    raw = run(["mdls", "-raw", "-name", "kMDItemLastUsedDate", app_path], timeout=10).strip()
    if not raw or raw == "(null)":
        return None, None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
    if not m:
        return None, None
    date_str = m.group(1)
    try:
        dt = datetime.date.fromisoformat(date_str)
        days = max(0, (datetime.date.today() - dt).days)
        return date_str, days
    except ValueError:
        return date_str, None


def _norm_token(s):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (s or "").lower())


def enrich_applications_macos(groups):
    """Add Info.plist metadata, last-used dates, and associated data to apps."""
    apps = groups.get("applications") or []
    # Index candidate data directories (Support, Containers, Caches, System Support)
    data_pools = []
    for gkey in ("app_support", "containers", "group_containers", "caches", "system_app_support"):
        for it in groups.get(gkey) or []:
            if it.get("denied") or not it.get("path"):
                continue
            data_pools.append((gkey, it))

    enriched = []
    for item in apps:
        path = item.get("path")
        if not path or item.get("denied"):
            enriched.append(item)
            continue
        meta = _read_app_plist_macos(path)
        last_used, days_unused = _parse_last_used_macos(path)
        app_stem = re.sub(r"\.app$", "", item.get("name", ""), flags=re.I)

        # Build match keys for this app
        bid = meta["bundle_id"].lower()
        tokens = set()
        for cand in (app_stem, meta["display_name"], meta["bundle_name"]):
            nt = _norm_token(cand)
            if len(nt) >= 3:
                tokens.add(nt)
            # Also handle common brand aliases
            if nt == "videofusionmacos":
                tokens.update({"jianyingpro", "lvpro"})
            elif nt == "wechat":
                tokens.update({"xinwechat"})
            elif nt == "googlechrome":
                tokens.update({"chrome"})
            elif nt == "lark" and "electron.lark" in bid:
                tokens.update({"larkshell", "feishu"})
            elif nt == "wpsoffice":
                tokens.update({"kingsoft", "wpsoffice"})
            elif "photoshop" in nt:
                tokens.update({"adobe"})

        related = []
        seen_rel = set()
        related_kb = 0
        for gkey, dit in data_pools:
            dpath = dit["path"]
            dname = dit.get("name", "")
            dlow = dname.lower()
            dnorm = _norm_token(dname)
            matched = False
            if bid and (dlow == bid or dlow.endswith("." + bid) or bid in dlow):
                matched = True
            elif dnorm in tokens:
                # Guard against Lark domestic (LarkShell) matching LarkSuite overseas (com.larksuite.macos.lark)
                if "larksuite" in bid and dnorm == "larkshell":
                    matched = False
                elif "electron.lark" in bid and "larksuite" in dlow:
                    matched = False
                else:
                    matched = True
            elif bid and len(bid.split(".")) >= 3:
                last_seg = _norm_token(bid.split(".")[-1])
                if len(last_seg) >= 5 and dnorm == last_seg and last_seg not in ("macos", "desktop", "client", "helper", "apple"):
                    matched = True

            if matched and dpath not in seen_rel:
                seen_rel.add(dpath)
                related.append({
                    "name": dname,
                    "path": dpath,
                    "size_kb": dit.get("size_kb", 0),
                    "size_h": dit.get("size_h", "?"),
                    "group": gkey,
                })
                related_kb += dit.get("size_kb", 0)

        # Also check Xcode's ~/Library/Developer/Xcode + /Library/Developer/CoreSimulator
        if bid == "com.apple.dt.xcode" or app_stem.lower() == "xcode":
            for extra in (
                os.path.join(HOME, "Library/Developer/Xcode"),
                os.path.join(HOME, "Library/Developer/CoreSimulator"),
                "/Library/Developer/CoreSimulator",
            ):
                if os.path.isdir(extra) and extra not in seen_rel:
                    ekb = du_kb(extra, timeout=60)
                    if ekb >= 51200:
                        seen_rel.add(extra)
                        related.append({
                            "name": os.path.basename(extra),
                            "path": extra,
                            "size_kb": ekb,
                            "size_h": human(ekb),
                            "group": "developer",
                        })
                        related_kb += ekb

        # Fallback: if Spotlight has no kMDItemLastUsedDate (common for CLI-launched
        # or auto-updated Electron apps like Cursor/Figma/Notion), infer recency
        # from the latest mtime of the app's own data directories.
        last_used_source = "spotlight" if last_used else None
        if last_used is None and related:
            latest_ts = 0.0
            for rel in related:
                rp = rel.get("path")
                if not rp:
                    continue
                try:
                    st = os.stat(rp)
                    if st.st_mtime > latest_ts:
                        latest_ts = st.st_mtime
                except OSError:
                    continue
            if latest_ts > 0:
                dt = datetime.date.fromtimestamp(latest_ts)
                last_used = dt.isoformat()
                days_unused = max(0, (datetime.date.today() - dt).days)
                last_used_source = "data_mtime"

        row = dict(item)
        row["bundle_id"] = meta["bundle_id"]
        row["display_name"] = meta["display_name"] or app_stem
        row["version"] = meta["version"]
        row["last_used"] = last_used
        row["last_used_source"] = last_used_source
        row["days_unused"] = days_unused
        row["related_paths"] = related
        row["related_kb"] = related_kb
        row["related_h"] = human(related_kb) if related_kb > 0 else ""
        row["total_kb"] = item.get("size_kb", 0) + related_kb
        row["total_h"] = human(row["total_kb"])
        enriched.append(row)

    enriched.sort(key=lambda r: r.get("total_kb", r.get("size_kb", 0)), reverse=True)
    groups["applications"] = enriched
    return enriched


# Known non-app / system / runtime folders in Application Support & Containers
# that should NOT be flagged as uninstalled-app orphans.
ORPHAN_IGNORE_TOKENS = {
    "apple", "caches", "clouddocs", "crashreporter", "dock", "fileprovider",
    "google", "icloud", "knowledge", "mobilesync", "syncservices", "addressbook",
    "callhistorydb", "callhistorytransactions", "differentialprivacy",
    "facetimelogs", "icloud", "animoji", "assistant", "billing", "cef",
    "comapplewallpaper", "antigravity", "codex", "claude", "mozilla",
    "microsoft", "jetbrains", "adobe", "tencent", "bytedance", "lark",
    "larkshell", "feishu", "wechat", "telegram", "discord", "figma", "notion",
    "obsidian", "cursor", "vscode", "code", "spotify", "1password", "iterm2",
    "homebrew", "pnpm", "npm", "pip", "uv", "raycast", "alfred", "cleanmymac",
    "clash", "flclash", "singbox", "screenstudio", "downie", "handbrake",
    "zoom", "zoomus", "keynote", "pages", "numbers", "xcode", "developer",
    "googledrive", "dropbox", "onedrive", "baidunetdisk", "adrive", "tldraw",
    "voicestudio", "grok", "grokbot", "chatgpt", "gemini", "concat",
}


def detect_orphans_macos(groups):
    """Find large dirs in ~/Library/Application Support & Containers whose app
    bundle no longer exists in /Applications, /System/Applications, or ~/Applications.
    """
    installed_tokens = set()
    installed_bids = set()
    app_dirs = [
        "/Applications",
        "/System/Applications",
        os.path.join(HOME, "Applications"),
        "/Library/Input Methods",
        os.path.join(HOME, "Library", "Input Methods"),
    ]
    for root in app_dirs:
        if not os.path.isdir(root):
            continue
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for entry_name in entries:
            if entry_name.startswith("."):
                continue
            full = os.path.join(root, entry_name)
            stem = re.sub(r"\.app$", "", entry_name, flags=re.I)
            nt = _norm_token(stem)
            if nt:
                installed_tokens.add(nt)
            if entry_name.endswith(".app") or os.path.isdir(full):
                meta = _read_app_plist_macos(full)
                if meta["bundle_id"]:
                    installed_bids.add(meta["bundle_id"].lower())
                    for seg in meta["bundle_id"].lower().split("."):
                        if len(seg) >= 4 and seg not in ("com", "org", "net", "app", "mac", "macos", "desktop", "electron"):
                            installed_tokens.add(_norm_token(seg))
                for nm in (meta["display_name"], meta["bundle_name"]):
                    if nm:
                        installed_tokens.add(_norm_token(nm))

    # Also collect CLI/tool names in ~/.codex, ~/.claude, ~/.gemini etc.
    cli_tokens = {"codex", "claude", "gemini", "antigravity", "cursor", "vscode", "code"}

    orphans = []
    for gkey in ("app_support", "containers"):
        for item in groups.get(gkey) or []:
            if item.get("denied") or not item.get("path"):
                continue
            kb = item.get("size_kb", 0)
            if kb < 102400:  # >= 100 MB
                continue
            name = item.get("name", "")
            low = name.lower()
            norm = _norm_token(name)
            # Skip Apple system bundles & UUID containers (UUIDs need manual check)
            if low.startswith("com.apple.") or re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-", low):
                continue
            if norm in ORPHAN_IGNORE_TOKENS or norm in cli_tokens:
                continue
            # Check if matched by any installed app token or bundle id
            matched = False
            if low in installed_bids:
                matched = True
            else:
                for bid in installed_bids:
                    if low == bid or low.startswith(bid + ".") or bid.startswith(low + "."):
                        matched = True
                        break
            if not matched:
                for tok in installed_tokens:
                    if len(tok) >= 4 and (tok == norm or tok in norm or norm in tok):
                        matched = True
                        break
            if not matched:
                orphans.append({
                    "name": name,
                    "path": item["path"],
                    "size_kb": kb,
                    "size_h": item.get("size_h") or human(kb),
                    "source": gkey,
                    "reason": "未在应用程序目录中找到对应软件，疑似已卸载软件的残留数据。",
                })
    orphans.sort(key=lambda x: x["size_kb"], reverse=True)
    return orphans[:20]


def safety_checks_macos():
    """Collect read-only environment guards (Xcode CLI, nvm Node versions)."""
    checks = {}
    xs = run(["xcode-select", "-p"], timeout=5).strip()
    checks["xcode_select_path"] = xs
    checks["clt_installed"] = os.path.isdir("/Library/Developer/CommandLineTools")

    nvm_root = os.path.join(HOME, ".nvm", "versions", "node")
    if os.path.isdir(nvm_root):
        default_alias = ""
        alias_file = os.path.join(HOME, ".nvm", "alias", "default")
        if os.path.isfile(alias_file):
            try:
                with open(alias_file, encoding="utf-8") as f:
                    default_alias = f.read().strip()
            except OSError:
                pass
        versions = []
        for v in sorted(os.listdir(nvm_root)):
            vp = os.path.join(nvm_root, v)
            if not os.path.isdir(vp):
                continue
            kb = du_kb(vp, timeout=30)
            nm_dir = os.path.join(vp, "lib", "node_modules")
            global_pkgs = []
            if os.path.isdir(nm_dir):
                try:
                    global_pkgs = [
                        p for p in sorted(os.listdir(nm_dir))
                        if p not in ("npm", "corepack", ".bin") and not p.startswith(".")
                    ]
                except OSError:
                    pass
            versions.append({
                "version": v,
                "path": vp,
                "size_kb": kb,
                "size_h": human(kb),
                "global_packages": global_pkgs[:20],
            })
        checks["nvm"] = {
            "default_alias": default_alias,
            "versions": versions,
        }
    return checks


def system_info_macos():
    info = {}
    info["os"] = "macOS " + run(["sw_vers", "-productVersion"]).strip()
    info["build"] = run(["sw_vers", "-buildVersion"]).strip()
    info["computer_name"] = run(["scutil", "--get", "ComputerName"]).strip() or run(["hostname"]).strip()
    arch = run(["uname", "-m"]).strip()
    brand = run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
    info["arch"] = (f"Apple Silicon (arm64){' / ' + brand if brand else ''}"
                    if arch == "arm64" else f"{arch}{' / ' + brand if brand else ''}")
    info["user"] = os.environ.get("USER", "") or run(["whoami"]).strip()
    info["home"] = HOME
    total, used, free = "?", "?", "?"
    try:
        t, u, f = shutil.disk_usage("/")
        total, used, free = human(t // 1024), human(u // 1024), human(f // 1024)
    except Exception:
        pass
    info["disk_total"], info["disk_used"], info["disk_free"] = total, used, free
    dinfo = run(["diskutil", "info", "/"])
    fs = re.search(r"File System Personality:\s*(.+)", dinfo)
    info["filesystem"] = fs.group(1).strip() if fs else "APFS"
    pm = re.search(r"Purgeable Space:\s*([\d.,]+ \w+)", dinfo)
    info["purgeable"] = pm.group(1).strip() if pm else ""
    info["disk_name"] = "Macintosh HD"
    info["disks"] = list_disks_macos(total, used, free)
    return info


def list_external_volumes_macos():
    vols = []
    root = "/Volumes"
    try:
        entries = sorted(os.listdir(root))
    except Exception:
        return vols
    for name in entries:
        mount = os.path.join(root, name)
        if os.path.islink(mount) or not os.path.isdir(mount):
            continue
        try:
            st = os.stat(mount)
            if st.st_dev == os.stat("/").st_dev:
                continue
            t, u, f = shutil.disk_usage(mount)
        except Exception:
            continue
        vols.append({
            "name": name,
            "mount": mount,
            "total": human(t // 1024),
            "used": human(u // 1024),
            "free": human(f // 1024),
            "external": True,
        })
    return vols


def list_disks_macos(total, used, free):
    disks = [{
        "name": "Macintosh HD",
        "mount": "/",
        "total": total,
        "used": used,
        "free": free,
        "external": False,
    }]
    disks.extend(list_external_volumes_macos())
    return disks


def scan_macos(quick=False, include_external=True):
    log_step("读取系统与磁盘信息...")
    system = system_info_macos()
    groups = {}
    log_step("扫描主目录、应用缓存、开发目录与系统级残留...")
    for key, path, floor in MAC_TARGETS:
        groups[key] = dev_caches_macos() if key == "dev_caches" else du_children(path, min_kb=floor)

    log_step("分析应用程序最后打开时间与关联数据...")
    enrich_applications_macos(groups)

    log_step("检测已卸载软件的孤儿残留与环境依赖...")
    orphans = detect_orphans_macos(groups)
    safety_checks = safety_checks_macos()

    external_volumes = [d for d in system.get("disks", []) if d.get("external") and d.get("mount")]
    groups["external_volumes"] = [
        {
            "name": d["name"],
            "path": d["mount"],
            "size_kb": 0,
            "size_h": d.get("used", "?"),
            "total_h": d.get("total", "?"),
            "free_h": d.get("free", "?"),
            "external": True,
        }
        for d in external_volumes
    ]
    if include_external and not quick:
        for d in external_volumes:
            log_step(f"扫描外接盘：{d['name']}...")
            groups["volume_" + safe_key(d["name"])] = du_children(d["mount"], min_kb=51200, limit=80)
    return system, groups, orphans, safety_checks


# ======================================================================
# Windows  (stdlib only: os, shutil, ctypes)
# ======================================================================
def dir_size_bytes(path):
    """Recursive size in bytes via os.scandir. Skips symlinks and unreadable."""
    total = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if e.is_symlink():
                        continue
                    if e.is_file(follow_symlinks=False):
                        total += e.stat(follow_symlinks=False).st_size
                    elif e.is_dir(follow_symlinks=False):
                        total += dir_size_bytes(e.path)
                except (PermissionError, OSError):
                    continue
    except (PermissionError, OSError):
        pass
    return total


def scandir_children(path, min_kb=51200, limit=40):
    """Size every immediate child of `path` via os.scandir. Windows."""
    if not path or not os.path.isdir(path):
        return []
    results = []
    try:
        entries = sorted(os.listdir(path))
    except PermissionError:
        return [{"name": "(permission denied)", "path": path,
                 "size_kb": 0, "size_h": "?", "denied": True}]
    for name in entries:
        child = os.path.join(path, name)
        if os.path.islink(child):
            continue
        try:
            kb = (os.path.getsize(child) if os.path.isfile(child)
                  else dir_size_bytes(child)) // 1024
        except (PermissionError, OSError):
            continue
        if kb < min_kb:
            continue
        results.append({"name": name, "path": child, "size_kb": kb, "size_h": human(kb)})
    results.sort(key=lambda r: r["size_kb"], reverse=True)
    return results[:limit]


def list_drives_windows():
    drives = []
    import string
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if os.path.exists(root):
            try:
                t, u, f = shutil.disk_usage(root)
                drives.append({"name": root, "mount": root, "total": human(t // 1024),
                               "used": human(u // 1024), "free": human(f // 1024),
                               "external": root.upper() != os.environ.get("SystemDrive", "C:").upper() + "\\"})
            except Exception:
                continue
    return drives


def system_info_windows():
    import platform
    info = {}
    info["os"] = platform.system() + " " + platform.release()
    info["build"] = platform.version()
    info["computer_name"] = platform.node()
    info["arch"] = os.environ.get("PROCESSOR_ARCHITECTURE", platform.machine())
    info["user"] = os.environ.get("USERNAME", "")
    info["home"] = os.environ.get("USERPROFILE", HOME)
    sysdrive = os.environ.get("SystemDrive", "C:") + "\\"
    total, used, free = "?", "?", "?"
    try:
        t, u, f = shutil.disk_usage(sysdrive)
        total, used, free = human(t // 1024), human(u // 1024), human(f // 1024)
    except Exception:
        pass
    info["disk_total"], info["disk_used"], info["disk_free"] = total, used, free
    info["filesystem"] = "NTFS"
    info["purgeable"] = ""
    info["disk_name"] = sysdrive
    info["disks"] = list_drives_windows()
    return info


def scan_windows(quick=False, include_external=True):
    log_step("读取 Windows 系统与磁盘信息...")
    system = system_info_windows()
    profile = os.environ.get("USERPROFILE", HOME)
    local = os.environ.get("LOCALAPPDATA", os.path.join(profile, "AppData", "Local"))
    roaming = os.environ.get("APPDATA", os.path.join(profile, "AppData", "Roaming"))
    targets = [
        ("user_profile", profile, 102400),
        ("appdata_local", local, 51200),
        ("appdata_roaming", roaming, 51200),
        ("temp", os.environ.get("TEMP", os.path.join(local, "Temp")), 51200),
        ("downloads", os.path.join(profile, "Downloads"), 51200),
        ("program_files", os.environ.get("ProgramFiles", r"C:\Program Files"), 102400),
        ("program_files_x86", os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), 102400),
    ]
    groups = {}
    for key, path, floor in targets:
        groups[key] = scandir_children(path, min_kb=floor)

    # Merge program_files into applications ranking for Windows UI parity
    apps = list(groups.get("program_files") or []) + list(groups.get("program_files_x86") or [])
    apps.sort(key=lambda r: r.get("size_kb", 0), reverse=True)
    groups["applications"] = apps[:40]

    dev_paths = [
        os.path.join(profile, ".npm"),
        os.path.join(profile, ".gradle", "caches"),
        os.path.join(profile, ".m2", "repository"),
        os.path.join(profile, ".nuget", "packages"),
        os.path.join(profile, ".cargo", "registry"),
        os.path.join(local, "pip", "Cache"),
        os.path.join(local, "Yarn"),
        os.path.join(local, "uv"),
        os.path.join(local, "pnpm", "store"),
        os.path.join(local, "ms-playwright"),
        os.path.join(local, "go-build"),
    ]
    dev = []
    for path in dev_paths:
        if not os.path.isdir(path):
            continue
        try:
            kb = dir_size_bytes(path) // 1024
        except (PermissionError, OSError):
            continue
        if kb < 51200:
            continue
        dev.append({"name": os.path.basename(path.rstrip("\\/")) or path,
                    "path": path, "size_kb": kb, "size_h": human(kb)})
    dev.sort(key=lambda r: r["size_kb"], reverse=True)
    groups["dev_caches"] = dev
    drives = [d for d in system.get("disks", []) if d.get("external")]
    groups["external_volumes"] = [
        {
            "name": d["name"],
            "path": d["mount"],
            "size_kb": 0,
            "size_h": d.get("used", "?"),
            "total_h": d.get("total", "?"),
            "free_h": d.get("free", "?"),
            "external": True,
        }
        for d in drives
    ]
    if include_external and not quick:
        for d in drives:
            log_step(f"扫描其他盘符：{d['name']}...")
            groups["volume_" + safe_key(d["name"])] = scandir_children(d["mount"], min_kb=51200, limit=80)
    return system, groups, [], {}


# ======================================================================
# Big single files + duplicate detection (cross-platform)
# ======================================================================
BIG_FILE_MIN_KB = 51200
BIG_FILE_TOP = 40
DUP_MIN_KB = 51200
DUP_MAX_GROUPS = 40


def _file_ext(path):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    return ext or "(no ext)"


def find_big_files_macos(roots, min_kb=BIG_FILE_MIN_KB):
    seen, out = set(), []
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        log_step(f"扫描大文件：{root}...")
        res = run(["find", "-x", root, "-type", "f", "-size", "+%dk" % min_kb], timeout=600)
        for path in res.splitlines():
            if not path or path in seen:
                continue
            seen.add(path)
            try:
                if os.path.islink(path):
                    continue
                kb = os.path.getsize(path) // 1024
            except OSError:
                continue
            if kb < min_kb:
                continue
            out.append({"name": os.path.basename(path), "path": path,
                        "size_kb": kb, "size_h": human(kb), "ext": _file_ext(path)})
    out.sort(key=lambda r: r["size_kb"], reverse=True)
    return out


def walk_big_files(roots, min_kb=BIG_FILE_MIN_KB):
    seen, out = set(), []
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        log_step(f"扫描大文件：{root}...")
        for dirpath, _dirs, filenames in os.walk(root):
            for name in filenames:
                p = os.path.join(dirpath, name)
                if p in seen:
                    continue
                try:
                    if os.path.islink(p):
                        continue
                    kb = os.path.getsize(p) // 1024
                except OSError:
                    continue
                if kb < min_kb:
                    continue
                seen.add(p)
                out.append({"name": name, "path": p, "size_kb": kb,
                            "size_h": human(kb), "ext": _file_ext(p)})
    out.sort(key=lambda r: r["size_kb"], reverse=True)
    return out


def _chunk_hash(path, size_bytes, chunk=262144):
    h = hashlib.sha1()
    h.update(str(size_bytes).encode())
    try:
        with open(path, "rb") as f:
            h.update(f.read(chunk))
            if size_bytes > chunk * 2:
                f.seek(-chunk, os.SEEK_END)
                h.update(f.read(chunk))
    except OSError:
        return None
    return h.hexdigest()


def find_duplicates(big_files, min_kb=DUP_MIN_KB, max_groups=DUP_MAX_GROUPS):
    by_size = {}
    for f in big_files:
        if f["size_kb"] < min_kb:
            continue
        by_size.setdefault(f["size_kb"], []).append(f)
    groups = []
    for size_kb, files in by_size.items():
        if len(files) < 2:
            continue
        by_hash = {}
        for f in files:
            digest = _chunk_hash(f["path"], size_kb * 1024)
            if digest is None:
                continue
            by_hash.setdefault(digest, []).append(f["path"])
        for paths in by_hash.values():
            if len(paths) < 2:
                continue
            wasted_kb = size_kb * (len(paths) - 1)
            groups.append({
                "size_kb": size_kb, "size_h": human(size_kb),
                "count": len(paths), "wasted_kb": wasted_kb,
                "wasted_h": human(wasted_kb), "paths": sorted(paths),
            })
    groups.sort(key=lambda g: g["wasted_kb"], reverse=True)
    return groups[:max_groups]


def big_file_roots(system, include_external=True):
    roots = [HOME]
    if include_external:
        for d in system.get("disks", []):
            if d.get("external") and d.get("mount"):
                roots.append(d["mount"])
    return roots


def main():
    global QUIET
    parser = argparse.ArgumentParser(description="Read-only storage scanner (macOS + Windows)")
    parser.add_argument("--quick", action="store_true",
                        help="Fast system-disk scan (skip external deep scan & full-disk big-file walk)")
    parser.add_argument("--no-external", action="store_true",
                        help="Skip external volumes / non-system drives")
    parser.add_argument("--quiet", action="store_true",
                        help="Suppress progress logs on stderr")
    args = parser.parse_args()
    QUIET = args.quiet
    include_external = not args.no_external

    started = time.time()
    if sys.platform == "darwin":
        system, groups, orphans, safety_checks = scan_macos(
            quick=args.quick, include_external=include_external
        )
        big_files = [] if args.quick else find_big_files_macos(
            big_file_roots(system, include_external=include_external)
        )
    elif sys.platform.startswith("win"):
        system, groups, orphans, safety_checks = scan_windows(
            quick=args.quick, include_external=include_external
        )
        big_files = [] if args.quick else walk_big_files(
            big_file_roots(system, include_external=include_external)
        )
    else:
        print(json.dumps({"error": "unsupported_platform", "platform": sys.platform,
                          "message": "scan.py supports macOS and Windows only."},
                         ensure_ascii=False))
        return

    duplicates = [] if args.quick else find_duplicates(big_files)
    elapsed = round(time.time() - started, 1)
    log_step(f"扫描完成，耗时 {elapsed}s。")
    data = {
        "version": "1.3.0",
        "scan_mode": "quick" if args.quick else "full",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "system": system,
        "groups": groups,
        "orphans": orphans,
        "safety_checks": safety_checks,
        "big_files": big_files[:BIG_FILE_TOP],
        "duplicates": duplicates,
        "scan_seconds": elapsed,
    }
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
