"""Taskbar titles that start with the workspace name: "店铺A · 订单列表" instead of "订单列表 - Chromium".

任务栏（tint2）优先显示 _NET_WM_VISIBLE_NAME，只改这一项，窗口真正的标题和浏览器内核都不动，网页也读不到它。
Openbox 在网页标题变化时会把它写回原标题，所以两个属性都要盯着，变了就再写一次。
"""

import re

_APP_SUFFIX = re.compile(r"\s+-\s+(?:Chromium|Google Chrome)\s*$")


def format_title(prof: dict, title: str) -> str:
    name = str(prof.get("name") or "").strip() or str(prof.get("id") or "").strip()
    if len(name) > 14:
        name = name[:13] + "…"
    page = _APP_SUFFIX.sub("", title).strip()
    return " · ".join(part for part in (name, page) if part)


class TaskbarTitles:
    """read(wid) -> (title, shown title), write(wid, text), watch(wid) subscribes to the window's property changes."""

    def __init__(self, read, write, watch):
        self.read, self.write, self.watch = read, write, watch
        self.owners: dict[int, dict] = {}

    def assign(self, wid: int, prof: dict) -> bool:
        if wid not in self.owners:
            self.watch(wid)
        self.owners[wid] = prof
        return self.refresh(wid)

    def refresh(self, wid: int) -> bool:
        """Rewrite the shown title when it is out of date. Returns True if something was written."""
        prof = self.owners.get(wid)
        if prof is None:
            return False
        title, shown = self.read(wid)
        wanted = format_title(prof, title)
        if not title or shown == wanted:
            return False
        self.write(wid, wanted)
        return True

    def keep_only(self, wids) -> None:
        self.owners = {wid: prof for wid, prof in self.owners.items() if wid in wids}
