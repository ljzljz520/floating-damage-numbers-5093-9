"""浏览器窗口与验收测试共用的应用层：JSON API + 静态页面。

孩子从窗口玩的每一步都走这里的动作接口，验收脚本也打同一套接口，
保证“窗口玩到的”和“程序验到的”是同一个游戏对象。
"""

from __future__ import annotations

import json
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from .camera import CameraSealed
from .engine import Color, Game, RuleError, ScoringMode
from .referee import Referee

STATIC_DIR = Path(__file__).parent / "static"


class GameStore:
    def __init__(
        self,
        players: Tuple[str, ...] = ("小甲", "小乙"),
        total_chances: int = 10,
    ) -> None:
        self.game = Game(players=players, total_chances=total_chances)
        self.referee = Referee(self.game)

    # ------------------------------------------------------------------ #
    def state(self) -> Dict[str, Any]:
        game = self.game
        popups = [asdict(p) for p in game.popups.drain()]
        data = game.ui_state()
        data["popups"] = popups
        data["referee"] = {
            "stop_token_available": self.referee.stop_token_available,
            "stopped_pillar": self.referee.stopped_pillar,
            "suggested_stop": self.referee.suggest_stop(),
        }
        data["tickets"] = [
            {
                "seq": t.seq,
                "owner": t.owner,
                "mode": t.mode.value,
                "reason": t.reason,
                "text": t.text,
                "evidence_ball_ids": t.evidence_ball_ids,
                "verified": t.verified,
            }
            for t in self.referee.tickets
        ]
        data["camera"] = {
            "entries": len(game.camera.entries),
            "sealed": game.camera.sealed,
        }
        return data

    # ------------------------------------------------------------------ #
    def act(self, action: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        handler = self._actions().get(action)
        if handler is None:
            raise RuleError(f"未知动作：{action}")
        return handler(payload)

    def _actions(self) -> Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]]:
        game, ref = self.game, self.referee

        def throw(p: Dict[str, Any]) -> Dict[str, Any]:
            color = Color(p["color"]) if p.get("color") else None
            rec = game.throw(
                pillar=int(p["pillar"]),
                power=float(p["power"]),
                color=color,
                player=p.get("player"),
            )
            return {"thrown": asdict(rec) | {"color": rec.color.value}}

        def spray(p: Dict[str, Any]) -> Dict[str, Any]:
            game.set_spray(int(p["pillar"]), float(p["spray"]))
            return {"ok": True}

        def mode(p: Dict[str, Any]) -> Dict[str, Any]:
            game.announce_mode(ScoringMode(p["mode"]))
            return {"ok": True}

        def stop(p: Dict[str, Any]) -> Dict[str, Any]:
            return ref.stop_pillar(int(p["pillar"]))

        def open_basket(p: Dict[str, Any]) -> Dict[str, Any]:
            return {"colors": [c.value for c in game.open_basket(int(p["pillar"]))]}

        def close_basket(p: Dict[str, Any]) -> Dict[str, Any]:
            game.close_basket(int(p["pillar"]))
            return {"ok": True}

        def swap(p: Dict[str, Any]) -> Dict[str, Any]:
            game.swap_baskets(int(p["pillar_a"]), int(p["pillar_b"]))
            return {"ok": True}

        def drag(p: Dict[str, Any]) -> Dict[str, Any]:
            game.drag_image_to_neighbor(int(p["pillar"]), Color(p["color"]))
            return {"ok": True}

        def seal(_p: Dict[str, Any]) -> Dict[str, Any]:
            return {"seal_digest": game.seal_camera()}

        def reconcile(_p: Dict[str, Any]) -> Dict[str, Any]:
            return game.reconcile()

        def camera_verify(_p: Dict[str, Any]) -> Dict[str, Any]:
            ok, at = game.camera.verify()
            return {"chain_ok": ok, "broken_at": at}

        return {
            "throw": throw,
            "spray": spray,
            "mode": mode,
            "stop": stop,
            "open_basket": open_basket,
            "close_basket": close_basket,
            "swap": swap,
            "drag": drag,
            "seal": seal,
            "reconcile": reconcile,
            "camera_verify": camera_verify,
        }


def build_server(
    store: Optional[GameStore] = None, host: str = "127.0.0.1", port: int = 8000
) -> ThreadingHTTPServer:
    store = store or GameStore()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body = (STATIC_DIR / "index.html").read_bytes()
                self._send(200, body, "text/html; charset=utf-8")
            elif path == "/api/state":
                self._send(
                    200,
                    json.dumps(store.state(), ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
            else:
                self._send(404, b"not found", "text/plain; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/action/"):
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            action = path[len("/api/action/") :]
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                result = store.act(action, payload)
                body = json.dumps(
                    {"ok": True, "result": result, "state": store.state()},
                    ensure_ascii=False,
                ).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
            except (RuleError, CameraSealed, KeyError, ValueError) as exc:
                body = json.dumps(
                    {"ok": False, "error": str(exc)}, ensure_ascii=False
                ).encode("utf-8")
                self._send(409, body, "application/json; charset=utf-8")

    return ThreadingHTTPServer((host, port), Handler)
