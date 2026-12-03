"""节点式工作流：节点目录（中文说明、类型化输入输出、参数默认值和提示）+ 新工具 + 结果复核接口。

节点 = 引擎工具。前端（static/flow.js，基于 LiteGraph.js）把连好的节点图转成引擎 Workflow：
按连线拓扑排序成 steps，连线变成 {"$ref": "上游步骤.字段"}；执行、断点续跑都由引擎 worker 负责。

插槽类型：IMAGES（图片 ID 列表）、DATASET（数据集版本）、MODEL（模型版本）、
PREDICTIONS（检测结果）、METRICS（评估指标）、REVIEW（复核单）。只有同类型的插槽能连。
"""
import hashlib
import json
import time
from pathlib import Path
from typing import Literal

from pydantic import Field

from . import config as deploy
from .store import Spec
from .tools import TOOLS, Selection, Tool
from . import progress as job_progress
from . import cleanup  # noqa: F401  注册：移除类别 / 排除 / 删除照片
from . import vlmcheck  # noqa: F401  注册：AI 预检（qwen 看图，从旧 7870 巡检图片筛选迁移）
from . import hub  # noqa: F401  注册：模型导出、评估记录（模型中心）
from . import media  # noqa: F401  注册：图像增强、视频抽帧、视频标注
from . import qa  # noqa: F401  注册：找标注错误
from . import backends_tv  # noqa: F401  注册：非 YOLO 经典分类网络、语义分割

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _fresh_dir(path):
    """新建一个不存在的文件夹；同名（同一秒内连续运行）就加 -2、-3…"""
    path = Path(path)
    cand, i = path, 1
    while True:
        try:
            cand.mkdir(parents=True, exist_ok=False)
            return cand
        except FileExistsError:
            i += 1
            cand = path.with_name(f"{path.name}-{i}")


def _images(folder: Path, recursive: bool):
    it = folder.rglob("*") if recursive else folder.glob("*")
    return sorted(p for p in it if p.is_file() and p.suffix.lower() in IMAGE_EXT)


# ── 新工具 ────────────────────────────────────────────────────────────────
class ImportFolder(Spec):
    folder: str = Field(min_length=1)
    recursive: bool = True


def import_folder(c, folder, recursive=True):
    """扫描一个文件夹（必须在引擎允许的目录下），按内容去重后复制进项目（源文件不动）。"""
    from .catalog import extract, scan
    root = c.engine.allowed_source(folder, directory=True)
    name = ("folder-" + hashlib.sha1(str(root).encode()).hexdigest()[:8])
    summary = scan(c.directory, [{"name": name, "path": str(root), "recursive": recursive}],
                   limit=1000000, stability_seconds=0)
    ids = list(dict.fromkeys(_sha256(p) for p in _images(root, recursive)))
    from .catalog import _database
    with _database(c.directory) as db:  # 用户删过的图片跳过（扫描也不会再登记它们）
        gone = {r[0] for r in db.execute("SELECT image_id FROM deleted")}
    skipped = len([i for i in ids if i in gone])
    ids = [i for i in ids if i not in gone]
    if len(ids) > 1000:
        raise ValueError(f"文件夹里有 {len(ids)} 张图，一次最多 1000 张，请分成多个文件夹")
    if ids:
        extract(c.directory, ids)
    return {"image_ids": ids, "count": len(ids), "skipped_deleted": skipped, "folder": str(root),
            "scan": {k: v for k, v in summary.items() if not isinstance(v, (list, dict))}}


class ImportYolo(Spec):
    images_folder: str = Field(min_length=1)
    labels_folder: str | None = None
    image_ids: list[str] | None = None   # 只用于连线排序（上游“导入图片文件夹”先跑完）


def _label_path(img: Path, images_root: Path, labels_root: Path | None) -> Path:
    rel = img.relative_to(images_root).with_suffix(".txt")
    if labels_root:
        return labels_root / rel
    parts = list(img.with_suffix(".txt").parts)  # 默认：路径里的 images 换成 labels（YOLO 标准目录）
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] == "images":
            parts[i] = "labels"
            break
    return Path(*parts)


def _yolo_results(txt: Path, classes: list[str]):
    results = []
    if txt.is_file():
        for line in txt.read_text(errors="ignore").splitlines():
            parts = line.split()
            if len(parts) < 5:
                continue
            k, nums = int(float(parts[0])), [float(x) for x in parts[1:]]
            if not 0 <= k < len(classes):
                raise ValueError(f"{txt.name} 里的类别编号 {k} 超出子项目类别 {classes}")
            if len(nums) == 4:
                cx, cy, w, h = nums
                x1, y1, x2, y2 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
            else:  # 多边形：取外接框
                xs, ys = nums[0::2], nums[1::2]
                x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
            x1, y1, x2, y2 = max(0, x1), max(0, y1), min(1, x2), min(1, y2)
            if x2 - x1 > 1e-4 and y2 - y1 > 1e-4:
                results.append({"type": "rectanglelabels", "from_name": "label", "to_name": "image",
                                "value": {"x": x1 * 100, "y": y1 * 100, "width": (x2 - x1) * 100,
                                          "height": (y2 - y1) * 100, "rectanglelabels": [classes[k]]}})
    results.append({"type": "choices", "from_name": "coverage", "to_name": "image",
                    "value": {"choices": ["Targets reviewed" if results else "No target"]}})
    return results


def import_yolo(c, images_folder, labels_folder=None, image_ids=None):
    """把现成的 YOLO 标签（txt）导入为已复核标注：有框 = 已复核全部目标，没框 = 已复核无目标。"""
    from .labels import import_annotations
    if c.scenario.task != "detect":
        raise ValueError("YOLO 检测标签只能导入到检测类子项目")
    images_root = c.engine.allowed_source(images_folder, directory=True)
    labels_root = c.engine.allowed_source(labels_folder, directory=True) if labels_folder else None
    classes = list(c.scenario.classes)
    tasks, boxes = [], 0
    for img in _images(images_root, True):
        res = _yolo_results(_label_path(img, images_root, labels_root), classes)
        boxes += len(res) - 1
        tasks.append({"data": {"image_id": _sha256(img), "source": "YOLO 标签导入"},
                      "annotations": [{"result": res, "was_cancelled": False}]})
    if not tasks:
        raise ValueError("文件夹里没有图片")
    out = import_annotations(c.directory, tasks, classes, task="detect")
    out["boxes"] = boxes
    out["image_ids"] = [t["data"]["image_id"] for t in tasks]
    return out


class Coverage(Spec):
    predictions: list[dict] = Field(min_length=1, max_length=1000)
    label: str = Field(default="", max_length=64)   # 空 = 所有目标
    region: str = Field(default="lower_half", pattern="^(full|lower_half|lower_third)$")
    min_confidence: float = Field(default=0.5, ge=0, le=1)
    threshold: float = Field(default=0.05, ge=0, le=1)


REGION_FRAC = {"full": 1.0, "lower_half": 0.5, "lower_third": 1 / 3}


def coverage_of(pred: dict, label: str, region: str, min_conf: float) -> float:
    w, h = pred.get("width") or 1, pred.get("height") or 1
    frac = REGION_FRAC[region]
    y0 = h * (1 - frac)
    area = 0.0  # 简化：框面积相加（重叠会略高估），够用于阈值判定
    for d in pred.get("detections") or []:
        if (label and d.get("label") != label) or d.get("confidence", 0) < min_conf:
            continue
        x1, y1, x2, y2 = d["xyxy"]
        y1 = max(y1, y0)
        if y2 > y1 and x2 > x1:
            area += (x2 - x1) * (y2 - y1)
    return min(1.0, area / (w * h * frac))


def judge_coverage(c, predictions, label="", region="lower_half", min_confidence=0.5, threshold=0.05):
    """按目标框覆盖率判定（如“杂草多”）：覆盖率 > 阈值 = 超标；生成复核单，网页上看图、调阈值、人工确认。"""
    items = []
    for p in predictions:
        cov = coverage_of(p, label, region, min_confidence)
        items.append({"image_id": p.get("image_id"), "width": p.get("width"), "height": p.get("height"),
                      "detections": [d for d in p.get("detections") or [] if not label or d.get("label") == label],
                      "coverage": round(cov, 4), "flagged": cov > threshold})
    review_id = f"{c.job_id[:8]}-{c.step_id}"
    folder = Path(c.directory) / "reviews"
    folder.mkdir(exist_ok=True)
    (folder / f"{review_id}.json").write_text(json.dumps({
        "review_id": review_id, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "label": label,
        "params": {"region": region, "min_confidence": min_confidence, "threshold": threshold},
        "items": items}, ensure_ascii=False), encoding="utf-8")
    flagged = [i["image_id"] for i in items if i["flagged"] and i["image_id"]]
    return {"review_id": review_id, "total": len(items), "flagged": len(flagged), "flagged_ids": flagged,
            "threshold": threshold}


# ── 抽图：从“照片类型”页某个图库的归类结果按照片类型取原图 ─────────────────
IMPORTS = deploy.IMPORTS_DIR


class PickType(Spec):
    photo_type: str = Field(min_length=1, max_length=64)
    only_confirmed: bool = False
    limit: int = Field(default=100, ge=1, le=1000)
    seed: int = 42
    library: str = ""          # 照片类型页的图库代号；空 = 默认图库


def pick_type(c, photo_type, only_confirmed=False, limit=100, seed=42, library=""):
    """按⑤页的照片类型（人工确认优先、否则模型预测）随机抽 N 张原图，复制进项目。抽过的不会重复抽。"""
    import random, shutil
    from . import imagelib
    L = imagelib.get(library)
    TAX = L.taxonomy
    eff, human = L.effective_types(), L.confirmed_labels()
    if photo_type not in TAX:
        raise ValueError(f"照片类型 {photo_type} 不在清单里")
    pool = [p for p, t in eff.items() if t == photo_type and (not only_confirmed or human.get(p) == photo_type)]
    project = Path(c.directory).name
    log = IMPORTS / project / "picked.json"   # 记录抽过的，下次不重复
    picked = set(json.loads(log.read_text())) if log.is_file() else set()
    pool = sorted(p for p in pool if p not in picked)
    random.Random(seed).shuffle(pool)
    chosen = pool[:limit]
    if not chosen:
        raise ValueError(f"“{TAX[photo_type]['name']}”没有可抽的新图片（已抽过 {len(picked)} 张）")
    folder = IMPORTS / project / f"{photo_type}-{time.strftime('%Y%m%d-%H%M%S')}"
    folder = _fresh_dir(folder)
    copied = {}   # 复制后的文件 → ⑤页里是不是人工确认过
    for p in chosen:  # 复制，源图不动
        src = Path(L.locate(p))
        dst, n = folder / src.name, 1
        while dst.exists():   # 不同文件夹里的同名照片，别互相覆盖
            n += 1
            dst = folder / f"{src.stem}-{n}{src.suffix}"
        shutil.copy2(src, dst)
        copied[dst] = human.get(p) == photo_type
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps(sorted(picked | set(chosen)), ensure_ascii=False))
    out = import_folder(c, str(folder), recursive=False)
    # 带上类别：⑤页人工确认过的 → 直接算本子项目已确认；只是模型预测的 → 归到这类、待复核
    kept = set(out["image_ids"])
    confirmed, predicted = set(), set()
    for dst, is_human in copied.items():
        key = _sha256(dst)
        if key in kept:
            (confirmed if is_human else predicted).add(key)
    predicted -= confirmed
    _ensure_category(c, photo_type, TAX[photo_type])
    from .learning import human_labels
    mine = human_labels(c.directory)
    # 本子项目里已经人工确认成别的类别的（比如先归了杂草，照片类型页又说是接地），保留原来的，不覆盖；结果里列出来让人看
    conflicts = sorted(k for k in confirmed | predicted if mine.get(k) not in (None, photo_type))
    confirmed -= set(conflicts)
    if confirmed:
        from .learning import confirm
        confirm(c, sorted(confirmed), photo_type)
    if predicted:
        from .sorting import store_results
        store_results(c.directory, [{"image_id": k, "category": photo_type, "review": "pending", "provenance": "photo_types",
                                     "candidates": [{"label": photo_type, "source": "照片类型页模型预测"}]}
                                    for k in sorted(predicted) if k not in mine])
    out.update({"photo_type": photo_type, "pool_left": len(pool) - len(chosen), "picked_before": len(picked),
                "confirmed": len(confirmed), "predicted": len(predicted),
                "kept_existing": len(conflicts), "kept_existing_ids": conflicts[:50]})
    if conflicts:
        out["note"] = (f"{len(conflicts)} 张在本子项目里已经确认成别的类别，保留原来的类别没改（一张照片只能有一个类别）。"
                       "要改的话，在原图与分拣里选中后用“确认所选图片类别”")
    return out


class BackfillTypes(Spec):
    only_confirmed: bool = False
    dry_run: bool = False
    library: str = ""          # 照片类型页的图库代号；空 = 默认图库


def backfill_types(c, only_confirmed=False, dry_run=False, library=""):
    """给子项目里已有的图补类别：按⑤“照片类型”页的结果。对得上的两种图：
    ① 以前“按照片类型抽图”复制进来的（picked.json 记着原图路径，按内容哈希对）；② 直接扫描原图目录收进来的（按原始路径对）。
    ⑤页人工确认过的 → 本子项目已确认；只是模型预测的 → 归到这类、待复核。本子项目已经人工确认过的图不动；“其他/无关”（临时仓库）不补。"""
    from collections import Counter
    from . import imagelib
    from .catalog import _database
    from .learning import human_labels
    L = imagelib.get(library)
    TAX = L.taxonomy
    eff, human = L.effective_types(), L.confirmed_labels()
    with _database(c.directory) as db:
        ids = {r[0] for r in db.execute("SELECT image_id FROM images")}
        paths = list(db.execute("SELECT image_id, path FROM observations"))
    found = {}   # image_id → ⑤页原图路径
    for key, path in paths:   # ② 按原始路径
        if path in eff:
            found.setdefault(key, path)
    log = IMPORTS / Path(c.directory).name / "picked.json"
    missing = 0
    for p in (json.loads(log.read_text()) if log.is_file() else []):   # ① 按内容哈希
        if p not in eff:
            continue           # 不是这个图库的照片
        src = Path(L.locate(p))
        if not src.is_file():
            missing += 1
            continue
        key = _sha256(src)
        if key in ids:
            found.setdefault(key, p)
    mine = human_labels(c.directory)
    confirmed, predicted, skipped = {}, {}, Counter()
    for key, p in found.items():
        t = eff.get(p)
        if not t or t == imagelib.BIN or t not in TAX:
            skipped["其他/无关或没有类型"] += 1
        elif key in mine:
            skipped["本子项目已人工确认"] += 1
        elif human.get(p) == t:
            confirmed.setdefault(t, []).append(key)
        elif only_confirmed:
            skipped["只是模型预测"] += 1
        else:
            predicted.setdefault(t, []).append(key)
    if not dry_run:
        from .learning import confirm
        from .sorting import store_results
        for t in sorted(set(confirmed) | set(predicted)):
            _ensure_category(c, t, TAX[t])
        for t, keys in confirmed.items():
            confirm(c, keys, t)
        store_results(c.directory, [{"image_id": k, "category": t, "review": "pending", "provenance": "photo_types",
                                     "candidates": [{"label": t, "source": "照片类型页模型预测"}]}
                                    for t, keys in predicted.items() for k in keys])
    name = lambda t: TAX[t].get("name", t)
    return {"dry_run": dry_run, "images": len(ids), "matched": len(found),
            "confirmed": sum(map(len, confirmed.values())), "predicted": sum(map(len, predicted.values())),
            "by_type": {name(t): {"confirmed": len(confirmed.get(t, [])), "predicted": len(predicted.get(t, []))}
                        for t in sorted(set(confirmed) | set(predicted))},
            "skipped": dict(skipped), "picked_missing": missing}


def _ensure_category(c, key, taxonomy=None):
    """子项目还没有这个类别（或停用了）→ 加进场景类别并启用；名称优先用标准照片类型清单，其次用⑤页的类型总表"""
    cats = c.scenario.categories
    if key in cats and cats[key].enabled:
        return
    from .store import Scenario
    from .tasks import project_id_of
    project = project_id_of(c)
    current = c.engine.store.project(project)
    config = dict(current["config"])
    categories = dict(config.get("categories") or {})
    if key in categories:
        categories[key] = {**dict(categories[key]), "enabled": True}
    else:
        std = _standard_categories().get(key)
        t = taxonomy or {}
        categories[key] = {**std, "enabled": True} if std else {
            "name": t.get("name") or key, "name_en": t.get("name_en", ""), "description": "", "enabled": True}
    config["categories"] = categories
    c.engine.save(project, Scenario.model_validate(config), current["revision"])
    c.scenario = c.scenario.model_copy(update={"categories": Scenario.model_validate(config).categories})  # 标注任务里只换类别，任务的标签表不动


def _ls_client(cfg):
    """连接 Label Studio；令牌没配好时给出中文提示。"""
    from .labels import LabelStudioClient
    try:
        return LabelStudioClient.from_config(cfg)
    except ValueError as e:
        if "unset" in str(e) or "token" in str(e).lower():
            import os
            name = (cfg or {}).get("token_env") or "LABEL_STUDIO_TOKEN"
            if name != "LABEL_STUDIO_TOKEN" and os.environ.get("LABEL_STUDIO_TOKEN"):   # 令牌其实配了，是连接里的变量名写错了
                raise ValueError(f"这个 Label Studio 连接读的令牌变量是 {name}，但引擎里没有这个变量（已配置的是 LABEL_STUDIO_TOKEN）："
                                 "到“管理标注任务”选这个任务，把“令牌环境变量”改成 LABEL_STUDIO_TOKEN 保存") from e
            raise ValueError(f"还没配置 Label Studio 令牌（变量 {name}）：在 Label Studio 右上角头像 → Account & Settings 复制访问令牌，"
                             f"写进引擎目录的 .env（一行 {name}=令牌），"
                             "然后 bash engine.sh restart") from e
        raise


# ── Label Studio：建项目 + 带模型预框推送 ─────────────────────────────────────
class LsSetup(Spec):
    base_url: str = "http://127.0.0.1:8081"
    title: str | None = None
    token_env: str = "LABEL_STUDIO_TOKEN"
    local_files_root: str = str(deploy.DATA_ROOT)
    new: bool = False   # True = 已连接过也新建一个（加了类别、旧项目缺“Targets reviewed”选项时用），旧项目留在 Label Studio 里不动


def ls_setup(c, base_url="http://127.0.0.1:8081", title=None, token_env="LABEL_STUDIO_TOKEN",
             local_files_root=str(deploy.DATA_ROOT), new=False):
    """给当前子项目建一个 Label Studio 项目（标注模板由引擎按当前类别生成，含确认选项），并登记本地图片目录；
    已连接过就直接复用（new=True 时新建一个并切换过去）。"""
    from .labels import LabelStudioClient, label_config
    from .tasks import project_id_of, source_project, task_id_of
    project, task_id = project_id_of(c), task_id_of(c)
    root = source_project(c.directory)
    if c.scenario.label_studio and not new:
        return {"project_id": c.scenario.label_studio.project_id, "reused": True,
                "url": f"{c.scenario.label_studio.base_url}/projects/{c.scenario.label_studio.project_id}"}
    cfg = {"base_url": base_url, "token_env": token_env}
    client = _ls_client(cfg)
    created = client._request("POST", "/api/projects/", payload={
        "title": title or f"LOTA · {c.scenario.name}" + (f" · {c.scenario.annotation_tasks[task_id].name}" if task_id else ""),
        "label_config": _pose_cfg(c) or label_config(list(c.scenario.classes), c.scenario.task)})
    pid = created["id"]
    from .hub import guideline_text, sync_guideline
    text = guideline_text(c.directory)   # 标注任务（没有就用子项目）写过标注规范：同步成新项目的标注说明
    if text.strip():
        try:
            sync_guideline({**cfg, "project_id": pid}, text)
        except Exception:
            pass
    raw = (root / "raw").resolve()   # 原图在子项目目录，标注任务共用
    raw.mkdir(exist_ok=True)
    client._request("POST", "/api/storages/localfiles", payload={  # 允许 Label Studio 读引擎复制进来的原图
        "project": pid, "path": str(raw), "use_blob_urls": True, "title": "LOTA raw"})
    from .store import Scenario
    current = c.engine.store.project(project)
    config = dict(current["config"])
    ls = {"base_url": base_url, "project_id": pid, "token_env": token_env, "local_files_root": local_files_root}
    if task_id:   # 标注任务：连接记在任务自己身上，不动子项目的默认连接
        tasks = dict(config.get("annotation_tasks") or {})
        tasks[task_id] = {**dict(tasks[task_id]), "label_studio": ls}
        config["annotation_tasks"] = tasks
    else:
        config["label_studio"] = ls
    c.engine.save(project, Scenario.model_validate(config), current["revision"])  # 走引擎校验，记一个新配置版本
    old = c.scenario.label_studio.project_id if c.scenario.label_studio else None
    return {"project_id": pid, "reused": False, "url": f"{base_url}/projects/{pid}", "previous_project_id": old}


# ── 送回复核（通用）：子项目加了新类别后，旧标注没检查过新类别；或旧 Label Studio 项目里有收不进来的标注。
#    把这些图带着已有的框送进当前 Label Studio 项目重新确认；可选一个模型给“标注时还没有的类别”预画框。任何子项目、任何类别都适用。
class Rereview(Spec):
    which: str = Field(default="all", pattern="^(all|stale|rejected)$")
    selector: str = ""                       # 用哪个模型给新类别预画框；空 = 不用模型
    confidence: float = Field(default=0.25, ge=0, le=1)
    device: str = "0"
    limit: int = Field(default=1000, ge=1, le=1000)
    preselect: bool = True    # 预先选好 Targets reviewed（有框）/ No target（没框）：看一眼直接提交，或在 Label Studio 里整批“从预测生成标注”
    replace: bool = False     # 已在当前 Label Studio 项目里、但还没人标过的任务：删掉重送（换成新的预填）；已经有人标过的不动
    spot_check: float = Field(default=0.1, ge=0, le=1)   # “可整批确认”里随机抽这么多放进“要看”（防止不看就认可）


def rereview_candidates(directory, task, classes):
    """要重新确认的图 → {image_id: (原因, 已有的框, 标注时的类别清单)}
    stale    = 已通过，但标注时的类别清单和现在不一样（后来加了类别，没检查过新类别）
    rejected = 回收了但没通过（类别名对不上、没选 Targets reviewed 等），里面有能用的框"""
    import sqlite3
    from contextlib import closing
    from .labels import _class_name, schema_ok
    db = Path(directory) / "annotations" / "index.sqlite3"
    if not db.is_file():
        return {}
    schema = {"task": task, "classes": list(classes)}
    with closing(sqlite3.connect(db, timeout=10)) as conn:
        rows = conn.execute("SELECT r.image_id, r.status, r.original FROM current_annotations c JOIN revisions r "
                            "ON r.task=c.task AND r.image_id=c.image_id AND r.revision=c.revision WHERE c.task=?", (task,)).fetchall()
    out = {}
    for image_id, status, original in rows:
        try:
            entries = json.loads(original)
        except (TypeError, ValueError):
            continue
        entries = [e for e in (entries if isinstance(entries, list) else [entries]) if isinstance(e, dict)]
        sent = next((e.get("_ailabel_schema") for e in entries if e.get("_ailabel_schema")), None)
        boxes = []
        for e in entries:
            anns = [a for a in (e.get("annotations") or []) if isinstance(a, dict) and isinstance(a.get("result"), list)
                    and not a.get("was_cancelled") and not a.get("skipped")]
            for item in (anns[-1]["result"] if anns else []):
                v = item.get("value") if isinstance(item, dict) else None
                if not isinstance(v, dict) or item.get("type") != "rectanglelabels":
                    continue
                name = _class_name(v.get("rectanglelabels"), classes)
                if name and all(k in v for k in ("x", "y", "width", "height")):
                    boxes.append({"x": v["x"], "y": v["y"], "width": v["width"], "height": v["height"],
                                  "rotation": v.get("rotation", 0), "rectanglelabels": [name]})
        old_classes = (sent or {}).get("classes") or []
        if status == "accepted" and sent and not schema_ok(sent, task, classes, directory):   # 认定过“旧图不含新类别”的不算旧标注
            out[image_id] = ("stale", boxes, old_classes)
        elif status in ("invalid", "unlabeled") and boxes:
            out[image_id] = ("rejected", boxes, old_classes)
    return out


def rereview(c, which="all", selector="", confidence=0.25, device="0", limit=1000, preselect=True, replace=False, spot_check=0.1):
    """把要重新确认的图带着已有的框送进当前 Label Studio 项目：打开就有框，补画新类别、改错框，再选 Targets reviewed 提交。
    选了模型的话，再用它给“标注时还没有的类别”预画框。已经在当前 Label Studio 项目里的图不重复送。"""
    from .labels import _classes, _make_tasks, _project_names, _remote_tasks_by_image
    from .tasks import require_label_studio
    ls = require_label_studio(c)
    task, classes = c.scenario.task, list(c.scenario.classes)
    if task != "detect":
        raise ValueError("送回复核目前只支持检测（画框）任务")
    cands = rereview_candidates(c.directory, task, classes)
    if which != "all":
        cands = {k: v for k, v in cands.items() if v[0] == which}
    client = _ls_client(ls)
    existing = _remote_tasks_by_image(client, ls["project_id"], _project_names(c.directory), task)
    replaced = 0
    if replace:   # 还没人标过的任务删掉重送；有标注（含跳过/取消）或草稿的不动
        from .labels import _matches_task
        untouched = {r["data"]["image_id"]: r["id"] for r in client.list_tasks(ls["project_id"])
                     if _matches_task(r, _project_names(c.directory), task) and r["data"].get("image_id") in cands
                     and not (r.get("total_annotations") or r.get("cancelled_annotations") or r.get("annotations") or r.get("drafts"))}
        for key, remote_id in list(untouched.items())[:limit]:
            client._request("DELETE", f"/api/tasks/{remote_id}")
            existing.pop(key, None)
            replaced += 1
    todo = [k for k in sorted(cands) if k not in existing][:limit]
    out = {"candidates": len(cands), "already_in_label_studio": len([k for k in cands if k in existing]),
           "stale": sum(1 for v in cands.values() if v[0] == "stale"),
           "rejected": sum(1 for v in cands.values() if v[0] == "rejected"),
           "url": f"{ls['base_url']}/projects/{ls['project_id']}"}
    if not todo:
        return {**out, "pushed": 0, "boxes": 0, "replaced": replaced, "image_ids": []}
    model_boxes, suspect = {}, {}   # suspect[key] = 模型在“标注时还没有的类别”上发现了疑似目标（哪怕把握很低）
    if selector:
        from .models import predict
        paths = c.image_paths(todo)
        # 用很低的门槛（5%）跑一遍：低于“预框置信度下限”的框不画，但用来判断这张图要不要人看
        result = predict(c.directory, selector, paths, output=f"{c.job_id}-{c.step_id}-rereview.json",
                         confidence=min(confidence, 0.05), device=device)
        by_path = {str(Path(p["path"]).resolve()): p for p in result.get("predictions", [])}
        for key, path in zip(todo, paths):
            p = by_path.get(str(Path(path).resolve()), {})
            w, h = p.get("width") or 1, p.get("height") or 1
            new = set(classes) - set(cands[key][2])   # 只要标注时还没有的类别
            suspect[key] = any(d.get("label") in new for d in p.get("detections") or [])
            model_boxes[key] = [{"x": d["xyxy"][0] / w * 100, "y": d["xyxy"][1] / h * 100,
                                 "width": (d["xyxy"][2] - d["xyxy"][0]) / w * 100,
                                 "height": (d["xyxy"][3] - d["xyxy"][1]) / h * 100,
                                 "rotation": 0, "rectanglelabels": [d["label"]], "_score": d.get("confidence")}
                                for d in p.get("detections") or [] if d.get("label") in new and (d.get("confidence") or 0) >= confidence]
    tasks = _make_tasks(c.directory, todo, local_files_root=ls.get("local_files_root"), media_base=ls.get("media_base"), task=task)
    n_boxes = 0
    for t in tasks:
        key = t["data"]["image_id"]
        res = []
        for b in cands[key][1] + model_boxes.get(key, []):
            b = dict(b)
            score = b.pop("_score", None)
            res.append({"from_name": "objects", "to_name": "image", "type": "rectanglelabels", "value": b,
                        **({"score": score} if score is not None else {})})
        n_boxes += len(res)
        if preselect:   # 预选确认：有框 = 框都画完了；没框 = 图里没有目标（打开后看一眼，不对就改）
            res.append({"from_name": "coverage", "to_name": "image", "type": "choices",
                        "value": {"choices": ["Targets reviewed" if res else "No target"]}})
        # 预测版本名按批次区分：在 Label Studio 任务列表里按 “Prediction model versions” 筛选，就能只整批确认其中一批
        batch = "加类别前的旧标注" if cands[key][0] == "stale" else "以前没收进来的标注"
        tag = "previously_rejected" if cands[key][0] == "rejected" else "stale"
        if selector:   # 按模型结果再分：没发现新类别的可以整批确认；发现了的要人看一眼
            spot = not suspect.get(key) and int(key[:8], 16) / 0xFFFFFFFF < spot_check   # 按图片编号固定抽，重送也是同一批
            if suspect.get(key) or spot:
                batch += "·模型发现新类别（要看）" if suspect.get(key) else "·随机抽查（要看）"
                tag = "look"
            else:
                batch += "·模型没发现新类别（可整批确认）"
                tag = "bulk_ok"
        t["data"]["review_batch"] = tag   # 英文批次标记：Label Studio 里按它建标签页 / 筛选
        t["predictions"] = [{"model_version": f"复核·{batch}" + (f" + {selector}" if selector else ""), "result": res}]
        t["data"]["ailabel_label_schema"] = {"task": task, "classes": _classes(classes, task)}   # 这次复核按现在的全部类别
    for i in range(0, len(tasks), 100):
        client.import_tasks(ls["project_id"], tasks[i:i + 100])
    _review_views(client, ls["project_id"], {t["data"]["review_batch"] for t in tasks})
    return {**out, "pushed": len(tasks), "boxes": n_boxes, "replaced": replaced,
            "model_found_new": sum(1 for k in todo if suspect.get(k)) if selector else None, "image_ids": todo}


REVIEW_VIEWS = {"look": "复核·要看（模型发现新类别）", "bulk_ok": "复核·可整批确认（模型没发现新类别）",
                "stale": "复核·加类别前的旧标注", "previously_rejected": "复核·以前没收进来的"}


def _review_views(client, project_id, batches):
    """在 Label Studio 项目里按批次建标签页（Data Manager 的 Tab），点一下就只看这一批；已有同名的不重复建。建不了不影响送图"""
    try:
        have = {v.get("data", {}).get("title") for v in (client._request("GET", "/api/dm/views/", query={"project": project_id}) or [])}
        for tag in sorted(batches):
            title = REVIEW_VIEWS.get(tag)
            if title and title not in have:
                client._request("POST", "/api/dm/views/", payload={"project": project_id, "data": {"title": title, "filters": {
                    "conjunction": "and", "items": [{"filter": "filter:tasks:data.review_batch", "operator": "equal", "type": "String", "value": tag}]}}})
    except Exception:
        pass


# ── 收不进来的标注：清单（给“标注系统”页显示和管理）+ 斜框一键转正 ─────────────────────
REASON_ZH = {   # 引擎内部原因 → (中文原因, 怎么改)；kind 用于网页分组和决定能不能一键转正
    "Rotated annotations need review before axis-aligned YOLO export":
        ("rotated", "框是斜的（旋转过）", "正框模型收不了斜框：在 Label Studio 把框的 Rotation 改成 0 或重画一个水平框；也可以在这里点“斜框转正”。"),
    "Rectangle class is unknown or ambiguous":
        ("class", "框的类别名对不上", "Label Studio 里框的类别不在本子项目的类别里：改成现有类别，或先在本页“添加类别”。"),
    "Confirm all target classes have been reviewed":
        ("coverage", "画了框但没选 Targets reviewed", "打开任务，确认框都画全了，选 Targets reviewed 再提交。"),
    "No boxes and no explicit negative label":
        ("coverage", "没画框也没选 No target", "图里有目标就画框并选 Targets reviewed；没有目标就选 No target。"),
    "Boxes contradict the explicit No target choice":
        ("coverage", "画了框却选了 No target", "有目标就改选 Targets reviewed；没有目标就删掉框。"),
    "Completed annotations disagree":
        ("conflict", "几份标注不一致", "同一张图有多人标注且结果不同：删掉错的那份，或把对的那份设为 Ground Truth。"),
    "Export contains conflicting tasks for this image":
        ("conflict", "同一张图有多个任务且标得不一样", "删掉重复的任务，只留一份。"),
    "Rectangle lies outside the image or has no area":
        ("geometry", "框超出图片或面积为 0", "把框拖回图片内，或删掉这个框。"),
    "Rectangle image dimensions do not match the managed image":
        ("geometry", "标注时的图片尺寸和原图对不上", "图片可能被换过：重新送这张图标注。"),
    "Rectangle is below YOLO export precision":
        ("geometry", "框太小了", "删掉这个框，或画大一点。"),
    "Annotator marked evidence as uncertain":
        ("unsure", "标注员选了 Unsure（拿不准）", "请有经验的人看一下再定。"),
}


def _straight(value, W, H):
    """Label Studio 斜框（左上角 x,y + 宽高 + 绕左上角顺时针转的角度，单位 %）→ 刚好包住它的水平框（%）"""
    import math
    x, y = float(value["x"]) / 100 * W, float(value["y"]) / 100 * H
    w, h = float(value["width"]) / 100 * W, float(value["height"]) / 100 * H
    t = math.radians(float(value.get("rotation", 0)))
    c, s = math.cos(t), math.sin(t)
    xs = [x, x + w * c, x + w * c - h * s, x - h * s]
    ys = [y, y + w * s, y + w * s + h * c, y + h * c]
    l, r = max(0.0, min(xs)), min(float(W), max(xs))
    tp, b = max(0.0, min(ys)), min(float(H), max(ys))
    return {**value, "x": l / W * 100, "y": tp / H * 100, "width": (r - l) / W * 100, "height": (b - tp) / H * 100, "rotation": 0}


def _rot(v):
    r = float((v or {}).get("rotation") or 0) % 360
    return r - 360 if r > 180 else r


def review_items(directory, task, classes, public_url=""):
    """收不进来 / 要重新确认的标注清单：每张图的原因（中文）、怎么改、框（含角度）、Label Studio 任务链接"""
    import sqlite3
    from contextlib import closing
    db = Path(directory) / "annotations" / "index.sqlite3"
    if not db.is_file():
        return []
    from .labels import excluded_images
    stale = {k for k, v in rereview_candidates(directory, task, classes).items() if v[0] == "stale"}
    rejected = excluded_images(directory)   # 从这个标注任务里排除了的图（质量不行）不再列出来
    with closing(sqlite3.connect(db, timeout=10)) as conn:
        rows = conn.execute("SELECT r.image_id, r.status, r.reason, r.original FROM current_annotations c JOIN revisions r "
                            "ON r.task=c.task AND r.image_id=c.image_id AND r.revision=c.revision WHERE c.task=?", (task,)).fetchall()
    out = []
    for image_id, status, reason, original in rows:
        if image_id in rejected:
            continue
        if status == "accepted" and image_id not in stale:
            continue
        if status == "unlabeled" and reason == "No completed annotation":
            continue   # 还没人标，不算问题
        try:
            entries = json.loads(original)
        except (TypeError, ValueError):
            entries = []
        entries = [e for e in (entries if isinstance(entries, list) else [entries]) if isinstance(e, dict)]
        boxes, links = [], []
        for e in entries:
            if e.get("id") and e.get("project"):
                links.append({"task": e["id"], "project": e["project"],
                              "url": f"{public_url.rstrip('/')}/projects/{e['project']}/data?task={e['id']}" if public_url else ""})
            anns = [a for a in (e.get("annotations") or []) if isinstance(a, dict) and isinstance(a.get("result"), list)
                    and not a.get("was_cancelled") and not a.get("skipped")]
            for item in (anns[-1]["result"] if anns else []):
                v = item.get("value") if isinstance(item, dict) else None
                if isinstance(v, dict) and item.get("type") == "rectanglelabels" and all(k in v for k in ("x", "y", "width", "height")):
                    boxes.append({"x": v["x"], "y": v["y"], "width": v["width"], "height": v["height"], "rotation": _rot(v),
                                  "label": (v.get("rectanglelabels") or ["?"])[0]})
        if status == "accepted":
            kind, zh, fix = "stale", "加新类别前标的，没检查过新类别", "用“送回 Label Studio 复核”送回去，补画新类别后选 Targets reviewed 提交。"
        else:
            kind, zh, fix = REASON_ZH.get(reason, ("other", reason or status, "打开 Label Studio 任务看一下，改好后重新提交。"))
        out.append({"image_id": image_id, "status": status, "kind": kind, "reason": zh, "fix": fix, "raw_reason": reason,
                    "boxes": boxes, "max_rotation": max((abs(b["rotation"]) for b in boxes), default=0), "links": links})
    order = {"rotated": 0, "class": 1, "coverage": 2, "conflict": 3, "geometry": 4, "unsure": 5, "other": 6, "stale": 7}
    return sorted(out, key=lambda r: (order.get(r["kind"], 9), r["image_id"]))


# ── 排除质量不行的图：记在当前标注任务里（不改图库的复核状态），可顺便删掉它在 Label Studio 里的任务 ──
class ExcludeImages(Spec):
    image_ids: list[str] = Field(min_length=1, max_length=5000)
    delete_in_label_studio: bool = True     # 删掉当前 Label Studio 项目里这些图的任务（不再排在标注队列里）
    note: str = Field(default="质量不行，从标注中排除", max_length=200)
    restore: bool = False                   # 撤销排除（Label Studio 任务删了的要重新提交）


def exclude_images(c, image_ids, delete_in_label_studio=True, note="质量不行，从标注中排除", restore=False):
    """拍糊、拍错、和任务无关的图：不进这个任务的数据集、不再送去标注、从“收不进来的标注”里消失。
    只记在当前标注任务里，图库里的照片和复核状态不动；restore=True 撤销"""
    import sqlite3
    from contextlib import closing
    from .labels import set_excluded
    from .tasks import live_label_studio
    ids = list(dict.fromkeys(image_ids))
    if restore:
        left = set_excluded(c.directory, ids, restore=True)
        return {"restored": len(ids), "excluded_total": len(left),
                "message": f"已恢复 {len(ids)} 张；在 Label Studio 里删掉了任务的，要重新“提交所选图片”"}
    set_excluded(c.directory, ids, note)
    done = ids
    deleted, failed = 0, []
    ls = live_label_studio(c) if delete_in_label_studio else None
    if ls and ls.get("project_id"):
        pid = ls["project_id"]
        db = Path(c.directory) / "annotations" / "index.sqlite3"
        remote = []
        if db.is_file():
            with closing(sqlite3.connect(db, timeout=10)) as conn:
                marks = ",".join("?" * len(done))
                remote = conn.execute(f"SELECT image_id, remote_id FROM label_studio_links WHERE project_id=? AND image_id IN ({marks})",
                                      (pid, *done)).fetchall() if done else []
        client = _ls_client(ls)
        gone = []
        for image_id, rid in remote:
            try:
                client._request("DELETE", f"/api/tasks/{int(rid)}/")
                deleted += 1
                gone.append((image_id, rid))
            except RuntimeError as e:
                if "HTTP 404" in str(e):          # 已经在 Label Studio 里删掉了
                    gone.append((image_id, rid))
                else:
                    failed.append(f"{image_id[:12]}: {e}")
        if gone:
            with closing(sqlite3.connect(db, timeout=10)) as conn, conn:
                conn.executemany("DELETE FROM label_studio_links WHERE project_id=? AND image_id=? AND remote_id=?",
                                 [(pid, i, r) for i, r in gone])
    msg = f"已从这个标注任务排除 {len(done)} 张（不进数据集、不再送去标注）"
    if delete_in_label_studio:
        msg += f"，删掉 Label Studio 任务 {deleted} 个" if ls else "；这个范围还没连 Label Studio，没有删任务"
    if failed:
        msg += f"；{len(failed)} 个任务没删掉"
    return {"excluded": len(done), "image_ids": done, "label_studio_deleted": deleted, "failed": failed[:20],
            "message": msg + "。要恢复：标注系统页“已排除的图”里点恢复。"}


TOOLS["labels.exclude"] = Tool("排除质量不行的图（可同时删掉 Label Studio 任务）", ExcludeImages, exclude_images)


# ── 批量补确认：画了框（分类：选了类别）但忘了选确认选项的任务，统一补上 Targets reviewed / Category reviewed 再回收 ──
#    只补“框画了、选项没选”这一种；没画框、或画了框却选 No target 的要人判断，不碰。跳过了逐张检查，漏框的图会直接进训练集。
CONFIRMABLE = {"Confirm all target classes have been reviewed": "Targets reviewed",
               "Confirm the single image category": "Category reviewed"}


class ConfirmReviewed(Spec):
    image_ids: list[str] = Field(default_factory=list, max_length=5000)   # 空 = “没选确认选项”这一组全部


def confirm_reviewed(c, image_ids=None):
    """给“没选确认选项”的标注补上确认选项（直接改 Label Studio 里的标注），然后回收"""
    from .hub import ls_config_check
    from .labels import pull_annotations
    from .tasks import require_label_studio
    ls = require_label_studio(c)
    client = _ls_client(ls)
    pid = ls["project_id"]
    task, classes = c.scenario.task, list(c.scenario.classes)
    project = client._request("GET", f"/api/projects/{pid}")
    if ls_config_check(project.get("label_config"), classes, task).get("has_review_choice") is False:
        raise ValueError(f"Label Studio 项目 #{pid} 的标注界面里没有确认选项，补了也收不进来："
                         "先在标注系统页“按现在的类别新建 Label Studio 项目”")
    wanted = set(image_ids or [])
    items = [it for it in review_items(c.directory, task, classes)
             if it["kind"] == "coverage" and (not wanted or it["image_id"] in wanted)]
    out = {"ls_project": pid, "confirmed": 0, "skipped": {}, "failed": []}
    skip = lambda why: out["skipped"].__setitem__(why, out["skipped"].get(why, 0) + 1)
    for it in items:
        choice = CONFIRMABLE.get(it.get("raw_reason"))
        if not choice:
            skip("没画框或选了 No target，要人判断")
            continue
        links = [l for l in it["links"] if str(l.get("project")) == str(pid)]
        if not links:
            skip("不在当前 Label Studio 项目里")
            continue
        try:
            t = client._request("GET", f"/api/tasks/{links[-1]['task']}")
            anns = [a for a in (t.get("annotations") or []) if isinstance(a.get("result"), list)
                    and not a.get("was_cancelled") and not a.get("skipped")]
            if not anns:
                skip("Label Studio 里已经没有有效标注")
                continue
            ann = max(anns, key=lambda a: a.get("id") or 0)
            result = ann["result"]
            if any(r.get("from_name") == "coverage" for r in result if isinstance(r, dict)):
                skip("Label Studio 里已经选过了（回收一下就好）")
                continue
            to_name = next((r.get("to_name") for r in result if isinstance(r, dict) and r.get("to_name")), "image")
            result = result + [{"id": f"lota-confirm-{ann['id']}", "type": "choices", "from_name": "coverage",
                                "to_name": to_name, "origin": "manual", "value": {"choices": [choice]}}]
            client._request("PATCH", f"/api/annotations/{ann['id']}", payload={"result": result})
            out["confirmed"] += 1
        except Exception as e:
            out["failed"].append({"image_id": it["image_id"], "error": str(e)[:200]})
    if out["confirmed"]:
        out["pull"] = pull_annotations(c.directory, ls, classes, task=task)
    return out


# ── 加了标签以后：直接更新现在这个 Label Studio 项目的标注界面（任务都留着，不另建项目）──
class LsUpdateConfig(Spec):
    pass


def ls_update_config(c):
    """把当前 Label Studio 项目的标注界面换成现在的标签（含确认选项）。只加标签没问题；
    删掉了已经有人用过的标签，Label Studio 会拒绝，那时要先改那些标注"""
    from .hub import ls_config_check
    from .labels import label_config
    from .tasks import require_label_studio
    ls = require_label_studio(c)
    client = _ls_client(ls)
    pid, task, classes = ls["project_id"], c.scenario.task, list(c.scenario.classes)
    before = ls_config_check(client._request("GET", f"/api/projects/{pid}").get("label_config"), classes, task)
    try:
        client._request("PATCH", f"/api/projects/{pid}", payload={"label_config": _pose_cfg(c) or label_config(classes, task)})
    except RuntimeError as e:
        raise ValueError(f"Label Studio 没接受新的标注界面（{e}）：多半是删了已经有人用过的标签。只加标签不会这样") from e
    return {"ls_project": pid, "added_classes": before.get("missing_classes") or [], "classes": classes,
            "added_review_choice": before.get("has_review_choice") is False}


# ── 旧标注认定不含新类别：标签表后来加了类别，旧标注当时没找过新类别。用户确定旧图里没有新类别时，认定它们在新标签表下也完整 ──
class AckNewClasses(Spec):
    dry_run: bool = True


def ack_new_classes(c, dry_run=True):
    """找出“旧标签表”（旧类别都还在、只是少了后来加的类别）；dry_run 只列出来，否则记下认定并回收"""
    import sqlite3
    from contextlib import closing
    from .labels import SCHEMA_ACKS, pull_annotations, schema_acks, schema_ok
    from .tasks import live_label_studio
    task, classes = c.scenario.task, list(c.scenario.classes)
    found = {}   # 旧类别清单(tuple) → 张数
    db = Path(c.directory) / "annotations" / "index.sqlite3"
    if db.is_file():
        with closing(sqlite3.connect(db, timeout=10)) as conn:
            rows = conn.execute("SELECT r.original FROM current_annotations k JOIN revisions r ON r.task=k.task AND "
                                "r.image_id=k.image_id AND r.revision=k.revision WHERE k.task=?", (task,)).fetchall()
        for row_no, (original,) in enumerate(rows):
            try:
                entries = json.loads(original)
            except (TypeError, ValueError):
                continue
            for e in (entries if isinstance(entries, list) else [entries]):
                sch = e.get("_ailabel_schema") if isinstance(e, dict) else None
                if isinstance(sch, dict) and sch.get("task") == task and isinstance(sch.get("classes"), list):
                    found.setdefault(tuple(sch["classes"]), set()).add(row_no)   # 按图计数（一张图一行）
    ls = live_label_studio(c)
    remote = {}
    if ls and ls.get("project_id"):
        from .labels import _matches_task, _project_names
        names = _project_names(c.directory)
        for r in _ls_client(ls).list_tasks(ls["project_id"]):
            sch = (r.get("data") or {}).get("ailabel_label_schema")
            if _matches_task(r, names, task) and isinstance(sch, dict) and isinstance(sch.get("classes"), list):
                remote[tuple(sch["classes"])] = remote.get(tuple(sch["classes"]), 0) + 1
    olds = []
    for old in sorted(set(found) | set(remote)):
        if list(old) == classes or not set(old) <= set(classes):
            continue
        olds.append({"classes": list(old), "new_classes": [x for x in classes if x not in old],
                     "annotations": len(found.get(old, ())), "label_studio_tasks": remote.get(old, 0),
                     "already": schema_ok({"task": task, "classes": list(old)}, task, classes, c.directory)})
    out = {"task": task, "classes": classes, "old_schemas": olds, "dry_run": dry_run}
    todo = [o for o in olds if not o["already"]]
    if dry_run or not todo:
        return out
    acks = schema_acks(c.directory) + [{"task": task, "classes": o["classes"], "now": classes,
                                        "at": time.strftime("%Y-%m-%d %H:%M:%S")} for o in todo]
    (Path(c.directory) / SCHEMA_ACKS).write_text(json.dumps(acks, ensure_ascii=False, indent=2), encoding="utf-8")
    out["acknowledged"] = len(todo)
    if ls and ls.get("project_id"):
        out["pull"] = pull_annotations(c.directory, ls, classes, task=task)
    return out


REVIEW_TAB_TITLES = {"rotated": "LOTA·框是斜的", "class": "LOTA·类别名对不上", "coverage": "LOTA·没选确认选项",
                     "conflict": "LOTA·标注不一致", "geometry": "LOTA·框有问题", "unsure": "LOTA·拿不准",
                     "stale": "LOTA·加类别前的旧标注", "other": "LOTA·其他问题"}


_TAB_JOBS = {}


def review_tab_start(directory, ls_cfg, task, classes, kind, public_url=""):
    """后台跑 review_tab（几百个任务要逐个改，要一两分钟，网页请求等不了这么久）；再调一次看进度 / 结果"""
    import threading
    key = (str(directory), kind)
    j = _TAB_JOBS.get(key)
    if j and j["running"]:
        return j
    j = _TAB_JOBS[key] = {"running": True, "done": 0, "total": 0, "result": None, "error": None}

    def run():
        try:
            j["result"] = review_tab(directory, ls_cfg, task, classes, kind, public_url, progress=j)
        except Exception as e:
            j["error"] = str(e)
        finally:
            j["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return j


def review_tab_status(directory, kind):
    return _TAB_JOBS.get((str(directory), kind)) or {"running": False, "result": None, "error": None}


def review_tab(directory, ls_cfg, task, classes, kind, public_url="", progress=None):
    """在 Label Studio 里建（或刷新）一个标签页，只显示“收不进来的标注”里这一组的任务，方便在 LS 里批量看、批量改。
    做法：给这些任务的 data 加一个字段 lota_check=<分组>（其他字段原样不动），标签页按这个字段筛选；
    已经改好、不在这一组里的任务把字段去掉，再点一次就是最新的清单。"""
    if kind not in REVIEW_TAB_TITLES:
        raise ValueError(f"没有这个分组：{kind}")
    if not ls_cfg or not ls_cfg.get("project_id"):
        raise ValueError("还没连接 Label Studio")
    client, pid = _ls_client(ls_cfg), ls_cfg["project_id"]
    want = {int(l["task"]) for it in review_items(directory, task, classes) if it["kind"] == kind
            for l in it["links"] if str(l.get("project")) == str(pid)}
    extra = []
    if kind == "coverage":   # 在 LS 里选了确认选项并点 Update 保存的，马上从这个标签页消失，不用等回收
        extra = [{"filter": "filter:tasks:annotations_results", "operator": "not_contains", "type": "String", "value": v}
                 for v in ("Targets reviewed", "No target", "Unsure")]
    return ls_tag_tab(client, pid, "lota_check", kind, want, REVIEW_TAB_TITLES[kind], extra,
                      public_url or ls_cfg.get("base_url") or "", progress)


BATCH_TAB_TITLE = "LOTA·最近提交的一批"


def batch_tab(directory, ls_cfg, image_ids, public_url="", progress=None):
    """在 Label Studio 里建（或刷新）“LOTA·最近提交的一批”标签页，只显示这一次“提交所选图片”送去的任务
    （新加的类别、新抽的照片类型混在几千个旧任务里找不到时用）。换一批再点，标签页换成那一批。"""
    import sqlite3
    from contextlib import closing
    if not ls_cfg or not ls_cfg.get("project_id"):
        raise ValueError("还没连接 Label Studio")
    pid, wanted = ls_cfg["project_id"], set(image_ids)
    db = Path(directory) / "annotations" / "index.sqlite3"
    want = set()
    if db.is_file():
        with closing(sqlite3.connect(db, timeout=10)) as conn:
            want = {int(remote) for image_id, project, remote in
                    conn.execute("SELECT image_id, project_id, remote_id FROM label_studio_links")
                    if str(project) == str(pid) and image_id in wanted}
    if not want:
        raise ValueError(f"这一批图在当前 Label Studio 项目 #{pid} 里找不到任务（可能提交到了别的项目，或任务已删）")
    out = ls_tag_tab(_ls_client(ls_cfg), pid, "lota_batch", "1", want, BATCH_TAB_TITLE, (),
                     public_url or ls_cfg.get("base_url") or "", progress)
    if len(want) < len(wanted):
        out["message"] += f"；另有 {len(wanted) - len(want)} 张不在项目 #{pid} 里"
    return out


def batch_tab_start(directory, ls_cfg, image_ids, public_url=""):
    """后台跑 batch_tab（要逐个改任务）；再调 review_tab_status(directory, "batch") 看进度 / 结果"""
    import threading
    key = (str(directory), "batch")
    j = _TAB_JOBS.get(key)
    if j and j["running"]:
        return j
    j = _TAB_JOBS[key] = {"running": True, "done": 0, "total": 0, "result": None, "error": None}

    def run():
        try:
            j["result"] = batch_tab(directory, ls_cfg, image_ids, public_url, progress=j)
        except Exception as e:
            j["error"] = str(e)
        finally:
            j["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return j


def ls_tag_tab(client, pid, field, value, want, title, extra_filters=(), base_url="", progress=None, on_step=None):
    """Label Studio 里建（或刷新）一个标签页，只显示 want 里的任务：给这些任务的 data 加字段 field=value
    （其他字段原样不动），标签页按这个字段筛选；不在 want 里、但还带着这个标记的任务把字段去掉。"""
    progress = progress if progress is not None else {}
    changes = []
    for t in client.list_tasks(pid):
        data = t.get("data") or {}
        has, should = data.get(field) == value, t.get("id") in want
        if has != should:
            new = {k: v for k, v in data.items() if k != field}
            if should:
                new[field] = value
            changes.append((t["id"], new, should))
    progress.update(total=len(changes), done=0)
    added = removed = 0
    for tid, new, should in changes:          # 逐个改（Label Studio 用 SQLite 时并发写会锁库）
        client._request("PATCH", f"/api/tasks/{tid}/", payload={"data": new})
        added, removed = added + should, removed + (not should)
        progress["done"] = added + removed
        if on_step:
            on_step(added + removed, len(changes))
    views = client._request("GET", "/api/dm/views/", query={"project": pid}) or []
    view = next((v for v in views if (v.get("data") or {}).get("title") == title), None)
    items = [{"filter": f"filter:tasks:data.{field}", "operator": "equal", "type": "String", "value": value}, *extra_filters]
    data = {"title": title, "filters": {"conjunction": "and", "items": items}}
    if view:
        client._request("PATCH", f"/api/dm/views/{view['id']}/", payload={"project": pid, "data": {**(view.get("data") or {}), **data}})
    else:
        view = client._request("POST", "/api/dm/views/", payload={"project": pid, "data": data})
    base = (base_url or "").rstrip("/")
    return {"tasks": len(want), "added": added, "removed": removed, "title": title,
            "url": f"{base}/projects/{pid}/data?tab={view['id']}" if base and view.get("id") else "",
            "message": f"Label Studio 里的“{title}”标签页现在有 {len(want)} 个任务"
                       + (f"（新加 {added}，去掉已改好的 {removed}）" if added or removed else "")}


class Straighten(Selection):
    max_angle: float = Field(default=45, ge=0, le=90)   # 超过这个角度的斜框不自动转（转出来背景太多），留给人重画


def straighten(c, image_ids, max_angle=45):
    """把 Label Studio 里这些图的斜框改成刚好包住它的水平框（直接改 Label Studio 里的标注，留得住），然后重新回收。"""
    import sqlite3
    from contextlib import closing
    from .labels import _raw_image, pull_annotations
    from .store import Scenario
    from .tasks import require_label_studio
    ls = require_label_studio(c)
    if c.scenario.task != "detect":
        raise ValueError("斜框转正只用于检测（正框）任务；旋转框任务（obb）本来就收斜框")
    client = _ls_client(ls)
    db = Path(c.directory) / "annotations" / "index.sqlite3"
    with closing(sqlite3.connect(db, timeout=10)) as conn:
        rows = conn.execute("SELECT r.image_id, r.original FROM current_annotations c JOIN revisions r ON r.task=c.task AND "
                            "r.image_id=c.image_id AND r.revision=c.revision WHERE c.task=? AND r.status='invalid' AND r.reason=?",
                            (c.scenario.task, "Rotated annotations need review before axis-aligned YOLO export")).fetchall()
    rows = {k: v for k, v in rows if k in set(image_ids)}
    fixed, boxes, too_steep, failed = [], 0, [], []
    for image_id, original in rows.items():
        row, _ = _raw_image(c.directory, image_id)
        W, H = row.get("width"), row.get("height")
        entries = json.loads(original)
        entries = entries if isinstance(entries, list) else [entries]
        changes = []
        for e in entries:
            anns = [a for a in (e.get("annotations") or []) if isinstance(a, dict) and isinstance(a.get("result"), list)
                    and not a.get("was_cancelled") and not a.get("skipped")]
            for a in anns:
                result, n = [], 0
                for item in a["result"]:
                    v = item.get("value") if isinstance(item, dict) else None
                    if isinstance(v, dict) and item.get("type") == "rectanglelabels" and _rot(v):
                        w0, h0 = item.get("original_width") or W, item.get("original_height") or H
                        if not (w0 and h0):
                            raise ValueError(f"{image_id[:12]}：不知道图片尺寸，没法转正")
                        if abs(_rot(v)) > max_angle:
                            too_steep.append(image_id)
                            result = None
                            break
                        item = {**item, "value": _straight(v, w0, h0)}
                        n += 1
                    result.append(item)
                if result is not None and n:
                    changes.append((a["id"], result, n))
        if image_id in too_steep:
            continue
        try:
            for ann_id, result, n in changes:
                client._request("PATCH", f"/api/annotations/{ann_id}", payload={"result": result})
                boxes += n
            if changes:
                fixed.append(image_id)
        except Exception as e:
            failed.append({"image_id": image_id, "error": str(e)[:200]})
    scenario = c.scenario if c.scenario.label_studio else Scenario.model_validate(cfg)
    pulled = pull_annotations(c.directory, ls, scenario.classes, task=scenario.task) if fixed else None
    return {"fixed": len(fixed), "boxes": boxes, "too_steep": sorted(set(too_steep)), "failed": failed,
            "not_rotated": sorted(set(image_ids) - set(rows)), "image_ids": fixed,
            "pulled": (pulled or {}).get("counts")}


TOOLS["labels.straighten"] = Tool("斜框转正（改成水平框并重新回收）", Straighten, straighten)


class PushPrelabel(Selection):
    selector: str = "production"
    confidence: float = Field(default=0.25, ge=0, le=1)
    device: str = "0"


def _ensure_ls(c):
    """送 Label Studio 前用：当前范围（子项目或标注任务）还没连接，就自动按当前标签建一个 LS 项目并记下，以后复用；
    绑定的项目在 Label Studio 里被删了（404），就用同样的地址重新建一个并改绑，不再一直报“连不上”。
    地址、令牌环境变量、本地图片根目录沿用已有连接（没有就用子项目的，再没有用默认值）。返回 (连接, 新建结果或 None)。"""
    from .tasks import live_label_studio, project_id_of
    ls, gone = live_label_studio(c), None
    if ls and ls.get("project_id"):
        try:
            _ls_client(ls)._request("GET", f"/api/projects/{ls['project_id']}")
            return ls, None
        except RuntimeError as e:
            if "HTTP 404" not in str(e):   # 只有“项目不存在”才重建；连不上、令牌错等照常报错
                raise
        base, gone = ls, ls["project_id"]
    else:
        base = c.engine.store.project(project_id_of(c))["config"].get("label_studio") or {}
    created = ls_setup(c, new=True, **{k: base[k] for k in ("base_url", "token_env", "local_files_root") if base.get(k)})
    if gone:
        created = {**created, "replaced_missing_project_id": gone}
    return live_label_studio(c), created


def ls_prediction_result(c, task, p):
    """一张图的模型预测（models.predict 的一项）→ Label Studio 的 prediction result（框 / 旋转框 / 多边形 / 关键点）"""
    w, h = p.get("width") or 1, p.get("height") or 1
    res = []
    for d in p.get("detections") or []:
        x1, y1, x2, y2 = d["xyxy"]
        if task == "obb" and d.get("obb"):   # 旋转框：四角点 → Label Studio 可旋转矩形（左上角 + 宽高 + 角度）
            import math
            (ax, ay), (bx, by), (cx_, cy_), _ = d["obb"]
            bw, bh = math.hypot(bx - ax, by - ay), math.hypot(cx_ - bx, cy_ - by)
            res.append({"from_name": "objects", "to_name": "image", "type": "rectanglelabels",
                        "original_width": w, "original_height": h, "image_rotation": 0,
                        "value": {"x": ax / w * 100, "y": ay / h * 100, "width": bw / w * 100, "height": bh / h * 100,
                                  "rotation": math.degrees(math.atan2(by - ay, bx - ax)) % 360, "rectanglelabels": [d["label"]]},
                        "score": d.get("confidence")})
            continue
        if task == "segment" and d.get("polygon") and len(d["polygon"]) >= 3:   # 分割：多边形预标注
            res.append({"from_name": "objects", "to_name": "image", "type": "polygonlabels",
                        "original_width": w, "original_height": h, "image_rotation": 0,
                        "value": {"points": [[x / w * 100, y / h * 100] for x, y in d["polygon"]], "polygonlabels": [d["label"]]},
                        "score": d.get("confidence")})
            continue
        if task == "pose" and d.get("keypoints"):   # 姿态：每个关键点作为 KeyPointLabels 预标注
            from .labels import pose_keypoints
            names = pose_keypoints(c.directory)
            for (kx, ky, kc), kname in zip(d["keypoints"], names):
                if kc >= 0.3:
                    res.append({"from_name": "kp", "to_name": "image", "type": "keypointlabels", "original_width": w, "original_height": h,
                                "value": {"x": kx / w * 100, "y": ky / h * 100, "width": 0.6, "keypointlabels": [kname]}})
        res.append({"from_name": "objects", "to_name": "image", "type": "rectanglelabels",
                    "original_width": w, "original_height": h,
                    "value": {"x": x1 / w * 100, "y": y1 / h * 100, "width": (x2 - x1) / w * 100,
                              "height": (y2 - y1) / h * 100, "rectanglelabels": [d["label"]]},
                    "score": d.get("confidence")})
    return res


def push_prelabel(c, image_ids, selector="production", confidence=0.25, device="0"):
    """把图片送进 Label Studio，并带上模型预框（打开就有框，只需删错框、补漏框、调边界，再选“Targets reviewed”）。"""
    from .labels import LabelStudioClient, _make_tasks, _project_names, _remote_tasks_by_image
    from .models import predict
    from .tools import auto_extract
    ls, _ = _ensure_ls(c)   # 还没连接就自动建项目
    auto_extract(c, image_ids)   # 还没抽取的图先复制进子项目
    client = _ls_client(ls)
    task = c.scenario.task
    existing = _remote_tasks_by_image(client, ls["project_id"], _project_names(c.directory), task)
    todo = [i for i in dict.fromkeys(image_ids) if i not in existing]
    if not todo:
        return {"pushed": 0, "skipped": len(image_ids), "url": f"{ls['base_url']}/projects/{ls['project_id']}"}
    paths = c.image_paths(todo)
    result = predict(c.directory, selector, paths, output=f"{c.job_id}-{c.step_id}-prelabel.json",
                     confidence=confidence, device=device)
    by_path = {str(Path(p["path"]).resolve()): p for p in result.get("predictions", [])}
    tasks = _make_tasks(c.directory, todo, local_files_root=ls.get("local_files_root"), media_base=ls.get("media_base"), task=task)
    n_boxes = 0
    for t, path in zip(tasks, paths):
        p = by_path.get(str(Path(path).resolve()), {})
        res = ls_prediction_result(c, task, p)
        n_boxes += len(res)
        t["data"]["ailabel_label_schema"] = {"task": task, "classes": list(c.scenario.classes)}
        t["predictions"] = [{"model_version": result.get("model_version", selector), "result": res}]
    for i in range(0, len(tasks), 100):
        client.import_tasks(ls["project_id"], tasks[i:i + 100])
    return {"pushed": len(tasks), "skipped": len(image_ids) - len(tasks), "prelabel_boxes": n_boxes,
            "model_version": result.get("model_version"), "url": f"{ls['base_url']}/projects/{ls['project_id']}"}


# ── 给已经在 Label Studio 里的任务补上某个模型的预测：Label Studio“Create Annotations From Predictions”里才选得到这个模型 ──
class AddPredictions(Spec):
    selector: str = "latest"                     # 用哪个模型（latest / production / 版本名）
    confidence: float = Field(default=0.25, ge=0.01, le=0.99)
    device: str = "0"
    only_unlabeled: bool = True                  # 只补还没人标过的任务（已标过的不打扰）
    limit: int = Field(default=2000, ge=1, le=20000)


def _ls_rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get("results") or payload.get("predictions") or []
    return []


def add_predictions(c, selector="latest", confidence=0.25, device="0", only_unlabeled=True, limit=2000):
    """用指定模型给当前 Label Studio 项目里已有的任务补预测（model_version = 模型版本名）。
    同一个模型补过的任务跳过，不会重复；标注不动。补完在 Label Studio 里：选中任务 → Actions →
    Create Annotations From Predictions → 选这个模型，或者打开任务直接看到预测框。"""
    from . import progress as jp
    from .labels import _matches_task, _project_names, excluded_images
    from .models import predict, resolve_model
    from .tasks import require_label_studio
    ls = require_label_studio(c)
    client, pid, task = _ls_client(ls), ls["project_id"], c.scenario.task
    meta, _ = resolve_model(Path(c.directory), selector)
    version = meta["version"]
    # 预测框按类别名字写进 Label Studio：模型的类别都在现在的标签里就行（加了新标签后，旧模型照样能给老类别补框，
    # 新标签它不认识、不会出框）；模型里有现在标签里没有的类别才拒绝，那些框在 Label Studio 里对不上
    model_classes, current = list(meta.get("classes") or []), list(c.scenario.classes)
    if meta.get("task") != task:
        raise ValueError(f"模型 {version} 是 {meta.get('task')} 任务，当前标注任务是 {task}；换一个同类型的模型")
    unknown = [k for k in model_classes if k not in current]
    if unknown or not model_classes:
        raise ValueError(f"模型 {version} 的类别 {model_classes} 里有当前标注任务没有的标签 {unknown}，"
                         f"补进去的框类别会对不上（现在的标签：{current}）；换一个按现在标签训练的模型")
    not_covered = [k for k in current if k not in model_classes]
    names, dropped = _project_names(c.directory), excluded_images(c.directory)
    targets, labeled = [], 0
    for t in client.list_tasks(pid):
        if not _matches_task(t, names, task):
            continue
        image_id = (t.get("data") or {}).get("image_id")
        if not isinstance(image_id, str) or image_id in dropped:
            continue
        done = t.get("total_annotations") or t.get("is_labeled") or any(
            not a.get("was_cancelled") for a in (t.get("annotations") or []) if isinstance(a, dict))
        if done:
            labeled += 1
            if only_unlabeled:
                continue
        targets.append((t["id"], image_id))
    todo, already = [], 0
    for i, (tid, image_id) in enumerate(targets):
        if len(todo) >= limit:
            break
        rows = _ls_rows(client._request("GET", "/api/predictions/", query={"task": tid}))
        if any(isinstance(r, dict) and r.get("model_version") == version for r in rows):
            already += 1
        else:
            todo.append((tid, image_id))
        jp.report(i + 1, len(targets), "个任务", f"检查哪些任务还没有 {version} 的预测：{i + 1}/{len(targets)}")
    added = boxes = missing = 0
    for k in range(0, len(todo), 32):
        chunk = todo[k:k + 32]
        pairs = []
        for tid, image_id in chunk:
            try:
                pairs.append((tid, c.image_paths([image_id])[0]))
            except (FileNotFoundError, ValueError, KeyError, OSError):
                missing += 1
        if not pairs:
            continue
        result = predict(c.directory, selector, [p for _, p in pairs], confidence=confidence, device=device)
        by_path = {str(Path(x["path"]).resolve()): x for x in result.get("predictions", [])}
        for tid, path in pairs:
            pred = by_path.get(str(Path(path).resolve()), {})
            res = ls_prediction_result(c, task, pred)
            scores = [d.get("confidence") for d in pred.get("detections") or [] if isinstance(d.get("confidence"), (int, float))]
            client._request("POST", "/api/predictions/", payload={
                "task": tid, "model_version": version, "result": res, "score": round(sum(scores) / len(scores), 4) if scores else 0})
            added += 1
            boxes += len(res)
        jp.report(k + len(chunk), len(todo), "个任务", f"用 {version} 补预测：{k + len(chunk)}/{len(todo)}，共 {boxes} 个框")
    base = ls.get("base_url") or ""
    return {"model_version": version, "added": added, "boxes": boxes, "already": already, "missing_image": missing,
            "skipped_labeled": labeled if only_unlabeled else 0, "url": f"{base}/projects/{pid}" if base else "",
            "not_covered": not_covered,
            "message": f"给 {added} 个任务补上了 {version} 的预测（{boxes} 个框）" + (f"，{already} 个以前补过" if already else "") +
                       (f"，跳过已标过的 {labeled} 个" if only_unlabeled and labeled else "") +
                       f"。在 Label Studio 里选中任务 → Actions → Create Annotations From Predictions → 选 {version}" +
                       (f"。注意：这个模型没学过 {len(not_covered)} 个新标签（{'、'.join(not_covered)}），这些类别不会有预测框，要人工补画"
                        if not_covered else "")}


TOOLS.update({
    "curation.pick_type": Tool("按照片类型抽图", PickType, pick_type),
    "curation.backfill_types": Tool("按照片类型补类别", BackfillTypes, backfill_types),
    "labels.ls_setup": Tool("连接 Label Studio", LsSetup, ls_setup),
    "labels.push_prelabel": Tool("送 Label Studio（带模型预框）", PushPrelabel, push_prelabel),
    "labels.add_predictions": Tool("给 Label Studio 里已有的任务补模型预测", AddPredictions, add_predictions),
    "labels.rereview": Tool("送回 Label Studio 复核（带已有的框）", Rereview, rereview),
    "labels.confirm_reviewed": Tool("批量补确认（框画了、忘选确认选项）", ConfirmReviewed, confirm_reviewed),
    "labels.ls_update_config": Tool("更新 Label Studio 标注界面（按现在的标签）", LsUpdateConfig, ls_update_config),
    "labels.ack_new_classes": Tool("旧标注认定不含新加的类别", AckNewClasses, ack_new_classes),
})


# ── 用权重找图：拿现成的 YOLO 权重扫海量原图，挑出含目标的照片（断点续扫）──────────────
class FindByModel(Spec):
    weights: str = ""                      # .pt 权重文件；和 model 二选一
    model: str = ""                        # 本场景已注册的模型版本或别名（如 latest）；填了就优先用它
    folder: str = str(deploy.IMAGES_DIR)
    photo_type: str = ""                   # 只在照片类型页归为这个照片类型的原图里找（如 ac_distribution）；空 = 扫 folder
    library: str = ""                      # photo_type 属于哪个图库；空 = 默认图库
    order: str = Field(default="sorted", pattern="^(sorted|random)$")   # random = 打乱顺序扫，找到的图更分散
    seed: int = 1
    skip_known: bool = True                # 已经在本场景里的图（含删过的）不算命中
    strategy: str = Field(default="confident", pattern="^(confident|uncertain|mixed)$")  # 挑图策略
    per_folder: int = Field(default=0, ge=0, le=1000)   # 每个文件夹（站点）最多挑几张；0 = 不限
    dedupe: bool = True                    # 几乎一样的照片只留一张
    labels: str | list[str] = ""           # "weeds,xxx" 或 ["weeds"]；空 = 模型的任何目标都算
    min_confidence: float = Field(default=0.5, ge=0, le=1)
    min_boxes: int = Field(default=1, ge=1, le=100)
    region: str = Field(default="full", pattern="^(full|lower_half|lower_third)$")
    min_coverage: float = Field(default=0.0, ge=0, le=1)
    scan_limit: int = Field(default=5000, ge=1, le=200000)
    max_hits: int = Field(default=200, ge=1, le=1000)
    imgsz: int = Field(default=640, ge=160, le=2048)
    batch: int = Field(default=16, ge=1, le=128)
    device: str = "0"
    restart: bool = False                  # 勾选 = 忘掉之前扫过的记录，从头扫


_NAMES_CACHE = {}


def _dhash(path):
    """感知哈希（64 位）：几乎一样的照片哈希距离很小"""
    try:
        from PIL import Image
        with Image.open(path) as im:
            g = im.convert("L").resize((9, 8))
            px = list(g.getdata())
        return sum(1 << i for i in range(64) if px[(i // 8) * 9 + i % 8] > px[(i // 8) * 9 + i % 8 + 1])
    except Exception:
        return None


def _weights_names(path):
    """读 YOLO 权重里的类别名和任务类型（带缓存）"""
    p = Path(path)
    key = (str(p), p.stat().st_mtime)
    if key not in _NAMES_CACHE:
        from ultralytics import YOLO
        m = YOLO(str(p))
        names = m.names
        _NAMES_CACHE[key] = {"names": [names[i] for i in sorted(names)] if isinstance(names, dict) else list(names),
                             "task": m.task}
    return _NAMES_CACHE[key]


def find_by_model(c, weights="", model="", folder=str(deploy.IMAGES_DIR), photo_type="", order="sorted", seed=1,
                  skip_known=True, strategy="confident", per_folder=0, dedupe=True, labels="", min_confidence=0.5, min_boxes=1,
                  region="full", min_coverage=0.0, scan_limit=5000, max_hits=200, imgsz=640, batch=16, device="0",
                  restart=False, library=""):
    """用一个 YOLO 模型（.pt 权重，或本场景已注册的模型/别名）去扫原图，把含目标的照片复制进项目。
    扫过的文件记下来，下次接着扫（断点续扫）；源文件不动。"""
    import random
    import shutil
    from ultralytics import YOLO
    if model:
        from .models import resolve_model
        try:
            _, w = resolve_model(Path(c.directory), model)
        except (FileNotFoundError, ValueError, KeyError) as e:
            raise ValueError(f"本场景还没有模型“{model}”（先训练一轮）：{e}") from e
        w = Path(w)
    elif weights:
        w = c.engine.allowed_weights(weights)
    else:
        raise ValueError("请选择权重文件，或填本场景已注册的模型（如 latest）")
    if photo_type:  # 只在照片类型页归为这个类型的原图里找
        from . import imagelib
        L = imagelib.get(library)
        pool = sorted(p for p, t in L.effective_types().items() if t == photo_type)
        if not pool:
            raise ValueError(f"图库“{L.name}”里没有“{photo_type}”类型的照片")
        all_files = [Path(L.locate(p)) for p in pool]
        all_files = [p for p in all_files if p.is_file()]
        root = "⑤:" + photo_type
    else:
        root = c.engine.allowed_source(folder, directory=True)
        all_files = _images(root, True)
    known = set()
    if skip_known:
        from .catalog import _database
        with _database(c.directory) as db:
            known = {r[0] for r in db.execute("SELECT image_id FROM images")} | {r[0] for r in db.execute("SELECT image_id FROM deleted")}
    info = _weights_names(w)
    if isinstance(labels, (list, tuple)):  # 旧工作台编辑器传列表，新编辑器传逗号分隔的文字
        labels = ",".join(str(x) for x in labels)
    wanted = [x.strip() for x in labels.replace("，", ",").split(",") if x.strip()]
    unknown = [x for x in wanted if x not in info["names"]]
    if unknown:
        raise ValueError(f"权重 {w.name} 认不出 {unknown}；它能识别的类别：{info['names']}")
    want = set(wanted or info["names"])
    rule = dict(weights=str(w), folder=str(root), labels=sorted(want), conf=min_confidence, boxes=min_boxes,
                region=region, cov=min_coverage)
    key = hashlib.sha1(json.dumps(rule, sort_keys=True).encode()).hexdigest()[:10]
    state = Path(c.directory) / "find" / key
    if restart and state.exists():
        shutil.rmtree(state)
    state.mkdir(parents=True, exist_ok=True)
    (state / "rule.json").write_text(json.dumps(rule, ensure_ascii=False, indent=1), encoding="utf-8")
    done_file = state / "scanned.txt"
    done = set(done_file.read_text(encoding="utf-8").splitlines()) if done_file.is_file() else set()
    files = [p for p in all_files if str(p) not in done]
    if order == "random":
        random.Random(seed).shuffle(files)
    total = len(files) + len(done)
    todo = files[:scan_limit]
    progress = state / "progress.json"
    model = YOLO(str(w))
    # 上次扫到了、但没来得及复制进项目（任务中途失败）的命中，这次一起补上
    pending = state / "pending_hits.jsonl"
    hits = [json.loads(x) for x in pending.read_text(encoding="utf-8").splitlines() if x.strip()] if pending.is_file() else []
    hits = [h for h in hits if Path(h["path"]).is_file()]
    scanned, t0 = 0, time.time()
    # 挑图策略（主动学习常用的“不确定性 + 多样性”）：confident = 挑模型最有把握的（够数就停）；
    # uncertain = 扫完本次范围，挑模型最拿不准的（置信度接近 0.5，标了最长本事）；mixed = 两者交替
    floor = min(min_confidence, 0.1) if strategy != "confident" else min_confidence
    pred_conf = min(floor, 0.25)

    def judge(r):
        h, wd = r.orig_shape
        if info["task"] == "classify":
            top = r.probs.top1
            name, conf = r.names[top], float(r.probs.top1conf)
            ok = {"top1": name, "confidence": round(conf, 4), "u": round(1 - abs(conf - 0.5) * 2, 4), "cmax": round(conf, 4)} \
                if name in want and conf >= floor else None
            return ok, wd, h, []
        dets = []
        for b in r.boxes:
            name, conf = r.names[int(b.cls)], float(b.conf)
            if name in want and conf >= floor:
                dets.append({"label": name, "confidence": round(conf, 4),
                             "xyxy": [round(float(v), 1) for v in b.xyxy[0]]})
        if len(dets) < min_boxes:
            return None, wd, h, dets
        pred = {"width": wd, "height": h, "detections": dets}
        cov = min(1.0, sum(coverage_of(pred, n, region, floor) for n in want))
        if cov < min_coverage:
            return None, wd, h, dets
        top3 = sorted((1 - abs(d["confidence"] - 0.5) * 2 for d in dets), reverse=True)[:3]
        return {"coverage": round(cov, 4), "u": round(sum(top3) / len(top3), 4),
                "cmax": max(d["confidence"] for d in dets)}, wd, h, dets

    with open(done_file, "a", encoding="utf-8") as log, open(pending, "a", encoding="utf-8") as keep:
        for i in range(0, len(todo), batch):
            if strategy == "confident" and len(hits) >= max_hits:
                break
            chunk = todo[i:i + batch]
            try:
                pairs = list(zip(chunk, model.predict([str(p) for p in chunk], imgsz=imgsz, conf=pred_conf,
                                                      device=device, verbose=False)))
            except Exception:  # 这一批里有坏图：逐张跑，坏的跳过
                pairs = []
                for p in chunk:
                    try:
                        pairs.append((p, model.predict(str(p), imgsz=imgsz, conf=pred_conf, device=device, verbose=False)[0]))
                    except Exception:
                        pass
            for p, r in pairs:
                ok, wd, h, dets = judge(r)
                if ok is not None:
                    sha = _sha256(Path(p))
                    if sha in known:   # 已经在本场景里（或删过）的不算
                        continue
                    known.add(sha)
                    hit = {"path": str(p), "sha": sha, "width": wd, "height": h, "detections": dets, **ok}
                    hits.append(hit)
                    keep.write(json.dumps(hit, ensure_ascii=False) + "\n")
            keep.flush()
            log.write("".join(str(p) + "\n" for p in chunk))
            log.flush()
            scanned += len(chunk)
            progress.write_text(json.dumps({
                "key": key, "step": c.step_id, "job": c.job_id, "scanned": scanned, "todo": len(todo),
                "hits": len(hits), "total_files": total, "scanned_total": len(done) + scanned,
                "seconds": round(time.time() - t0), "updated": time.strftime("%H:%M:%S")}), encoding="utf-8")
            job_progress.report(scanned, len(todo), "张", f"扫了 {scanned}/{len(todo)} 张，命中 {len(hits)} 张")
    # 命中的复制进项目（按内容去重，同一张图在多个目录里只算一次），再登记进图库
    candidates = len(hits)
    if strategy == "uncertain":
        hits.sort(key=lambda x: -x.get("u", 0))
    elif strategy == "mixed":  # 最拿不准的和最有把握的交替挑
        a = sorted(hits, key=lambda x: -x.get("u", 0)); b = sorted(hits, key=lambda x: -x.get("cmax", 0))
        hits = [x for pair in zip(a, b) for x in pair]
    # 多样性：每个文件夹（通常是一个站点/一次巡检）最多 per_folder 张；几乎一样的照片（感知哈希）只留一张
    by_sha, per_dir, hashes = {}, {}, []
    for hit in hits:
        if len(by_sha) >= max_hits:
            break
        sha = hit.get("sha") or _sha256(Path(hit["path"]))
        if sha in by_sha:
            continue
        folder_key = str(Path(hit["path"]).parent)
        if per_folder and per_dir.get(folder_key, 0) >= per_folder:
            continue
        if dedupe:
            dh = _dhash(hit["path"])
            if dh is not None and any(bin(dh ^ x).count("1") <= 5 for x in hashes):
                continue
            if dh is not None:
                hashes.append(dh)
        by_sha[sha] = hit
        per_dir[folder_key] = per_dir.get(folder_key, 0) + 1
    out = {"image_ids": [], "predictions": [], "count": 0}
    if by_sha:
        dest = IMPORTS / Path(c.directory).name / f"find-{w.stem}-{time.strftime('%Y%m%d-%H%M%S')}"
        dest = _fresh_dir(dest)
        for sha, hit in by_sha.items():
            src = Path(hit["path"])
            shutil.copy2(src, dest / f"{sha[:8]}_{src.name}")
        out = import_folder(c, str(dest), recursive=False)
        pending.unlink(missing_ok=True)  # 已经进项目了，清掉待补记录
        out["predictions"] = [{"image_id": sha, "width": h["width"], "height": h["height"], "detections": h["detections"],
                               "source": h["path"], **{k: h[k] for k in ("coverage", "top1", "confidence") if k in h}}
                              for sha, h in by_sha.items()]
        # 直接生成复核单：网页上看找到的图和框
        review_id = f"{c.job_id[:8]}-{c.step_id}"
        rv = Path(c.directory) / "reviews"
        rv.mkdir(exist_ok=True)
        (rv / f"{review_id}.json").write_text(json.dumps({
            "review_id": review_id, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "label": ",".join(sorted(want)),
            "params": {"region": region, "min_confidence": min_confidence, "threshold": min_coverage},
            "items": [{"image_id": p["image_id"], "width": p["width"], "height": p["height"],
                       "detections": p["detections"], "coverage": p.get("coverage", 0), "flagged": True}
                      for p in out["predictions"]]}, ensure_ascii=False), encoding="utf-8")
        out["review_id"] = review_id
    out.update({"candidates": candidates, "strategy": strategy, "scanned": scanned, "hits": len(by_sha), "scanned_total": len(done) + scanned, "total_files": total,
                "remaining": total - len(done) - scanned, "classes": info["names"], "task": info["task"], "state": key})
    return out


TOOLS.update({
    "catalog.import_folder": Tool("导入图片文件夹", ImportFolder, import_folder),
    "labels.import_yolo": Tool("导入 YOLO 标签", ImportYolo, import_yolo),
    "judge.coverage": Tool("覆盖率判定（如杂草多）", Coverage, judge_coverage),
    "curation.find_by_model": Tool("用权重找图", FindByModel, find_by_model),
})


# ── 节点目录（给工作流编辑器）────────────────────────────────────────────────
def P(label, help, kind="text", default=None, **kw):
    return {"label": label, "help": help, "kind": kind, "default": default, **kw}


NODES = {
    "catalog.import_folder": {
        "title": "导入图片文件夹", "desc": "扫描服务器上的一个文件夹，按图片内容去重后**复制**进当前子项目（原文件不动）。一次最多 1000 张。",
        "inputs": [], "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "folder": P("文件夹（服务器路径）", "必须在引擎允许的目录下，例如 /data/imports/demo_v0/images"),
            "recursive": P("包含子文件夹", "勾选后连 train/val 等子文件夹一起导入", "toggle", True)}},
    "labels.import_yolo": {
        "title": "导入 YOLO 标签", "desc": "把现成的 YOLO 标签（每张图一个同名 .txt，类别编号对应子项目的类别顺序）导入为**已复核**标注。有框 = 已复核全部目标；没有框 = 已复核、无目标。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "已标注图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "images_folder": P("图片文件夹", "和上游“导入图片文件夹”相同的路径"),
            "labels_folder": P("标签文件夹（可不填）", "不填 = 把路径里的 images 换成 labels（YOLO 标准目录结构）")}},
    "dataset.publish": {
        "title": "发布数据集", "desc": "把已复核的标注冻结成一个数据集版本，按重复组/站点划分训练集和验证集，同一组的图不会两边都有。",
        "inputs": [{"name": "已标注图片", "type": "IMAGES", "arg": None}],
        "outputs": [{"name": "数据集", "type": "DATASET", "field": "version"}],
        "params": {
            "version": P("数据集版本名", "例如 demo-v2；写 {n} 自动编号，如 mcb-r{n} → mcb-r1、mcb-r2…；同名同内容会直接复用，同名不同内容会报错"),
            "val_fraction": P("验证集比例", "0.2 = 20% 的图做验证", "number", 0.2, min=0.05, max=0.5, step=0.05),
            "test_fraction": P("测试集比例", "0 = 不留测试集；要和原模型公平比较时建议留 0.1", "number", 0.0, min=0, max=0.4, step=0.05),
            "seed": P("随机种子", "同样的种子划分结果一样，方便复现", "number", 42, min=0, max=99999, step=1)}},
    "model.train": {
        "title": "训练模型", "desc": "用数据集训练 YOLO 模型，训练完自动注册为一个模型版本。8G 显卡建议 batch ≤ 8。",
        "inputs": [{"name": "数据集", "type": "DATASET", "arg": "dataset_version"}],
        "outputs": [{"name": "模型", "type": "MODEL", "field": "version"}],
        "params": {
            "model_version": P("模型版本名", "例如 demo-y8m-v2；可写 {dataset}（= 数据集版本名）和 {n}（自动编号），如 {dataset}-n"),
            "continue_from": P("从这个模型继续训（可不填）", "填已注册模型的版本或别名，如 latest：有就从它继续训（主动学习每轮接着上一轮）；还没有就用下面的初始权重", "text", ""),
            "weights": P("初始权重", "从哪个模型开始训：已有的杂草模型（继续训）或 yolov8n（从通用模型开始）", "weights"),
            "epochs": P("训练轮数", "数据少时 50～100；轮数多不一定好，有早停", "number", 60, min=1, max=500, step=1),
            "imgsz": P("图片尺寸", "640 常用；小目标多可以 960，但更慢、更占显存", "combo", 640, values=[320, 480, 640, 800, 960, 1280]),
            "batch": P("批大小", "8G 显卡：yolov8m 用 8，yolov8n 可以 16", "number", 8, min=1, max=64, step=1),
            "lr0": P("初始学习率", "从已训好的模型继续训建议 0.001（小）；从通用模型开始可用 0.01（默认）", "number", 0.001, min=0.0001, max=0.1, step=0.0005),
            "patience": P("早停轮数", "验证指标连续多少轮不提升就提前停止", "number", 20, min=0, max=200, step=1),
            "device": P("设备", "0 = GPU；cpu 会非常慢", "combo", "0", values=["0", "cpu"]),
            "workers": P("读图线程", "2 即可", "number", 2, min=0, max=8, step=1)}},
    "model.evaluate": {
        "title": "评估模型", "desc": "在数据集的验证集（或测试集）上算指标：precision 准确率、recall 召回率、mAP50。要比较两个模型，用同一个数据集评估。",
        "inputs": [{"name": "模型", "type": "MODEL", "arg": "selector"}, {"name": "数据集", "type": "DATASET", "arg": "dataset_version"}],
        "outputs": [{"name": "指标", "type": "METRICS", "field": "metrics"}],
        "params": {
            "split": P("评估集", "val 验证集；发布数据集时留了测试集才能选 test", "combo", "val", values=["val", "test"]),
            "device": P("设备", "0 = GPU", "combo", "0", values=["0", "cpu"])}},
    "model.alias": {
        "title": "发布模型", "desc": "把模型版本设为某个别名（默认 production）。批量检测默认用 production；可以随时切回旧版本（回滚）。",
        "inputs": [{"name": "模型", "type": "MODEL", "arg": "version"}],
        "outputs": [{"name": "模型", "type": "MODEL", "field": "version"}],
        "params": {"alias": P("别名", "production = 正式使用的模型", "text", "production")}},
    "model.predict": {
        "title": "批量检测", "desc": "用模型检测一批图片。不连“模型”就用 production。一次最多 1000 张。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}, {"name": "模型", "type": "MODEL", "arg": "selector", "optional": True}],
        "outputs": [{"name": "检测结果", "type": "PREDICTIONS", "field": "predictions"}],
        "params": {
            "selector": P("模型（没连线时用）", "模型版本名或别名", "model", "production"),
            "confidence": P("置信度下限", "低于这个分数的框不要；0.25 召回多、0.5 更准", "number", 0.25, min=0.05, max=0.95, step=0.05),
            "device": P("设备", "0 = GPU", "combo", "0", values=["0", "cpu"])}},
    "judge.coverage": {
        "title": "覆盖率判定", "desc": "按目标框占画面的比例判定是否超标（如“杂草多”）。会生成**复核单**：网页上看带框的图、拖动阈值、人工确认。",
        "inputs": [{"name": "检测结果", "type": "PREDICTIONS", "arg": "predictions"}],
        "outputs": [{"name": "超标图片", "type": "IMAGES", "field": "flagged_ids"}, {"name": "复核单", "type": "REVIEW", "field": "review_id"}],
        "params": {
            "label": P("目标类别", "算哪一类框的覆盖率；留空 = 所有目标", "text", ""),
            "region": P("统计区域", "lower_half 下半部分（地面）；lower_third 下三分之一；full 全图", "combo", "lower_half", values=["lower_half", "lower_third", "full"]),
            "min_confidence": P("框的置信度下限", "低于这个分数的框不计入覆盖率", "number", 0.5, min=0.05, max=0.95, step=0.05),
            "threshold": P("超标阈值", "覆盖率超过它就判为超标；0.05 = 5%", "number", 0.05, min=0.005, max=0.5, step=0.005)}},
    "curation.unconfirm": {
        "title": "移除照片类别", "desc": "撤销这些照片的人工确认类别：分类器不再从它们学习，分拣结果回到 unknown（待复核）。照片本身不动。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}], "params": {}},
    "catalog.reject": {
        "title": "排除或恢复照片", "desc": "把照片标成“已排除”（不进数据集、不参与训练，照片还在），或者改回“待复核”/“已确认”。随时可以改回来。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "decision": P("改成", "rejected 排除 / pending 待复核 / accepted 已确认", "combo", "rejected", values=["rejected", "pending", "accepted"]),
            "note": P("备注（可不填）", "如：拍糊了、与巡检无关", "text", "")}},
    "catalog.delete": {
        "title": "删除照片", "desc": "从本场景**彻底删除**照片（登记、复制件、缩略图、类别、标注），以后扫描到同样内容也不再登记。已发布的数据集版本不受影响。勾选“删原图文件”才会删服务器上的原文件，**不可恢复**。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}], "outputs": [],
        "params": {"delete_source": P("同时删原图文件", "不勾 = 原图目录里的文件保留；勾选 = 真的删掉（不可恢复）", "toggle", False)}},
    "inspect.batch": {
        "title": "批量质检", "desc": "按“智能质检”页配置的规则逐张判定上游图片：合格 / 需注意 / 不合格，并记入质检记录。**不合格**和**需注意**的图分两路输出，可接“送 Label Studio”人工复核或“分流到目录”。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "不合格的图", "type": "IMAGES", "field": "fail_ids"}, {"name": "需注意的图", "type": "IMAGES", "field": "warn_ids"}],
        "params": {
            "photo_type": P("照片类型（可不填）", "空 = 用每张图自己的检查点去匹配规则；填了就所有图都按这个类型", "text", ""),
            "pipelines": P("只用这些规则（可不填）", "规则 ID，逗号隔开；空 = 按照片类型自动匹配", "text", "")}},
    "model.export": {
        "title": "导出到手机", "desc": "把模型导出成手机 / 边缘设备能跑的格式，文件出现在“模型中心”的模型卡片上，可下载。",
        "inputs": [{"name": "模型", "type": "MODEL", "arg": "version", "optional": True}], "outputs": [],
        "params": {
            "version": P("模型（没连线时用）", "模型版本或别名，如 production", "model", "production"),
            "format": P("格式", "tflite_int8 = 安卓首选（体积约 1/4）；tflite = 不量化；ncnn = 安卓/ARM；onnx = 通用", "combo", "tflite_int8", values=["tflite_int8", "tflite", "ncnn", "onnx"]),
            "imgsz": P("尺寸", "手机上 640 常用；要更快可 480/320", "number", 640, min=160, max=1600, step=32)}},
    "image.enhance": {
        "title": "图像增强（生成增强副本）", "desc": "对上游图片（或一个文件夹）做增强，生成**副本**加进子项目（原图不动）：暗光、雾天、偏色、模糊的照片更清楚；也可用来扩充训练数据。效果可先在“工具箱”里预览。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids", "optional": True}],
        "outputs": [{"name": "增强后的图", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "folder": P("文件夹（没连线时用）", "服务器上的图片文件夹", "text", ""),
            "method": P("增强方法", "auto 自动 / dehaze 去雾 / low_light 暗光 / clahe 提升对比度 / denoise 去噪（慢）/ sharpen 锐化 / white_balance 白平衡", "combo", "auto",
                        values=["auto", "dehaze", "low_light", "clahe", "denoise", "sharpen", "white_balance"]),
            "strength": P("强度", "0–1；0.6 适中，太强会失真", "number", 0.6, min=0, max=1, step=0.05),
            "max_side": P("最长边（像素）", "0 = 保持原尺寸；2000 可明显加快、节省空间", "number", 0, min=0, max=8000, step=100),
            "limit": P("最多几张", "一次最多 1000", "number", 500, min=1, max=1000, step=10)}},
    "video.frames": {
        "title": "视频抽帧", "desc": "把视频按间隔抽成图片（文件名带时间点），跳过几乎一样的帧，加进子项目；之后就和照片一样标注、训练、质检。视频可在“工具箱”上传。",
        "inputs": [], "outputs": [{"name": "帧图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "video": P("视频文件（服务器路径）", "如 /data/imports/<子项目>/videos/xxx.mp4（在工具箱上传后可复制路径）", "text", ""),
            "every_sec": P("每隔几秒一帧", "固定机位 2–5 秒；走动拍摄 0.5–1 秒", "number", 1.0, min=0.1, max=600, step=0.5),
            "max_frames": P("最多几帧", "一次最多 1000", "number", 300, min=1, max=1000, step=10),
            "skip_similar": P("跳过相似帧", "和上一帧几乎一样就不要", "toggle", True),
            "start_sec": P("从第几秒开始", "", "number", 0, min=0, max=100000, step=1),
            "end_sec": P("到第几秒结束", "0 = 到结尾", "number", 0, min=0, max=100000, step=1)}},
    "labels.ls_video": {
        "title": "建视频标注项目", "desc": "在 Label Studio 建一个视频跟踪标注项目：关键帧画框，中间帧自动插值；类别 = 本子项目的类别。",
        "inputs": [], "outputs": [],
        "params": {
            "videos": P("视频文件（服务器路径）", "多个用逗号隔开", "text", "", array=True),
            "title": P("项目名（可不填）", "", "text", "")}},
    "quality.mistakes": {
        "title": "找标注错误", "desc": "用模型“复查”已标注的数据集（借鉴 FiftyOne 的 mistakenness）：挑出**疑似漏标**（模型很确定有、标注里没有）、**疑似多标/标错**（标了但模型不认）、**框不准**的图，按可疑程度排序；报告在“数据集”页查看，可一键跳到 Label Studio 修改。",
        "inputs": [{"name": "数据集", "type": "DATASET", "arg": "dataset_version", "optional": True}],
        "outputs": [{"name": "可疑的图", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "selector": P("用哪个模型复查", "一般用正式模型 production；模型越准，查得越准", "model", "production"),
            "split": P("查哪部分", "空 = 全部；val/test = 只查验证或测试部分（模型没见过，结论更可靠）", "combo", "", values=["", "train", "val", "test"]),
            "conf_missing": P("漏标门槛", "模型置信度 ≥ 它、标注里却没有，算疑似漏标；0.5 稳妥，调低查得多但误报多", "number", 0.5, min=0.05, max=0.99, step=0.05),
            "iou_good": P("框准的标准", "和模型框的重叠低于它算“框不准”；0.6 合适", "number", 0.6, min=0.1, max=0.95, step=0.05),
            "limit": P("最多查几张", "", "number", 500, min=1, max=5000, step=50)}},
    "labels.ls_webhook": {
        "title": "Label Studio 自动回收", "desc": "在 Label Studio 登记 webhook：你在 Label Studio **一提交或修改标注，引擎就自动回收**，总览、数据集页的数字实时更新，不用再手动“回收标注”。接在“连接 Label Studio”后面。",
        "inputs": [], "outputs": [],
        "params": {
            "enabled": P("开启", "勾选 = 开启自动回收；不勾 = 关闭", "toggle", True),
            "engine_url": P("引擎地址（给 Label Studio 回调用）", "Label Studio 和引擎在同一台服务器，用 http://127.0.0.1:8795", "text", "http://127.0.0.1:8795")}},
    "model.train_classic": {
        "title": "训练经典分类网络（非 YOLO）", "desc": "用 torchvision 的经典网络（ResNet / EfficientNet / ConvNeXt / MobileNet / ViT，ImageNet 预训练）训练图像分类，医学影像、工业外观分类常用。数据集必须是分类任务；训练好后和 YOLO 模型一样在模型中心管理、试一试、评估、质检。",
        "inputs": [{"name": "数据集", "type": "DATASET", "arg": "dataset_version"}],
        "outputs": [{"name": "模型", "type": "MODEL", "field": "version"}],
        "params": {
            "model_version": P("模型版本名", "可写 {dataset}、{n}，如 {dataset}-resnet50", "text", "{dataset}-resnet50"),
            "arch": P("网络", "resnet50 经典基线 / efficientnet_b0 小而准 / convnext_tiny 精度高 / resnet18 数据少 / mobilenet_v3_large 手机 / vit_b_16 Transformer", "combo", "resnet50",
                      values=["resnet50", "efficientnet_b0", "convnext_tiny", "resnet18", "mobilenet_v3_large", "vit_b_16"]),
            "epochs": P("训练轮数", "20 左右；验证准确率连续 patience 轮不涨就提前停", "number", 20, min=1, max=500, step=1),
            "imgsz": P("输入尺寸", "这些网络标准是 224；细节多的图可用 384（更慢）", "number", 224, min=64, max=1024, step=32),
            "batch": P("每批张数", "显存 8G 用 32；报显存不足就减半", "number", 32, min=1, max=512, step=1),
            "lr": P("学习率", "微调用 0.0005 左右", "number", 0.0005, min=0.00001, max=0.1, step=0.0001),
            "patience": P("提前停止（轮）", "", "number", 8, min=0, max=200, step=1),
            "device": P("设备", "0 = 显卡；cpu = 处理器", "combo", "0", values=["0", "cpu"])}},
    "catalog.import_dicom": {
        "title": "导入医学影像（DICOM）", "desc": "把 CT / MR / X 光 / 超声等 DICOM 文件按**窗宽窗位**转成普通图片加进子项目（多帧可取中间一帧或全部），之后就能标注、训练检测/分割/分类模型。**不复制病人姓名等隐私字段**，只记录模态和部位。",
        "inputs": [], "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "folder": P("DICOM 文件夹（服务器路径）", "放在引擎允许读的目录里", "text", ""),
            "window": P("窗宽窗位", "auto 自动拉伸 / dicom 用文件自带 / lung 肺窗 / mediastinum 纵隔窗 / bone 骨窗 / brain 脑窗 / abdomen 腹窗", "combo", "auto",
                        values=["auto", "dicom", "lung", "mediastinum", "bone", "brain", "abdomen"]),
            "frames": P("多帧取哪些", "middle = 每个序列取中间一帧；all = 全部帧", "combo", "middle", values=["middle", "all"]),
            "max_frames": P("最多几张", "", "number", 200, min=1, max=1000, step=10),
            "recursive": P("包含子文件夹", "", "toggle", True)}},
    "model.train_semseg": {
        "title": "训练语义分割网络（非 YOLO）", "desc": "用 torchvision 的 DeepLabV3 / LR-ASPP / FCN 做**逐像素**分割（医学器官/病灶勾画、自动驾驶可行驶区域的经典做法），复用“分割”子项目的多边形标注；预测的掩膜自动转成轮廓，质检覆盖率规则、试一试都能直接用。",
        "inputs": [{"name": "数据集", "type": "DATASET", "arg": "dataset_version"}],
        "outputs": [{"name": "模型", "type": "MODEL", "field": "version"}],
        "params": {
            "model_version": P("模型版本名", "可写 {dataset}、{n}", "text", "{dataset}-deeplab-v{n}"),
            "arch": P("网络", "deeplabv3_resnet50 精度高 / deeplabv3_mobilenet_v3_large 均衡 / lraspp_mobilenet_v3_large 最快 / fcn_resnet50 经典", "combo",
                      "deeplabv3_mobilenet_v3_large", values=["deeplabv3_mobilenet_v3_large", "deeplabv3_resnet50", "lraspp_mobilenet_v3_large", "fcn_resnet50"]),
            "epochs": P("训练轮数", "30 左右；验证 mIoU 连续 patience 轮不涨就停", "number", 30, min=1, max=500, step=1),
            "imgsz": P("输入尺寸", "512 常用；细节多用 768", "number", 512, min=128, max=1024, step=32),
            "batch": P("每批张数", "显存 8G、512 尺寸用 8", "number", 8, min=1, max=128, step=1),
            "lr": P("学习率", "0.0003 左右", "number", 0.0003, min=0.00001, max=0.1, step=0.0001),
            "device": P("设备", "0 = 显卡", "combo", "0", values=["0", "cpu"])}},
    # ── 原工作台的工具（迁移到新编辑器）────────────────────────────────────
    "catalog.scan": {
        "title": "扫描原图", "desc": "按场景配置里的“图片来源”目录建立索引：原地登记、按内容去重，**不复制**文件。新拍的照片要先扫描，才能被分拣。",
        "inputs": [], "outputs": [{"name": "扫描完成", "type": "SCAN", "field": "scanned"}],
        "params": {
            "limit": P("本次最多检查几个新文件", "已登记过的不算；数量大时分几次扫", "number", 1000, min=1, max=1000000, step=100),
            "stability_seconds": P("文件稳定等待（秒）", "文件最后修改后要过这么久才登记，避免登记正在拷贝的半截文件", "number", 2, min=0, max=3600, step=1)}},
    "sorting.candidates": {
        "title": "读取待分拣图片", "desc": "从本场景图库里取出最多 N 张图片，作为后面画质检查、去重、归类的输入。前面可以接“扫描原图”，保证先扫描再读取。",
        "inputs": [{"name": "扫描完成", "type": "SCAN", "arg": None, "optional": True}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {"limit": P("最多读取几张", "一次最多 1000 张", "number", 1000, min=1, max=1000, step=50)}},
    "sorting.quality": {
        "title": "检查画质并标记", "desc": "给每张图标出画质问题（模糊、过暗、过曝、太小等）。**只打标记，不删除**，之后可以在图库里按标记筛选。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}], "params": {}},
    "sorting.vlm_check": {
        "title": "AI 预检（qwen 看图）", "desc": "用服务器本机的视觉大模型（Ollama qwen2.5vl）逐张看图，判断能不能做训练数据：截图/文档、不是现场照片、主体不清楚、模糊过暗过曝遮挡的**不通过**；本场景定义了照片类别时，和所有类别都不相关的也不通过。通过 / 不通过分两路输出，可以只把通过的送去标注。同一张图判断过会复用结果。约 3–6 秒一张。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "通过", "type": "IMAGES", "field": "image_ids"},
                    {"name": "不通过", "type": "IMAGES", "field": "failed_ids"}],
        "params": {
            "model": P("视觉模型", "Ollama 里的视觉模型名；默认 qwen2.5vl:7b（服务器上已有）", "combo", "qwen2.5vl:7b",
                       values=["qwen2.5vl:7b", "qwen2.5vl:3b", "qwen2.5vl:32b"]),
            "min_clarity": P("最低清晰度", "主体清晰度 1–5 分（1 完全看不清，5 非常清楚），低于它不通过；4 是做训练数据的稳妥值", "number", 4, min=1, max=5, step=1),
            "reject_failed": P("不通过的标为“排除”", "勾上：不通过的照片在图库里标为“已排除”（不删除，可恢复），备注写原因；不勾：只分流，不改图库", "toggle", False),
            "recheck": P("重新判断", "勾上：忽略以前的结果重新问一遍模型（换了提问或想复核时用）", "toggle", False),
        }},
    "sorting.duplicates": {
        "title": "重复图候选归组", "desc": "按感知哈希把几乎一样的照片（同一场景连拍、重复上传）归成一组，方便复核时只看一张。**不删除**。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}], "params": {}},
    "sorting.classify": {
        "title": "自动照片类型归类", "desc": "给每张图一个照片类型候选（待人工复核）。依据的优先级：人工确认 > 照片自带的检查点 > 照片分类器或特征模型 > 历史分类文件。已经训练并启用了照片分类器时，直接用它。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "hints_path": P("历史分类文件（可不填）", "以前⑤类型归类的结果，如 /data/pipeline/work/emb/pred.json", "text", ""),
            "model_dir": P("特征模型（可不填）", "填 SigLIP2 模型目录时，按类别名零样本归类；留空就用已启用的照片分类器或上面的历史文件", "feature_model", "")}},
    "selection.find": {
        "title": "检测指定目标（已注册模型）", "desc": "用本场景**已注册**的检测模型（版本名或别名）检查图片里有没有指定目标，分成“命中”和“未命中”两路。要直接用 .pt 权重扫海量原图，请用“用权重找图”。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "命中图片", "type": "IMAGES", "field": "image_ids"},
                    {"name": "未命中图片", "type": "IMAGES", "field": "remaining_ids"},
                    {"name": "检测结果", "type": "PREDICTIONS", "field": "predictions"}],
        "params": {
            "selector": P("模型版本或别名", "本场景已注册的模型，如 production、demo-y8m-v1", "model", "production"),
            "labels": P("目标类别", "模型类别名，多个用逗号隔开，如 weeds", "text", "", array=True),
            "confidence": P("置信度阈值", "把握分数低于它的框不算", "number", 0.4, min=0, max=1, step=0.05)}},
    "selection.files": {
        "title": "分流到指定目录", "desc": "把图片复制到本场景 sorting/ 下的一个子文件夹（原文件不动）。**默认只预演**，列出会复制哪些文件；勾选“真的执行”才复制。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "destination": P("子文件夹名", "如 matched、many_targets；会建在本场景的 sorting/ 目录下", "text", "matched"),
            "execute": P("真的执行", "不勾 = 只预演；勾选 = 真的复制", "toggle", False)}},
    "workflow.route": {
        "title": "按类别和阈值分流", "desc": "按检测/分类结果里把握最大的类别，查场景配置的 routes（类别 → 去向）给每张图一个去向；把握不够的去“review”（人工复核）。只出清单，不搬文件。",
        "inputs": [{"name": "检测结果", "type": "PREDICTIONS", "arg": "predictions"}], "outputs": [],
        "params": {"min_confidence": P("最低置信度", "低于它的一律去人工复核", "number", 0.7, min=0, max=1, step=0.05)}},
    "catalog.extract": {
        "title": "复制选中原图进项目", "desc": "把图片从原图目录复制进本场景的 raw/（标注、训练前必须有这一步；“导入图片文件夹”“用权重找图”已经自带）。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}], "params": {}},
    "labels.push": {
        "title": "送 Label Studio（不带预框）", "desc": "把图片作为空白任务送进本场景连接的 Label Studio 项目，从零画框。要带模型预框请用“送 Label Studio（带模型预框）”。前面要先有“连接 Label Studio”。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}], "outputs": [], "params": {}},
    "labels.import": {
        "title": "导入标注 JSON", "desc": "导入 Label Studio 导出的 JSON 任务（含标注）。JSON 较大时，建议用工作台“标注系统 → 导入标注 JSON”。",
        "inputs": [], "outputs": [],
        "params": {"tasks": P("标注 JSON", "粘贴 Label Studio 导出的 JSON（一个数组）", "text", "", json=True)}},
    "ocr.read": {
        "title": "读取图片文字（OCR）", "desc": "识别图片里的文字，如铭牌、站点编号、标签。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}], "outputs": [],
        "params": {"language": P("语言", "en = 英文，ch = 中英文", "combo", "en", values=["en", "ch"])}},
    "curation.suggest": {
        "title": "生成照片类型候选（零样本）", "desc": "不用训练，直接用 SigLIP2 按场景类别名猜每张图是什么类型，给出前几个候选供复核。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}], "outputs": [],
        "params": {
            "model_dir": P("特征模型", "SigLIP2 模型目录，服务器上已有，选默认即可", "feature_model", ""),
            "batch_size": P("批大小", "16 即可", "number", 16, min=1, max=128, step=1),
            "device": P("设备", "cuda = 显卡，cpu = 处理器", "combo", "cuda", values=["cuda", "cpu"])}},
    "curation.confirm": {
        "title": "确认照片类别", "desc": "把输入的图片**人工确认**为某个照片类别；照片分类器只从人工确认过的照片学习。类别在工作台“类别编辑器”里定义（可一键导入 44 类）。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [{"name": "已确认", "type": "CONFIRMED", "field": "confirmed"}],
        "params": {"category": P("照片类别", "本场景已启用的类别", "category", "")}},
    "curation.train": {
        "title": "训练照片分类器", "desc": "用人工确认过的照片训练一个照片类型分类器（SigLIP2 特征 + 逻辑回归，几秒到几分钟）。至少 2 个类别、每类最好 5 张以上且来自不同站点。",
        "inputs": [{"name": "已确认", "type": "CONFIRMED", "arg": None, "optional": True}],
        "outputs": [{"name": "分类器", "type": "CLASSIFIER", "field": "version"}],
        "params": {
            "version": P("分类器版本名（可不填）", "留空自动按日期时间命名，如 cls-20261112-0930", "text", ""),
            "model_dir": P("特征模型", "SigLIP2 模型目录，服务器上已有，选默认即可", "feature_model", "")}},
    "curation.reclassify": {
        "title": "重新归类照片", "desc": "用训练好的照片分类器给图片重新归类；把握不够的记为“unknown”，留给人工。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"},
                   {"name": "分类器", "type": "CLASSIFIER", "arg": "version", "optional": True}],
        "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "version": P("分类器版本（没连线时用）", "连了“训练照片分类器”就用它刚训练的；否则从已训练的分类器里选", "classifier", ""),
            "min_confidence": P("最低置信度", "把握不到这个分数的记为 unknown；0.7 稳妥，调低归得多但错得也多", "number", 0.7, min=0, max=1, step=0.05)}},
    "catalog.review": {
        "title": "复核单张照片", "desc": "对一张照片下复核结论（一般在工作台图库里点着做，这里给自动化用）。",
        "inputs": [], "outputs": [],
        "params": {
            "image_id": P("图片 ID", "图片内容的 SHA-256", "text", ""),
            "decision": P("复核结论", "accepted 已确认 / rejected 已排除 / pending 待复核", "combo", "accepted", values=["accepted", "rejected", "pending"]),
            "checkpoint": P("检查点（可不填）", "", "text", ""), "site_id": P("站点（可不填）", "", "text", ""), "note": P("备注（可不填）", "", "text", "")}},
    "catalog.near": {
        "title": "查找近重复图片", "desc": "找和某一张图几乎一样的其他图片（感知哈希距离）。",
        "inputs": [], "outputs": [],
        "params": {
            "image_id": P("图片 ID", "图片内容的 SHA-256", "text", ""),
            "max_distance": P("最大哈希距离", "越小越严格，6 左右合适", "number", 6, min=0, max=16, step=1),
            "limit": P("最多返回几张", "", "number", 30, min=1, max=100, step=1)}},
    "dataset.freeze_test": {
        "title": "固定考试集",
        "desc": "把某一版数据集的**测试集固定下来当考试集**：以后每次打包，这些图（连同同站点的图，防止泄题）都放进测试集，"
                "其余新图只分训练 / 验证。这样 r1、r2、r3… 每一版的测试集核心不变，模型成绩才能直接比。勾“取消固定”恢复按比例随机分。",
        "inputs": [], "outputs": [],
        "params": {
            "dataset_version": P("用哪一版数据集的测试集", "比如最新的 demo-r2；这一版要有测试集", "text", ""),
            "clear": P("取消固定", "勾选 = 不再固定考试集", "toggle", False)}},
    "types.classify_by_weights": {
        "title": "按权重给照片类型归类",
        "desc": "用一个 YOLO 模型（当前子项目的模型，或一个权重文件）扫**“照片类型”页某个图库的全部照片**（不属于哪个子项目；默认图库，或在“图库”里填代号），"
                "按规则“权重里的这些类别 → 这个照片类型”给出**建议**。可以设多条规则（比如 grounding_bar → 接地/防雷；rust → 站内地面），一张图中了多条取置信度最高的。"
                "已经人工确认过类型的照片不扫、不改。建议**不算人工确认**：到“照片类型”页各类型的「权重建议」里看图，整批确认或忽略。扫过的会记住，再运行接着扫。",
        "inputs": [], "outputs": [],
        "params": {
            "model": P("用当前子项目的模型（可不填）", "填模型版本或别名，如 latest；填了就不用下面的权重文件", "model", ""),
            "weights": P("权重", "或者用一个现成的 YOLO 权重文件（检测、分类都行）", "weights"),
            "rules": P("归类规则", "每条：勾选权重里的类别 → 选一个照片类型；可以加多条。一张图中了多条规则，取置信度最高的那条", "typerules", ""),
            "scope_types": P("只扫这些类型里的照片（可不选）", "只扫现在归在这些照片类型里的照片（比如只扫“其他/无关”）；都不选 = 扫全部照片", "phototypes", ""),
            "min_confidence": P("最低置信度", "目标的把握分数低于它就不算；0.5 稳妥，调低建议多但误判也多", "number", 0.5, min=0.05, max=0.95, step=0.05),
            "min_boxes": P("至少几个目标", "一张图里至少检出几个才算（分类权重忽略这项）", "number", 1, min=1, max=100, step=1),
            "scan_limit": P("本次最多扫多少张", "没扫完的下次运行接着扫。显卡上约每分钟几千张", "number", 20000, min=100, max=500000, step=1000),
            "imgsz": P("推理尺寸", "640 常用；目标很小用 960", "number", 640, min=160, max=2048, step=32),
            "batch": P("批大小", "", "number", 16, min=1, max=128, step=1),
            "device": P("设备", "0 = 显卡，cpu = 处理器（很慢）", "combo", "0", values=["0", "cpu"]),
            "restart": P("从头扫", "勾选 = 忘掉之前扫过的记录，全部重扫", "toggle", False),
            "library": P("图库（可不填）", "照片类型页的哪个图库（填图库代号，在照片类型页顶部能看到）；空 = 默认图库。上面的照片类型下拉框列的是默认图库的类型", "text", "")}},
    "curation.find_by_model": {
        "title": "用权重找图", "desc": "选一个现成的 YOLO 权重（如 yolov8n.pt），去扫服务器上的海量原图，把**含目标的照片**挑出来复制进项目（源文件不动），"
                "并生成复核单看框。扫过的会记住，**再运行就接着往下扫**（断点续扫）。",
        "inputs": [{"name": "在…之后（可选）", "type": "MODEL", "arg": None, "optional": True}],
        "outputs": [{"name": "找到的图片", "type": "IMAGES", "field": "image_ids"},
                                  {"name": "检测结果", "type": "PREDICTIONS", "field": "predictions"}],
        "params": {
            "model": P("用本场景的模型（可不填）", "填本场景已注册的模型版本或别名，如 latest（主动学习每轮训练出的最新模型）；填了就不用下面的权重文件", "model", ""),
            "weights": P("权重", "用哪个 YOLO 权重来找，检测模型、分类模型都行。选中节点后，右侧说明里会列出它能识别的类别", "weights"),
            "photo_type": P("只在这类照片里找（可不填）", "只扫“照片类型”页归为这一类的原图，又快又准，如 交流配电/空开；空 = 扫下面的文件夹", "phototype", ""),
            "library": P("图库（可不填）", "照片类型页的哪个图库（填图库代号，在照片类型页顶部能看到）；空 = 默认图库。上面的照片类型下拉框列的是默认图库的类型", "text", ""),
            "order": P("扫描顺序", "random = 打乱顺序（找到的图来自更多站点，推荐）；sorted = 按文件名顺序", "combo", "sorted", values=["sorted", "random"]),
            "seed": P("打乱用的随机种子", "换个数字就换一种顺序", "number", 1, min=0, max=100000, step=1),
            "strategy": P("挑图策略", "confident = 挑模型最有把握的（找到够数就停，快）；uncertain = 扫完本次范围再挑模型最拿不准的（置信度接近 0.5，标这些模型进步最快，主动学习推荐）；mixed = 两种交替", "combo", "confident", values=["confident", "uncertain", "mixed"]),
            "per_folder": P("每个文件夹最多几张", "多样性：同一个文件夹（通常是同一站点/同一次巡检）最多挑几张，避免挑一堆相似照片；0 = 不限", "number", 0, min=0, max=1000, step=1),
            "dedupe": P("去掉几乎一样的照片", "勾选 = 感知哈希几乎相同的只留一张", "toggle", True),
            "skip_known": P("跳过已在项目里的图", "勾选 = 已经在本场景（含删除过）的图不算命中，每轮都是新图", "toggle", True),
            "folder": P("在哪个文件夹里找", "服务器上的原图目录（含子文件夹）。默认是全部原图目录", "text", str(deploy.IMAGES_DIR)),
            "labels": P("找什么目标", "从所选权重里读出的类别，可多选；都不勾 = 这个权重能认出的任何目标", "labels", ""),
            "min_confidence": P("最低置信度", "框的把握分数低于它就不算。0.5 稳妥；调低找得多，但误报也多", "number", 0.5, min=0, max=1, step=0.05),
            "min_boxes": P("至少几个框", "一张图里至少检出几个目标才算命中", "number", 1, min=1, max=100, step=1),
            "region": P("只看哪块区域", "full = 整张图，lower_half = 下半部（地面），lower_third = 下三分之一", "combo", "full", values=["full", "lower_half", "lower_third"]),
            "min_coverage": P("最小覆盖率", "目标框至少占所看区域面积的多少才算，如 0.05 = 5%（找“草多”的图）；0 = 不限", "number", 0.0, min=0, max=1, step=0.01),
            "scan_limit": P("本次扫描张数", "这次最多扫多少张原图，没扫完的下次接着扫。小模型扫 5000 张约几分钟", "number", 5000, min=1, max=200000, step=1000),
            "max_hits": P("找到多少张就停", "命中够这么多张就停（最多 1000），够标一轮就行", "number", 200, min=1, max=1000, step=10),
            "imgsz": P("推理尺寸", "把图缩放到这个边长再推理，640 是常用值", "number", 640, min=160, max=2048, step=32),
            "batch": P("批大小", "一次送几张给显卡，16 即可", "number", 16, min=1, max=128, step=1),
            "device": P("设备", "0 = 显卡，cpu = 处理器（很慢）", "combo", "0", values=["0", "cpu"]),
            "restart": P("从头扫", "勾选 = 忘掉之前扫过的记录，从第一张重新扫", "toggle", False)}},
    "curation.backfill_types": {
        "title": "按照片类型补类别", "desc": "给子项目里**已有**的图补上类别，按“照片类型”页的归类结果：以前“按照片类型抽图”抽进来的图（按内容对），以及直接扫描原图目录收进来的图（按路径对）。"
                "在“照片类型”页人工确认过的 → 本子项目已确认；只是模型预测的 → 归到这类、待复核。本子项目已经人工确认过的图不动；“其他/无关”不补。缺的类别自动加上。",
        "inputs": [], "outputs": [],
        "params": {
            "only_confirmed": P("只补人工确认过的", "勾选 = 只补“照片类型”页人工确认过的（最准）；不勾 = 模型预测的也补上，标成待复核", "toggle", False),
            "dry_run": P("只统计，不写入", "勾选 = 先看看能补多少张、各是什么类型，不改任何东西", "toggle", False),
            "library": P("图库（可不填）", "照片类型页的哪个图库（填图库代号，在照片类型页顶部能看到）；空 = 默认图库。上面的照片类型下拉框列的是默认图库的类型", "text", "")}},
    "curation.pick_type": {
        "title": "按照片类型抽图", "desc": "从原始图片里按照片类型（⑤类型归类的结果：人工确认优先，否则模型预测）随机抽 N 张，**复制**进当前子项目，**类别一起带过来**：在“照片类型”页人工确认过的直接算本子项目已确认（可马上训练照片分类器），只是模型预测的归到这类、待复核。子项目还没有这个类别会自动加上。抽过的不会重复抽。",
        "inputs": [], "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "photo_type": P("照片类型", "从“照片类型”页的归类结果里抽（括号里是这类有多少张）；类型不准就先去“照片类型”页确认、重新训练", "phototype", "site_ground"),
            "only_confirmed": P("只抽人工确认过的", "勾选 = 只抽你在⑤页确认过类型的图（更准，但少）；不勾 = 也抽模型预测的", "toggle", False),
            "limit": P("抽多少张", "一次标注建议 30～100 张；最多 1000", "number", 50, min=1, max=1000, step=1),
            "seed": P("随机种子", "换一个数会抽到另一批", "number", 42, min=0, max=99999, step=1),
            "library": P("图库（可不填）", "照片类型页的哪个图库（填图库代号，在照片类型页顶部能看到）；空 = 默认图库。上面的照片类型下拉框列的是默认图库的类型", "text", "")}},
    "labels.ls_setup": {
        "title": "连接 Label Studio", "desc": "给当前子项目在 Label Studio 里建一个标注项目（标注模板由引擎生成），并允许它读取复制进来的原图。**只需第一次运行**，之后自动复用。需要服务器 .env 里配好 LABEL_STUDIO_TOKEN。",
        "inputs": [], "outputs": [],
        "params": {
            "base_url": P("Label Studio 地址", "引擎在服务器上访问的地址", "text", "http://127.0.0.1:8081"),
            "title": P("项目名（可不填）", "不填 = “LOTA · 子项目名”"),
            "token_env": P("令牌环境变量名", "引擎从这个环境变量读 Label Studio 令牌（放在服务器 LOTA/.env）", "text", "LABEL_STUDIO_TOKEN"),
            "new": P("新建一个（替换现在的）", "勾选 = 已经连接过也按现在的类别新建一个 Label Studio 项目并切换过去。子项目加了新类别、或旧项目没有 Targets reviewed 选项时用；旧项目留在 Label Studio 里不动，里面的标注可以用“送回复核”带过来", "toggle", False)}},
    "labels.rereview": {
        "title": "送回 Label Studio 复核（带已有的框）",
        "desc": "子项目**加了新类别**后，以前的标注没检查过新类别，不能直接进数据集；以前 Label Studio 项目里**收不进来**的标注（类别名对不上、没选 Targets reviewed）也要重新确认。"
                "这个节点把这些图**带着已有的框**送进当前 Label Studio 项目：打开就有框，补画新类别、改错框，选 **Targets reviewed** 提交即可。"
                "选了模型的话，还会用它给“标注时还没有的类别”预画框（先用少量新类别标注训一个模型，再用它补查旧图）。已在当前 Label Studio 项目里的图不重复送。",
        "inputs": [], "outputs": [{"name": "图片", "type": "IMAGES", "field": "image_ids"}],
        "params": {
            "which": P("送哪些", "all = 全部；stale = 加新类别前已通过的旧标注；rejected = 以前回收没通过、但有框的", "combo", "all", values=["all", "stale", "rejected"]),
            "selector": P("给新类别预画框的模型（可不填）", "填模型版本或别名（如 latest）；不填 = 只带已有的框。选了模型，任务会按模型结果分成两批："
                          "“模型没发现新类别（可整批确认）”和“模型发现新类别（要看）”，在 Label Studio 里按预测版本筛选，前一批可以整批确认", "model", ""),
            "confidence": P("预框置信度下限", "", "number", 0.25, min=0.05, max=0.95, step=0.05),
            "device": P("设备", "0 = GPU", "combo", "0", values=["0", "cpu"]),
            "limit": P("一次最多送几张", "", "number", 1000, min=1, max=1000, step=50),
            "preselect": P("预选 Targets reviewed", "勾选 = 有框的预先选好 Targets reviewed、没框的预选 No target：打开看一眼直接提交（Ctrl+Enter），"
                           "或在 Label Studio 任务列表全选 → Actions → Create Annotations From Predictions 整批确认。整批确认等于不看就认可，只对你确定没问题的批次用", "toggle", True),
            "spot_check": P("随机抽查比例", "“可整批确认”那批里随机抽这么多放进“要看”，提醒人工抽看（预标注最常见的坑是不看就认可）。0.1 = 10%；0 = 不抽", "number", 0.1, min=0, max=1, step=0.05),
            "replace": P("替换还没人标过的任务", "勾选 = 已经送进当前 Label Studio 项目、但还没人标过的任务删掉重送（换成新的预填，比如加了预选、换了模型）；已经有人标过的不动", "toggle", False)}},
    "labels.push_prelabel": {
        "title": "送 Label Studio（带模型预框）", "desc": "用模型先把框画好，再把图片送进 Label Studio。打开图片就有框：删错框、补漏框、调边界，最后选 **Targets reviewed**（有目标）或 **No target**（没有目标）再提交。已经送过的图不会重复送。",
        "inputs": [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}],
        "outputs": [],
        "params": {
            "selector": P("预标注用的模型", "模型版本名或别名；production = 当前正式模型", "model", "production"),
            "confidence": P("预框置信度下限", "0.25 预框多（多删）；0.5 预框少（多补）", "number", 0.25, min=0.05, max=0.95, step=0.05),
            "device": P("设备", "0 = GPU", "combo", "0", values=["0", "cpu"])}},
    "labels.pull": {
        "title": "回收 Label Studio 标注", "desc": "把你在 Label Studio 里提交的标注拉回引擎。只有选了 Targets reviewed / No target 的才算已复核，才会进数据集。",
        "inputs": [], "outputs": [{"name": "已标注", "type": "IMAGES", "field": "accepted"}], "params": {}},
    "model.register": {
        "title": "注册模型", "desc": "把一个现成的权重文件登记为模型版本（不训练），比如已有的杂草模型。登记后可以评估、发布、检测。",
        "inputs": [], "outputs": [{"name": "模型", "type": "MODEL", "field": "version"}],
        "params": {
            "version": P("模型版本名", "例如 demo-base"),
            "weights": P("权重文件", "runtime/weights 里的 .pt", "weights"),
            "dataset_version": P("关联数据集（可不填）", "这个权重是用哪个数据集训的")}},
}

# 现成模板
TEMPLATES = {
    "sorting-auto": {
        "name": "自动分拣：扫描原图 → 读取 → 画质检查 → 重复归组 → 照片类型归类",
        "desc": "原工作台“自动分拣”的新版。把场景“图片来源”里的新照片登记进来，标出画质问题、归组重复图、给出照片类型候选，然后到工作台图库里按类型复核。",
        "simple": [["scan", "limit"], ["candidates", "limit"], ["classify", "hints_path"]],
        "nodes": [
            {"id": "scan", "tool": "catalog.scan", "pos": [40, 40], "args": {"limit": 1000, "stability_seconds": 2}},
            {"id": "candidates", "tool": "sorting.candidates", "pos": [560, 40], "args": {"limit": 1000}},
            {"id": "quality", "tool": "sorting.quality", "pos": [1080, 40], "args": {}},
            {"id": "duplicates", "tool": "sorting.duplicates", "pos": [40, 300], "args": {}},
            {"id": "classify", "tool": "sorting.classify", "pos": [560, 300], "args": {"hints_path": str(deploy.LEGACY_PIPELINE / "work/emb/pred.json")}},
        ],
        "links": [["scan", 0, "candidates", 0], ["candidates", 0, "quality", 0], ["quality", 0, "duplicates", 0], ["duplicates", 0, "classify", 0]],
    },
    "pick-type-confirmed": {
        "name": "从照片类型抽已确认的图：接地/防雷 → 复制进子项目（类别一起带过来）",
        "desc": "从“照片类型”页把人工确认过的“接地/防雷（grounding_lightning）”照片抽进当前子项目，类别直接算已确认，不用重新分拣；"
                "子项目没有这个类别会自动加上。抽过的不会重复抽：以后在“照片类型”页又确认了新图，再运行一次就只抽新的。"
                "要抽别的类型，改“照片类型”这一项就行。",
        "simple": [["pick", "photo_type"], ["pick", "only_confirmed"], ["pick", "limit"]],
        "nodes": [
            {"id": "pick", "tool": "curation.pick_type", "pos": [40, 40],
             "args": {"photo_type": "grounding_lightning", "only_confirmed": True, "limit": 1000, "seed": 42}},
        ],
        "links": [],
    },
    "find-route": {
        "name": "按目标分流：读取图库 → 检测指定目标（已注册模型）→ 命中的分流到目录",
        "desc": "用本场景已注册的模型检查图库里的图片，含指定目标的复制到 sorting/ 下的子文件夹（默认只预演）。",
        "simple": [["find", "selector"], ["find", "labels"], ["find", "confidence"], ["route", "destination"], ["route", "execute"]],
        "nodes": [
            {"id": "candidates", "tool": "sorting.candidates", "pos": [40, 40], "args": {"limit": 1000}},
            {"id": "find", "tool": "selection.find", "pos": [560, 40], "args": {"selector": "production", "labels": "", "confidence": 0.4}},
            {"id": "route", "tool": "selection.files", "pos": [1080, 40], "args": {"destination": "matched", "execute": False}},
        ],
        "links": [["candidates", 0, "find", 0], ["find", 0, "route", 0]],
    },
    "mcb-start": {
        "name": "空开·开始：从“交流配电/空开”照片里抽 20 张 → 送 Label Studio（从零画框）",
        "project": "mcb",
        "desc": "主动学习的第一步：还没有空开模型，先从⑤归类为“交流配电/空开”的照片里（优先人工确认过的）抽 20 张，送进 Label Studio。"
                "标注时只画一个类别 mcb（空开本体），没有空开的图选 No target。标完 10–15 张后去运行“空开·主动学习一轮”。",
        "simple": [["pick", "limit"], ["pick", "only_confirmed"], ["pick", "seed"]],
        "nodes": [
            {"id": "ls", "tool": "labels.ls_setup", "pos": [40, 40], "args": {"base_url": "http://127.0.0.1:8081", "token_env": "LABEL_STUDIO_TOKEN"}},
            {"id": "autopull", "tool": "labels.ls_webhook", "pos": [560, 40], "args": {"enabled": True, "engine_url": "http://127.0.0.1:8795"}},
            {"id": "pick", "tool": "curation.pick_type", "pos": [40, 300], "args": {"photo_type": "ac_distribution", "only_confirmed": True, "limit": 20, "seed": 42}},
            {"id": "push", "tool": "labels.push", "pos": [560, 300], "args": {}},
        ],
        "links": [["pick", 0, "push", 0]],
    },
    "mcb-loop": {
        "name": "空开·主动学习一轮：回收标注 → 发布 → 训练（接着上一轮）→ 评估 → 用新模型找更多图 → 带预框送 Label Studio",
        "project": "mcb",
        "desc": "在 Label Studio 里标完一批（已提交的）后运行一次：自动编号发布数据集 mcb-r1、r2…，从上一轮模型继续训练（第一轮从 yolov8n 开始），"
                "设为 latest，然后用它在“交流配电/空开”照片里找 30 张新图，带预框送进同一个 Label Studio 项目。训练时你可以继续标注。",
        "simple": [["train", "epochs"], ["find", "strategy"], ["find", "max_hits"], ["find", "per_folder"], ["find", "seed"], ["push", "confidence"]],
        "nodes": [
            {"id": "pull", "tool": "labels.pull", "pos": [40, 40], "args": {}},
            {"id": "publish", "tool": "dataset.publish", "pos": [560, 40], "args": {"version": "mcb-r{n}", "val_fraction": 0.2, "test_fraction": 0.0, "seed": 42}},
            {"id": "train", "tool": "model.train", "pos": [1080, 40],
             "args": {"model_version": "{dataset}-n", "weights": str(deploy.WEIGHTS_DIR / "yolov8n.pt"),
                      "continue_from": "latest", "epochs": 60, "imgsz": 640, "batch": 8, "patience": 20, "device": "0", "workers": 2}},
            {"id": "evaluate", "tool": "model.evaluate", "pos": [40, 460], "args": {"split": "val", "device": "0"}},
            {"id": "latest", "tool": "model.alias", "pos": [560, 460], "args": {"alias": "latest"}},
            {"id": "find", "tool": "curation.find_by_model", "pos": [40, 720],
             "args": {"model": "latest", "photo_type": "ac_distribution", "order": "random", "seed": 1, "skip_known": True,
                      "strategy": "mixed", "per_folder": 3, "dedupe": True,
                      "labels": "mcb", "min_confidence": 0.25, "min_boxes": 1, "region": "full", "min_coverage": 0.0,
                      "scan_limit": 1200, "max_hits": 30, "imgsz": 640, "batch": 16, "device": "0", "restart": False}},
            {"id": "push", "tool": "labels.push_prelabel", "pos": [560, 720], "args": {"selector": "latest", "confidence": 0.25, "device": "0"}},
        ],
        "links": [["pull", 0, "publish", 0], ["publish", 0, "train", 0], ["train", 0, "evaluate", 0], ["publish", 0, "evaluate", 1],
                  ["train", 0, "latest", 0], ["latest", 0, "find", 0], ["find", 0, "push", 0]],
    },
    "inspect-batch": {
        "name": "批量质检：读取图库 → 按规则判定 → 不合格的送 Label Studio 复核",
        "desc": "用“智能质检”页的规则批量审核子项目里的图片；不合格的自动送进 Label Studio（带模型预框）给人复核，质检记录在“智能质检”页查看。",
        "simple": [["candidates", "limit"], ["check", "photo_type"], ["push", "confidence"]],
        "nodes": [
            {"id": "candidates", "tool": "sorting.candidates", "pos": [40, 40], "args": {"limit": 200}},
            {"id": "check", "tool": "inspect.batch", "pos": [560, 40], "args": {"photo_type": "", "pipelines": ""}},
            {"id": "ls", "tool": "labels.ls_setup", "pos": [40, 300], "args": {"base_url": "http://127.0.0.1:8081", "token_env": "LABEL_STUDIO_TOKEN"}},
            {"id": "push", "tool": "labels.push_prelabel", "pos": [1080, 40], "args": {"selector": "production", "confidence": 0.25, "device": "0"}},
        ],
        "links": [["candidates", 0, "check", 0], ["check", 0, "push", 0]],
    },
    "video-label": {
        "name": "视频标注：视频抽帧 → 送 Label Studio（带模型预框）",
        "desc": "把一段巡检视频抽成图片，用当前正式模型预先画框，送进 Label Studio 修正；标完后用“主动学习一轮”或模型中心训练。",
        "simple": [["frames", "video"], ["frames", "every_sec"], ["frames", "max_frames"], ["push", "confidence"]],
        "nodes": [
            {"id": "frames", "tool": "video.frames", "pos": [40, 40], "args": {"video": "", "every_sec": 1.0, "max_frames": 300, "skip_similar": True}},
            {"id": "ls", "tool": "labels.ls_setup", "pos": [40, 300], "args": {"base_url": "http://127.0.0.1:8081", "token_env": "LABEL_STUDIO_TOKEN"}},
            {"id": "push", "tool": "labels.push_prelabel", "pos": [560, 40], "args": {"selector": "production", "confidence": 0.25, "device": "0"}},
        ],
        "links": [["frames", 0, "push", 0]],
    },
    "enhance-label": {
        "name": "增强后标注：导入文件夹 → 图像增强 → 送 Label Studio",
        "desc": "暗光、雾天照片先增强再标注，人看得更清楚；增强副本作为新图加入子项目，原图不动。",
        "simple": [["import", "folder"], ["enhance", "method"], ["enhance", "strength"]],
        "nodes": [
            {"id": "import", "tool": "catalog.import_folder", "pos": [40, 40], "args": {"folder": "", "recursive": True}},
            {"id": "enhance", "tool": "image.enhance", "pos": [560, 40], "args": {"method": "auto", "strength": 0.6, "max_side": 0, "limit": 500}},
            {"id": "ls", "tool": "labels.ls_setup", "pos": [40, 300], "args": {"base_url": "http://127.0.0.1:8081", "token_env": "LABEL_STUDIO_TOKEN"}},
            {"id": "push", "tool": "labels.push", "pos": [1080, 40], "args": {}},
        ],
        "links": [["import", 0, "enhance", 0], ["enhance", 0, "push", 0]],
    },
    "export-phone": {
        "name": "导出到手机：正式模型 → TFLite INT8",
        "desc": "把当前正式使用的模型导出为安卓手机格式，文件在模型中心下载。",
        "simple": [["export", "version"], ["export", "format"], ["export", "imgsz"]],
        "nodes": [{"id": "export", "tool": "model.export", "pos": [40, 40], "args": {"version": "production", "format": "tflite_int8", "imgsz": 640}}],
        "links": [],
    },
}
# 自己业务专用的模板放在私有目录 templates.json（不进仓库），路径可写 {WEIGHTS_DIR} 等占位符
TEMPLATES.update(deploy.private_json("templates.json", {}))


# 关键节点的避坑提示（业界做模型辅助标注 / 主动学习最常踩的坑），接在节点说明后面
NODE_PITFALLS = {
    "curation.find_by_model": "只挑“模型拿不准”的图，数据会越来越偏：挑图策略用 mixed，或每轮掺一些随机的；每个文件夹最多 3 张左右，避免一堆几乎一样的照片。",
    "labels.push_prelabel": "预画的框只是建议：删错框、补漏框、调边界后再选 Targets reviewed，别看到有框就提交；每张图要框全所有类别。",
    "labels.rereview": "整批确认 = 不看就认可，只用在“可整批确认”那一批；“要看”那批（含随机抽查）一定逐张看。",
    "dataset.publish": "没固定考试集时，每版测试集都不一样，成绩不能直接比（用“固定考试集”节点）；负样本（No target 图）保持 10% 左右。",
    "model.train": "训练完先在同一个考试集上和旧模型比，确实更好再设为正式使用；成绩连续两三轮涨不动，就去补成绩差的类别或场景。",
    "types.classify_by_weights": "结果只是建议：确认前先抽看几张（尤其置信度低的），确认后会成为照片类型分类器的样板。",
}
for _k, _tip in NODE_PITFALLS.items():
    if _k in NODES:
        NODES[_k]["desc"] = NODES[_k]["desc"] + " **⚠️ 避坑**：" + _tip


# 工作流 Add Node 菜单的分组和组内顺序（按使用流程排；序号唯一）。新工具记得加进来，没列到的进“⑦ 其他工具”
NODE_GROUPS = [
    ("① 数据导入", ["catalog.scan", "catalog.import_folder", "catalog.import_dicom", "video.frames", "catalog.extract"]),
    ("② 分拣与筛图", ["sorting.candidates", "sorting.quality", "sorting.vlm_check", "sorting.duplicates", "catalog.near", "catalog.review",
                     "catalog.reject", "catalog.delete", "curation.pick_type", "curation.find_by_model", "selection.find",
                     "workflow.route", "selection.files"]),
    ("③ 照片分类", ["types.classify_by_weights", "curation.suggest", "curation.backfill_types", "curation.confirm", "curation.unconfirm", "curation.train", "curation.reclassify",
                   "sorting.classify"]),
    ("④ 标注", ["labels.ls_setup", "labels.ls_guide", "labels.push", "labels.push_prelabel", "labels.add_predictions", "labels.class_tab", "labels.rereview", "labels.exclude", "labels.pull", "labels.import",
               "labels.import_yolo", "labels.ls_video", "labels.ls_webhook", "quality.mistakes"]),
    ("⑤ 数据集与训练", ["image.enhance", "dataset.publish", "dataset.freeze_test", "model.train", "model.train_classic", "model.train_semseg",
                      "model.register", "model.evaluate", "model.alias"]),
    ("⑥ 推理、质检与部署", ["model.predict", "judge.coverage", "inspect.batch", "ocr.read", "model.export"]),
]
OTHER_GROUP = "⑦ 其他工具"
NODE_CATEGORY = {t: g for g, ts in NODE_GROUPS for t in ts}


def node_catalog():
    """节点目录：有中文说明的用说明；其他引擎工具也列出来（参数取自 schema）。"""
    out = {}
    for tool_id, tool in TOOLS.items():
        meta = NODES.get(tool_id)
        if meta:
            out[tool_id] = {"id": tool_id, "category": NODE_CATEGORY.get(tool_id, OTHER_GROUP), **meta}
            continue
        schema = tool.model.model_json_schema()
        params = {}
        for k, s in (schema.get("properties") or {}).items():
            if k in ("image_ids", "predictions", "tasks"):
                continue
            kind = {"integer": "number", "number": "number", "boolean": "toggle"}.get(s.get("type"), "text")
            params[k] = P(s.get("title", k), s.get("description", "（暂无中文说明）"), kind, s.get("default"))
        ins = [{"name": "图片", "type": "IMAGES", "arg": "image_ids"}] if "image_ids" in (schema.get("properties") or {}) else []
        out[tool_id] = {"id": tool_id, "title": tool.title, "category": NODE_CATEGORY.get(tool_id, OTHER_GROUP),
                        "desc": "引擎原有工具（参数说明待补充）。", "inputs": ins, "outputs": [], "params": params}
    # 按分组和组内顺序输出：工作流页按这个顺序注册节点，Add Node 菜单就是这个顺序
    rank = {t: i for i, t in enumerate(t for _, ts in NODE_GROUPS for t in ts)}
    return dict(sorted(out.items(), key=lambda kv: rank.get(kv[0], len(rank))))


def find_feature_models(engine):
    """在权重根目录（含 HF 缓存）里找 SigLIP/SigLIP2 模型文件夹，供照片分类器抽特征用"""
    out = []
    for root in engine.weights_roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for cfg in list(root.glob("*/config.json")) + list(root.glob("models--*/snapshots/*/config.json")):
            try:
                kind = json.loads(cfg.read_text(encoding="utf-8")).get("model_type")
            except (OSError, ValueError):
                continue
            if kind in ("siglip", "siglip2"):
                name = cfg.parent.parent.parent.name.replace("models--", "").replace("--", "/") if "snapshots" in cfg.parts else cfg.parent.name
                out.append({"path": str(cfg.parent), "name": name, "type": kind})
    return out


def register_routes(router, engine, directory):
    from fastapi import Body

    @router.get("/nodes", tags=["flow"])
    def nodes():
        return {"nodes": node_catalog(), "templates": TEMPLATES}

    @router.get("/weights", tags=["flow"])
    def weights():
        files = []
        for root in engine.weights_roots:
            if Path(root).is_dir():
                files += [str(p) for p in sorted(Path(root).glob("*.pt"))]
        return {"weights": files}

    @router.get("/projects/{project_id}/images/{image_id}/original", tags=["flow"])
    def original(project_id: str, image_id: str):
        """原图（原始分辨率、原文件），给大图查看器用"""
        from fastapi.responses import FileResponse
        from .catalog import get_image
        scope = directory(project_id)
        path = engine.image_path(scope, get_image(scope, image_id), raw_only=False)
        kind = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
                ".bmp": "image/bmp"}.get(Path(path).suffix.lower(), "application/octet-stream")
        return FileResponse(path, media_type=kind, headers={"Cache-Control": "private, max-age=3600"})

    @router.get("/weights/info", tags=["flow"])
    def weights_info(path: str):
        """权重能识别哪些类别、是检测还是分类"""
        return _weights_names(engine.allowed_weights(path))

    @router.get("/projects/{project_id}/find_progress", tags=["flow"])
    def find_progress(project_id: str, job: str = "", step: str = ""):
        """用权重找图的实时进度（运行中轮询）"""
        folder = directory(project_id) / "find"
        files = sorted(folder.glob("*/progress.json"), key=lambda f: f.stat().st_mtime, reverse=True) if folder.is_dir() else []
        for f in files:
            d = json.loads(f.read_text(encoding="utf-8"))
            if (not job or d.get("job") == job) and (not step or d.get("step") == step):
                return d
        return {}

    @router.get("/feature_models", tags=["flow"])
    def feature_models():
        """照片分类器用的 SigLIP 特征模型（权重目录里找 config.json 的 model_type 是 siglip/siglip2 的文件夹）"""
        return {"models": find_feature_models(engine)}

    @router.get("/projects/{project_id}/classifiers", tags=["flow"])
    def classifiers(project_id: str):
        """已训练的照片分类器版本 + 人工已确认的照片数（按类别）"""
        from collections import Counter
        from .learning import human_labels
        root = directory(project_id)
        folder = root / "classifiers"
        items = []
        for f in sorted(folder.glob("*/classifier.json"), key=lambda p: p.stat().st_mtime, reverse=True) if folder.is_dir() else []:
            d = json.loads(f.read_text(encoding="utf-8"))
            items.append({"version": d["version"], "classes": d["classes"],
                          "accuracy": d.get("report", {}).get("validation_accuracy"),
                          "train_count": d.get("report", {}).get("train_count")})
        active = folder / "active.json"
        return {"classifiers": items, "active": json.loads(active.read_text(encoding="utf-8")) if active.is_file() else None,
                "confirmed": dict(Counter(human_labels(root).values()))}

    @router.get("/projects/{project_id}/reviews", tags=["flow"])
    def reviews(project_id: str):
        folder = directory(project_id) / "reviews"
        out = []
        for f in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if folder.is_dir() else []:
            if f.name.endswith(".decisions.json"):
                continue
            d = json.loads(f.read_text(encoding="utf-8"))
            out.append({"review_id": d["review_id"], "created": d["created"], "label": d["label"],
                        "params": d["params"], "total": len(d["items"]),
                        "flagged": sum(1 for i in d["items"] if i["flagged"])})
        return out

    @router.get("/projects/{project_id}/reviews/{review_id}", tags=["flow"])
    def review(project_id: str, review_id: str):
        folder = directory(project_id) / "reviews"
        f = folder / f"{Path(review_id).name}.json"
        d = json.loads(f.read_text(encoding="utf-8"))
        dec = folder / f"{Path(review_id).name}.decisions.json"
        d["decisions"] = json.loads(dec.read_text(encoding="utf-8")) if dec.is_file() else {}
        return d

    @router.post("/projects/{project_id}/reviews/{review_id}/decisions", tags=["flow"])
    def decide(project_id: str, review_id: str, payload: dict = Body(...)):
        """人工确认：{image_id: "many"（超标）| "ok"（不超标）| "unsure" | ""（撤销）}"""
        folder = directory(project_id) / "reviews"
        if not (folder / f"{Path(review_id).name}.json").is_file():
            raise FileNotFoundError("复核单不存在")
        dec_file = folder / f"{Path(review_id).name}.decisions.json"
        dec = json.loads(dec_file.read_text(encoding="utf-8")) if dec_file.is_file() else {}
        for k, v in (payload.get("decisions") or {}).items():
            if v in ("many", "ok", "unsure"):
                dec[k] = {"decision": v, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
            elif v == "":
                dec.pop(k, None)
        dec_file.write_text(json.dumps(dec, ensure_ascii=False), encoding="utf-8")
        return {"saved": len(payload.get("decisions") or {}), "total_decided": len(dec)}


# ── 主动学习：版本自动编号、从上一轮模型继续训 ──────────────────────────────────
import re as _re


def _next_name(folder: Path, pattern: str) -> str:
    """版本名里写 {n} 就自动编号：mcb-r{n} → 已有 mcb-r1、mcb-r2 时得到 mcb-r3"""
    if "{n}" not in pattern:
        return pattern
    rx = _re.compile("^" + _re.escape(pattern).replace(_re.escape("{n}"), r"(\d+)") + "$")
    nums = [int(m.group(1)) for p in (folder.iterdir() if folder.is_dir() else []) if (m := rx.match(p.name))]
    return pattern.replace("{n}", str(max(nums, default=0) + 1))


_orig_publish = TOOLS["dataset.publish"]


def _publish_auto(c, version, **kw):
    return _orig_publish.function(c, _next_name(Path(c.directory) / "datasets", version), **kw)


TOOLS["dataset.publish"] = Tool(_orig_publish.title, _orig_publish.model, _publish_auto)

from .tools import Train as _TrainSpec  # noqa: E402


class TrainLoop(_TrainSpec):
    batch: int = Field(default=8, ge=-1, le=512)   # -1 = 自动（按显存的 60% 自动挑批大小，Ultralytics AutoBatch）
    continue_from: str | None = None   # 已注册模型的版本或别名（如 latest）；有就从它继续训，没有就用 weights
    # 数据增强（不填 = Ultralytics 默认）；项目设置页统一管理
    hsv_h: float | None = Field(default=None, ge=0, le=1)
    hsv_s: float | None = Field(default=None, ge=0, le=1)
    hsv_v: float | None = Field(default=None, ge=0, le=1)
    degrees: float | None = Field(default=None, ge=0, le=180)
    translate: float | None = Field(default=None, ge=0, le=1)
    scale: float | None = Field(default=None, ge=0, le=1)
    fliplr: float | None = Field(default=None, ge=0, le=1)
    flipud: float | None = Field(default=None, ge=0, le=1)
    mosaic: float | None = Field(default=None, ge=0, le=1)
    mixup: float | None = Field(default=None, ge=0, le=1)
    cos_lr: bool | None = None                                    # 余弦学习率（不填 = 自动：接着训时开）
    warmup_epochs: float | None = Field(default=None, ge=0, le=20)
    use_tuned: bool = True                                        # 有自动调参结果就用


_orig_train = TOOLS["model.train"]

TUNED_FILE = "tuned_hyp.json"   # 自动调参结果：存在当前标注任务（或子项目）目录
FINETUNE = {"optimizer": "AdamW", "lr0": 0.0005, "warmup_epochs": 1.0, "cos_lr": True}   # 接着已训好的模型训


def load_tuned(directory):
    f = Path(directory) / TUNED_FILE
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
    except (ValueError, OSError):
        return None


def auto_train_options(directory, kw, continuing, use_tuned=True):
    """训练参数自动选：手动填了的一律不动；接着训用小学习率微调；从底座训用自动调参结果（有的话）。
    注意 Ultralytics 的 optimizer=auto 会忽略 lr0，所以要自己控制学习率就得同时定下优化器。返回 (参数, 说明)"""
    out, notes = dict(kw), []
    user = {k for k, v in kw.items() if v is not None}
    tuned = load_tuned(directory) if use_tuned else None
    if tuned and tuned.get("hyp"):
        lr_keys = {"lr0", "lrf", "momentum", "warmup_epochs", "warmup_momentum"}   # 调参的学习率是按“从底座训”搜的
        used = {k: v for k, v in tuned["hyp"].items() if k not in user and not (continuing and k in lr_keys)}
        out.update(used)
        if not continuing and "optimizer" not in user and tuned.get("optimizer"):
            out["optimizer"] = tuned["optimizer"]
        if used:
            notes.append(f"用了自动调参（{tuned.get('at', '')}，数据集 {tuned.get('dataset_version', '')}）的 {len(used)} 个参数")
    if continuing:
        auto = {k: v for k, v in FINETUNE.items() if k not in user}
        if "lr0" in user and "optimizer" not in user:
            auto["optimizer"] = "AdamW" if kw["lr0"] < 0.005 else "SGD"
        out.update(auto)
        if auto:
            notes.append("接着已训好的模型训：" + "、".join(f"{k}={v}" for k, v in auto.items()) + "（小学习率微调，不冲掉已学到的）")
    elif "lr0" in user and kw.get("optimizer") in (None, "auto"):
        out["optimizer"] = "AdamW" if kw["lr0"] < 0.005 else "SGD"   # optimizer=auto 会忽略 lr0
        notes.append(f"填了学习率 {kw['lr0']}，优化器定为 {out['optimizer']}（自动模式会忽略学习率）")
    elif not tuned:
        notes.append("从底座训：优化器和学习率由 Ultralytics 自动选")
    return out, notes


def _train_loop(c, dataset_version, model_version, weights, continue_from=None, use_tuned=True, **kw):
    if kw.get("batch") == 0:
        raise ValueError("批大小不能是 0；填正数，或 -1 表示自动")
    model_version = _next_name(Path(c.directory) / "models", model_version.replace("{dataset}", dataset_version))
    if continue_from:
        from .models import resolve_model, train
        try:
            _, path = resolve_model(Path(c.directory), continue_from)
        except (FileNotFoundError, ValueError, KeyError, OSError):
            path = None   # 第一轮还没有上一轮模型
        if path is not None:
            opts, notes = auto_train_options(c.directory, kw, True, use_tuned)
            out = train(c.directory, dataset_version, model_version, path, **opts)
            out["continued_from"] = continue_from
            out["strategy"] = notes
            _write_card(c, out, continued_from=continue_from, base=Path(str(path)).parent.name, strategy=notes)
            return out
    opts, notes = auto_train_options(c.directory, kw, False, use_tuned)
    out = _orig_train.function(c, dataset_version, model_version, weights, **opts)
    out["continued_from"] = None
    out["strategy"] = notes
    _write_card(c, out, continued_from=None, base=Path(weights).name, strategy=notes)
    return out


# ── 自动调参：在一个数据集版本上试多组超参数，挑最好的存下来，以后训练默认用 ──
class TuneSpec(Spec):
    dataset_version: str
    weights: str = ""                                           # 空 = 标准底座（yolo26s）
    iterations: int = Field(default=30, ge=3, le=300)           # 试多少组
    epochs: int = Field(default=30, ge=3, le=300)               # 每组训多少轮
    stop_patience: int = Field(default=8, ge=0, le=100)         # 连续这么多组成绩没提高就提前结束（0 = 试满）
    imgsz: int = Field(default=640, ge=32, le=4096)
    batch: int = Field(default=8, ge=1, le=512)
    device: str = "0"
    workers: int = Field(default=2, ge=0, le=32)
    optimizer: Literal["AdamW", "SGD"] = "AdamW"


def tune_hyp(c, dataset_version, weights="", iterations=30, epochs=30, **kw):
    """自动调参：结果存到当前标注任务（或子项目）的 tuned_hyp.json，以后“从底座训”默认用这组参数"""
    from .hub import base_weights
    from .models import tune
    if weights:
        w = c.engine.allowed_weights(weights)
    else:
        w = base_weights(c.engine, "yolo26", "s", c.scenario.task) or base_weights(c.engine, "yolov8", "s", c.scenario.task)
        if not w:
            raise ValueError("没有找到标准底座权重（yolo26s / yolov8s），请在参数里选一个权重文件")
    out = tune(c.directory, dataset_version, w, iterations=iterations, epochs=epochs, **kw)
    record = {**out, "optimizer": kw.get("optimizer", "AdamW"), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    (Path(c.directory) / TUNED_FILE).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


TOOLS["model.tune"] = Tool("自动调参（试多组超参数，挑最好的）", TuneSpec, tune_hyp)


def _write_card(c, out, **kv):
    try:
        from .hub import _card_update
        _card_update(c.directory, out["version"], **kv)
    except Exception:
        pass


TOOLS["model.train"] = Tool(_orig_train.title, TrainLoop, _train_loop)


# 同一个任务里先“连接 Label Studio”再“送/回收”：任务开始时的场景快照里还没有连接，这里读最新配置
def _with_live_ls(tool_id):
    orig = TOOLS[tool_id]

    def run(c, **kw):
        from .store import LabelStudio
        from .tasks import require_label_studio
        created = None
        # 送：每次都核对绑定的项目还在（没有 / 被删了就自动建）；回收：没连接就没东西可收，照常提示
        if tool_id == "labels.push" or c.scenario.label_studio is None:
            ls, created = _ensure_ls(c) if tool_id == "labels.push" else (require_label_studio(c), None)
            # 只补上连接，任务的标签表、类型不动（以前整个换成子项目配置，标注任务里会查错子项目、丢掉任务标签）
            c.scenario = c.scenario.model_copy(update={"label_studio": LabelStudio.model_validate(ls)})
        out = orig.function(c, **kw)
        if created and isinstance(out, dict):
            out = {**out, "label_studio_created": created}
        return out
    TOOLS[tool_id] = Tool(orig.title, orig.model, run)


for _t in ("labels.push", "labels.pull"):
    _with_live_ls(_t)


# 确认照片类别：选的是 44 个标准照片类型之一、但场景里还没有 → 自动加进场景类别再确认（不用先去类别编辑器导入）
def _standard_categories():
    f = Path(__file__).parent / "static" / "standard_categories.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}


_orig_confirm = TOOLS["curation.confirm"]


def _confirm_auto(c, image_ids, category):
    cats = c.scenario.categories
    if category not in cats or not cats[category].enabled:
        std = _standard_categories()
        if category not in std:
            raise ValueError(f"“{category}”既不是本场景的类别，也不是标准照片类型；请在类别编辑器里先添加")
        from .store import Scenario
        project = Path(c.directory).name
        current = c.engine.store.project(project)
        config = dict(current["config"])
        config["categories"] = {**(config.get("categories") or {}), category: {**std[category], "enabled": True}}
        c.engine.save(project, Scenario.model_validate(config), current["revision"])
        c.scenario = Scenario.model_validate(config)
    return _orig_confirm.function(c, image_ids=image_ids, category=category)


TOOLS["curation.confirm"] = Tool(_orig_confirm.title, _orig_confirm.model, _confirm_auto)


from . import agent  # noqa: E402,F401  注册：批量质检（需要在 TEMPLATES/NODES 定义之后导入）


def _pose_cfg(c):
    """姿态任务建 Label Studio 项目时，先把项目设置里的关键点名称交给 label_config"""
    if c.scenario.task != "pose":
        return None
    from .labels import _KP, label_config, pose_keypoints
    _KP.set(pose_keypoints(c.directory))
    return label_config(list(c.scenario.classes), "pose")


# 按权重给“照片类型”归类（全平台照片，模型建议待确认）
from .typesuggest import ClassifyTypes, classify_types  # noqa: E402
TOOLS["types.classify_by_weights"] = Tool("按权重给照片类型归类", ClassifyTypes, classify_types)


# 固定考试集
class FreezeTest(Spec):
    dataset_version: str = ""
    clear: bool = False


def freeze_test(c, dataset_version="", clear=False):
    from .labels import freeze_holdout
    if not clear and not dataset_version:
        raise ValueError("选一版数据集，用它的测试集当考试集")
    return freeze_holdout(c.directory, dataset_version, clear=clear)


TOOLS["dataset.freeze_test"] = Tool("固定考试集", FreezeTest, freeze_test)
