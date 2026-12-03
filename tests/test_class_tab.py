"""按类别集中到 Label Studio 重新检查：只挑当前已收回、含这个类别的图；排除的不算；可限定数据集；每个类别各用一个字段"""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lota import qa


def make_db(root, rows, links):
    (root / "annotations").mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "annotations" / "index.sqlite3")) as db:
        db.execute("CREATE TABLE revisions (task TEXT, image_id TEXT, revision INTEGER, status TEXT, labels TEXT)")
        db.execute("CREATE TABLE current_annotations (task TEXT, image_id TEXT, revision INTEGER)")
        db.execute("CREATE TABLE label_studio_links (base_url TEXT, project_id INTEGER, task TEXT, image_id TEXT, remote_id INTEGER)")
        for image_id, status, labels in rows:
            db.execute("INSERT INTO revisions VALUES ('detect', ?, 2, ?, ?)", (image_id, status, json.dumps(labels)))
            db.execute("INSERT INTO revisions VALUES ('detect', ?, 1, 'accepted', ?)", (image_id, json.dumps([["weed", 0.5, 0.5, 0.1, 0.1]])))
            db.execute("INSERT INTO current_annotations VALUES ('detect', ?, 2)", (image_id,))
        db.executemany("INSERT INTO label_studio_links VALUES ('u', ?, 'detect', ?, ?)", links)
        db.commit()


class ClassTabTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        make_db(self.root, [
            ("a", "accepted", [["weed", 0.5, 0.5, 0.1, 0.1], ["camera", 0.2, 0.2, 0.1, 0.1]]),
            ("b", "accepted", [["camera", 0.5, 0.5, 0.1, 0.1]]),          # 旧版本有 weed，当前版本没有 → 不算
            ("c", "invalid", [["weed", 0.5, 0.5, 0.1, 0.1]]),             # 当前没收进来 → 不算
            ("d", "accepted", [["weed", 0.5, 0.5, 0.1, 0.1]]),
            ("bad", "accepted", [["weed", 0.5, 0.5, 0.1, 0.1]]),          # 排除掉的 → 不算
        ], [(9, "a", 101), (9, "d", 104), (8, "d", 555)])

    def _images(self, version=""):
        with mock.patch("lota.labels.excluded_images", lambda d: {"bad": {}}):
            return qa.images_with_class(self.root, "detect", "weed", version)

    def test_pick_current_accepted_with_class(self):
        self.assertEqual(self._images(), ["a", "d"])

    def test_limit_to_dataset(self):
        ds = self.root / "datasets" / "r3"
        ds.mkdir(parents=True)
        (ds / "manifest.json").write_text(json.dumps({"images": [{"image_id": "d"}, {"image_id": "b"}]}), encoding="utf-8")
        self.assertEqual(self._images("r3"), ["d"])
        with self.assertRaises(ValueError):
            self._images("nope")

    def test_tab_marks_tasks_in_current_project(self):
        seen = {}

        def fake_tab(client, pid, field, value, want, title, **kw):
            seen.update(pid=pid, field=field, value=value, want=want, title=title)
            return {"message": "ok", "tasks": len(want)}
        c = SimpleNamespace(directory=self.root, scenario=SimpleNamespace(task="detect", classes=["weed", "camera"]))
        with mock.patch("lota.labels.excluded_images", lambda d: {"bad": {}}), \
                mock.patch("lota.tasks.require_label_studio", lambda c: {"project_id": 9, "base_url": "http://ls"}), \
                mock.patch("lota.tasks.source_project", lambda d: d), \
                mock.patch("lota.hub.load_settings", lambda d: {"label_studio": {}}), \
                mock.patch("lota.flow._ls_client", lambda ls: object()), \
                mock.patch("lota.flow.ls_tag_tab", fake_tab):
            out = qa.class_tab(c, "weed")
            with self.assertRaises(ValueError):
                qa.class_tab(c, "fence")
        self.assertEqual(seen, {"pid": 9, "field": "lota_class_weed", "value": "1", "want": {101, 104}, "title": "LOTA·重查 weed"})
        self.assertEqual((out["images"], out["not_in_label_studio"]), (2, 0))


if __name__ == "__main__":
    unittest.main()
