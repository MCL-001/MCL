# -*- coding: utf-8 -*-
"""MCL 启动器 - 下载中心

后台下载统一登记：右下角圆形进度球展示整体进度，点进球内看下载列表、
按 × 取消；下载完成在左下角弹出不挡操作的提示。线程只改任务数据，
UI 刷新一律回主线程（root.after(0, ...)）。
"""
import logging
import threading
import time
from pathlib import Path

from . import net

log = logging.getLogger("mcl.dlcenter")

# 任务状态：pending 排队 / downloading 下载中 / stopping 正在停止 /
# done 完成 / error 失败 / canceled 已取消
_STATE_DONE = "done"
_STATE_ERROR = "error"
_STATE_CANCELED = "canceled"


class DlTask:
    """一条下载任务。"""

    def __init__(self, tid, name, url, dest, sha1=None, size=None, note=""):
        self.id = tid
        self.name = name
        self.url = url
        self.dest = Path(dest)
        self.sha1 = sha1
        self.size = size
        self.note = note
        self.state = "pending"
        self.done = 0
        self.total = size or 0
        self.err = None
        self.had_file = False          # 入队前同名文件是否已存在（取消时保护）
        self.cancel_event = threading.Event()
        self.thread = None
        self.last_ui = 0.0

    @property
    def pct(self):
        if not self.total:
            return 0.0
        return min(100.0, self.done * 100.0 / self.total)

    def is_active(self):
        return self.state in ("pending", "downloading", "stopping")


class DownloadCenter:
    def __init__(self, app):
        self.app = app
        self.tasks = []
        self._seq = 0

    # ---------------- 任务生命周期 ----------------
    def start(self, name, url, dest, sha1=None, size=None, note=""):
        self._seq += 1
        t = DlTask(self._seq, name, url, dest, sha1, size, note)
        t.had_file = Path(dest).exists()
        self.tasks.append(t)
        t.thread = threading.Thread(target=self._run, args=(t,), daemon=True)
        t.thread.start()
        self._ui_refresh()
        return t

    def _run(self, t: DlTask):
        t.state = "downloading"
        try:
            def progress(d, total):
                t.done, t.total = d, (total or t.total)
                # 节流：UI 刷新最多 200ms 一次，避免大文件刷爆主线程
                if time.time() - t.last_ui >= 0.2:
                    t.last_ui = time.time()
                    self._ui_refresh()

            net.download(t.url, t.dest, sha1=t.sha1, progress=progress,
                         cancel=t.cancel_event.is_set)
            t.state = _STATE_DONE
            t.done = t.total
        except net.DownloadCancelled:
            t.state = _STATE_CANCELED
        except Exception as e:  # noqa: BLE001
            t.state = _STATE_ERROR
            t.err = e
            log.warning("下载失败 %s: %s", t.name, e)
        finally:
            self._ui_refresh()
            self._ui_on_settle(t)

    def cancel(self, t: DlTask):
        if t.state in (_STATE_DONE, _STATE_CANCELED, "stopping"):
            return
        t.state = "stopping"
        t.cancel_event.set()
        self._ui_refresh()

    def remove(self, t: DlTask):
        if t.state in (_STATE_DONE, _STATE_ERROR, _STATE_CANCELED) and t in self.tasks:
            self.tasks.remove(t)
            self._ui_refresh()

    def active_tasks(self):
        return [t for t in self.tasks if t.is_active()]

    def overall_pct(self):
        """进度球展示的整体进度：在跑任务的平均百分比。"""
        active = self.active_tasks()
        if not active:
            return 100.0 if self.tasks else 0.0
        return sum(t.pct for t in active) / len(active)

    # ---------------- 主线程 UI 回调 ----------------
    def _ui_refresh(self):
        def _do():
            try:
                self.app.refresh_download_center()
            except Exception:  # noqa: BLE001
                pass
        self.app.root.after(0, _do)

    def _ui_on_settle(self, t: DlTask):
        def _do():
            try:
                self.app.on_download_settled(t)
            except Exception:  # noqa: BLE001
                pass
        self.app.root.after(0, _do)
