"""原有游戏沿用下来的弹字机制：得分/事件以弹字推送到直播屏。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class Popup:
    seq: int
    text: str
    tag: str


class PopupQueue:
    """直播屏弹字。弹出过的内容不可改写，只追加。"""

    def __init__(self) -> None:
        self._items: List[Popup] = []

    def push(self, text: str, tag: str = "info") -> Popup:
        item = Popup(seq=len(self._items), text=text, tag=tag)
        self._items.append(item)
        return item

    def drain(self) -> List[Popup]:
        """窗口界面取走尚未显示的弹字（直播屏已显示过的不重复发送）。"""
        items = self._items
        self._items = []
        return items

    @property
    def history(self) -> List[Popup]:
        """完整弹字历史，供复盘，不允许修改。"""
        return list(self._items)
