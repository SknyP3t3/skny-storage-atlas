# tests/test_atlas.py
# SKNY LABS Storage Atlas verification suite
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from system_layers import (  # noqa: E402
    get_volume_info, get_disk_info, get_system_layers, scan_directory_tree,
    squarify, file_size, format_bytes,
)
import atlas_features  # noqa: E402


class TestVolumes(unittest.TestCase):
    def test_volume_discovery(self):
        vols = get_volume_info()
        self.assertIsInstance(vols, list)
        self.assertGreaterEqual(len(vols), 1)
        drives = [v["drive"].upper() for v in vols]
        self.assertIn("C:\\", drives)
        for v in vols:
            self.assertNotIn("Unknown Drive", v["display"])
            self.assertTrue(v["filesystem"])
            self.assertGreater(v["total_bytes"], 0)
            self.assertEqual(v["used_bytes"], v["total_bytes"] - v["free_bytes"])


class TestDisks(unittest.TestCase):
    def test_physical_disks_and_partitions(self):
        info = get_disk_info()
        self.assertGreaterEqual(len(info["disks"]), 1)
        for d in info["disks"]:
            self.assertTrue(d["model"])
            self.assertIn(d["partition_style"], ("GPT", "MBR", "RAW"))
            for p in d["partitions"]:
                self.assertTrue(p["type"])
                self.assertNotEqual(p["type"], "N/A")


class TestSystemLayers(unittest.TestCase):
    def test_locked_system_files_report_sizes(self):
        if os.path.lexists(r"C:\pagefile.sys"):
            page = file_size(r"C:\pagefile.sys")
            self.assertIsNotNone(page)
            self.assertGreater(page, 0)

    def test_system_layers(self):
        data = get_system_layers("C:\\")
        keys = [l["key"] for l in data["layers"]]
        for k in ("boot", "kernel", "winsxs", "virtual_memory", "shadow"):
            self.assertIn(k, keys)


class TestScanner(unittest.TestCase):
    def test_scan_directory_tree(self):
        root = scan_directory_tree(os.path.join(ROOT, "tests"), max_depth=2)
        self.assertGreater(root.files, 0)
        self.assertGreater(root.size, 0)


class TestTreemapMath(unittest.TestCase):
    def test_squarify_area_and_bounds(self):
        values = [600, 400, 300, 200, 100, 50, 20]
        rects = squarify(values, 0, 0, 800, 500)
        self.assertEqual(len(rects), len(values))
        total_area = sum(w * h for _, _, w, h in rects)
        self.assertAlmostEqual(total_area, 800 * 500, delta=1.0)

    def test_squarify_no_overlap(self):
        rects = squarify([10, 9, 8, 7, 6, 5, 4, 3, 2, 1], 0, 0, 400, 300)
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                ax, ay, aw, ah = rects[i]
                bx, by, bw, bh = rects[j]
                overlap_w = min(ax + aw, bx + bw) - max(ax, bx)
                overlap_h = min(ay + ah, by + bh) - max(ay, by)
                self.assertFalse(overlap_w > 1e-3 and overlap_h > 1e-3)


def _make_sample_tree(base):
    os.makedirs(os.path.join(base, "sub"), exist_ok=True)
    with open(os.path.join(base, "big.bin"), "wb") as fh:
        fh.write(b"A" * 5000)
    with open(os.path.join(base, "copy1.bin"), "wb") as fh:
        fh.write(b"B" * 3000)
    with open(os.path.join(base, "sub", "copy2.bin"), "wb") as fh:
        fh.write(b"B" * 3000)
    with open(os.path.join(base, "sub", "notes.txt"), "wb") as fh:
        fh.write(b"hello world")
    with open(os.path.join(base, "same_size_diff.bin"), "wb") as fh:
        fh.write(b"C" * 3000)


class TestInventory(unittest.TestCase):
    def test_top_files_extensions_and_ages(self):
        with tempfile.TemporaryDirectory() as base:
            _make_sample_tree(base)
            inv = atlas_features.scan_inventory(base, top_n=100, workers=2)
            self.assertEqual(inv["top_files"][0]["name"], "big.bin")
            self.assertEqual(inv["top_files"][0]["size"], 5000)
            self.assertLessEqual(len(inv["top_files"]), 100)
            exts = {e["extension"]: e for e in inv["extensions"]}
            self.assertIn(".bin", exts)
            self.assertEqual(exts[".bin"]["files"], 4)
            self.assertEqual(sum(a["files"] for a in inv["ages"]), inv["total_files"])
            self.assertEqual([a["bucket"] for a in inv["ages"]], atlas_features.AGE_BUCKETS)
            self.assertTrue(inv["folders"])

    def test_duplicate_finder(self):
        with tempfile.TemporaryDirectory() as base:
            _make_sample_tree(base)
            res = atlas_features.find_duplicates(base, workers=2)
            self.assertEqual(len(res["groups"]), 1)
            group = res["groups"][0]
            self.assertEqual(group["count"], 2)
            self.assertEqual(group["wasted"], 3000)
            names = sorted(os.path.basename(p) for p in group["paths"])
            self.assertEqual(names, ["copy1.bin", "copy2.bin"])

    def test_snapshot_save_and_diff(self):
        with tempfile.TemporaryDirectory() as base:
            _make_sample_tree(base)
            inv = atlas_features.scan_inventory(base, workers=2)
            old = {"folders": dict(inv["folders"])}
            key = os.path.abspath(base)
            old["folders"][key] = old["folders"].get(key, 0) - 1000
            rows = atlas_features.diff_snapshots(old, inv["folders"])
            match = [r for r in rows if os.path.normcase(r["path"]) == os.path.normcase(key)]
            self.assertEqual(len(match), 1)
            self.assertEqual(match[0]["delta"], 1000)
            path = atlas_features.save_snapshot(inv)
            self.assertTrue(os.path.isfile(path))
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertIn("folders", saved)
            os.remove(path)

    def test_bloat_advisor(self):
        data = atlas_features.audit_bloat()
        self.assertIn("rows", data)
        self.assertGreater(len(data["rows"]), 3)
        self.assertGreaterEqual(data["reclaimable"], 0)
        for row in data["rows"]:
            self.assertTrue(row["name"])
            self.assertTrue(row["status"])

    def test_export_csv_and_json(self):
        with tempfile.TemporaryDirectory() as base:
            _make_sample_tree(base)
            inv = atlas_features.scan_inventory(base, workers=2)
            vols = get_volume_info()
            disks = get_disk_info()
            csv_path = atlas_features.export_report(os.path.join(base, "report.csv"), inv, vols, disks, {})
            json_path = atlas_features.export_report(os.path.join(base, "report.json"), inv, vols, disks, {})
            self.assertGreater(os.path.getsize(csv_path), 50)
            with open(json_path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data["product"], "SKNY LABS Storage Atlas")
            self.assertTrue(data["inventory"]["top_files"])


class TestGitHubProfile(unittest.TestCase):
    def test_github_profile_is_real_account(self):
        self.assertEqual(atlas_features.GITHUB_PROFILE_URL, "https://github.com/SknyP3t3")
        self.assertFalse(hasattr(atlas_features, "detect_local_software"))
        self.assertFalse(hasattr(atlas_features, "github_user_repos"))
        self.assertFalse(hasattr(atlas_features, "local_commits"))


class TestMainWindow(unittest.TestCase):
    def test_main_window_headless_with_tabs(self):
        from PySide6.QtWidgets import QApplication
        import app as atlas_app
        qapp = QApplication.instance() or QApplication([])
        win = atlas_app.MainWindow(autoload=False)
        self.assertEqual(win.tabs.count(), 3)
        labels = [win.tabs.tabText(i) for i in range(3)]
        self.assertEqual(labels, ["Storage Map", "Top Files && Types", "Bonus Pro Tools"])
        self.assertEqual(win.github_btn.text(), "GitHub")
        self.assertEqual(win.github_btn.toolTip(), "https://github.com/SknyP3t3")
        self.assertFalse(hasattr(win, "commit_table"))
        banned = ("fake", "mock", "simulation", "placeholder", "cutscene")
        for text in labels + [win.windowTitle(), win.github_btn.text(), win.export_btn.text()]:
            for word in banned:
                self.assertNotIn(word, text.lower())
        win.close()
        qapp.processEvents()


if __name__ == "__main__":
    unittest.main()
