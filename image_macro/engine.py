from __future__ import annotations

import os
import time
from typing import Optional

import cv2
from PySide6.QtCore import QThread, Signal

from .adb_backend import AdbBackend, AdbError
from .image_io import imread_unicode
from .models import MacroAction, MacroItem


def match_template(screen, item: MacroItem):
    if item.item_type == "empty":
        return True, 1.0, None
    if not item.image_path or not os.path.exists(item.image_path):
        return False, 0.0, None

    template = imread_unicode(item.image_path, cv2.IMREAD_COLOR)
    if template is None:
        return False, 0.0, None

    x0 = y0 = 0
    search = screen
    if item.roi:
        x, y, w, h = item.roi
        h_screen, w_screen = screen.shape[:2]
        x = max(0, min(x, w_screen - 1))
        y = max(0, min(y, h_screen - 1))
        w = max(1, min(w, w_screen - x))
        h = max(1, min(h, h_screen - y))
        search = screen[y : y + h, x : x + w]
        x0, y0 = x, y

    th, tw = template.shape[:2]
    sh, sw = search.shape[:2]
    if th > sh or tw > sw:
        return False, 0.0, None

    result = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(result)
    cx = x0 + max_loc[0] + tw // 2
    cy = y0 + max_loc[1] + th // 2
    return max_val >= item.threshold, float(max_val), (cx, cy)


class MacroEngineThread(QThread):
    log = Signal(str)
    state_changed = Signal(str)
    item_hit = Signal(str, str, float)  # list name, item id, similarity
    target_enabled_changed = Signal(str, str, str, bool)  # list_kind, target_type, target_name, enabled
    current_step_changed = Signal(str)  # 현재 실행(검사) 중인 메인 항목 id

    def __init__(
        self,
        backend: AdbBackend,
        sequence: list[MacroItem],
        always: list[MacroItem],
        scan_delay_ms: int = 250,
        parent=None,
    ):
        super().__init__(parent)
        self.backend = backend
        self.sequence = sequence
        self.always = always
        self.scan_delay_ms = max(40, int(scan_delay_ms))
        self._stop_requested = False
        self._paused = False
        self._seq_index = 0
        self._sequence_halted = False
        self._last_executed_at: dict[str, float] = {}

    def request_stop(self):
        self._stop_requested = True

    def set_paused(self, paused: bool):
        self._paused = paused
        self.state_changed.emit("paused" if paused else "running")

    def _next_enabled_sequence_index(self) -> Optional[int]:
        if not self.sequence or self._sequence_halted:
            return None
        if self._seq_index < 0 or self._seq_index >= len(self.sequence):
            return None
        # 현재 포인터부터 아래 방향으로만 검사한다. 마지막 항목 아래에는 자동 래핑하지 않는다.
        for idx in range(self._seq_index, len(self.sequence)):
            item = self.sequence[idx]
            if item.enabled and item.folder_enabled:
                return idx
        return None

    def _nearest_enabled_below(self, current_idx: int, image_only: bool = False) -> Optional[int]:
        """현재 항목 아래에서 가장 가까운 활성 단계(또는 활성 이미지)를 반환한다."""
        for idx in range(current_idx + 1, len(self.sequence)):
            item = self.sequence[idx]
            if not item.enabled or not item.folder_enabled:
                continue
            if image_only and item.item_type != "image":
                continue
            return idx
        return None

    def _resolve_sequence_target(self, target: str) -> Optional[int]:
        target = (target or "").strip().casefold()
        if not target:
            return None
        for idx, item in enumerate(self.sequence):
            if item.item_type == "image" and item.name.strip().casefold() == target:
                return idx
        return None

    def _set_sequence_item_enabled(self, item: MacroItem, enabled: bool):
        item.enabled = enabled
        self.target_enabled_changed.emit("sequence", "item", item.name, enabled)

    def _move_to_next(self, idx: int, *, image_only: bool = False):
        next_idx = self._nearest_enabled_below(idx, image_only=image_only)
        if next_idx is None:
            self._sequence_halted = True
            label = "다음 활성 이미지" if image_only else "다음 활성 단계"
            self.log.emit(f"[MAIN] {label} 없음: {self.sequence[idx].name}")
            return
        self._seq_index = next_idx
        self._sequence_halted = False
        label = "다음 이미지" if image_only else "다음 단계"
        self.log.emit(f"[MAIN] {label}로 이동: {self.sequence[next_idx].name}")

    def _move_to_target_image(self, item: MacroItem) -> bool:
        target_idx = self._resolve_sequence_target(item.target_item)
        if target_idx is None:
            self._sequence_halted = True
            self.log.emit(f"[MAIN] 대상 이미지를 찾지 못함: {item.target_item or '(미지정)'}")
            return False
        target = self.sequence[target_idx]
        if not target.enabled or not target.folder_enabled:
            self._sequence_halted = True
            self.log.emit(f"[MAIN] 대상 이미지가 비활성화 상태임: {target.name}")
            return False
        self._seq_index = target_idx
        self._sequence_halted = False
        self.log.emit(f"[MAIN] 대상 이미지로 이동: {target.name}")
        return True

    def _apply_after_run(self, idx: int, item: MacroItem):
        mode = item.after_run or "next_step"

        # 우선 감지 목록은 이 메서드를 호출하지 않지만, 이전 프로젝트의 none 값은 안전하게 유지한다.
        if mode == "none":
            self._seq_index = idx
            self._sequence_halted = False
            self.log.emit(f"[MAIN] 완료 후 처리 없음: {item.name}")
            return

        if mode in ("next_step", "next"):
            self._move_to_next(idx)
            return

        if mode in ("disable_next_step", "disable_next"):
            self._set_sequence_item_enabled(item, False)
            self._move_to_next(idx)
            return

        if mode in ("target_image", "activate_target"):
            self._move_to_target_image(item)
            return

        if mode in ("disable_target_image", "disable_next_image"):
            self._set_sequence_item_enabled(item, False)
            self._move_to_target_image(item)
            return

        # 알 수 없는 값은 새 기본값처럼 다음 단계로 진행한다.
        self._move_to_next(idx)

    def _execute_action(self, action: MacroAction, match_center: Optional[tuple[int, int]]):
        kind = action.type
        p = action.params
        if kind == "click_center":
            if match_center is None:
                self.log.emit("[ACTION] 이미지 중심 좌표가 없어 클릭을 건너뜁니다.")
                return
            self.backend.tap(*match_center)
            self.log.emit(f"[ACTION] 이미지 중심 클릭 {match_center}")
        elif kind == "click_xy":
            x, y = int(p.get("x", 0)), int(p.get("y", 0))
            self.backend.tap(x, y)
            self.log.emit(f"[ACTION] 좌표 클릭 ({x}, {y})")
        elif kind == "hold":
            x, y = int(p.get("x", 0)), int(p.get("y", 0))
            ms = int(p.get("duration_ms", 1000))
            self.backend.hold(x, y, ms)
            self.log.emit(f"[ACTION] 홀드 ({x}, {y}) / {ms}ms")
        elif kind in ("swipe", "drag"):
            x1, y1 = int(p.get("x1", 0)), int(p.get("y1", 0))
            x2, y2 = int(p.get("x2", 0)), int(p.get("y2", 0))
            ms = int(p.get("duration_ms", 300))
            self.backend.swipe(x1, y1, x2, y2, ms)
            self.log.emit(f"[ACTION] {kind} ({x1},{y1}) → ({x2},{y2}) / {ms}ms")
        elif kind == "wait":
            ms = int(p.get("duration_ms", 500))
            self.log.emit(f"[ACTION] 대기 {ms}ms")
            self.msleep(max(0, ms))
        elif kind == "keyevent":
            keycode = int(p.get("keycode", 4))
            key_name = str(p.get("key_name") or f"키 {keycode}")
            self.backend.keyevent(keycode)
            self.log.emit(f"[ACTION] 키 입력: {key_name}")
        elif kind == "text":
            value = str(p.get("text", ""))
            self.backend.text(value)
            self.log.emit(f"[ACTION] 텍스트 입력: {value}")
        elif kind in ("enable_target", "disable_target"):
            enabled = kind == "enable_target"
            target_type = str(p.get("target_type", "item"))
            target_name = str(p.get("target_name", "")).strip()
            list_kind = str(p.get("list_kind", "")).strip()
            changed = 0
            groups = []
            if list_kind in ("sequence", "always"):
                groups.append((list_kind, self.sequence if list_kind == "sequence" else self.always))
            else:
                groups.extend((("sequence", self.sequence), ("always", self.always)))
            if target_type == "folder":
                for lk, items in groups:
                    group_changed = 0
                    for item in items:
                        if item.folder.strip().casefold() == target_name.casefold():
                            item.folder_enabled = enabled
                            changed += 1
                            group_changed += 1
                    if group_changed:
                        self.target_enabled_changed.emit(lk, "folder", target_name, enabled)
            else:
                for lk, items in groups:
                    for item in items:
                        if item.name.strip().casefold() == target_name.casefold():
                            item.enabled = enabled
                            changed += 1
                            self.target_enabled_changed.emit(lk, "item", item.name, enabled)
            state = "활성화" if enabled else "비활성화"
            if changed:
                self.log.emit(f"[ACTION] {target_name} {state}")
            else:
                self.log.emit(f"[ACTION] 대상 없음: {target_name} ({state})")

    def _wait_for_cooldown(self, item: MacroItem) -> bool:
        if item.item_type != "image":
            return True
        cooldown_ms = max(0, int(item.cooldown_ms))
        if cooldown_ms <= 0:
            return True
        last_at = self._last_executed_at.get(item.id)
        if last_at is None:
            return True
        remaining = (cooldown_ms / 1000.0) - (time.monotonic() - last_at)
        if remaining <= 0:
            return True
        self.log.emit(f"[COOLDOWN] {item.name} / {remaining:.2f}초 대기")
        while remaining > 0 and not self._stop_requested:
            sleep_ms = min(100, max(1, int(remaining * 1000)))
            self.msleep(sleep_ms)
            remaining = (cooldown_ms / 1000.0) - (time.monotonic() - last_at)
        return not self._stop_requested

    def _execute_item(self, list_name: str, item: MacroItem, similarity: float, center):
        if not self._wait_for_cooldown(item):
            return False
        self.item_hit.emit(list_name, item.id, similarity)
        list_label = "MAIN" if list_name == "sequence" else "PRIORITY" if list_name == "always" else list_name.upper()
        if item.item_type == "empty":
            self.log.emit(f"[{list_label}] 빈 항목 실행: {item.name}")
        else:
            self.log.emit(f"[{list_label}] {item.name} 발견 / 유사도 {similarity:.3f}")
        for action in item.actions:
            if self._stop_requested:
                break
            self._execute_action(action, center)
        if not self._stop_requested and item.item_type == "image":
            self._last_executed_at[item.id] = time.monotonic()
        return not self._stop_requested

    def run(self):
        self.state_changed.emit("running")
        self.log.emit("[INFO] 매크로 실행 시작")
        try:
            while not self._stop_requested:
                if self._paused:
                    self.msleep(100)
                    continue

                screen = self.backend.screencap()

                # 우선 감지 이미지는 메인 단계보다 먼저 확인한다.
                handled_always = False
                for item in self.always:
                    if self._stop_requested:
                        break
                    if not item.enabled or not item.folder_enabled:
                        continue
                    found, similarity, center = match_template(screen, item)
                    if found:
                        handled_always = self._execute_item("always", item, similarity, center)
                        if handled_always:
                            break

                if handled_always:
                    self.msleep(self.scan_delay_ms)
                    continue

                idx = self._next_enabled_sequence_index()
                if idx is None:
                    self.msleep(self.scan_delay_ms)
                    continue

                self._seq_index = idx
                item = self.sequence[idx]
                self.current_step_changed.emit(item.id)
                found, similarity, center = match_template(screen, item)
                if found and self._execute_item("sequence", item, similarity, center):
                    self._apply_after_run(idx, item)

                self.msleep(self.scan_delay_ms)

        except AdbError as exc:
            self.log.emit(f"[ERROR] {exc}")
        except Exception as exc:
            self.log.emit(f"[ERROR] 실행 중 예외: {exc}")
        finally:
            self.state_changed.emit("stopped")
            self.log.emit("[INFO] 매크로 실행 종료")
