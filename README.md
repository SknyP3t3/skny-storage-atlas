# SKNY LABS Storage Atlas

Open-source Windows storage visualizer from [SKNY LABS](https://github.com/SknyP3t3).

Storage Atlas scans a drive, maps where space is used, and shows real disk, partition, and system-file information. It is read-only: it does not delete files.

![SKNY LABS Storage Atlas overview with a preview of the Windows storage visualizer](assets/examples/storage-atlas-overview.jpg)

## Features

- Parallel folder scanner with a synced folder tree and a metallic cushion-shaded treemap
- Physical disk and partition map, including EFI, recovery, and unallocated space
- System allocation cards for boot and EFI files, kernel and drivers, WinSxS, virtual memory, and shadow copies
- Top 100 largest files
- File extension breakdown
- File age distribution: under 30 days, 30–180 days, 6–12 months, and 1+ year
- Duplicate File Hunter using size, then partial and full SHA-256. Duplicates are listed only and are never deleted automatically
- Safe space-reclaim advisor for temporary files, the Recycle Bin, and common caches. The audit is read-only and opens the folder instead of deleting anything
- Snapshot diff that saves a compact JSON snapshot and compares folder growth or shrinkage
- CSV and JSON report export
- Right-click actions to drill into a folder, open it in File Explorer, copy the full path, or open a terminal there
- Header button that opens the SKNY LABS GitHub profile: https://github.com/SknyP3t3

### Storage Map example

![Illustrated Storage Map with a folder tree on the left, allocation details at the top, and a colored treemap below](assets/examples/storage-map.png)

Larger rectangles in the treemap represent more disk space. Select a folder in the tree to explore how its contents contribute to that total.

## Comparison with TreeSize

| Feature | TreeSize Free | TreeSize Professional | SKNY LABS Storage Atlas |
| --- | --- | --- | --- |
| Folder tree with size and percentage | Yes | Yes | Yes, synced with the treemap |
| Treemap | Yes | Yes | Yes, metallic cushion shading |
| Disk and partition overview | Basic | Yes | Yes, physical disks and partitions |
| Boot, kernel, WinSxS, virtual memory, shadow copies | No | No | Yes |
| Largest files | Limited | Yes | Top 100 |
| File type breakdown | Basic | Yes | Yes |
| File age distribution | No | Yes | Yes |
| Duplicate finder | No | Yes | Yes, read-only |
| Snapshot comparison | No | Yes | Yes |
| Space-reclaim advisor | No | Cleanup tools | Yes, read-only |
| CSV and JSON export | Limited | Yes | Yes |
| Open source | No | No | Yes, MIT |

## Install from source

Requires Windows and Python 3.10 or newer.

```powershell
python -m pip install -r requirements.txt
python app.py
```

## Build a Windows executable

```powershell
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name app --icon "assets\skny_labs.ico" --add-data "assets;assets" app.py
```

The executable is written to `dist\app.exe`.

## Privacy and safety

- Scans stay on the local computer.
- The app does not delete files.
- Duplicate results and the space-reclaim advisor only report locations and offer to open a folder.
- Snapshots are stored under the current user's local application data folder.
- The GitHub button opens https://github.com/SknyP3t3 in the browser. The app does not fetch repository lists or scan other installed programs.

## Tests

```powershell
python -m unittest tests.test_atlas
```

## License

MIT License. Copyright (c) 2026 SKNY LABS.
