"""裁判程序：一枚停水筹码、报分时机与只追加的奖票账本。

约束：
- 整场只有一枚停水筹码，用掉即无；停用某柱立刻开篮验票，但该柱下一球必失。
- 直播屏已发的票保留原领取者：账本只追加，改领人直接拒绝。
- 模式未公布时不结算奖票；公布后回溯已发生的落篮。
- 一枚筹码只能验证一只篮，证据分散在多只篮的集色票无法验全，
  保留领取人并标注“未验全”，不得重发或改发。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .engine import Color, Game, RuleError, ScoringMode


@dataclass
class Ticket:
    seq: int
    owner: str
    mode: ScoringMode
    reason: Dict[str, Any]
    text: str
    evidence_ball_ids: List[str] = field(default_factory=list)
    verified: bool = False


class Referee:
    def __init__(self, game: Game) -> None:
        self.game = game
        game.referee = self  # type: ignore[attr-defined]
        game.award_ticket = self.award
        self.tickets: List[Ticket] = []
        self.stop_token_available = True
        self.stopped_pillar: Optional[int] = None

    # ------------------------------------------------------------------ #
    # 奖票：只追加，领取人不可更改
    # ------------------------------------------------------------------ #
    def award(
        self, player: str, mode: ScoringMode, reason: Dict[str, Any], text: str
    ) -> Ticket:
        evidence = list(reason.get("ball_ids", []))
        ticket = Ticket(
            seq=len(self.tickets),
            owner=player,
            mode=mode,
            reason=dict(reason),
            text=text,
            evidence_ball_ids=evidence,
        )
        self.tickets.append(ticket)
        self.game.popups.push(f"直播屏发票：{text} → 领取人 {player}", "ticket")
        return ticket

    def reassign(self, ticket_seq: int, new_owner: str) -> None:
        """直播屏已发的票须保留原领取者：任何改派都拒绝。"""
        raise RuleError(
            f"奖票{ticket_seq}已在直播屏发给{self.tickets[ticket_seq].owner}，"
            "领取人不可更改"
        )

    # ------------------------------------------------------------------ #
    # 报分时机：建议何时打出唯一的停水筹码
    # ------------------------------------------------------------------ #
    def suggest_stop(self) -> Optional[int]:
        """返回裁判当前最值得停用的柱，没有可验的票则继续等待。

        策略：选“可当场验全的未验票”最多的柱；集色票证据跨篮时不建议
        （一枚筹码验不全，贸然停用只会白丢下一球）。
        """
        if not self.stop_token_available:
            return None
        pillar_score: Dict[int, int] = {i: 0 for i in range(3)}
        for ticket in self.tickets:
            if ticket.verified:
                continue
            if not ticket.evidence_ball_ids:
                # 连中票按选手命中分布：只在单一柱上凑够里程碑才当场可验。
                needed = min(int(ticket.reason.get("streak", 3)), 3)
                for i in range(3):
                    hits_here = sum(
                        1
                        for r in self.game.records
                        if r.hit
                        and r.player == ticket.owner
                        and r.pillar == i
                    )
                    if hits_here >= needed:
                        pillar_score[i] += 1
                continue
            baskets = self._evidence_baskets(ticket)
            if len(baskets) == 1:
                pillar_score[baskets[0]] += 1
        best = max(pillar_score, key=lambda i: pillar_score[i])
        return best if pillar_score[best] > 0 else None

    def _evidence_baskets(self, ticket: Ticket) -> List[int]:
        if not ticket.evidence_ball_ids:
            return []
        baskets: List[int] = []
        for ball_id in ticket.evidence_ball_ids:
            rec = next((r for r in self.game.records if r.ball_id == ball_id), None)
            if rec is not None and rec.hit:
                home = next(
                    (
                        b.index
                        for b in self.game.baskets
                        if any(x.id == ball_id for x in b.balls)
                    ),
                    None,
                )
                if home is not None and home not in baskets:
                    baskets.append(home)
        return baskets

    # ------------------------------------------------------------------ #
    # 打出停水筹码：停柱、开篮、验票
    # ------------------------------------------------------------------ #
    def stop_pillar(self, pillar: int) -> Dict[str, Any]:
        if not self.stop_token_available:
            raise RuleError("停水筹码已用过，裁判手里没有筹码了")
        idx = Game._pillar_index(pillar)
        self.stop_token_available = False
        self.stopped_pillar = idx

        p = self.game.pillars[idx]
        p.stopped = True
        p.next_ball_misses = True  # 下一球再也打不到该柱

        basket = self.game.baskets[idx]
        basket.opened = True
        contents = [c.value for c in basket.contents()]
        self.game.popups.push(
            f"裁判打出停水筹码：{idx + 1}号柱停水，开篮验球，实物 {contents}；"
            f"该柱下一球必定落空",
            "stop",
        )

        verified_tickets: List[int] = []
        partial_tickets: List[int] = []
        for ticket in self.tickets:
            if ticket.verified:
                continue
            baskets = self._evidence_baskets(ticket)
            if not ticket.evidence_ball_ids:
                # 连中票没有逐球证据，以当前篮内实物与命中记录对照验票。
                if self._verify_streak_ticket(ticket, idx):
                    ticket.verified = True
                    verified_tickets.append(ticket.seq)
                continue
            if baskets == [idx]:
                ticket.verified = True
                verified_tickets.append(ticket.seq)
            elif idx in baskets:
                partial_tickets.append(ticket.seq)

        for seq in verified_tickets:
            self.game.popups.push(f"奖票{seq}经{idx + 1}号篮实物核验通过", "verify")
        for seq in partial_tickets:
            self.game.popups.push(
                f"奖票{seq}证据分散在多只篮，一枚筹码验不全，"
                "保留原领取人待期末对账",
                "verify",
            )
        return {
            "stopped_pillar": idx,
            "basket_contents": contents,
            "verified_tickets": verified_tickets,
            "partial_tickets": partial_tickets,
        }

    def _verify_streak_ticket(self, ticket: Ticket, pillar: int) -> bool:
        """连中票：该选手在停水柱上的实物命中数足以支撑票面上的连中里程碑。"""
        streak_needed = int(ticket.reason.get("streak", 3))
        hits_here = sum(
            1
            for r in self.game.records
            if r.hit and r.player == ticket.owner and r.pillar == pillar
        )
        return hits_here >= min(streak_needed, 3)
