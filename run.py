#!/usr/bin/env python3
"""启动游园喷泉投球挑战窗口服务（仅用标准库）。

用法：python3 run.py [--port 8000] [--chances 12] [--players 小甲 小乙]
然后浏览器打开 http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fountain.app import GameStore, build_server


def main() -> None:
    parser = argparse.ArgumentParser(description="游园喷泉投球挑战")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--chances", type=int, default=12)
    parser.add_argument("--players", nargs="+", default=["小甲", "小乙"])
    args = parser.parse_args()

    store = GameStore(players=tuple(args.players), total_chances=args.chances)
    server = build_server(store, host=args.host, port=args.port)
    print(f"喷泉投球挑战已启动：http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
