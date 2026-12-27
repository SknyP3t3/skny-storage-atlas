# atlas_features.py
# SKNY LABS Storage Atlas v2.0 - analysis, pro tools, and reports.
#
# Sections
#   1. Paths and helpers
#   2. Drive inventory: Top files, extension breakdown, file age distribution, folder sizes
#   3. Duplicate File Hunter
#   4. Safe Space-Reclaim / Bloat Advisor
#   5. Snapshots and snapshot diff
#   6. Report export (CSV / JSON)

import csv
import hashlib
import heapq
import json
import os
import stat as statmod
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from system_layers import format_bytes, file_size, FILE_ATTRIBUTE_REPARSE_POINT

APP_VERSION = "v2.0"
GITHUB_USER = "SknyP3t3"
GITHUB_PROFILE_URL = "https://github.com/SknyP3t3"


def app_data_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "SKNY-Storage-Atlas")
    os.makedirs(path, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# 2. Drive inventory
# ---------------------------------------------------------------------------
AGE_BUCKETS = ["<30 days", "30-180 days", "6-12 months", "1+ year"]


def age_bucket(mtime: float, now: Optional[float] = None) -> str:
    now = now or time.time()
    days = (now - mtime) / 86400.0
    if days < 30:
        return AGE_BUCKETS[0]
    if days < 180:
        return AGE_BUCKETS[1]
    if days < 365:
        return AGE_BUCKETS[2]
    return AGE_BUCKETS[3]


def scan_inventory(root: str, top_n: int = 100, folder_depth: int = 4,
                   progress_cb: Optional[Callable[[str], None]] = None,
                   cancel: Optional[threading.Event] = None, workers: int = 16) -> Dict[str, Any]:
    """One parallel pass over a drive collecting top files, extensions, ages and folder sizes."""
    root = os.path.abspath(root)
    now = time.time()
    lock = threading.Lock()
    heap: List[tuple] = []  # (size, counter, record)
    counter = [0]
    exts: Dict[str, List[int]] = {}
    ages = {b: [0, 0] for b in AGE_BUCKETS}
    folders: Dict[str, int] = {}
    totals = {"files": 0, "bytes": 0, "dirs": 0}
    last = [0.0]

    def listdir(item):
        path, depth = item
        subdirs = []
        files = []
        try:
            with os.scandir(path) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if statmod.S_ISDIR(st.st_mode):
                        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        subdirs.append(e.path)
                    else:
                        files.append((e.name, e.path, st.st_size, st.st_mtime))
        except OSError:
            pass
        return path, depth, subdirs, files

    frontier = [(root, 0)]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        while frontier:
            if cancel is not None and cancel.is_set():
                break
            nxt = []
            for path, depth, subdirs, files in ex.map(listdir, frontier, chunksize=8):
                local = 0
                for name, fpath, size, mtime in files:
                    local += size
                    ext = os.path.splitext(name)[1].lower() or "(no extension)"
                    slot = exts.setdefault(ext, [0, 0])
                    slot[0] += size
                    slot[1] += 1
                    b = age_bucket(mtime, now)
                    ages[b][0] += size
                    ages[b][1] += 1
                    counter[0] += 1
                    rec = (size, counter[0], {
                        "name": name, "path": fpath, "size": size,
                        "extension": ext,
                        "modified": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M") if mtime > 0 else "",
                    })
                    if len(heap) < top_n:
                        heapq.heappush(heap, rec)
                    elif size > heap[0][0]:
                        heapq.heapreplace(heap, rec)
                totals["files"] += len(files)
                totals["bytes"] += local
                totals["dirs"] += len(subdirs)
                if depth <= folder_depth:
                    # attribute local bytes to this folder and ancestors up to folder_depth
                    cur = path
                    folders[cur] = folders.get(cur, 0) + local
                    d = depth
                    while d > 0:
                        parent = os.path.dirname(cur.rstrip("\\"))
                        if not parent or parent == cur:
                            break
                        if len(parent) == 2:
                            parent += "\\"
                        folders[parent] = folders.get(parent, 0) + local
                        cur = parent
                        d -= 1
                for sd in subdirs:
                    nxt.append((sd, depth + 1))
            frontier = nxt
            if progress_cb and time.time() - last[0] > 0.7:
                last[0] = time.time()
                progress_cb(f"Analyzing files on {root} · {totals['files']:,} files · {format_bytes(totals['bytes'])}")

    top = [rec for _, _, rec in sorted(heap, key=lambda r: r[0], reverse=True)]
    total_bytes = totals["bytes"] or 1
    for rec in top:
        rec["percent"] = round(100.0 * rec["size"] / total_bytes, 2)
    ext_rows = [{"extension": k, "size": v[0], "files": v[1], "percent": round(100.0 * v[0] / total_bytes, 2)}
                for k, v in exts.items()]
    ext_rows.sort(key=lambda r: r["size"], reverse=True)
    age_rows = [{"bucket": b, "size": ages[b][0], "files": ages[b][1],
                 "percent": round(100.0 * ages[b][0] / total_bytes, 2)} for b in AGE_BUCKETS]
    return {
        "root": root,
        "scanned_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_bytes": totals["bytes"],
        "total_files": totals["files"],
        "top_files": top,
        "extensions": ext_rows,
        "ages": age_rows,
        "folders": folders,
    }


# ---------------------------------------------------------------------------
# 3. Duplicate File Hunter
# ---------------------------------------------------------------------------
def _hash_file(path: str, limit: Optional[int] = None) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            if limit:
                h.update(fh.read(limit))
            else:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def find_duplicates(root: str, min_size: int = 1, progress_cb: Optional[Callable[[str], None]] = None,
                    cancel: Optional[threading.Event] = None, workers: int = 8) -> Dict[str, Any]:
    """Group files by size, then partial SHA-256, then full SHA-256. Read-only."""
    by_size: Dict[int, List[str]] = {}
    files_seen = 0
    stack = [root]
    while stack:
        if cancel is not None and cancel.is_set():
            break
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if statmod.S_ISDIR(st.st_mode):
                        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        stack.append(e.path)
                    elif st.st_size >= min_size:
                        by_size.setdefault(st.st_size, []).append(e.path)
                        files_seen += 1
        except OSError:
            pass
        if progress_cb and files_seen % 20000 < 50:
            progress_cb(f"Indexing {root} · {files_seen:,} files")

    candidates = {s: p for s, p in by_size.items() if len(p) > 1}
    partial_groups: Dict[tuple, List[str]] = {}
    flat = [(s, p) for s, paths in candidates.items() for p in paths]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        hashes = list(ex.map(lambda sp: _hash_file(sp[1], 65536), flat))
    for (s, p), h in zip(flat, hashes):
        if h:
            partial_groups.setdefault((s, h), []).append(p)

    full_candidates = [(s, p) for (s, _), paths in partial_groups.items() if len(paths) > 1 for p in paths]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        full = list(ex.map(lambda sp: _hash_file(sp[1]), full_candidates))
    groups: Dict[tuple, List[str]] = {}
    for (s, p), h in zip(full_candidates, full):
        if h:
            groups.setdefault((s, h), []).append(p)

    result = []
    wasted = 0
    for (s, h), paths in groups.items():
        if len(paths) < 2:
            continue
        w = s * (len(paths) - 1)
        wasted += w
        result.append({"size": s, "count": len(paths), "wasted": w, "sha256": h, "paths": sorted(paths)})
    result.sort(key=lambda g: g["wasted"], reverse=True)
    if progress_cb:
        progress_cb(f"Duplicate scan complete · {len(result)} groups · {format_bytes(wasted)} duplicated")
    return {"root": root, "files_seen": files_seen, "groups": result, "wasted": wasted}


# ---------------------------------------------------------------------------
# 4. Bloat advisor
# ---------------------------------------------------------------------------
def _dir_size(path: str, timeout: float = 40.0) -> Dict[str, Any]:
    total = 0
    files = 0
    denied = 0
    deadline = time.time() + timeout
    stack = [path]
    complete = True
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        denied += 1
                        continue
                    if statmod.S_ISDIR(st.st_mode):
                        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        stack.append(e.path)
                    else:
                        total += st.st_size
                        files += 1
        except OSError:
            denied += 1
        if time.time() > deadline:
            complete = False
            break
    return {"size": total, "files": files, "denied": denied, "complete": complete}


def bloat_locations() -> List[Dict[str, str]]:
    env = os.environ
    local = env.get("LOCALAPPDATA", "")
    roaming = env.get("APPDATA", "")
    home = env.get("USERPROFILE", os.path.expanduser("~"))
    temp = env.get("TEMP", os.path.join(local, "Temp"))
    sysdrive = env.get("SystemDrive", "C:") + "\\"
    items = [
        ("User Temp", temp, "Temporary files created by apps for your account"),
        ("Windows Temp", os.path.join(sysdrive, "Windows", "Temp"), "System temporary files"),
        ("Recycle Bin", os.path.join(sysdrive, "$Recycle.Bin"), "Deleted files still held in the Recycle Bin"),
        ("pip cache", os.path.join(local, "pip", "Cache"), "Downloaded Python packages kept by pip"),
        ("npm cache", os.path.join(local, "npm-cache"), "Downloaded Node packages kept by npm"),
        ("PyInstaller cache", os.path.join(local, "pyinstaller"), "PyInstaller build cache"),
        ("Hugging Face cache", os.path.join(home, ".cache", "huggingface"), "Downloaded models and datasets"),
        ("Chrome cache", os.path.join(local, "Google", "Chrome", "User Data", "Default", "Cache"), "Browser cache"),
        ("Edge cache", os.path.join(local, "Microsoft", "Edge", "User Data", "Default", "Cache"), "Browser cache"),
        ("DirectX shader cache", os.path.join(local, "D3DSCache"), "Compiled DirectX shaders"),
        ("NVIDIA shader cache", os.path.join(local, "NVIDIA", "DXCache"), "Compiled NVIDIA shaders"),
        ("Windows Update downloads", os.path.join(sysdrive, "Windows", "SoftwareDistribution", "Download"), "Downloaded update packages"),
        ("Crash dumps", os.path.join(local, "CrashDumps"), "Application crash dumps"),
        ("Thumbnail cache", os.path.join(local, "Microsoft", "Windows", "Explorer"), "Explorer thumbnail database"),
        ("Roaming temp", os.path.join(roaming, "Temp"), "Roaming temporary files"),
    ]
    return [{"name": n, "path": p, "note": note} for n, p, note in items if p]


def audit_bloat(progress_cb: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    rows = []
    for loc in bloat_locations():
        path = loc["path"]
        if progress_cb:
            progress_cb(f"Checking {loc['name']}")
        row = dict(loc)
        if not os.path.exists(path):
            row.update({"size": 0, "files": 0, "status": "Not present", "exists": False})
        else:
            m = _dir_size(path)
            status = "Measured" if m["complete"] else "Partial"
            if m["denied"] and m["size"] == 0:
                status = "Protected (Administrator required)"
            row.update({"size": m["size"], "files": m["files"], "status": status, "exists": True})
        rows.append(row)
    sysdrive = os.environ.get("SystemDrive", "C:") + "\\"
    hiber = os.path.join(sysdrive, "hiberfil.sys")
    hs = file_size(hiber)
    rows.append({
        "name": "Hibernation file",
        "path": hiber,
        "note": "Reserved for hibernation. Turning hibernation off with 'powercfg /h off' (Administrator) releases this space.",
        "size": hs or 0,
        "files": 1 if hs else 0,
        "status": "Insight only" if hs else "Not present",
        "exists": hs is not None,
        "insight": True,
    })
    reclaimable = sum(r["size"] for r in rows if not r.get("insight") and r.get("exists"))
    return {"rows": rows, "reclaimable": reclaimable}


# ---------------------------------------------------------------------------
# 5. Snapshots
# ---------------------------------------------------------------------------
def snapshot_dir() -> str:
    path = os.path.join(app_data_dir(), "snapshots")
    os.makedirs(path, exist_ok=True)
    return path


def save_snapshot(inventory: Dict[str, Any]) -> str:
    drive = os.path.splitdrive(inventory["root"])[0].replace(":", "") or "drive"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(snapshot_dir(), f"snapshot-{drive}-{stamp}.json")
    data = {
        "root": inventory["root"],
        "scanned_at": inventory.get("scanned_at"),
        "total_bytes": inventory.get("total_bytes"),
        "total_files": inventory.get("total_files"),
        "folders": inventory.get("folders", {}),
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path


def list_snapshots(root: Optional[str] = None) -> List[str]:
    d = snapshot_dir()
    out = []
    for name in os.listdir(d):
        if name.startswith("snapshot-") and name.endswith(".json"):
            p = os.path.join(d, name)
            if root:
                try:
                    with open(p, encoding="utf-8") as fh:
                        if os.path.normcase(json.load(fh).get("root", "")) != os.path.normcase(root):
                            continue
                except Exception:
                    continue
            out.append(p)
    out.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return out


def diff_snapshots(old: Dict[str, Any], new_folders: Dict[str, int], limit: int = 300) -> List[Dict[str, Any]]:
    old_folders = old.get("folders", {})
    keys = set(old_folders) | set(new_folders)
    rows = []
    for k in keys:
        before = int(old_folders.get(k, 0))
        after = int(new_folders.get(k, 0))
        delta = after - before
        if delta == 0:
            continue
        rows.append({"path": k, "before": before, "after": after, "delta": delta})
    rows.sort(key=lambda r: abs(r["delta"]), reverse=True)
    return rows[:limit]


# ---------------------------------------------------------------------------
# 6. Report export
# ---------------------------------------------------------------------------
def export_report(path: str, inventory: Dict[str, Any], volumes: List[Dict[str, Any]],
                  disks: Dict[str, Any], layers: Optional[Dict[str, Any]] = None) -> str:
    if path.lower().endswith(".json"):
        data = {
            "product": "SKNY LABS Storage Atlas",
            "version": APP_VERSION,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "volumes": volumes,
            "disks": disks.get("disks", []) if isinstance(disks, dict) else [],
            "system_layers": (layers or {}).get("layers", []),
            "inventory": {k: v for k, v in inventory.items() if k != "folders"},
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, default=str)
        return path
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Section", "Name", "Path", "Size (bytes)", "Size", "Detail"])
        for v in volumes:
            w.writerow(["Volume", v.get("drive"), v.get("label"), v.get("used_bytes"), format_bytes(v.get("used_bytes")),
                        f"{v.get('filesystem')} · {format_bytes(v.get('free_bytes'))} free of {format_bytes(v.get('total_bytes'))}"])
        for d in (disks.get("disks", []) if isinstance(disks, dict) else []):
            w.writerow(["Physical disk", f"Disk {d.get('number')} {d.get('model')}", "", d.get("size"), format_bytes(d.get("size")),
                        f"{d.get('bus_type')} · {d.get('partition_style')}"])
            for p in d.get("partitions", []):
                w.writerow(["Partition", p.get("type"), p.get("drive_letter"), p.get("size"), format_bytes(p.get("size")),
                            f"offset {format_bytes(p.get('offset'))}"])
        for l in (layers or {}).get("layers", []):
            w.writerow(["System layer", l.get("name"), "; ".join(l.get("paths") or []), l.get("size") or "",
                        format_bytes(l.get("size")) if l.get("size") is not None else l.get("status"), " · ".join(l.get("details") or [])])
        for f in inventory.get("top_files", []):
            w.writerow(["Top file", f["name"], f["path"], f["size"], format_bytes(f["size"]), f"{f.get('percent', 0)}% · {f.get('modified', '')}"])
        for e in inventory.get("extensions", [])[:200]:
            w.writerow(["Extension", e["extension"], "", e["size"], format_bytes(e["size"]), f"{e['files']} files · {e['percent']}%"])
        for a in inventory.get("ages", []):
            w.writerow(["File age", a["bucket"], "", a["size"], format_bytes(a["size"]), f"{a['files']} files · {a['percent']}%"])
    return path
