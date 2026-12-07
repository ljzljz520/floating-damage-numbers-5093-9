"""验收人手里的另一台相机：独立、只追加、封存后不可再写入。

每条落篮记录按固定顺序序列化为规范 JSON，前后用 SHA-256 串成哈希链。
游戏自身的账本动不到它，期末封存并可整条验链。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


class CameraSealed(RuntimeError):
    """相机已封存，拒绝再记录。"""


GENESIS = "GENESIS"


def _canonical(payload: Dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass
class SealedCamera:
    name: str = "验收相机"
    _chain: List[Dict[str, Any]] = None  # type: ignore[assignment]
    sealed: bool = False

    def __post_init__(self) -> None:
        if self._chain is None:
            self._chain = []

    def _head(self) -> str:
        if not self._chain:
            return GENESIS
        return self._chain[-1]["hash"]

    def record(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.sealed:
            raise CameraSealed(f"{self.name}已封存，拒绝新记录")
        entry = {
            "seq": len(self._chain),
            "prev": self._head(),
            "payload": dict(payload),
        }
        entry["hash"] = hashlib.sha256(
            entry["prev"].encode("utf-8") + _canonical(entry["payload"])
        ).hexdigest()
        self._chain.append(entry)
        return entry

    def seal(self) -> str:
        self.sealed = True
        return self._head()

    @property
    def entries(self) -> List[Dict[str, Any]]:
        return list(self._chain)

    def verify(self) -> Tuple[bool, Optional[int]]:
        """从链首逐条重算哈希；返回 (是否完整, 首个断链序号)。"""
        prev = GENESIS
        for entry in self._chain:
            if entry["prev"] != prev:
                return False, entry["seq"]
            digest = hashlib.sha256(
                prev.encode("utf-8") + _canonical(entry["payload"])
            ).hexdigest()
            if digest != entry["hash"]:
                return False, entry["seq"]
            prev = entry["hash"]
        return True, None
