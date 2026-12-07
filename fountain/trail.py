"""水幕亮痕：同色球擦过同一道水幕时，亮痕会短暂叠在一起。

这是纯视觉现象。拖动一颗球到邻柱也能造出相似的叠痕影像，但它不移动
任何实物球、不产生落篮记录，因此永远不会进入裁判账本。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, List, Optional, Tuple

if TYPE_CHECKING:  # 避免与 engine 循环导入
    from .engine import Color

TTL_TICKS = 6


@dataclass
class TrailMark:
    ball_id: str
    color: Color
    pillar: int
    start_tick: float
    ttl: int = TTL_TICKS
    origin: str = "throw"  # throw（抛球擦过）或 drag（拖球造像）

    def alive_at(self, tick: float) -> bool:
        return tick < self.start_tick + self.ttl


@dataclass
class TrailBoard:
    clock: Callable[[], float]
    ttl: int = TTL_TICKS
    _marks: List[TrailMark] = field(default_factory=list)
    overlaps: List[Tuple[str, str, int, Color]] = field(default_factory=list)

    def mark(
        self,
        ball_id: str,
        color: "Color",
        pillar: int,
        origin: str = "throw",
    ) -> Optional[TrailMark]:
        now = float(self.clock())
        self._expire(now)
        partner = self._find(ball_id, color, pillar, now)
        if partner is not None:
            self.overlaps.append((partner.ball_id, ball_id, pillar, color))
        mark = TrailMark(
            ball_id=ball_id,
            color=color,
            pillar=pillar,
            start_tick=now,
            ttl=self.ttl,
            origin=origin,
        )
        self._marks.append(mark)
        return mark

    def _find(
        self, ball_id: str, color: Color, pillar: int, now: float
    ) -> Optional[TrailMark]:
        for m in self._marks:
            if (
                m.alive_at(now)
                and m.color == color
                and m.pillar == pillar
                and m.ball_id != ball_id
            ):
                return m
        return None

    def _expire(self, now: float) -> None:
        self._marks = [m for m in self._marks if m.alive_at(now)]

    def active(self, now: Optional[float] = None) -> List[TrailMark]:
        if now is None:
            now = float(self.clock())
        self._expire(now)
        return list(self._marks)

    def overlap_count(self) -> int:
        return len(self.overlaps)
