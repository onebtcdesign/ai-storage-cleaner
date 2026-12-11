#!/usr/bin/env python3
"""Turn scan.py JSON into an interactive report analysis JSON (v1.3.0).

This is the heuristic "agent brain" for ai-storage-cleaner. It does not delete
anything. It classifies scan results into green/yellow/red cleanup decisions,
deduplicates nested parent/child paths, scopes system-disk tier_stats cleanly,
surfaces uninstalled-app orphans, and generates copyable clean-uninstall
commands for apps.

Usage:
    python3 scripts/analyze.py /tmp/storage_scan.json /tmp/storage_analysis.json
"""
import json
import os
import re
import shlex
import sys
import time


def parse_gb(text):
    if text is None:
        return 0.0
    m = re.search(r"([\d.]+)\s*(TB|GB|MB|KB|B)?", str(text), re.I)
    if not m:
        return 0.0
    value = float(m.group(1))
    unit = (m.group(2) or "GB").upper()
    if unit == "TB":
        return value * 1024
    if unit == "MB":
        return value / 1024
    if unit == "KB":
        return value / 1024 / 1024
    if unit == "B":
        return value / 1024 / 1024 / 1024
    return value


def gb_from_item(item):
    if item.get("size_kb"):
        return float(item["size_kb"]) / 1024 / 1024
    return parse_gb(item.get("size_h") or item.get("size"))


def size_label(gb):
    if gb >= 1024:
        return "约 %.1f TB" % (gb / 1024)
    if gb >= 1:
        return "约 %.1f GB" % gb
    return "约 %.0f MB" % (gb * 1024)


def clean_name(path):
    return os.path.basename(path.rstrip("/\\")) or path


def norm_path(path):
    if not path:
        return ""
    return os.path.realpath(os.path.expanduser(path))


def is_descendant(child, parent):
    """Return True if `child` is strictly inside `parent`."""
    if not child or not parent or child == parent:
        return False
    p = parent.rstrip("/\\")
    c = child.rstrip("/\\")
    if not p:
        return False
    return c.startswith(p + "/") or c.startswith(p + "\\")


def is_external_path(path, system):
    rp = norm_path(path)
    for d in (system.get("disks") or []):
        if d.get("external") and d.get("mount"):
            mp = norm_path(d["mount"])
            if rp == mp or is_descendant(rp, mp):
                return True
    return rp.startswith("/Volumes/")


def is_system_root_path(path):
    rp = norm_path(path)
    return rp.startswith("/Library/") or rp.startswith("/System/")


def aggregate_roots(system):
    """Container root dirs that must NEVER appear as standalone cleanup entries."""
    home = norm_path(system.get("home") or os.path.expanduser("~"))
    roots = {
        home,
        os.path.join(home, "Library"),
        os.path.join(home, "Library", "Caches"),
        os.path.join(home, "Library", "Application Support"),
        os.path.join(home, "Library", "Containers"),
        os.path.join(home, "Library", "Group Containers"),
        os.path.join(home, "Library", "Developer"),
        os.path.join(home, "Library", "pnpm"),
        os.path.join(home, ".cache"),
        "/Library",
        "/Library/Caches",
        "/Library/Developer",
        "/Library/Application Support",
        "/Applications",
    }
    return {norm_path(r) for r in roots}


def drop_nested_parents(items, path_key="path"):
    """If both a parent dir and one or more of its child dirs exist in `items`,
    drop the parent so we keep finer-grained items and avoid double counting.
    """
    normed = [(i, norm_path(it.get(path_key, ""))) for i, it in enumerate(items)]
    drop_idx = set()
    for i, pi in normed:
        if not pi:
            continue
        for j, pj in normed:
            if i == j or not pj:
                continue
            if is_descendant(pj, pi):
                drop_idx.add(i)
                break
    return [it for i, it in enumerate(items) if i not in drop_idx]


def entry(name, path, gb, level="light", procs=None, commands=None, paths=None, tag=None):
    paths = paths or [path]
    obj = {
        "name": name,
        "path": path,
        "size_estimate": size_label(gb),
        "cleanup_level": level,
        "kill_processes": procs or [],
        "trash_paths": paths,
        "commands": commands or [{"label": "查看大小", "cmd": "du -sh %s" % shlex.quote(path)}],
    }
    if tag:
        obj["tag"] = tag
    return obj


def yellow(name, path, gb, profile, manual, disposal, risk, level="medium",
           trash_paths=None, open_note=None, tag=None):
    item = {
        "name": name,
        "path": path,
        "size": size_label(gb),
        "cleanup_level": level,
        "content_profile": profile,
        "why_manual": manual,
        "disposal": disposal,
        "risk": risk,
    }
    if trash_paths:
        item["trash_paths"] = trash_paths
    if open_note:
        item["open_note"] = open_note
    if tag:
        item["tag"] = tag
    return item


# Caches that belong to macOS core services or actively running tools — skip auto-green.
SKIP_GREEN_BASENAMES = {
    "geoservices", "cloudkit", "com.apple.bird", "com.apple.spotlight",
    "com.apple.helpd", "com.apple.nsurlsessiond", "com.apple.containermanagerd",
    "com.apple.siri", "siritts", "com.apple.cache_delete",
    "com.google.antigravity", "antigravity",
}


def is_cache_path(path):
    p = path.lower()
    words = (
        "cache", "caches", "缓存", "temporary", "temp", ".tmp",
        "deriveddata", "coresimulator", "ios devicesupport",
        "node-gyp", "typescript", ".npm", ".pnpm-store", "pnpm/store",
        ".gradle", ".m2", "homebrew", "cacheddata", "cursor-agent-worker",
        "cursor-agent", "notion-updater", "binance-updater", "puppeteer",
        "ms-playwright", "huggingface", "codex-runtimes",
    )
    return any(w in p for w in words)


def is_installer(path):
    return os.path.splitext(path.lower())[1] in (".dmg", ".pkg", ".zip", ".rar", ".7z", ".iso")


def infer_process(path):
    """Accurately map a cache path to the process that should be closed first."""
    p = path.lower()
    base = clean_name(path).lower()
    if "iterm2" in base or "googlecode.iterm2" in p:
        return ["iTerm2"]
    if "geminimacos" in p:
        return ["Gemini"]
    if "antigravity" in p:
        return ["Antigravity"]
    if "caches/google" in p or "google/chrome" in p or "/chrome/" in p:
        return ["Google Chrome"]
    if "spotify" in p:
        return ["Spotify"]
    if "telegram" in p:
        return ["Telegram"]
    if "adobe" in p or "after effects" in p:
        return ["Adobe apps"]
    if "larkshell" in p or "lark" in base:
        return ["Lark"]
    if "cursor" in p:
        return ["Cursor"]
    if "codex" in p:
        return ["Codex"]
    if "notion" in p:
        return ["Notion"]
    if "coresimulator" in p:
        return ["Xcode", "Simulator"]
    if "xcode" in p or "deriveddata" in p or "devicesupport" in p:
        return ["Xcode"]
    if "jianying" in p:
        return ["JianyingPro", "CapCut"]
    return []


def friendly_green_label(path, external=False):
    p = path.lower()
    base = clean_name(path)
    if is_installer(path):
        return "安装包/压缩包：%s" % base
    if external:
        return "外接盘缓存：%s" % base
    mapping = [
        ("/.cache/uv", "uv Python 包缓存"),
        ("/.npm", "npm 包与 npx 缓存"),
        ("/pnpm/store", "pnpm 全局依赖缓存（store）"),
        ("/caches/pnpm", "pnpm 缓存目录"),
        ("ios devicesupport", "Xcode iOS 真机调试符号（DeviceSupport）"),
        ("coresimulator", "Xcode CoreSimulator 模拟器数据"),
        ("deriveddata", "Xcode DerivedData 编译产物缓存"),
        ("anysphere.cursor-agent-worker", "Cursor 旧版 Agent CLI 残留"),
        ("cursor/cacheddata", "Cursor 字节码缓存（CachedData）"),
        ("cursor-agent", "Cursor Agent CLI 缓存"),
        ("/caches/google", "Google Chrome 浏览器缓存"),
        ("/caches/codex", "Codex 应用缓存"),
        ("codex-runtimes", "Codex 运行时缓存"),
        ("com.spotify.client", "Spotify 媒体播放缓存"),
        ("/caches/larkshell", "飞书 / Lark 缓存"),
        ("swiftui.drag", "SwiftUI 拖拽临时缓存"),
        ("huggingface", "HuggingFace 模型缓存"),
        ("puppeteer", "Puppeteer 浏览器缓存"),
        ("ms-playwright", "Playwright 浏览器缓存"),
        ("/caches/homebrew", "Homebrew 下载缓存"),
        ("/caches/node-gyp", "node-gyp 编译缓存"),
        ("/caches/typescript", "TypeScript 语言服务缓存"),
        ("notion-updater", "Notion 更新器缓存"),
        ("com.googlecode.iterm2", "iTerm2 缓存"),
        ("com.google.geminimacos", "Gemini 桌面端缓存"),
    ]
    for needle, label in mapping:
        if needle in p:
            return label
    return "缓存/临时文件：%s" % base


def group_items(scan):
    for group, items in (scan.get("groups") or {}).items():
        for item in items or []:
            yield group, item


def build_green(scan, system, agg_roots):
    greens = []
    seen = set()
    # Skip user-custom runtimes under ~/.cache unless recognized as standard cache
    custom_dot_cache_allow = {
        "uv", "pip", "huggingface", "puppeteer", "ms-playwright",
        "codex-runtimes", "node", "yarn", "pnpm", "go-build", "pre-commit",
        "torch", "whisper", "matplotlib", "fontconfig", "clip",
    }

    for group, item in group_items(scan):
        path = item.get("path")
        if not path or item.get("denied"):
            continue
        rp = norm_path(path)
        if rp in agg_roots or is_system_root_path(rp):
            continue
        gb = gb_from_item(item)
        if gb < 0.08:
            continue
        base_low = clean_name(path).lower()
        if base_low in SKIP_GREEN_BASENAMES:
            continue
        if group == "dot_cache" and base_low not in custom_dot_cache_allow:
            continue

        external = group.startswith("volume_") or is_external_path(rp, system)
        if group in ("caches", "dot_cache", "dev_caches") or is_cache_path(path) or is_installer(path):
            if any(x in path.lower() for x in (
                "application support/google/chrome/profile",
                "xwechat_files",
                "optguideondevicemodel",
                "vm_bundles",
            )):
                continue
            if rp in seen:
                continue
            seen.add(rp)
            greens.append(entry(
                friendly_green_label(path, external=external),
                path,
                gb,
                level="light",
                procs=infer_process(path),
                commands=[{"label": "查看大小", "cmd": "du -sh %s" % shlex.quote(path)}],
                tag="外接盘" if external else None,
            ))

    greens = drop_nested_parents(greens, path_key="path")
    greens.sort(key=lambda x: parse_gb(x.get("size_estimate")), reverse=True)
    return greens[:28]


def build_yellow(scan, system, green_paths, agg_roots):
    yellows = []
    important_groups = (
        "app_support", "containers", "group_containers",
        "documents", "movies", "home",
        "system_developer", "system_app_support",
    )
    green_roots = {norm_path(p) for p in green_paths}
    seen = set()

    # 1. Surface uninstalled-app orphans first (high-value actionable items)
    for orph in (scan.get("orphans") or []):
        path = orph.get("path")
        if not path:
            continue
        rp = norm_path(path)
        if rp in green_roots or rp in seen or rp in agg_roots:
            continue
        gb = gb_from_item(orph)
        if gb < 0.1:
            continue
        seen.add(rp)
        yellows.append(yellow(
            "疑似已卸载软件残留：%s" % (orph.get("name") or clean_name(path)),
            path,
            gb,
            orph.get("reason") or "未在应用程序目录中找到对应软件。",
            "请确认该软件确已卸载且无需保留历史数据。",
            "确认无用后可直接移到废纸篓释放空间。",
            "若该软件装在非标准路径或为命令行工具，删除可能丢失配置。",
            level="medium",
            trash_paths=[path] if not is_system_root_path(rp) else None,
            tag="已卸载残留",
        ))

    # 2. Scan main groups + system-level developer/app_support + external volumes
    for group, item in group_items(scan):
        path = item.get("path")
        if not path or item.get("denied"):
            continue
        rp = norm_path(path)
        if rp in green_roots or rp in seen or rp in agg_roots:
            continue
        # Skip if already nested inside a green path
        if any(is_descendant(rp, g) for g in green_roots):
            continue
        gb = gb_from_item(item)
        if gb < 1.0:
            continue
        p = path.lower()
        base = clean_name(path)

        if group.startswith("volume_"):
            if is_cache_path(path) or is_installer(path):
                continue
            seen.add(rp)
            yellows.append(yellow(
                "外接盘大目录：%s" % base,
                path,
                gb,
                "外接盘素材、导出成片、旧项目或归档备份。",
                "需要确认是否仍在使用或已有备份。",
                "先在访达打开核对，确认不用再移到废纸篓。",
                "删除未备份的原始素材不可恢复。",
                level="medium",
                trash_paths=[path],
                open_note="优先排查重复导出、剪辑转码缓存和旧年份归档。",
                tag="外接盘",
            ))
        elif group in ("system_developer", "system_app_support"):
            # Skip CommandLineTools — critical for git/python3!
            if "commandlinetools" in p:
                continue
            seen.add(rp)
            yellows.append(yellow(
                "系统级应用/开发目录：%s" % base,
                path,
                gb,
                "位于 /Library 的系统级大目录（如模拟器运行时或大型套件共享数据）。",
                "需要管理员权限处理，请先确认对应软件是否已卸载。",
                "确认不再需要后，用管理员权限在终端或系统设置中清理。",
                "系统级目录请勿误删正在使用的开发工具链（如 CommandLineTools）。",
                level="medium",
                open_note="属于 /Library 系统级目录，不支持网页直接移废纸篓。",
                tag="系统级",
            ))
        elif group in important_groups:
            # Skip home dotfiles that are small or already split into sub-items
            if base.lower() in (".nvm", ".local"):
                continue
            seen.add(rp)
            if "chrome" in p or (group == "app_support" and base.lower() == "google"):
                name = "Google / Chrome 本地数据"
                profile = "浏览器 Profile、扩展数据，以及可能存在的数 GB 端侧 AI 模型权重。"
                disposal = "优先在 Chrome 设置里清理浏览数据或移除不用的旧 Profile。"
                open_note = "浏览器内部目录结构，不建议整包手删。"
            elif "xinwechat" in p or "wechat" in p:
                name = "微信本地数据：%s" % base
                profile = "聊天记录、图片、视频和工作文件。"
                disposal = "优先打开微信 > 设置 > 通用 > 存储空间清理缓存与大视频。"
                open_note = "微信加密/散列目录，请用微信内置存储空间管理。"
            elif "telegram" in p:
                name = "Telegram 本地数据：%s" % base
                profile = "聊天媒体缓存、视频与本地索引数据库。"
                disposal = "优先打开 Telegram > 设置 > 数据与存储 > Storage Usage 一键清理。"
                open_note = "沙盒内部格式，建议在 Telegram 客户端内清理。"
            elif group == "app_support" and base.lower() == "claude":
                name = "Claude 桌面端数据（含虚拟机镜像）"
                profile = "可能包含 10 GB+ 的本地沙盒虚拟机镜像（vm_bundles/rootfs.img）。"
                disposal = "若长期不用 Claude 桌面端沙盒，退出后可清理 vm_bundles 或整套卸载。"
                open_note = "不影响云端对话记录，也不影响 ~/.claude CLI 配置。"
            elif group == "app_support" and base.lower() == "cursor":
                name = "Cursor 用户数据与配置"
                profile = "包含 state.vscdb 对话数据库及扩展数据（旧版 Agent 缓存已在绿灯单独列出）。"
                disposal = "打开核对，避免误删对话数据库 state.vscdb。"
                open_note = None
            elif base.lower() == "documents":
                name = "本机文档与工作项目（Documents）"
                profile = "个人文档、代码项目、依赖目录或本地 AI 模型。"
                disposal = "打开排查旧项目的 node_modules / .venv 或归档到外接盘。"
                open_note = None
            elif base.lower() == "movies":
                name = "本机视频与剪辑工程（Movies）"
                profile = "剪映/FCPX 等视频工程草稿、代理缓存或录屏文件。"
                disposal = "确认已导出的完结工程可迁移到外接盘或清理代理缓存。"
                open_note = None
            else:
                name = "需确认的大目录：%s" % base
                profile = "包含应用本地数据、离线缓存或个人项目文件。"
                disposal = "先在访达打开确认内容再决定是否清理。"
                open_note = None

            yellows.append(yellow(
                name,
                path,
                gb,
                profile,
                "包含用户数据或应用托管配置。",
                disposal,
                "整包删除可能丢失本地数据或登录态。",
                level="medium",
                open_note=open_note,
            ))

    yellows = drop_nested_parents(yellows, path_key="path")
    # Also ensure no yellow item wraps a green item with almost the same size?
    # Keep yellow items like Documents/Cursor if they have substantial non-green user data,
    # only drop exact overlaps (already handled by green_roots).
    yellows.sort(key=lambda x: parse_gb(x.get("size")), reverse=True)
    return yellows[:30]


def usage_badge_for_app(last_used, days_unused):
    if last_used is None:
        return "从未打开", "idle"
    if days_unused is not None and days_unused >= 365:
        return "超 1 年未用", "stale"
    if days_unused is not None and days_unused >= 90:
        return "超 90 天未用", "warn"
    if days_unused is not None and days_unused >= 30:
        return "%d 天未用" % days_unused, "muted"
    return "近期使用", "active"


def build_uninstall_cmd(app_item, safety_checks):
    """Build a read-only, copyable clean-uninstall command for an app."""
    path = app_item.get("path", "")
    bid = (app_item.get("bundle_id") or "").lower()
    name = app_item.get("name") or clean_name(path)
    lines = []
    # Guard Xcode uninstall with CommandLineTools check
    if bid == "com.apple.dt.xcode" or name.lower() == "xcode.app":
        xs = (safety_checks or {}).get("xcode_select_path", "")
        clt = (safety_checks or {}).get("clt_installed", False)
        if "xcode.app" in xs.lower():
            if clt:
                lines.append("# 1. 先切换 CommandLineTools，避免卸载 Xcode 后 git / python3 报错")
                lines.append("sudo xcode-select --switch /Library/Developer/CommandLineTools")
            else:
                lines.append("# 1. 请先安装独立 CommandLineTools，再卸载 Xcode")
                lines.append("xcode-select --install")
    paths = [path]
    for rel in (app_item.get("related_paths") or []):
        rp = rel.get("path")
        if rp and rp not in paths:
            paths.append(rp)
    need_sudo = any(p.startswith("/Library/") or p.startswith("/Applications/") for p in paths)
    prefix = "sudo rm -rf" if need_sudo else "rm -rf"
    quoted = " \\\n  ".join(shlex.quote(p) for p in paths)
    lines.append("# 请确认不再需要以下应用本体及关联数据后再在终端执行：")
    lines.append("%s \\\n  %s" % (prefix, quoted))
    return "\n".join(lines)


def build_applications(scan, safety_checks, limit=45):
    out = []
    for item in (scan.get("groups") or {}).get("applications") or []:
        path = item.get("path")
        if not path or item.get("denied"):
            continue
        gb = gb_from_item(item)
        if gb <= 0:
            continue
        rel_kb = item.get("related_kb", 0) or 0
        rel_gb = float(rel_kb) / 1024 / 1024
        tot_gb = gb + rel_gb
        badge_text, badge_tone = usage_badge_for_app(item.get("last_used"), item.get("days_unused"))
        out.append({
            "name": item.get("name") or clean_name(path),
            "display_name": item.get("display_name") or item.get("name") or clean_name(path),
            "bundle_id": item.get("bundle_id") or "",
            "path": path,
            "size": size_label(gb),
            "data_size": size_label(rel_gb) if rel_gb >= 0.05 else "",
            "total_size": size_label(tot_gb),
            "last_used": item.get("last_used"),
            "days_unused": item.get("days_unused"),
            "usage_badge": badge_text,
            "usage_tone": badge_tone,
            "related_paths": item.get("related_paths") or [],
            "uninstall_cmd": build_uninstall_cmd(item, safety_checks),
            "kind": "应用程序",
            "_sort_gb": tot_gb,
        })
    out.sort(key=lambda x: x["_sort_gb"], reverse=True)
    for item in out:
        item.pop("_sort_gb", None)
    return out[:limit]


def build_red(scan, applications):
    """Build actionable Red items: duplicate/parallel apps + stale/heavy apps."""
    reds = []
    used_paths = set()

    # 1. Detect duplicate / parallel app pairs
    by_name = {a["name"].lower(): a for a in applications}
    duplicate_pairs = [
        ("lark.app", "larksuite.app", "并行安装的飞书客户端（国内版 Feishu + 海外版 LarkSuite）"),
        ("antigravity.app", "antigravity ide.app", "并行安装的 Antigravity 客户端（App + IDE）"),
    ]
    for a_key, b_key, title in duplicate_pairs:
        if a_key in by_name and b_key in by_name:
            a, b = by_name[a_key], by_name[b_key]
            sz = parse_gb(a["size"]) + parse_gb(b["size"])
            used_paths.update({a["path"], b["path"]})
            reds.append({
                "name": title,
                "path": "%s & %s" % (a["name"], b["name"]),
                "size": size_label(sz),
                "cleanup_level": "deep",
                "why_keep": "同时安装了两个相似版本，请先通过 Info.plist 或打开确认哪一个在用，仅保留主力版本。",
                "indirect_release": "在访达「应用程序」中正规卸载不用的那一个，再清理其对应数据目录。",
                "auto_reclaim": "卸载后可释放本体及对应容器数据。",
                "app_paths": [a["path"], b["path"]],
            })

    # 2. Stale / never-used apps (>= 90 days unused or never opened, >= 200 MB)
    stale = [
        a for a in applications
        if a["path"] not in used_paths
        and a.get("usage_tone") in ("stale", "warn", "idle")
        and parse_gb(a.get("size")) >= 0.2
    ]
    if stale:
        stale_gb = sum(parse_gb(a["size"]) for a in stale[:12])
        names = " / ".join(a["name"].replace(".app", "") for a in stale[:5])
        reds.append({
            "name": "长期未打开的应用候选（%s 等 %d 个）" % (names, len(stale[:12])),
            "path": "/Applications",
            "size": size_label(stale_gb),
            "cleanup_level": "deep",
            "why_keep": "系统记录这些应用超过 90 天未打开或从未打开，但应用本体建议先确认再正规卸载。",
            "indirect_release": "前往「应用程序」页签查看每个应用的最后使用时间与关联数据，使用「彻底卸载命令」或在访达卸载。",
            "auto_reclaim": "连同关联 Application Support / Containers 一并清理可释放更多空间。",
            "app_paths": [a["path"] for a in stale[:12]],
        })
        used_paths.update(a["path"] for a in stale[:12])

    # 3. Remaining large apps (>= 1.0 GB)
    heavy = [
        a for a in applications
        if a["path"] not in used_paths and parse_gb(a.get("size")) >= 1.0
    ]
    if heavy:
        heavy_gb = sum(parse_gb(a["size"]) for a in heavy[:8])
        names = " / ".join(a["name"].replace(".app", "") for a in heavy[:4])
        reds.append({
            "name": "大型专业应用本体（%s）" % names,
            "path": "/Applications",
            "size": size_label(heavy_gb),
            "cleanup_level": "deep",
            "why_keep": "大型生产力软件本体，若近期仍在使用请保留；卸载 Xcode 前务必先切换 CommandLineTools。",
            "indirect_release": "通过访达、启动台或官方卸载器处理；可在「应用程序」页签复制彻底卸载命令。",
            "auto_reclaim": "卸载大型开发/设计套件后记得同步排查 /Library/ 下的系统级残留。",
            "app_paths": [a["path"] for a in heavy[:8]],
        })

    return reds


def build_top5(green, yellow_items, red, system):
    """Pick Top 5 non-overlapping system-disk occupiers for Overview coherence."""
    def collect(only_local=True):
        rows = []
        for tier, items, size_key in (
            ("green", green, "size_estimate"),
            ("yellow", yellow_items, "size"),
            ("red", red, "size"),
        ):
            for item in items:
                p = item.get("path", "")
                if only_local and is_external_path(p, system):
                    continue
                if tier == "red" and p == "/Applications":
                    continue  # aggregate app card shouldn't crowd out real folders
                rows.append({
                    "tier": tier,
                    "size": item.get(size_key, ""),
                    "type": item.get("tag") or (
                        "可清理缓存" if tier == "green"
                        else ("需人工判断" if tier == "yellow" else "谨慎清理")
                    ),
                    "name": item.get("name", ""),
                    "path": p,
                    "note": item.get("content_profile") or item.get("why_keep") or "可再生缓存",
                    "_gb": parse_gb(item.get(size_key)),
                })
        rows.sort(key=lambda x: x["_gb"], reverse=True)
        return rows

    rows = collect(only_local=True)
    if len(rows) < 5:
        seen = {r["path"] for r in rows}
        for r in collect(only_local=False):
            if r["path"] not in seen:
                rows.append(r)
                seen.add(r["path"])
    out = []
    for i, row in enumerate(rows[:5], 1):
        row = dict(row)
        row.pop("_gb", None)
        row["rank"] = i
        out.append(row)
    return out


def denied(scan):
    out = []
    for _, item in group_items(scan):
        if item.get("denied") and item.get("path"):
            out.append(item["path"])
    return out[:30]


EXT_KIND = {
    "mp4": "视频", "mov": "视频", "mkv": "视频", "avi": "视频", "flv": "视频", "webm": "视频",
    "iso": "镜像", "dmg": "镜像/安装包", "pkg": "安装包", "exe": "安装包", "msi": "安装包",
    "img": "镜像/虚拟机",
    "zip": "压缩包", "rar": "压缩包", "7z": "压缩包", "tar": "压缩包", "gz": "压缩包",
    "psd": "设计稿", "ai": "设计稿", "sketch": "设计稿", "fig": "设计稿",
    "vmdk": "虚拟机镜像", "vdi": "虚拟机镜像", "qcow2": "虚拟机镜像", "sparsebundle": "虚拟机/磁盘镜像",
    "wav": "音频", "aiff": "音频", "flac": "音频",
    "raw": "原片", "arw": "原片", "cr2": "原片", "nef": "原片", "dng": "原片",
    "pdf": "文档", "pptx": "文档", "key": "文档",
    "bin": "模型/二进制", "safetensors": "模型权重", "gguf": "模型权重",
}


def ext_kind(ext):
    return EXT_KIND.get((ext or "").lower(), "大文件")


def build_big_files(scan, limit=30):
    out = []
    for f in scan.get("big_files") or []:
        gb = gb_from_item(f)
        if gb < 0.2:
            continue
        out.append({
            "name": f.get("name") or clean_name(f.get("path", "")),
            "path": f.get("path", ""),
            "size": size_label(gb),
            "kind": ext_kind(f.get("ext")),
            "ext": f.get("ext", ""),
        })
    return out[:limit]


def build_duplicates(scan, limit=20):
    out = []
    for g in scan.get("duplicates") or []:
        wasted_gb = float(g.get("wasted_kb", 0)) / 1024 / 1024
        if wasted_gb < 0.2:
            continue
        paths = g.get("paths") or []
        ext = os.path.splitext(paths[0])[1].lstrip(".").lower() if paths else ""
        out.append({
            "name": clean_name(paths[0]) if paths else "重复文件",
            "size": size_label(float(g.get("size_kb", 0)) / 1024 / 1024),
            "count": g.get("count", len(paths)),
            "wasted": size_label(wasted_gb),
            "kind": ext_kind(ext),
            "paths": paths,
        })
    return out[:limit]


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "/tmp/storage_analysis.json"
    with open(src, encoding="utf-8") as f:
        scan = json.load(f)

    system = scan.get("system") or {}
    safety_checks = scan.get("safety_checks") or {}
    agg_roots = aggregate_roots(system)

    green = build_green(scan, system, agg_roots)
    green_paths = [p for item in green for p in item.get("trash_paths", [])]
    yellow_items = build_yellow(scan, system, green_paths, agg_roots)
    applications = build_applications(scan, safety_checks)
    red = build_red(scan, applications)
    big_files = build_big_files(scan)
    duplicates = build_duplicates(scan)

    # Scope tier_stats strictly to the system disk so the Overview bar never overflows!
    local_g = sum(parse_gb(x.get("size_estimate")) for x in green if not is_external_path(x.get("path", ""), system))
    local_y = sum(parse_gb(x.get("size")) for x in yellow_items if not is_external_path(x.get("path", ""), system))
    local_r = sum(parse_gb(x.get("size")) for x in red)
    ext_y = sum(parse_gb(x.get("size")) for x in yellow_items if is_external_path(x.get("path", ""), system))
    orphan_gb = sum(parse_gb(x.get("size")) for x in yellow_items if x.get("tag") == "已卸载残留")

    disk_used_gb = parse_gb(system.get("disk_used"))
    if disk_used_gb > 0 and (local_g + local_y + local_r) > disk_used_gb:
        # Defensive cap in case an app's data overlaps with yellow
        local_y = max(0.0, disk_used_gb - local_g - local_r)

    overview_parts = ["优先清理本机绿灯缓存，预计可安全释放%s" % size_label(local_g)]
    if orphan_gb >= 0.2:
        overview_parts.append("另发现%s已卸载软件残留" % size_label(orphan_gb))
    if ext_y >= 10:
        overview_parts.append("外接盘另有%s大目录待确认" % size_label(ext_y))
    overview_text = "；".join(overview_parts) + "。"

    report = {
        "version": "1.3.0",
        "scan_mode": scan.get("scan_mode") or "full",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scan_seconds": scan.get("scan_seconds"),
        "report": {
            "title": "%s 的存储分析报告" % (system.get("computer_name") or system.get("user") or "这台电脑"),
            "computer_name": system.get("computer_name") or "",
        },
        "cleanup_profile": {"default_mode": "medium", "selected_label": "中度清理"},
        "system": system,
        "safety_checks": safety_checks,
        "orphans": scan.get("orphans") or [],
        "top5": build_top5(green, yellow_items, red, system),
        "green": green,
        "yellow": yellow_items,
        "red": red,
        "big_files": big_files,
        "duplicates": duplicates,
        "applications": applications,
        "denied": denied(scan),
        "summary": {
            "overview": overview_text,
            "tier_stats": {
                "green": size_label(local_g),
                "yellow": size_label(local_y),
                "red": size_label(local_r),
            },
            "external_stats": {
                "flagged": size_label(ext_y) if ext_y > 0 else "0 GB",
            },
            "priority": [
                "先清绿灯缓存：在「存储分析 > 可清理」中勾选开发缓存与应用缓存移入废纸篓，清完记得清空废纸篓。",
                "再清孤儿残留与聊天媒体：检查带「已卸载残留」标签的目录，并在微信/Telegram 内置存储管理里清缓存。",
                "最后看「应用程序」页签：按「长期未用」筛选闲置软件，结合「本体+关联数据」总占用决定是否卸载。",
            ],
            "long_term": [
                "定期清理开发缓存：uv cache clean、npm cache clean --force、pnpm store prune、brew cleanup --prune=all。",
                "卸载大型开发/设计套件（如 Xcode / Adobe）后，顺手复查 /Library/ 系统级残留并先确认 CommandLineTools。",
                "视频素材与归档定期按年份迁移到外接盘或 NAS，清理重复导出的工程副本。",
            ],
        },
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("分析已生成: %s" % out)


if __name__ == "__main__":
    main()
