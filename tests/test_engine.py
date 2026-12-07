import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fountain.camera import CameraSealed, SealedCamera
from fountain.engine import (
    Color,
    Game,
    ModeLocked,
    NoChanceLeft,
    RuleError,
    ScoringMode,
)
from fountain.referee import Referee
from fountain.trail import TrailBoard


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class SprayAndPowerTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(players=("小甲",), total_chances=6)

    def test_spray_changes_required_power(self):
        p = self.game.pillars[1]
        before = p.required_power()
        self.game.set_spray(1, 1.0)
        self.assertGreater(self.game.pillars[1].required_power(), before)
        self.game.set_spray(1, 0.0)
        self.assertAlmostEqual(self.game.pillars[1].required_power(), p.distance)

    def test_hit_and_miss_consume_chance(self):
        p = self.game.pillars[2]
        rec = self.game.throw(2, p.required_power(), Color.RED, "小甲")
        self.assertTrue(rec.hit)
        rec2 = self.game.throw(2, 0.0, Color.BLUE, "小甲")
        self.assertFalse(rec2.hit)
        self.assertEqual(self.game.used_chances, 2)
        self.assertEqual(len(self.game.misses()), 1)

    def test_chances_exhausted(self):
        g = Game(players=("小甲",), total_chances=1)
        g.throw(2, g.pillars[2].required_power(), Color.RED, "小甲")
        with self.assertRaises(NoChanceLeft):
            g.throw(2, 0.5, Color.RED, "小甲")


class StopTokenTests(unittest.TestCase):
    def test_stop_opens_basket_and_forces_next_miss(self):
        g = Game(players=("小甲",), total_chances=5)
        ref = Referee(g)
        p = g.pillars[0]
        g.throw(0, p.required_power(), Color.RED, "小甲")
        result = ref.stop_pillar(0)
        self.assertEqual(result["stopped_pillar"], 0)
        self.assertTrue(g.baskets[0].opened)
        self.assertFalse(ref.stop_token_available)
        # 同样的力度，停水后下一球必失。
        rec = g.throw(0, g.pillars[0].required_power(), Color.RED, "小甲")
        self.assertTrue(rec.forced_miss)
        self.assertFalse(rec.hit)
        with self.assertRaises(RuleError):
            ref.stop_pillar(1)

    def test_stopped_pillar_spray_locked(self):
        g = Game(players=("小甲",), total_chances=3)
        Referee(g)
        g.referee.stop_pillar(1)
        with self.assertRaises(RuleError):
            g.set_spray(1, 0.9)


class TicketAndModeTests(unittest.TestCase):
    def test_mode_announced_late_backfills_streak_tickets(self):
        g = Game(players=("小甲",), total_chances=8)
        ref = Referee(g)
        p0 = g.pillars[0].required_power()
        for _ in range(3):
            g.throw(0, p0, Color.RED, "小甲")
        self.assertEqual(ref.tickets, [])  # 模式未公布，不发票
        g.announce_mode(ScoringMode.STREAK)
        self.assertEqual(len(ref.tickets), 1)
        self.assertEqual(ref.tickets[0].owner, "小甲")
        with self.assertRaises(ModeLocked):
            g.announce_mode(ScoringMode.COLOR_SET)
        # 已发票的领取人不可改派。
        with self.assertRaises(RuleError):
            ref.reassign(0, "小乙")

    def test_streak_six_issues_two_distinct_tickets(self):
        g = Game(players=("小甲",), total_chances=8)
        ref = Referee(g)
        p0 = g.pillars[0].required_power()
        g.announce_mode(ScoringMode.STREAK)
        for _ in range(6):
            g.throw(0, p0, Color.RED, "小甲")
        self.assertEqual(len(ref.tickets), 2)

    def test_color_set_ticket_carries_evidence_balls(self):
        g = Game(players=("小甲",), total_chances=6)
        ref = Referee(g)
        g.announce_mode(ScoringMode.COLOR_SET)
        # 三色分别落进三只不同的篮，证据因此分散。
        g.throw(0, g.pillars[0].required_power(), Color.RED, "小甲")
        g.throw(1, g.pillars[1].required_power(), Color.YELLOW, "小甲")
        g.throw(2, g.pillars[2].required_power(), Color.BLUE, "小甲")
        self.assertEqual(len(ref.tickets), 1)
        self.assertEqual(len(ref.tickets[0].evidence_ball_ids), 3)
        # 一枚筹码停一根柱：证据分散三只篮，验不全但保留领取人。
        result = ref.stop_pillar(2)
        self.assertIn(ref.tickets[0].seq, result["partial_tickets"])
        self.assertFalse(ref.tickets[0].verified)
        self.assertEqual(ref.tickets[0].owner, "小甲")

    def test_color_set_ticket_single_basket_verifies(self):
        g = Game(players=("小甲",), total_chances=6)
        ref = Referee(g)
        g.announce_mode(ScoringMode.COLOR_SET)
        for c in (Color.RED, Color.YELLOW, Color.BLUE):
            g.throw(2, g.pillars[2].required_power(), c, "小甲")
        result = ref.stop_pillar(2)
        self.assertIn(ref.tickets[0].seq, result["verified_tickets"])
        self.assertTrue(ref.tickets[0].verified)

    def test_suggest_stop_picks_verifiable_pillar(self):
        g = Game(players=("小甲",), total_chances=6)
        ref = Referee(g)
        p0 = g.pillars[0].required_power()
        for _ in range(3):
            g.throw(0, p0, Color.RED, "小甲")
        g.announce_mode(ScoringMode.STREAK)
        self.assertEqual(ref.suggest_stop(), 0)
        ref.stop_pillar(0)
        self.assertTrue(ref.tickets[0].verified)
        self.assertIsNone(ref.suggest_stop())


class TrailTests(unittest.TestCase):
    def test_same_color_overlap_then_expire(self):
        clock = FakeClock()
        board = TrailBoard(clock=clock)
        board.mark("球1", Color.RED, 0)
        board.mark("球2", Color.RED, 0)
        self.assertEqual(board.overlap_count(), 1)
        clock.advance(board.ttl + 1)
        self.assertEqual(board.active(), [])
        # 亮痕过期后再来同色球，不叠痕。
        board.mark("球3", Color.RED, 0)
        self.assertEqual(board.overlap_count(), 1)

    def test_drag_makes_image_but_no_ball_moves(self):
        g = Game(players=("小甲",), total_chances=4)
        before = g.used_chances
        g.drag_image_to_neighbor(0, Color.RED)
        self.assertEqual(g.used_chances, before)
        self.assertEqual(g.records, [])
        self.assertEqual(len(g.camera.entries), 0)
        self.assertEqual(g.trail.overlaps, [])  # 邻柱原本无亮痕
        marks = g.trail.active()
        self.assertEqual(marks[0].origin, "drag")


class BasketSwapTests(unittest.TestCase):
    def test_swap_moves_physical_balls_camera_keeps_basket_identity(self):
        g = Game(players=("小甲",), total_chances=6)
        Referee(g)
        g.throw(0, g.pillars[0].required_power(), Color.RED, "小甲")
        g.throw(1, g.pillars[1].required_power(), Color.BLUE, "小甲")
        red_basket = g.baskets[0].index
        self.swap = g.swap_baskets(0, 1)
        # 装红球的篮（篮1）现在挂在 1 号柱下。
        self.assertEqual(g.baskets[1].index, red_basket)
        self.assertEqual(g.baskets[1].contents(), [Color.RED])
        # 相机旧记录仍写篮1，对账按篮身份仍然吻合。
        report = g.reconcile()
        self.assertEqual(report["discrepancies"], [])

    def test_swap_requires_distinct_baskets(self):
        g = Game(players=("小甲",), total_chances=3)
        with self.assertRaises(RuleError):
            g.swap_baskets(1, 1)


class CameraTests(unittest.TestCase):
    def test_hash_chain_detects_tampering(self):
        cam = SealedCamera()
        cam.record({"a": 1})
        cam.record({"a": 2})
        ok, _ = cam.verify()
        self.assertTrue(ok)
        cam._chain[0]["payload"]["a"] = 99
        ok, at = cam.verify()
        self.assertFalse(ok)
        self.assertEqual(at, 0)

    def test_sealed_camera_rejects_new_record(self):
        cam = SealedCamera()
        cam.record({"a": 1})
        cam.seal()
        with self.assertRaises(CameraSealed):
            cam.record({"a": 2})

    def test_game_seal_blocks_further_throws(self):
        g = Game(players=("小甲",), total_chances=4)
        g.throw(2, g.pillars[2].required_power(), Color.RED, "小甲")
        g.seal_camera()
        with self.assertRaises(RuleError):
            g.throw(2, 0.5, Color.RED, "小甲")


if __name__ == "__main__":
    unittest.main()
