"""验收剧本：另一台相机封存落篮记录，孩子从窗口玩完一局再领票。

全程只走浏览器窗口同款 HTTP 接口；期末以篮里实物颜色、漏玩机会和
各人真正拿走的奖票对照。最后调换一对篮子，把同样两颗球再投一次。
"""

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fountain.app import GameStore, build_server


def request(url, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read().decode("utf-8"))


class AcceptanceThroughWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = GameStore(players=("小甲", "小乙"), total_chances=12)
        cls.server = build_server(cls.store, host="127.0.0.1", port=8137)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:8137"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def act(self, action, payload=None):
        return request(f"{self.base}/api/action/{action}", payload or {})

    def state(self):
        return request(f"{self.base}/api/state")

    def test_full_round_from_window(self):
        s = self.state()
        self.assertEqual(s["chances_left"], 12)
        p0, p1, p2 = (s["pillars"][i]["required_power"] for i in range(3))

        # T1/T2：两颗同色红球擦过同一道水幕，亮痕短暂叠在一起。
        r1 = self.act("throw", {"pillar": 0, "power": p0, "color": "红"})
        self.assertTrue(r1["result"]["thrown"]["hit"])
        r2 = self.act("throw", {"pillar": 0, "power": p0, "color": "红"})
        self.assertTrue(r2["result"]["thrown"]["hit"])
        self.assertEqual(len(r2["state"]["trail_overlaps"]), 1)
        self.assertEqual(r2["state"]["trail_overlaps"][0]["color"], "红")

        # 把一颗红球拖到邻柱，制造相似影像：不占机会、不落篮。
        chances_before = r2["state"]["used_chances"]
        rd = self.act("drag", {"pillar": 0, "color": "红"})
        self.assertTrue(rd["ok"])
        self.assertEqual(rd["state"]["used_chances"], chances_before)
        self.assertEqual(len(rd["state"]["records"]), chances_before)
        self.assertTrue(any(t["origin"] == "drag" for t in rd["state"]["active_trails"]))

        # T3-T6 凑出两人各自的三连中（都打 1 号柱），此时模式尚未公布，无票。
        for color in ("红", "黄", "蓝", "红"):
            r = self.act("throw", {"pillar": 0, "power": p0, "color": color})
            self.assertTrue(r["result"]["thrown"]["hit"])
        self.assertEqual(self.state()["tickets"], [])

        # 开赛后才公布：本轮按连中次数兑换；公布前的落篮回溯补发。
        r = self.act("mode", {"mode": "按连中次数兑换"})
        self.assertTrue(r["ok"])
        owners = sorted(t["owner"] for t in r["state"]["tickets"])
        self.assertEqual(owners, ["小乙", "小甲"])
        for t in r["state"]["tickets"]:
            self.assertFalse(t["verified"])

        # T7 小甲再中（4 连中，不发新票），T8 小乙打 3 号柱落空（断连中，漏玩）。
        r = self.act("throw", {"pillar": 0, "power": p0, "color": "黄"})
        self.assertTrue(r["result"]["thrown"]["hit"])
        r = self.act("throw", {"pillar": 2, "power": 0.0, "color": "蓝"})
        self.assertFalse(r["result"]["thrown"]["hit"])
        self.assertEqual(len(self.state()["tickets"]), 2)

        # 裁判在约束下选择报分时机：程序建议停用 1 号柱（两票都能当场验）。
        self.assertEqual(self.state()["referee"]["suggested_stop"], 0)
        stop = self.act("stop", {"pillar": 0})
        self.assertTrue(stop["ok"])
        self.assertEqual(sorted(stop["result"]["verified_tickets"]), [0, 1])
        for t in stop["state"]["tickets"]:
            self.assertTrue(t["verified"])
            self.assertIn(t["owner"], ("小甲", "小乙"))
        # 筹码已耗尽。
        self.assertFalse(stop["state"]["referee"]["stop_token_available"])
        again = self.act("stop", {"pillar": 1})
        self.assertFalse(again["ok"])

        # T9：同样力度再打 1 号柱，停水残波令下一球必失（漏玩机会 +1）。
        forced = self.act("throw", {"pillar": 0, "power": p0, "color": "红"})
        self.assertTrue(forced["result"]["thrown"]["forced_miss"])
        self.assertFalse(forced["result"]["thrown"]["hit"])

        # 三只球篮都能打开清点。
        for i in range(3):
            op = self.act("open_basket", {"pillar": i})
            self.assertTrue(op["ok"])
        s = self.state()
        physical = {p["basket"]["basket_id"]: p["basket"]["colors"]
                    for p in s["pillars"]}
        self.assertEqual(
            {c: physical["篮1"].count(c) for c in ("红", "黄", "蓝")},
            {"红": 4, "黄": 2, "蓝": 1},
        )

        # 中途对账（相机尚未封存）：实物、记录、奖票、机会四方一致。
        mid = self.act("reconcile")
        self.assertEqual(mid["result"]["discrepancies"], [])
        self.assertEqual(mid["result"]["hits"], 7)
        self.assertEqual(mid["result"]["missed_chances"], 2)

        # 直播屏发票的领取人不可改派（HTTP 层不开放改派，引擎层直接拒绝）。
        with self.assertRaises(RuntimeError):
            self.store.referee.reassign(0, "外人")
        self.assertEqual(
            [t["owner"] for t in self.state()["tickets"]],
            [t.owner for t in self.store.referee.tickets],
        )

        # 调换一对篮子（1号柱与2号柱下的篮），实物随篮移动。
        swap = self.act("swap", {"pillar_a": 0, "pillar_b": 1})
        self.assertTrue(swap["ok"])
        s = self.state()
        # 原篮1（7颗）现挂在 2 号柱位，原篮2（空）挂到 1 号柱位。
        self.assertEqual(s["pillars"][1]["basket"]["basket_id"], "篮1")
        self.assertEqual(s["pillars"][1]["basket"]["count"], 7)
        self.assertEqual(s["pillars"][0]["basket"]["basket_id"], "篮2")

        # 把同样的两颗红球再投一次：T10 命中 2 号柱位，球随实物规则落进
        # 此刻挂在该位的篮1（7 颗那只）；T11 用打不到的力度再投，记一次漏玩。
        same1 = self.act("throw", {"pillar": 1, "power": p1, "color": "红"})
        self.assertTrue(same1["result"]["thrown"]["hit"])
        self.assertEqual(same1["result"]["thrown"]["basket_id"], "篮1")
        same2 = self.act("throw", {"pillar": 2, "power": 1.0, "color": "红"})
        self.assertFalse(same2["result"]["thrown"]["hit"])
        self.assertFalse(same2["result"]["thrown"]["forced_miss"])

        # 验收人封存另一台相机，之后拒绝再投。
        seal = self.act("seal", {})
        self.assertTrue(seal["ok"])
        self.assertTrue(seal["state"]["camera"]["sealed"])
        blocked = self.act("throw", {"pillar": 2, "power": p2, "color": "红"})
        self.assertFalse(blocked["ok"])

        # 相机哈希链可独立验证。
        chain = self.act("camera_verify", {})
        self.assertTrue(chain["result"]["chain_ok"])

        # 期末四方对账：篮里实物颜色、漏玩机会、各人真正拿走的奖票。
        final = self.act("reconcile")
        r = final["result"]
        self.assertEqual(r["discrepancies"], [])
        self.assertEqual(r["total_throws"], 11)
        self.assertEqual(r["hits"], 8)
        self.assertEqual(r["missed_chances"], 3)
        self.assertEqual(r["chances_left"], 1)
        self.assertTrue(r["camera_sealed"])
        # 相机按篮身份记账：调换后新落球仍归入篮1，篮2/篮3 保持空篮。
        self.assertEqual(r["camera_baskets"], r["physical_baskets"])
        self.assertEqual(r["physical_baskets"]["篮1"].count("红"), 5)
        self.assertEqual(r["physical_baskets"]["篮2"], [])
        self.assertEqual(r["physical_baskets"]["篮3"], [])
        # 两张奖票各有原领取人，且都已验。
        self.assertEqual(len(r["tickets"]), 2)
        self.assertTrue(all(t["evidence_ok"] for t in r["tickets"]))
        owners_final = sorted(t["owner"] for t in r["tickets"])
        self.assertEqual(owners_final, ["小乙", "小甲"])


if __name__ == "__main__":
    unittest.main()
