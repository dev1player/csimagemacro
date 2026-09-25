from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional
import uuid


@dataclass
class MacroAction:
    type: str
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "params": self.params}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MacroAction":
        return cls(type=data.get("type", "wait"), params=dict(data.get("params", {})))


@dataclass
class MacroItem:
    name: str
    item_type: str = "image"  # image | empty
    image_path: str = ""
    enabled: bool = True
    threshold: float = 0.85
    roi: Optional[tuple[int, int, int, int]] = None  # x, y, w, h / None = full screen
    actions: list[MacroAction] = field(default_factory=list)
    after_run: str = "disable_next"  # none | disable | disable_next | next | activate_target
    target_item: str = ""
    folder: str = ""
    folder_enabled: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "item_type": self.item_type,
            "image_path": self.image_path,
            "enabled": self.enabled,
            "threshold": self.threshold,
            "roi": list(self.roi) if self.roi else None,
            "actions": [a.to_dict() for a in self.actions],
            "after_run": self.after_run,
            "target_item": self.target_item,
            "folder": self.folder,
            "folder_enabled": self.folder_enabled,
        }

    @staticmethod
    def _after_run_from_dict(data: dict[str, Any]) -> str:
        value = str(data.get("after_run", "")).strip()
        if value in {"none", "disable", "disable_next", "next", "activate_target"}:
            return value
        # v0.9.3 and earlier compatibility: once + next_item
        old_once = bool(data.get("once", False))
        old_next = str(data.get("next_item", "")).strip()
        if old_next:
            return "activate_target"
        return "disable_next" if old_once else "next"

    @staticmethod
    def _target_item_from_dict(data: dict[str, Any]) -> str:
        value = str(data.get("target_item", "")).strip()
        if value:
            return value
        return str(data.get("next_item", "")).strip()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MacroItem":
        roi = data.get("roi")
        return cls(
            id=data.get("id") or uuid.uuid4().hex,
            name=data.get("name", "새 항목"),
            item_type=data.get("item_type", "image"),
            image_path=data.get("image_path", ""),
            enabled=bool(data.get("enabled", True)),
            threshold=float(data.get("threshold", 0.85)),
            roi=tuple(map(int, roi)) if roi else None,
            actions=[MacroAction.from_dict(x) for x in data.get("actions", [])],
            after_run=cls._after_run_from_dict(data),
            target_item=cls._target_item_from_dict(data),
            folder=str(data.get("folder", "")),
            folder_enabled=bool(data.get("folder_enabled", True)),
        )


@dataclass
class MacroProject:
    name: str = "새 프로젝트"
    sequence: list[MacroItem] = field(default_factory=list)
    always: list[MacroItem] = field(default_factory=list)
    adb_endpoint: str = "127.0.0.1:5555"
    player_type: str = "auto"
    scan_delay_ms: int = 250
    sequence_layout: list[dict[str, Any]] = field(default_factory=list)
    always_layout: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "name": self.name,
            "adb_endpoint": self.adb_endpoint,
            "player_type": self.player_type,
            "scan_delay_ms": self.scan_delay_ms,
            "sequence": [x.to_dict() for x in self.sequence],
            "always": [x.to_dict() for x in self.always],
            "sequence_layout": self.sequence_layout,
            "always_layout": self.always_layout,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MacroProject":
        return cls(
            name=data.get("name", "프로젝트"),
            adb_endpoint=data.get("adb_endpoint", "127.0.0.1:5555"),
            player_type=data.get("player_type", "auto"),
            scan_delay_ms=int(data.get("scan_delay_ms", 250)),
            sequence=[MacroItem.from_dict(x) for x in data.get("sequence", [])],
            always=[MacroItem.from_dict(x) for x in data.get("always", [])],
            sequence_layout=list(data.get("sequence_layout", [])),
            always_layout=list(data.get("always_layout", [])),
        )
