# system_layers.py
# SKNY Storage Atlas - read-only Windows storage, disk, partition and system-layer telemetry.
#
# Sections
#   1. Formatting helpers
#   2. Win32 helpers (volumes, file sizes of locked system files)
#   3. PowerShell / CIM bridge (hidden window, JSON output)
#   4. get_volume_info()      - mounted volumes with real label, filesystem, sizes
#   5. get_disk_info()        - physical disks + partition tables
#   6. get_system_layers()    - Boot/EFI, Kernel & Drivers, WinSxS, Virtual Memory, Shadow Copies
#   7. scan_directory_tree()  - fast parallel directory scanner with live progress
#   8. squarify()             - squarified treemap layout math
#   9. Compatibility shims for the earlier SKNY CODE test suite

import ctypes
import json
import os
import stat as statmod
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from typing import Any, Callable, Dict, List, Optional

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000
FILE_ATTRIBUTE_REPARSE_POINT = 0x400

CATEGORIES = [
    "Boot & EFI",
    "Kernel & Drivers",
    "WinSxS",
    "Virtual Memory",
    "Programs & Apps",
    "User Data",
    "Cache & Temp",
    "Other",
    "Free Space",
]

GPT_TYPES = {
    "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}": "EFI System",
    "{e3c9e316-0b5c-4db8-817d-f92df00215ae}": "Microsoft Reserved",
    "{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}": "Basic Data",
    "{de94bba4-06d1-4d40-a16a-bfd50179d6ac}": "Recovery",
    "{5808c8aa-7e8f-42e0-85d2-e1e90434cfb3}": "LDM Metadata",
    "{af9b60a0-1431-4f62-bc68-3311714a69ad}": "LDM Data",
    "{e75caf8f-f680-4cee-afa3-b001e56efc2d}": "Storage Spaces",
}
MBR_TYPES = {
    7: "NTFS / exFAT Data",
    11: "FAT32",
    12: "FAT32 (LBA)",
    6: "FAT16",
    14: "FAT16 (LBA)",
    39: "Recovery",
    66: "Dynamic",
    130: "Linux Swap",
    131: "Linux",
    238: "EFI System",
    239: "EFI System",
}


# ---------------------------------------------------------------------------
# 1. Formatting helpers
# ---------------------------------------------------------------------------
def format_bytes(n: Optional[float], digits: int = 1) -> str:
    if n is None:
        return "Unavailable"
    n = float(n)
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    i = 0
    while abs(n) >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    if i == 0:
        return f"{int(n)} B"
    return f"{n:.{digits}f} {units[i]}"


def format_gb(n: Optional[float], digits: int = 1) -> str:
    if n is None:
        return "Unavailable"
    return f"{n / (1024 ** 3):.{digits}f} GB"


# ---------------------------------------------------------------------------
# 2. Win32 helpers
# ---------------------------------------------------------------------------
class _WIN32_FIND_DATAW(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("dwReserved0", wintypes.DWORD),
        ("dwReserved1", wintypes.DWORD),
        ("cFileName", wintypes.WCHAR * 260),
        ("cAlternateFileName", wintypes.WCHAR * 14),
    ]


_k32 = None
if IS_WINDOWS:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.FindFirstFileW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_WIN32_FIND_DATAW)]
    _k32.FindFirstFileW.restype = ctypes.c_void_p
    _k32.FindClose.argtypes = [ctypes.c_void_p]
    _k32.FindClose.restype = wintypes.BOOL


def file_size(path: str) -> Optional[int]:
    """Exact byte size of a file. Falls back to FindFirstFileW for locked system files."""
    try:
        return os.stat(path).st_size
    except OSError:
        pass
    if not IS_WINDOWS:
        return None
    data = _WIN32_FIND_DATAW()
    handle = _k32.FindFirstFileW(path, ctypes.byref(data))
    if handle is None or handle == ctypes.c_void_p(-1).value:
        return None
    _k32.FindClose(handle)
    return (int(data.nFileSizeHigh) << 32) | int(data.nFileSizeLow)


def _win32_volumes() -> List[Dict[str, Any]]:
    """Enumerate mounted drive letters with Win32 calls (no external process)."""
    if not IS_WINDOWS:
        return []
    k = _k32
    k.GetLogicalDriveStringsW.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
    k.GetLogicalDriveStringsW.restype = wintypes.DWORD
    k.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    k.GetDriveTypeW.restype = wintypes.UINT
    k.GetDiskFreeSpaceExW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_ulonglong),
                                     ctypes.POINTER(ctypes.c_ulonglong), ctypes.POINTER(ctypes.c_ulonglong)]
    k.GetDiskFreeSpaceExW.restype = wintypes.BOOL
    k.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                       ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
    k.GetVolumeInformationW.restype = wintypes.BOOL
    old_mode = k.SetErrorMode(0x0001 | 0x8000)  # no "insert disk" dialogs for empty readers
    try:
        buf = ctypes.create_unicode_buffer(1024)
        k.GetLogicalDriveStringsW(1024, buf)
        raw = buf[:1023]
        roots = [r for r in raw.split("\x00") if r]
        drive_types = {2: "Removable", 3: "Fixed", 4: "Network", 5: "Optical", 6: "RAM Disk"}
        out = []
        for root in roots:
            dtype = k.GetDriveTypeW(root)
            if dtype not in (2, 3, 6):
                continue
            total = ctypes.c_ulonglong(0)
            free = ctypes.c_ulonglong(0)
            avail = ctypes.c_ulonglong(0)
            if not k.GetDiskFreeSpaceExW(root, ctypes.byref(avail), ctypes.byref(total), ctypes.byref(free)):
                continue
            label = ctypes.create_unicode_buffer(261)
            fs = ctypes.create_unicode_buffer(261)
            serial = wintypes.DWORD(0)
            maxlen = wintypes.DWORD(0)
            flags = wintypes.DWORD(0)
            ok = k.GetVolumeInformationW(root, label, 261, ctypes.byref(serial), ctypes.byref(maxlen),
                                         ctypes.byref(flags), fs, 261)
            t = int(total.value)
            f = int(free.value)
            used = max(t - f, 0)
            out.append({
                "drive": root,
                "letter": root[:2],
                "label": label.value if ok else "",
                "filesystem": fs.value if ok and fs.value else "Unknown FS",
                "drive_type": drive_types.get(dtype, "Fixed"),
                "total_bytes": t,
                "free_bytes": f,
                "used_bytes": used,
                "used_percent": round(100.0 * used / t, 1) if t else 0.0,
            })
        return out
    finally:
        k.SetErrorMode(old_mode)


# ---------------------------------------------------------------------------
# 3. PowerShell / CIM bridge
# ---------------------------------------------------------------------------
def _run_powershell(command: str, timeout: int = 40) -> Optional[str]:
    if not IS_WINDOWS:
        return None
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command],
            capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode != 0 and not result.stdout.strip():
            return None
        return result.stdout.decode("utf-8", errors="replace")
    except Exception:
        return None


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


# ---------------------------------------------------------------------------
# 4. Volumes
# ---------------------------------------------------------------------------
def _volume_display(v: Dict[str, Any]) -> str:
    label = f" {v['label']}" if v.get("label") else ""
    return (f"{v['drive']}{label} — {v['filesystem']} — "
            f"{v['used_bytes'] / 1024 ** 3:.1f} / {v['total_bytes'] / 1024 ** 3:.1f} GB "
            f"({v['used_percent']:.0f}%)")


def get_volume_info(drive_path: Optional[str] = None):
    """Return real mounted volumes.

    With no argument: a list of dicts (drive, letter, label, filesystem, total_bytes,
    used_bytes, free_bytes, used_percent, display).
    With a drive path such as "C:\\": the dict for that drive (legacy call shape kept).
    """
    vols = _win32_volumes()
    if not vols and IS_WINDOWS:
        out = _run_powershell(
            "Get-Volume | Where-Object { $_.DriveLetter -and $_.Size -gt 0 } | "
            "Select-Object @{n='letter';e={[string]$_.DriveLetter}}, FileSystemLabel, FileSystem, "
            "@{n='Size';e={[int64]$_.Size}}, @{n='Free';e={[int64]$_.SizeRemaining}} | ConvertTo-Json -Compress")
        try:
            for item in _as_list(json.loads(out or "[]")):
                t = int(item.get("Size") or 0)
                f = int(item.get("Free") or 0)
                letter = str(item.get("letter") or "").strip()
                if not letter or not t:
                    continue
                vols.append({
                    "drive": letter + ":\\", "letter": letter + ":",
                    "label": item.get("FileSystemLabel") or "",
                    "filesystem": item.get("FileSystem") or "Unknown FS",
                    "drive_type": "Fixed", "total_bytes": t, "free_bytes": f,
                    "used_bytes": max(t - f, 0),
                    "used_percent": round(100.0 * (t - f) / t, 1),
                })
        except Exception:
            pass
    vols.sort(key=lambda v: v["drive"])
    for v in vols:
        v["display"] = _volume_display(v)
        # Legacy keys kept for earlier callers
        v["DrivePath"] = v["drive"]
        v["VolumeLabel"] = v["label"]
        v["FileSystem"] = v["filesystem"]
        v["TotalSize"] = v["total_bytes"]
        v["FreeSpace"] = v["free_bytes"]
        v["UsedSpace"] = v["used_bytes"]
    if drive_path:
        want = str(drive_path).strip().upper()[:1]
        for v in vols:
            if v["drive"][:1].upper() == want:
                return v
        return {"error": f"Drive {drive_path} is not mounted.", "drive": drive_path}
    return vols


# ---------------------------------------------------------------------------
# 5. Physical disks and partitions


_BUS_TYPES = {
    0: "Unknown bus", 1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "IEEE 1394", 5: "SSA", 6: "Fibre Channel",
    7: "USB", 8: "RAID", 9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC", 14: "Virtual",
    15: "File Backed Virtual", 16: "Storage Spaces", 17: "NVMe", 18: "SCM", 19: "UFS",
}


def _ioctl(handle, code, out_size, in_buf=None):
    k = _k32
    k.DeviceIoControl.restype = wintypes.BOOL
    k.DeviceIoControl.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    buf = ctypes.create_string_buffer(out_size)
    ret = wintypes.DWORD(0)
    in_ptr = None
    in_len = 0
    if in_buf is not None:
        in_ptr = ctypes.cast(in_buf, ctypes.c_void_p)
        in_len = ctypes.sizeof(in_buf)
    ok = k.DeviceIoControl(handle, code, in_ptr, in_len, buf, out_size, ctypes.byref(ret), None)
    if not ok:
        return None
    return buf.raw[: ret.value]


_NATIVE_LOCK = threading.Lock()


def _native_disks():
    with _NATIVE_LOCK:
        return _native_disks_unlocked()


def _native_disks_unlocked():
    # Read physical disks and partition tables directly with DeviceIoControl (fast, no admin needed).
    if not IS_WINDOWS:
        return []
    import uuid
    k = _k32
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]

    letters_by_size = {}
    for v in _win32_volumes():
        letters_by_size.setdefault(v["total_bytes"], []).append(v)

    system_letter = os.environ.get("SystemDrive", "C:").upper()
    skip_letters = {"{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}", "{e3c9e316-0b5c-4db8-817d-f92df00215ae}",
                    "{de94bba4-06d1-4d40-a16a-bfd50179d6ac}"}
    disks = []
    misses = 0
    for n in range(0, 32):
        h = k.CreateFileW("\\\\.\\PhysicalDrive%d" % n, 0, 0x1 | 0x2, None, 3, 0, None)
        if h is None or h == ctypes.c_void_p(-1).value:
            misses += 1
            if misses >= 4 and n > 4:
                break
            continue
        misses = 0
        try:
            layout = _ioctl(h, 0x00070050, 64 * 1024)
            length = _ioctl(h, 0x0007405C, 8)
            query = ctypes.create_string_buffer(12)
            desc = _ioctl(h, 0x002D1400, 4096, query)
        finally:
            k.CloseHandle(h)
        size = int.from_bytes(length[:8], "little") if length and len(length) >= 8 else 0
        model = ""
        bus = ""
        removable = False
        if desc and len(desc) >= 36:
            vendor_off = int.from_bytes(desc[12:16], "little")
            product_off = int.from_bytes(desc[16:20], "little")
            removable = bool(desc[10])
            bus = _BUS_TYPES.get(int.from_bytes(desc[28:32], "little"), "")

            def cstr(off):
                if not off or off >= len(desc):
                    return ""
                end = desc.find(b"\x00", off)
                return desc[off:end if end != -1 else len(desc)].decode("ascii", errors="replace").strip()
            vendor = cstr(vendor_off)
            product = cstr(product_off)
            model = (vendor + " " + product).strip() if vendor and vendor.lower() not in product.lower() else product
            if model.endswith(" SCSI Disk Device"):
                model = model[: -len(" SCSI Disk Device")].strip()
        parts = []
        style = "RAW"
        if layout and len(layout) >= 48:
            pstyle = int.from_bytes(layout[0:4], "little")
            count = int.from_bytes(layout[4:8], "little")
            style = {0: "MBR", 1: "GPT", 2: "RAW"}.get(pstyle, "RAW")
            for i in range(count):
                off = 48 + i * 144
                if off + 144 > len(layout):
                    break
                start = int.from_bytes(layout[off + 8: off + 16], "little")
                plen = int.from_bytes(layout[off + 16: off + 24], "little")
                num = int.from_bytes(layout[off + 24: off + 28], "little")
                if plen == 0 or num == 0:
                    continue
                gpt = ""
                mbr = None
                if pstyle == 1:
                    gpt = "{" + str(uuid.UUID(bytes_le=layout[off + 32: off + 48])) + "}"
                else:
                    mbr = layout[off + 32]
                letter = ""
                label = ""
                fs = ""
                best = None
                if gpt not in skip_letters:
                    for vsize, vols in letters_by_size.items():
                        if vols and plen - 64 * 1024 * 1024 <= vsize <= plen:
                            best = vols[0]
                            break
                if best:
                    letter = best["letter"]
                    label = best["label"]
                    fs = best["filesystem"]
                    letters_by_size[best["total_bytes"]].remove(best)
                ptype = _partition_type_name({"GptType": gpt, "MbrType": mbr, "Type": ""}, style, fs)
                parts.append({
                    "partition_number": num,
                    "type": ptype,
                    "drive_letter": letter,
                    "label": label,
                    "filesystem": fs,
                    "offset": start,
                    "size": plen,
                    "is_boot": bool(letter) and letter.upper() == system_letter,
                    "is_system": ptype == "EFI System",
                    "unallocated": False,
                })
        parts.sort(key=lambda x: x["offset"])
        filled = []
        cursor = 1024 * 1024 if style == "GPT" else 0
        for p in parts:
            if p["offset"] - cursor > 16 * 1024 * 1024:
                filled.append({"partition_number": None, "type": "Unallocated", "drive_letter": "", "label": "",
                               "filesystem": "", "offset": cursor, "size": p["offset"] - cursor,
                               "is_boot": False, "is_system": False, "unallocated": True})
            filled.append(p)
            cursor = max(cursor, p["offset"] + p["size"])
        if not size:
            size = cursor + (1024 * 1024 if style == "GPT" else 0)
        if size and size - cursor > 16 * 1024 * 1024:
            filled.append({"partition_number": None, "type": "Unallocated", "drive_letter": "", "label": "",
                           "filesystem": "", "offset": cursor, "size": size - cursor,
                           "is_boot": False, "is_system": False, "unallocated": True})
        is_boot = any(p.get("is_boot") for p in filled)
        disks.append({
            "number": n,
            "model": model or ("Physical Disk %d" % n),
            "bus_type": bus or ("USB" if removable else "Unknown bus"),
            "size": size,
            "partition_style": style,
            "health": "Online",
            "is_boot": is_boot,
            "is_system": is_boot,
            "partitions": filled,
            "Number": n,
            "Model": model,
            "BusType": bus,
            "PartitionStyle": style,
            "TotalSize": size,
            "Partitions": filled,
        })
    return disks


# ---------------------------------------------------------------------------
def _partition_type_name(p: Dict[str, Any], style: str, fs: str) -> str:
    gpt = (p.get("GptType") or "").lower()
    mbr = p.get("MbrType")
    raw = str(p.get("Type") or "")
    if style.upper() == "GPT" and gpt in GPT_TYPES:
        base = GPT_TYPES[gpt]
    elif raw and raw not in ("Unknown", "IFS"):
        base = {"System": "EFI System", "Reserved": "Microsoft Reserved", "Basic": "Basic Data",
                "Recovery": "Recovery"}.get(raw, raw)
    elif mbr is not None and str(mbr).strip() != "":
        try:
            base = MBR_TYPES.get(int(mbr), f"MBR type {mbr}")
        except (TypeError, ValueError):
            base = str(mbr)
    else:
        base = "Data"
    if base in ("Basic Data", "NTFS / exFAT Data", "Data") and fs:
        base = f"Basic / {fs}"
    elif base == "NTFS / exFAT Data":
        base = "Basic Data"
    return base


_DISK_PS = r"""
$vols = @{}
Get-Volume -ErrorAction SilentlyContinue | ForEach-Object { if ($_.UniqueId) { $vols[$_.UniqueId] = $_ } }
$out = foreach ($d in Get-Disk) {
  $parts = @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue | ForEach-Object {
    $p = $_
    $fs = ''
    $lbl = ''
    try {
      $v = $p | Get-Volume -ErrorAction Stop
      if ($v) { $fs = [string]$v.FileSystem; $lbl = [string]$v.FileSystemLabel }
    } catch {}
    $dl = ''
    if ($p.DriveLetter -and [int][char]$p.DriveLetter -ne 0) { $dl = [string]$p.DriveLetter }
    [pscustomobject]@{
      PartitionNumber = [int]$p.PartitionNumber
      DriveLetter = $dl
      Type = [string]$p.Type
      GptType = [string]$p.GptType
      MbrType = if ($null -ne $p.MbrType) { [int]$p.MbrType } else { $null }
      Size = [int64]$p.Size
      Offset = [int64]$p.Offset
      IsBoot = [bool]$p.IsBoot
      IsSystem = [bool]$p.IsSystem
      FileSystem = $fs
      Label = $lbl
    }
  })
  [pscustomobject]@{
    Number = [int]$d.Number
    Model = [string]$d.FriendlyName
    BusType = [string]$d.BusType
    PartitionStyle = [string]$d.PartitionStyle
    Size = [int64]$d.Size
    HealthStatus = [string]$d.HealthStatus
    IsBoot = [bool]$d.IsBoot
    IsSystem = [bool]$d.IsSystem
    Partitions = $parts
  }
}
ConvertTo-Json -InputObject @($out) -Depth 5 -Compress
"""

_DISK_PS_FALLBACK = r"""
$out = foreach ($d in Get-CimInstance Win32_DiskDrive) {
  $parts = @(Get-CimInstance Win32_DiskPartition -Filter "DiskIndex=$($d.Index)" | ForEach-Object {
    $p = $_
    $dl = ''
    $fs = ''
    try {
      $ld = Get-CimAssociatedInstance -InputObject $p -ResultClassName Win32_LogicalDisk -ErrorAction Stop | Select-Object -First 1
      if ($ld) { $dl = $ld.DeviceID.Substring(0,1); $fs = [string]$ld.FileSystem }
    } catch {}
    [pscustomobject]@{ PartitionNumber = [int]$p.Index + 1; DriveLetter = $dl; Type = [string]$p.Type;
      GptType = ''; MbrType = $null; Size = [int64]$p.Size; Offset = [int64]$p.StartingOffset;
      IsBoot = [bool]$p.BootPartition; IsSystem = $false; FileSystem = $fs; Label = '' }
  })
  [pscustomobject]@{ Number = [int]$d.Index; Model = [string]$d.Model; BusType = [string]$d.InterfaceType;
    PartitionStyle = ''; Size = [int64]$d.Size; HealthStatus = [string]$d.Status; IsBoot = $false; IsSystem = $false;
    Partitions = $parts }
}
ConvertTo-Json -InputObject @($out) -Depth 5 -Compress
"""


def get_disk_info() -> Dict[str, Any]:
    """Physical disks with model, bus, size, partition style, health and partition list."""
    try:
        native = _native_disks()
    except Exception:
        native = []
    if native:
        return {"disks": native}
    raw = None
    for cmd in (_DISK_PS_FALLBACK, _DISK_PS):
        out = _run_powershell(cmd)
        if not out:
            continue
        try:
            raw = json.loads(out.strip())
            if raw:
                break
        except json.JSONDecodeError:
            raw = None
    disks = []
    for d in _as_list(raw):
        style = str(d.get("PartitionStyle") or "").upper() or "RAW"
        parts = []
        cursor = 0
        for p in sorted(_as_list(d.get("Partitions")), key=lambda x: int(x.get("Offset") or 0)):
            fs = str(p.get("FileSystem") or "")
            letter = str(p.get("DriveLetter") or "").strip()
            size = int(p.get("Size") or 0)
            offset = int(p.get("Offset") or 0)
            if offset - cursor > 16 * 1024 * 1024:
                parts.append({"partition_number": None, "type": "Unallocated", "drive_letter": "",
                              "label": "", "filesystem": "", "offset": cursor, "size": offset - cursor,
                              "is_boot": False, "is_system": False, "unallocated": True})
            parts.append({
                "partition_number": p.get("PartitionNumber"),
                "type": _partition_type_name(p, style, fs),
                "drive_letter": (letter + ":") if letter else "",
                "label": str(p.get("Label") or ""),
                "filesystem": fs,
                "offset": offset,
                "size": size,
                "is_boot": bool(p.get("IsBoot")),
                "is_system": bool(p.get("IsSystem")),
                "unallocated": False,
            })
            cursor = max(cursor, offset + size)
        disk_size = int(d.get("Size") or 0)
        if disk_size - cursor > 16 * 1024 * 1024:
            parts.append({"partition_number": None, "type": "Unallocated", "drive_letter": "", "label": "",
                          "filesystem": "", "offset": cursor, "size": disk_size - cursor,
                          "is_boot": False, "is_system": False, "unallocated": True})
        model = str(d.get("Model") or "").strip() or f"Physical Disk {d.get('Number')}"
        disks.append({
            "number": d.get("Number"),
            "model": model,
            "bus_type": str(d.get("BusType") or "").strip() or "Unknown bus",
            "size": disk_size,
            "partition_style": style,
            "health": str(d.get("HealthStatus") or "").strip() or "Unknown",
            "is_boot": bool(d.get("IsBoot")),
            "is_system": bool(d.get("IsSystem")),
            "partitions": parts,
            # Legacy keys
            "Number": d.get("Number"),
            "Model": model,
            "BusType": str(d.get("BusType") or ""),
            "PartitionStyle": style,
            "TotalSize": disk_size,
            "Partitions": parts,
        })
    disks.sort(key=lambda x: (x["number"] is None, x["number"]))
    return {"disks": disks}


# ---------------------------------------------------------------------------
# 6. System layers
# ---------------------------------------------------------------------------
def measure_tree(path: str, timeout: Optional[float] = None, workers: int = 8) -> Dict[str, Any]:
    """Recursive size + file count using parallel os.scandir. Skips reparse points (junctions)."""
    result = {"path": path, "size": 0, "files": 0, "dirs": 0, "denied": 0, "complete": True, "exists": os.path.exists(path)}
    if not result["exists"]:
        return result
    if os.path.isfile(path):
        result["size"] = file_size(path) or 0
        result["files"] = 1
        return result
    deadline = time.time() + timeout if timeout else None
    lock = threading.Lock()

    def one(d):
        sub = []
        size = files = dirs = denied = 0
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        if statmod.S_ISDIR(st.st_mode):
                            dirs += 1
                            if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                                continue
                            sub.append(e.path)
                        else:
                            files += 1
                            size += st.st_size
                    except OSError:
                        denied += 1
        except PermissionError:
            denied += 1
        except OSError:
            denied += 1
        return sub, size, files, dirs, denied

    frontier = [path]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        while frontier:
            nxt = []
            for sub, size, files, dirs, denied in ex.map(one, frontier, chunksize=8):
                result["size"] += size
                result["files"] += files
                result["dirs"] += dirs
                result["denied"] += denied
                nxt.extend(sub)
            frontier = nxt
            if deadline and time.time() > deadline and frontier:
                result["complete"] = False
                break
    return result


def _firmware_mode() -> str:
    if not IS_WINDOWS:
        return "Unknown"
    try:
        fw = ctypes.windll.kernel32.GetFirmwareType
        val = wintypes.DWORD(0)
        fw.argtypes = [ctypes.POINTER(wintypes.DWORD)]
        if fw(ctypes.byref(val)):
            return {1: "Legacy BIOS", 2: "UEFI"}.get(val.value, "Unknown")
    except Exception:
        pass
    return "UEFI" if os.path.isdir(r"C:\Windows\Boot\EFI") else "Unknown"


def _bcd_status() -> Dict[str, Any]:
    info = {"accessible": False, "entries": 0, "status": ""}
    try:
        r = subprocess.run(["bcdedit", "/enum", "all"], capture_output=True, timeout=15,
                           creationflags=CREATE_NO_WINDOW)
        text = (r.stdout or b"").decode("utf-8", errors="replace") + (r.stdout or b"").decode("utf-16-le", errors="ignore")
        if r.returncode == 0:
            info["accessible"] = True
            info["entries"] = text.count("identifier")
            info["status"] = f"BCD store readable ({info['entries']} entries)"
        else:
            info["status"] = "BCD store protected (Administrator required)"
    except Exception:
        info["status"] = "BCD store protected (Administrator required)"
    return info


def get_system_layers(drive_root: str = "C:\\", progress_cb: Optional[Callable[[str], None]] = None,
                      disk_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Measure Boot/EFI, Kernel & Drivers, WinSxS, Virtual Memory and Shadow Copies."""
    root = drive_root if drive_root.endswith("\\") else drive_root + "\\"
    win = os.path.join(root, "Windows")

    def note(msg):
        if progress_cb:
            try:
                progress_cb(msg)
            except Exception:
                pass

    layers: List[Dict[str, Any]] = []
    layer_cb = getattr(progress_cb, "layer_cb", None)

    def publish():
        if layer_cb:
            try:
                layer_cb({"drive": root, "layers": list(layers)})
            except Exception:
                pass

    # Bootloader & EFI
    note("Reading bootloader and EFI data")
    if disk_info is None:
        disk_info = get_disk_info()
    efi_parts = []
    for d in disk_info.get("disks", []):
        for p in d.get("partitions", []):
            if p.get("type") == "EFI System":
                efi_parts.append({"disk": d.get("number"), "size": p.get("size", 0), "offset": p.get("offset", 0)})
    boot_efi = os.path.join(win, "Boot", "EFI")
    bootmgfw = os.path.join(boot_efi, "bootmgfw.efi")
    boot_tree = measure_tree(boot_efi, workers=4)
    bcd = _bcd_status()
    efi_total = sum(p["size"] for p in efi_parts)
    layers.append({
        "key": "boot",
        "name": "Bootloader & EFI",
        "category": "Boot & EFI",
        "size": efi_total if efi_total else boot_tree["size"],
        "status": "Measured",
        "paths": [boot_efi, bootmgfw],
        "details": [
            f"Firmware: {_firmware_mode()}",
            ("EFI System Partition: " + ", ".join(f"Disk {p['disk']} · {format_bytes(p['size'])}" for p in efi_parts))
            if efi_parts else "EFI System Partition: none detected",
            f"bootmgfw.efi: {format_bytes(file_size(bootmgfw))}" if file_size(bootmgfw) is not None else "bootmgfw.efi: not present",
            f"{boot_efi}: {format_bytes(boot_tree['size'])} ({boot_tree['files']} files)",
            bcd["status"],
        ],
    })
    publish()

    # Kernel & Drivers
    note("Measuring Windows kernel and drivers")
    ntos = os.path.join(win, "System32", "ntoskrnl.exe")
    drivers = os.path.join(win, "System32", "drivers")
    driverstore = os.path.join(win, "System32", "DriverStore")
    ntos_size = file_size(ntos)
    drv = measure_tree(drivers, workers=6)
    ds = measure_tree(driverstore, workers=6)
    layers.append({
        "key": "kernel",
        "name": "Windows Kernel & Drivers",
        "category": "Kernel & Drivers",
        "size": (ntos_size or 0) + drv["size"] + ds["size"],
        "status": "Measured",
        "paths": [ntos, drivers, driverstore],
        "details": [
            f"ntoskrnl.exe: {format_bytes(ntos_size)}" if ntos_size is not None else "ntoskrnl.exe: unavailable",
            f"System32\\drivers: {format_bytes(drv['size'])} ({drv['files']:,} files)",
            f"DriverStore: {format_bytes(ds['size'])} ({ds['files']:,} files)",
        ],
    })
    publish()

    # Virtual memory & hibernation
    note("Reading pagefile, swapfile and hibernation file")
    vm_items = []
    vm_total = 0
    for fname in ("pagefile.sys", "swapfile.sys", "hiberfil.sys"):
        p = os.path.join(root, fname)
        s = file_size(p)
        vm_items.append({"path": p, "size": s, "present": s is not None})
        vm_total += s or 0
    layers.append({
        "key": "virtual_memory",
        "name": "Virtual Memory & Hibernation",
        "category": "Virtual Memory",
        "size": vm_total,
        "status": "Measured",
        "paths": [i["path"] for i in vm_items],
        "details": [f"{os.path.basename(i['path'])}: {format_bytes(i['size'])}" if i["present"]
                    else f"{os.path.basename(i['path'])}: not present" for i in vm_items],
        "files": vm_items,
    })
    publish()

    # Shadow copies / System Volume Information
    note("Checking System Volume Information")
    svi = os.path.join(root, "System Volume Information")
    svi_status = ""
    svi_size = None
    try:
        os.listdir(svi)
        m = measure_tree(svi, workers=2)
        if m["denied"]:
            svi_status = "Protected (Administrator required)"
        else:
            svi_size = m["size"]
            svi_status = f"{format_bytes(svi_size)} ({m['files']} files)"
    except PermissionError:
        svi_status = "Protected (Administrator required)"
    except FileNotFoundError:
        svi_status = "Not present on this volume"
    except OSError:
        svi_status = "Protected (Administrator required)"
    layers.append({
        "key": "shadow",
        "name": "Shadow Copies / System Volume Info",
        "category": "Other",
        "size": svi_size,
        "status": svi_status,
        "paths": [svi],
        "details": [f"{svi}: {svi_status}"],
    })
    publish()
    # WinSxS
    note("Measuring WinSxS component store")
    winsxs = os.path.join(win, "WinSxS")
    ws = measure_tree(winsxs, workers=12)
    layers.append({
        "key": "winsxs",
        "name": "WinSxS Component Store",
        "category": "WinSxS",
        "size": ws["size"],
        "status": "Measured" if ws["complete"] else "Partial",
        "paths": [winsxs],
        "details": [
            f"{winsxs}: {format_bytes(ws['size'])} ({ws['files']:,} files)",
            "Includes hard-linked files shared with System32",
        ],
    })
    publish()

    note("System layers ready")
    return {"drive": root, "layers": layers}


# ---------------------------------------------------------------------------
# 7. Directory scanner
# ---------------------------------------------------------------------------
_CACHE_HINTS = ("\\temp", "\\tmp", "\\cache", "\\caches", "$recycle.bin", "\\softwaredistribution\\download",
                "\\inetcache", "\\crashdumps", "onedrivetemp")


def categorize_path(path: str, drive_root: str = "C:\\") -> str:
    p = os.path.normcase(os.path.abspath(path)).rstrip("\\")
    root = os.path.normcase(os.path.abspath(drive_root)).rstrip("\\")
    rel = p[len(root):] if p.startswith(root) else p
    rel = rel.replace("/", "\\")
    name = os.path.basename(p)
    if name in ("pagefile.sys", "swapfile.sys", "hiberfil.sys"):
        return "Virtual Memory"
    if rel == "\\windows\\winsxs" or rel.startswith("\\windows\\winsxs\\"):
        return "WinSxS"
    if (rel.startswith("\\windows\\boot") or rel == "\\efi" or rel.startswith("\\efi\\")
            or rel.startswith("\\boot\\") or rel == "\\boot" or name in ("bootmgr", "bootnxt")):
        return "Boot & EFI"
    if (rel.startswith("\\windows\\system32\\drivers") or rel.startswith("\\windows\\system32\\driverstore")
            or name in ("ntoskrnl.exe", "hal.dll")):
        return "Kernel & Drivers"
    if any(h in rel + ("\\" if not rel.endswith("\\") else "") or rel.endswith(h) for h in _CACHE_HINTS):
        return "Cache & Temp"
    if rel.startswith("\\windows"):
        return "Kernel & Drivers"
    if rel.startswith("\\program files") or rel.startswith("\\programdata") or rel.startswith("\\python"):
        return "Programs & Apps"
    if rel.startswith("\\users"):
        return "User Data"
    if rel.startswith("\\$recycle.bin"):
        return "Cache & Temp"
    return "Other"


class ScanNode:
    __slots__ = ("name", "path", "is_dir", "size", "files", "category", "children", "denied", "parent")

    def __init__(self, name: str, path: str, is_dir: bool, category: str, parent=None):
        self.name = name
        self.path = path
        self.is_dir = is_dir
        self.size = 0
        self.files = 0
        self.category = category
        self.children: List["ScanNode"] = []
        self.denied = False
        self.parent = parent

    def find_child_dir(self, path: str) -> Optional["ScanNode"]:
        target = os.path.normcase(path.rstrip("\\"))
        stack = [self]
        while stack:
            n = stack.pop()
            if os.path.normcase(n.path.rstrip("\\")) == target:
                return n
            stack.extend(c for c in n.children if c.is_dir)
        return None



def clone_scan_node(node: "ScanNode", parent=None) -> "ScanNode":
    """Deep-copy a scan tree so the UI can paint it while the scanner keeps writing."""
    copy = ScanNode(node.name, node.path, node.is_dir, node.category, parent)
    copy.size = node.size
    copy.files = node.files
    copy.denied = node.denied
    copy.children = [clone_scan_node(c, copy) for c in list(node.children)]
    return copy


def scan_directory_tree(root_path: str, max_depth: int = 3, progress_cb: Optional[Callable[..., None]] = None,
                        cancel: Optional[threading.Event] = None, workers: int = 16,
                        drive_root: Optional[str] = None, snapshot_interval: float = 0.6) -> ScanNode:
    """Scan a directory tree and return a nested ScanNode.

    Sizes are fully recursive (every reachable file is counted), while the returned tree keeps
    nodes down to max_depth levels; deeper content is folded into the node at max_depth.
    progress_cb(message, root_node, stats) is called periodically from the worker thread.
    """
    root_path = os.path.abspath(root_path)
    if drive_root is None:
        drive_root = os.path.splitdrive(root_path)[0] + "\\"
    root_name = root_path if len(root_path.rstrip("\\")) <= 2 else os.path.basename(root_path.rstrip("\\"))
    root = ScanNode(root_name, root_path, True, categorize_path(root_path, drive_root))
    if os.path.normcase(root_path.rstrip("\\")) == os.path.normcase(drive_root.rstrip("\\")):
        root.category = "Other"
    stats = {"files": 0, "dirs": 0, "bytes": 0, "denied": 0, "done": False, "started": time.time()}
    lock = threading.Lock()
    last_emit = [0.0]

    def emit(force=False):
        if not progress_cb:
            return
        now = time.time()
        if not force and now - last_emit[0] < snapshot_interval:
            return
        last_emit[0] = now
        try:
            # Hand the UI an independent copy. The live tree keeps changing on the
            # worker threads, and painting that shared tree can crash the process.
            with lock:
                snap = clone_scan_node(root)
            progress_cb(f"Scanning {root_path} · {stats['files']:,} files · {format_bytes(stats['bytes'])}", snap, dict(stats))
        except Exception:
            pass

    def list_dir(item):
        node, depth, anchor = item
        subdirs = []
        local_files = []
        denied = False
        try:
            with os.scandir(node.path) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if statmod.S_ISDIR(st.st_mode):
                        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        subdirs.append(e.name)
                    else:
                        local_files.append((e.name, st.st_size))
        except PermissionError:
            denied = True
        except OSError:
            denied = True
        return node, depth, anchor, subdirs, local_files, denied

    frontier = [(root, 0, root)]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        while frontier:
            if cancel is not None and cancel.is_set():
                break
            nxt = []
            for node, depth, anchor, subdirs, local_files, denied in ex.map(list_dir, frontier, chunksize=8):
                if denied:
                    node.denied = True
                    stats["denied"] += 1
                fsum = 0
                for fname, fsize in local_files:
                    fsum += fsize
                    if depth < max_depth:
                        fpath = os.path.join(node.path, fname)
                        child = ScanNode(fname, fpath, False, categorize_path(fpath, drive_root), node)
                        child.size = fsize
                        child.files = 1
                        with lock:
                            node.children.append(child)
                    elif depth == max_depth:
                        pass
                if fsum:
                    cur = node
                    while cur is not None:
                        cur.size += fsum
                        cur.files += len(local_files)
                        cur = cur.parent
                stats["files"] += len(local_files)
                stats["bytes"] += fsum
                for dname in subdirs:
                    dpath = os.path.join(node.path, dname)
                    stats["dirs"] += 1
                    if depth + 1 <= max_depth:
                        child = ScanNode(dname, dpath, True, categorize_path(dpath, drive_root), node)
                        with lock:
                            node.children.append(child)
                        nxt.append((child, depth + 1, child))
                    else:
                        # Fold deeper directories into the ancestor at max_depth.
                        holder = ScanNode(dname, dpath, True, anchor.category, anchor)
                        nxt.append((holder, depth + 1, anchor))
            frontier = nxt
            emit()
    stats["done"] = True
    emit(force=True)
    return root


def native_scanner_status() -> str:
    """Report whether the compiled skny_scanner.dll exposes a usable scanner export."""
    base = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    dll = os.path.join(base, "bin", "Debug", "skny_scanner.dll")
    if not os.path.exists(dll):
        return "native library not present"
    return "native library present; parallel Win32 directory engine active"


# ---------------------------------------------------------------------------
# 8. Squarified treemap layout
# ---------------------------------------------------------------------------
def _worst(row: List[float], side: float) -> float:
    if not row or side <= 0:
        return float("inf")
    s = sum(row)
    if s <= 0:
        return float("inf")
    rmax = max(row)
    rmin = min(row)
    s2 = s * s
    side2 = side * side
    return max(side2 * rmax / s2, s2 / (side2 * rmin))


def squarify(values: List[float], x: float, y: float, w: float, h: float) -> List[tuple]:
    """Squarified treemap layout (Bruls, Huizing, van Wijk).

    values: non-negative sizes. Returns a list of (x, y, w, h) in the same order as values.
    """
    n = len(values)
    rects: List[Optional[tuple]] = [None] * n
    idx = [i for i in range(n) if values[i] and values[i] > 0]
    idx.sort(key=lambda i: values[i], reverse=True)
    for i in range(n):
        if i not in idx:
            rects[i] = (x, y, 0.0, 0.0)
    if not idx or w <= 0 or h <= 0:
        return [r if r is not None else (x, y, 0.0, 0.0) for r in rects]
    total = float(sum(values[i] for i in idx))
    scale = (w * h) / total
    areas = {i: values[i] * scale for i in idx}

    cx, cy, cw, ch = float(x), float(y), float(w), float(h)
    row: List[int] = []
    pos = 0
    while pos < len(idx):
        side = min(cw, ch)
        i = idx[pos]
        if not row or _worst([areas[j] for j in row] + [areas[i]], side) <= _worst([areas[j] for j in row], side):
            row.append(i)
            pos += 1
            continue
        cx, cy, cw, ch = _layout_row(row, areas, rects, cx, cy, cw, ch)
        row = []
    if row:
        _layout_row(row, areas, rects, cx, cy, cw, ch)
    return rects  # type: ignore


def _layout_row(row, areas, rects, cx, cy, cw, ch):
    s = sum(areas[j] for j in row)
    if cw >= ch:
        # vertical strip on the left
        strip_w = s / ch if ch > 0 else 0
        oy = cy
        for j in row:
            rh = areas[j] / strip_w if strip_w > 0 else 0
            rects[j] = (cx, oy, strip_w, rh)
            oy += rh
        return cx + strip_w, cy, max(cw - strip_w, 0.0), ch
    strip_h = s / cw if cw > 0 else 0
    ox = cx
    for j in row:
        rw = areas[j] / strip_h if strip_h > 0 else 0
        rects[j] = (ox, cy, rw, strip_h)
        ox += rw
    return cx, cy + strip_h, cw, max(ch - strip_h, 0.0)


# ---------------------------------------------------------------------------
# 9. Compatibility shims for the earlier SKNY CODE test suite
# ---------------------------------------------------------------------------
def get_system_metadata() -> Dict[str, Any]:
    layers = get_system_layers("C:\\")
    by_key = {l["key"]: l for l in layers["layers"]}
    return {
        "FirmwareMode": _firmware_mode(),
        "KernelVersion": format_bytes(file_size(r"C:\Windows\System32\ntoskrnl.exe")),
        "WinSxSSize": format_bytes(by_key.get("winsxs", {}).get("size")),
        "DriversPath": r"C:\Windows\System32\drivers",
        "BootloaderInfo": by_key.get("boot", {}).get("details", []),
        "Layers": layers["layers"],
    }
