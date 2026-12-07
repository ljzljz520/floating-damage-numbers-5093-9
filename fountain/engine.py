"""喷泉投球挑战核心引擎：水池、三根水柱、底部三只球篮与投掷判定。

判定模型（确定性，便于验收复算）：
  每根水柱有固定距离 distance，喷头喷水强度 spray∈[0,1] 会把球向外推。
  所需抛球力度 required = distance + spray * SPRAY_RESISTANCE，截断到 1。
  实际力度与所需力度之差在 HIT_TOLERANCE 内即落篮，否则记一次漏玩。
水柱被裁判停用后喷头关闭，下一球还会因停水残波必定落空。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from .camera import CameraSealed, SealedCamera
from .popup import PopupQueue
from .trail import TrailBoard

HIT_TOLERANCE = 0.12
SPRAY_RESISTANCE = 0.25


class Color(str, Enum):
    RED = "红"
    YELLOW = "黄"
    BLUE = "蓝"

    @classmethod
    def values(cls) -> List["Color"]:
        return list(cls)


class GameState(str, Enum):
    RUNNING = "进行中"
    SEALED = "已封存"


class ScoringMode(str, Enum):
    STREAK = "按连中次数兑换"
    COLOR_SET = "按集齐的颜色兑换"


class RuleError(RuntimeError):
    """违反挑战规则的操作。"""


class NoChanceLeft(RuleError):
    """本局机会已用完。"""


class ModeLocked(RuleError):
    """兑奖模式已公布，不可再改。"""


@dataclass(frozen=True)
class Ball:
    id: str
    color: Color


@dataclass
class ThrowRecord:
    seq: int
    ball_id: str
    color: Color
    player: str
    pillar: int
    power: float
    spray: float
    hit: bool
    forced_miss: bool
    stopped_pillar: bool
    basket_id: str            # 落进的篮（实物当前随篮走），未中为 ""
    basket_index_at_throw: int  # 当时该篮安装在哪根柱下
    clock: float


@dataclass
class Basket:
    """底部球篮。篮有固定身份，调换篮子时球和篮一起移动。"""

    index: int
    balls: List[Ball] = field(default_factory=list)
    opened: bool = False

    def contents(self) -> List[Color]:
        return [b.color for b in self.balls]


class Pillar:
    def __init__(self, index: int, distance: float, spray: float = 0.3) -> None:
        self.index = index
        self.distance = distance
        self.spray = spray
        self.stopped = False
        self.next_ball_misses = False

    @property
    def water_on(self) -> bool:
        return not self.stopped

    def required_power(self) -> float:
        if self.stopped:
            return self.distance
        return min(1.0, self.distance + self.spray * SPRAY_RESISTANCE)

    def set_spray(self, value: float) -> None:
        if self.stopped:
            raise RuleError(f"{self.index + 1}号柱已停水，喷头不可再调")
        self.spray = min(1.0, max(0.0, float(value)))


@dataclass
class RoundConfig:
    players: Tuple[str, ...]
    total_chances: int = 10


class Game:
    def __init__(
        self,
        players: Tuple[str, ...] = ("小甲", "小乙"),
        total_chances: int = 10,
        clock: Optional[Callable[[], float]] = None,
        camera: Optional[SealedCamera] = None,
    ) -> None:
        if not players:
            raise RuleError("至少要有一名选手")
        self.config = RoundConfig(players=tuple(players), total_chances=total_chances)
        # 远、中、近三根柱，初始喷头各不同，便于现场调节演示。
        self.pillars: List[Pillar] = [
            Pillar(0, 0.55, 0.4),
            Pillar(1, 0.35, 0.3),
            Pillar(2, 0.20, 0.2),
        ]
        self.baskets: List[Basket] = [Basket(i) for i in range(3)]
        self.popups = PopupQueue()
        self.trail = TrailBoard(clock=clock or self._default_clock)
        self.camera = camera or SealedCamera()
        self.records: List[ThrowRecord] = []
        self.used_chances = 0
        self.state = GameState.RUNNING
        self.scoring_mode: Optional[ScoringMode] = None
        self._turns = itertools.cycle(self.config.players)
        self.current_player = next(self._turns)
        self._ball_seq = 0
        self._tick = 0.0
        self._streak: Dict[str, int] = {p: 0 for p in self.config.players}
        self._color_sets: Dict[str, int] = {p: 0 for p in self.config.players}
        self._landed_colors: Dict[str, List[Color]] = {
            p: [] for p in self.config.players
        }
        # 裁判回调由 Referee 注入，避免引擎与裁判循环依赖。
        self.award_ticket: Optional[Callable[..., Any]] = None

    # ------------------------------------------------------------------ #
    # 基本查询
    # ------------------------------------------------------------------ #
    @staticmethod
    def _default_clock() -> float:
        import time

        return time.monotonic()

    @property
    def chances_left(self) -> int:
        return self.config.total_chances - self.used_chances

    def basket_at_pillar(self, pillar: int) -> Basket:
        return self.baskets[pillar]

    def hits(self) -> List[ThrowRecord]:
        return [r for r in self.records if r.hit]

    def misses(self) -> List[ThrowRecord]:
        return [r for r in self.records if not r.hit]

    # ------------------------------------------------------------------ #
    # 喷头 / 模式
    # ------------------------------------------------------------------ #
    def set_spray(self, pillar: int, value: float) -> None:
        self._require_running()
        self.pillars[self._pillar_index(pillar)].set_spray(value)

    def announce_mode(self, mode: ScoringMode) -> None:
        """开赛后才公布本轮按连中还是按集色兑票，且只能公布一次。"""
        self._require_running()
        if self.scoring_mode is not None:
            raise ModeLocked("兑奖模式已经公布过")
        self.scoring_mode = mode
        self.popups.push(f"裁判公布：本轮{mode.value}", "mode")
        self._evaluate_all()

    # ------------------------------------------------------------------ #
    # 投球
    # ------------------------------------------------------------------ #
    def throw(
        self,
        pillar: int,
        power: float,
        color: Optional[Color] = None,
        player: Optional[str] = None,
    ) -> ThrowRecord:
        self._require_running()
        idx = self._pillar_index(pillar)
        power = min(1.0, max(0.0, float(power)))
        if player is None:
            player = self.current_player
        elif player not in self.config.players:
            raise RuleError(f"未知选手：{player}")
        if self.used_chances >= self.config.total_chances:
            raise NoChanceLeft("本局机会已用完")
        if color is None:
            color = Color.values()[self._ball_seq % len(Color)]
        self._ball_seq += 1
        ball = Ball(id=f"球{self._ball_seq:03d}", color=color)
        p = self.pillars[idx]

        # 擦过水幕才留亮痕；停水柱没有水幕。
        if p.water_on:
            mark = self.trail.mark(ball.id, color, idx, origin="throw")
            if mark is not None and self.trail.overlaps:
                latest = self.trail.overlaps[-1]
                if latest[2] == idx and latest[3] == color:
                    self.popups.push(
                        f"{color.value}色亮痕在{idx + 1}号水幕叠在一起",
                        "trail",
                    )

        forced = p.next_ball_misses
        if forced:
            p.next_ball_misses = False
        hit = (not forced) and abs(power - p.required_power()) <= HIT_TOLERANCE

        basket = self.baskets[idx]
        basket_id = f"篮{basket.index + 1}"
        record = ThrowRecord(
            seq=len(self.records),
            ball_id=ball.id,
            color=color,
            player=player,
            pillar=idx,
            power=power,
            spray=p.spray,
            hit=hit,
            forced_miss=forced,
            stopped_pillar=p.stopped,
            basket_id=(basket_id if hit else ""),
            basket_index_at_throw=(idx if hit else -1),
            clock=self._tick,
        )
        self._tick += 1
        self.used_chances += 1

        if hit:
            basket.balls.append(ball)
            self._streak[player] += 1
            self._landed_colors[player].append(color)
            if len(set(self._landed_colors[player])) == len(Color):
                self._color_sets[player] += 1
            self.popups.push(
                f"{player} 命中{idx + 1}号柱 {color.value}球 +1分 "
                f"（连中{self._streak[player]}次）",
                "score",
            )
        else:
            self._streak[player] = 0
            why = "停水残波" if forced else "力度不合"
            self.popups.push(f"{player} 投{idx + 1}号柱落空（{why}）", "miss")

        self.records.append(record)
        try:
            self.camera.record(
                {
                    "seq": record.seq,
                    "ball_id": record.ball_id,
                    "color": record.color.value,
                    "player": record.player,
                    "pillar": record.pillar,
                    "hit": record.hit,
                    "forced_miss": record.forced_miss,
                    "basket_id": record.basket_id,
                    "basket_index_at_throw": record.basket_index_at_throw,
                }
            )
        except CameraSealed:
            raise RuleError("相机已封存，不能再投球")

        if self.scoring_mode is not None:
            self._evaluate(player)

        self.current_player = next(self._turns)
        return record

    # ------------------------------------------------------------------ #
    # 水幕造像：拖球到邻柱（纯视觉）
    # ------------------------------------------------------------------ #
    def drag_image_to_neighbor(self, from_pillar: int, color: Color) -> TrailBoard:
        self._require_running()
        src = self._pillar_index(from_pillar)
        neighbors = [n for n in (src - 1, src + 1) if 0 <= n < len(self.pillars)]
        if not neighbors:
            raise RuleError("该柱没有邻柱")
        dst = neighbors[0]
        if not self.pillars[dst].water_on:
            raise RuleError(f"{dst + 1}号柱已停水，水幕上造不出影像")
        self._ball_seq += 1
        ghost_id = f"影{self._ball_seq:03d}"
        self.trail.mark(ghost_id, color, dst, origin="drag")
        self.popups.push(
            f"拖一颗{color.value}球到邻柱{dst + 1}号水幕，造出相似亮痕（无落篮）",
            "trail",
        )
        return self.trail

    # ------------------------------------------------------------------ #
    # 球篮清点与调换
    # ------------------------------------------------------------------ #
    def open_basket(self, pillar: int) -> List[Color]:
        idx = self._pillar_index(pillar)
        basket = self.baskets[idx]
        basket.opened = True
        self.popups.push(
            f"打开{idx + 1}号柱下{basket.index + 1}号篮清点，"
            f"实物{len(basket.balls)}颗：{[c.value for c in basket.contents()]}",
            "basket",
        )
        return basket.contents()

    def close_basket(self, pillar: int) -> None:
        self.baskets[self._pillar_index(pillar)].opened = False

    def swap_baskets(self, pillar_a: int, pillar_b: int) -> None:
        """调换一对篮子：篮内实物随篮移动，相机旧记录的篮身份保持不变。"""
        self._require_running()
        a, b = self._pillar_index(pillar_a), self._pillar_index(pillar_b)
        if a == b:
            raise RuleError("必须选择两个不同的篮")
        self.baskets[a], self.baskets[b] = self.baskets[b], self.baskets[a]
        for basket in self.baskets:
            basket.opened = False
        self.popups.push(f"调换{a + 1}号柱与{b + 1}号柱下的篮子（实物随篮走）", "swap")

    # ------------------------------------------------------------------ #
    # 兑奖
    # ------------------------------------------------------------------ #
    def _evaluate_all(self) -> None:
        if self.scoring_mode is None or self.award_ticket is None:
            return
        if self.scoring_mode is ScoringMode.STREAK:
            for player in self.config.players:
                # 以当前连中数补发里程碑（每 3 连中一张）。
                for k in range(1, self._streak[player] // 3 + 1):
                    self._safe_award(
                        player,
                        ScoringMode.STREAK,
                        {"streak": k * 3},
                        f"{player} 连中{k * 3}次兑换奖票",
                    )
        else:
            for player in self.config.players:
                for n in range(1, self._color_sets[player] + 1):
                    self._safe_award(
                        player,
                        ScoringMode.COLOR_SET,
                        {"set": n},
                        f"{player} 集齐第{n}套三色兑换奖票",
                    )

    def _evaluate(self, player: str) -> None:
        if self.award_ticket is None:
            return
        if self.scoring_mode is ScoringMode.STREAK and self._streak[player] > 0:
            if self._streak[player] % 3 == 0:
                self._safe_award(
                    player,
                    ScoringMode.STREAK,
                    {"streak": self._streak[player]},
                    f"{player} {self._streak[player]}连中兑换奖票",
                )
        elif self.scoring_mode is ScoringMode.COLOR_SET:
            landed = self._landed_colors[player]
            if landed and len(set(landed)) == len(Color):
                n = self._color_sets[player]
                ball_ids = self._ball_ids_for_set(player, n)
                self._safe_award(
                    player,
                    ScoringMode.COLOR_SET,
                    {"set": n, "ball_ids": ball_ids},
                    f"{player} 集齐第{n}套三色兑换奖票",
                )

    def _ball_ids_for_set(self, player: str, nth: int) -> List[str]:
        seen: Dict[Color, str] = {}
        completed = 0
        for rec in self.records:
            if not rec.hit or rec.player != player:
                continue
            if rec.color not in seen:
                seen[rec.color] = rec.ball_id
            if len(seen) == len(Color):
                completed += 1
                if completed == nth:
                    return list(seen.values())
                seen = {}
        return list(seen.values())

    def _safe_award(
        self, player: str, mode: ScoringMode, reason: Dict[str, Any], text: str
    ) -> None:
        assert self.award_ticket is not None

        def freeze(value: Any) -> Any:
            if isinstance(value, list):
                return tuple(freeze(v) for v in value)
            if isinstance(value, dict):
                return tuple(sorted((k, freeze(v)) for k, v in value.items()))
            return value

        key = (player, mode.value, tuple(sorted(
            (k, freeze(v)) for k, v in reason.items()
        )))
        awarded = getattr(self, "_awarded_keys", set())
        if key in awarded:
            return
        awarded.add(key)
        self._awarded_keys = awarded
        self.award_ticket(player, mode, reason, text)

    # ------------------------------------------------------------------ #
    # 封存与对账
    # ------------------------------------------------------------------ #
    def seal_camera(self) -> str:
        digest = self.camera.seal()
        self.state = GameState.SEALED
        self.popups.push("验收相机封存落篮记录", "seal")
        return digest

    def reconcile(self) -> Dict[str, Any]:
        """以篮里实物、相机落篮记录、奖票账本与漏玩机会四方对照。"""
        discrepancies: List[str] = []

        # 1) 机会账：总投 = 命中 + 漏玩。
        if len(self.records) != self.used_chances:
            discrepancies.append("投球记录数与已用机会不符")
        if len(self.hits()) + len(self.misses()) != self.used_chances:
            discrepancies.append("命中数加漏玩数不等于总投数")

        # 2) 实物账：开篮清点到的球数/颜色须与相机命中记录一致（按篮身份）。
        physical: Dict[str, List[str]] = {}
        for basket in self.baskets:
            physical[f"篮{basket.index + 1}"] = sorted(
                b.color.value for b in basket.balls
            )
        camera_view: Dict[str, List[str]] = {
            f"篮{i + 1}": [] for i in range(3)
        }
        for rec in self.hits():
            camera_view[rec.basket_id].append(rec.color.value)
        camera_view = {k: sorted(v) for k, v in camera_view.items()}
        if physical != camera_view:
            discrepancies.append(
                f"篮内实物与相机记录不符：实物{physical} / 相机{camera_view}"
            )

        # 3) 相机哈希链。
        chain_ok, broken_at = self.camera.verify()
        if not chain_ok:
            discrepancies.append(f"相机哈希链在第{broken_at}条断裂")

        # 4) 奖票账：已发票均有领取人，且证据球仍在对应篮内（按篮身份）。
        ticket_report: List[Dict[str, Any]] = []
        from .referee import Referee  # 局部导入避免循环

        if isinstance(getattr(self, "referee", None), Referee):
            for t in self.referee.tickets:
                evidence_ok = True
                for ball_id in t.evidence_ball_ids:
                    rec = next(
                        (r for r in self.records if r.ball_id == ball_id), None
                    )
                    if rec is None:
                        evidence_ok = False
                        break
                    home = next(
                        (
                            b
                            for b in self.baskets
                            if any(x.id == ball_id for x in b.balls)
                        ),
                        None,
                    )
                    if home is None or f"篮{home.index + 1}" != rec.basket_id:
                        evidence_ok = False
                ticket_report.append(
                    {
                        "seq": t.seq,
                        "owner": t.owner,
                        "reason": t.text,
                        "verified": t.verified,
                        "evidence_ok": evidence_ok,
                    }
                )
                if not t.owner:
                    discrepancies.append(f"奖票{t.seq}没有领取人")

        return {
            "total_throws": self.used_chances,
            "hits": len(self.hits()),
            "missed_chances": len(self.misses()),
            "chances_left": self.chances_left,
            "physical_baskets": physical,
            "camera_baskets": camera_view,
            "camera_chain_ok": chain_ok,
            "camera_sealed": self.camera.sealed,
            "tickets": ticket_report,
            "discrepancies": discrepancies,
        }

    # ------------------------------------------------------------------ #
    def ui_state(self) -> Dict[str, Any]:
        return {
            "state": self.state.value,
            "players": list(self.config.players),
            "current_player": self.current_player,
            "used_chances": self.used_chances,
            "total_chances": self.config.total_chances,
            "chances_left": self.chances_left,
            "scoring_mode": self.scoring_mode.value if self.scoring_mode else None,
            "pillars": [
                {
                    "index": p.index,
                    "distance": p.distance,
                    "spray": p.spray,
                    "required_power": round(p.required_power(), 3),
                    "stopped": p.stopped,
                    "next_ball_misses": p.next_ball_misses,
                    "water_on": p.water_on,
                    "basket": {
                        "basket_id": f"篮{b.index + 1}",
                        "opened": b.opened,
                        "count": len(b.balls),
                        "colors": [c.value for c in b.contents()],
                    },
                }
                for p, b in zip(self.pillars, self.baskets)
            ],
            "records": [
                {
                    "seq": r.seq,
                    "ball_id": r.ball_id,
                    "color": r.color.value,
                    "player": r.player,
                    "pillar": r.pillar,
                    "power": r.power,
                    "hit": r.hit,
                    "forced_miss": r.forced_miss,
                    "basket_id": r.basket_id,
                    "basket_index_at_throw": r.basket_index_at_throw,
                }
                for r in self.records
            ],
            "trail_overlaps": [
                {
                    "ball_a": a,
                    "ball_b": b,
                    "pillar": pillar,
                    "color": color.value,
                }
                for a, b, pillar, color in self.trail.overlaps
            ],
            "active_trails": [
                {
                    "ball_id": m.ball_id,
                    "color": m.color.value,
                    "pillar": m.pillar,
                    "origin": m.origin,
                }
                for m in self.trail.active()
            ],
        }

    # ------------------------------------------------------------------ #
    def _require_running(self) -> None:
        if self.state is GameState.SEALED:
            raise RuleError("相机已封存，本局结束")

    @staticmethod
    def _pillar_index(pillar: int) -> int:
        idx = int(pillar)
        if not 0 <= idx < 3:
            raise RuleError("水柱编号必须是 0、1、2")
        return idx
