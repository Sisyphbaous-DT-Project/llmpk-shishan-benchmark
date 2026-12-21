"""生成 V3 交卷快照并组装正式报告。界面和自动验证走同一条路径。"""

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time

from assessment import assess
from manifest import (GRADING_REVISION, load_manifest, manifest_digest,
                      regression_catalog_digest, validate_report)
from options import metadata, validate_workers
from sources import prepare_host, snapshot_submission, tree_digest


def evaluate(folder, settings, workers, notify, cancelled=lambda: False):
    info = metadata(settings)
    limits = validate_workers(workers)
    start = time.monotonic()
    manifest = load_manifest()
    notify("status", message="正在核对随卷宿主并建立独立答卷副本")
    with tempfile.TemporaryDirectory(prefix="astrna-v3-") as folder_name:
        work = Path(folder_name)
        plugin = snapshot_submission(folder, work / "submission")
        snapshot = tree_digest(plugin)
        prepare_host(work)
        data = assess(work, plugin, limits, notify, cancelled)
    report = {
        "format": 2, "benchmark_version": manifest["benchmark_version"], "grading_revision": GRADING_REVISION,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"), **info,
        "submission": str(Path(folder).resolve()), "snapshot_sha256": snapshot, "preview": False,
        "manifest_sha256": manifest_digest(manifest), "regression_catalog_sha256": regression_catalog_digest(),
        "workers": limits, "duration": round(time.monotonic() - start, 3), **data,
    }
    validate_report(report, manifest)
    return report
