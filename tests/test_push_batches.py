"""标注系统页“最近提交的批次”：从任务记录里读提交过的批次，一键在 Label Studio 里只看这一批"""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import tests.test_hub_task_scope as scope   # 没装 fastapi 时它会先装上替身
from lota import flow, hub
from lota.store import Scenario, Store
from tests.test_qa_tab import FakeLS

LS = scope.LS


def _push_job(store, project, ids, task="", pushed=None, status="succeeded", created=1.0, tool="labels.push"):
    args = {"image_ids": ids, **({"annotation_task": task} if task else {})}
    job_id = f"job{created}"
    spec = {"name": "提交", "steps": [{"id": "result", "tool": tool, "args": args}]}
    outputs = {"result": {"pushed": len(ids) if pushed is None else pushed, "existing": 0, "project_id": 9}}
    with store.connection() as db:
        db.execute("INSERT INTO jobs(id,project_id,revision,kind,spec,inputs,outputs,status,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (job_id, project, 1, tool, json.dumps(spec), "{}", json.dumps(outputs), status, created, created))
    return job_id


class PushBatchesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "runtime")
        self.store.save_project("site", Scenario.model_validate({
            "name": "Site", "classes": ["mcb"], "label_studio": {**LS, "project_id": 13},
            "annotation_tasks": {"weeds": {"name": "Weeds", "task": "detect", "classes": ["weeds", "breakers"],
                                           "label_studio": {**LS, "project_id": 9}}}}))
        self.router = scope.FakeRouter()
        hub.register_overview(self.router, SimpleNamespace(store=self.store), lambda pid: self.store.project_dir(pid))

    def tearDown(self):
        self.tmp.cleanup()

    def test_lists_batches_of_current_task_newest_first(self):
        _push_job(self.store, "site", ["a", "b"], task="weeds", created=10)
        new = _push_job(self.store, "site", ["c", "d", "e"], task="weeds", created=20)
        _push_job(self.store, "site", ["x"], created=30)                          # 子项目默认，不是这个标注任务
        _push_job(self.store, "site", ["y"], task="weeds", status="failed", created=40)
        with mock.patch("lota.learning.human_labels", lambda d: {"c": "breakers", "d": "breakers"}):
            out = self.router.routes[("GET", "/projects/{project_id}/hub/push-batches")]("site", annotation_task="weeds")
        self.assertEqual([b["images"] for b in out], [3, 2])
        self.assertEqual(out[0]["job_id"], new)
        self.assertEqual(out[0]["categories"], [["breakers", 2], ["未归类", 1]] if isinstance(out[0]["categories"][0], list)
                         else [("breakers", 2), ("未归类", 1)])
        self.assertNotIn("image_ids", out[0])

    def test_batch_tab_marks_only_that_batch(self):
        job = _push_job(self.store, "site", ["c", "d"], task="weeds")
        started = []
        with mock.patch.object(flow, "batch_tab_start", lambda d, cfg, ids, public: started.append((Path(d), cfg["project_id"], ids)) or {"running": True}), \
                mock.patch.object(hub, "load_settings", lambda d: {"label_studio": {"public_url": "http://pub"}}):
            self.router.routes[("POST", "/projects/{project_id}/hub/batch-tab")]("site", {"job_id": job, "annotation_task": "weeds"})
            with self.assertRaises(Exception):
                self.router.routes[("POST", "/projects/{project_id}/hub/batch-tab")]("site", {"job_id": "nope", "annotation_task": "weeds"})
        self.assertEqual(started[0][1:], (9, ["c", "d"]))
        self.assertEqual(started[0][0].parts[-2:], ("annotation-tasks", "weeds"))

    def test_batch_tab_tags_tasks_in_label_studio(self):
        root = Path(self.tmp.name) / "task"
        (root / "annotations").mkdir(parents=True)
        with closing(sqlite3.connect(root / "annotations" / "index.sqlite3")) as db:
            db.execute("CREATE TABLE label_studio_links (image_id TEXT, project_id INTEGER, remote_id INTEGER)")
            db.executemany("INSERT INTO label_studio_links VALUES (?,?,?)", [("c", 9, 201), ("d", 9, 202), ("old", 9, 100), ("c", 8, 999)])
            db.commit()
        client = FakeLS([{"id": 100, "data": {"image": "o", "lota_batch": "1"}}, {"id": 201, "data": {"image": "c"}},
                         {"id": 202, "data": {"image": "d"}}])
        with mock.patch.object(flow, "_ls_client", lambda cfg: client):
            out = flow.batch_tab(root, {"project_id": 9}, ["c", "d", "gone"], "http://pub")
        self.assertEqual(client.tasks[201]["data"], {"image": "c", "lota_batch": "1"})
        self.assertEqual(client.tasks[100]["data"], {"image": "o"})          # 上一批的标记去掉
        self.assertEqual(out["url"], "http://pub/projects/9/data?tab=7")
        self.assertEqual(client.views[0]["data"]["title"], flow.BATCH_TAB_TITLE)
        self.assertIn("1 张不在项目 #9", out["message"])
        with mock.patch.object(flow, "_ls_client", lambda cfg: client), self.assertRaises(ValueError):
            flow.batch_tab(root, {"project_id": 9}, ["gone"])


if __name__ == "__main__":
    unittest.main()
