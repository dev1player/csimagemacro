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
        # UI 밖에서 전달된 목록에도 메인 단일 활성화 규칙을 적용한다.
        has_enabled = False
        for item in self.sequence:
            if item.enabled:
                if has_enabled:
                    item.enabled = False
                else:
                    has_enabled = True
        self.always = always
        self.scan_delay_ms = max(40, int(scan_delay_ms))
        self._stop_requested = False
        self._paused = False
        self._seq_index = 0
        self._sequence_halted = False
        self._retry_item_id = ""
        self._retry_failure_count = 0
        self._retry_due_at = 0.0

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

    def _next_sequence_index(self, current_idx: int) -> Optional[int]:
        """현재 단계 아래에서 다음 실행 가능한 단계를 찾는다.

        메인 단계는 평소 한 개만 체크되므로 후보의 enabled는 검사하지 않는다.
        사용자가 비활성화한 폴더는 건너뛴다.
        """
        for idx in range(current_idx + 1, len(self.sequence)):
            if self.sequence[idx].folder_enabled:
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
        if enabled:
            # 메인에서는 한 번에 최대 한 개의 항목만 체크한다.
            for other in self.sequence:
                if other is not item and other.enabled:
                    other.enabled = False
                    self.target_enabled_changed.emit("sequence", "item", other.name, False)
        if item.enabled != enabled:
            item.enabled = enabled
            self.target_enabled_changed.emit("sequence", "item", item.name, enabled)

    def _activate_sequence_index(self, idx: int):
        """현재 활성 단계를 해제하고 이동 대상만 활성화한다."""
        self._set_sequence_item_enabled(self.sequence[idx], True)
        self._seq_index = idx
        self._sequence_halted = False

    def _halt_sequence(self, idx: int):
        """대상이 없으면 현재 단계를 해제하고 자동 진행을 종료한다."""
        self._set_sequence_item_enabled(self.sequence[idx], False)
        self._seq_index = len(self.sequence)
        self._sequence_halted = True

    def _enable_sequence_folder(self, item: MacroItem):
        """명시적으로 지정한 대상 이미지의 폴더가 꺼져 있으면 함께 켠다."""
        if not item.folder or item.folder_enabled:
            return
        for other in self.sequence:
            if other.folder.strip().casefold() == item.folder.strip().casefold():
                other.folder_enabled = True
        self.target_enabled_changed.emit("sequence", "folder", item.folder, True)

    def _move_to_next(self, idx: int):
        next_idx = self._next_sequence_index(idx)
        if next_idx is None:
            self._halt_sequence(idx)
            self.log.emit(f"[MAIN] 다음 단계 없음, 현재 단계 비활성화: {self.sequence[idx].name}")
            return
        self._activate_sequence_index(next_idx)
        self.log.emit(f"[MAIN] 다음 단계로 이동: {self.sequence[next_idx].name}")

    def _move_to_target_image(self, idx: int, target_item: str) -> bool:
        target_idx = self._resolve_sequence_target(target_item)
        if target_idx is None:
            self._halt_sequence(idx)
            self.log.emit(f"[MAIN] 대상 이미지를 찾지 못해 현재 단계 비활성화: {target_item or '(미지정)'}")
            return False
        target = self.sequence[target_idx]
        # 대상 이미지를 명시했다면 비활성 폴더에 속해 있어도 실행 가능하게 전환한다.
        self._enable_sequence_folder(target)
        self._activate_sequence_index(target_idx)
        self.log.emit(f"[MAIN] 대상 이미지로 이동: {target.name}")
        return True

    def _apply_processing(self, idx: int, item: MacroItem, mode: str, target_item: str, label: str):
        mode = mode or "next_step"

        # 우선 감지 목록은 이 메서드를 호출하지 않지만, 이전 프로젝트의 none 값은 안전하게 유지한다.
        if mode == "none":
            self._seq_index = idx
            self._sequence_halted = False
            self.log.emit(f"[MAIN] {label} 없음: {item.name}")
            return

        if mode in ("next_step", "next", "disable_next_step", "disable_next"):
            self._move_to_next(idx)
            return

        if mode in ("target_image", "activate_target", "disable_target_image", "disable_next_image"):
            self._move_to_target_image(idx, target_item)
            return

        # 알 수 없는 값은 새 기본값처럼 다음 단계로 진행한다.
        self._move_to_next(idx)

    def _apply_after_run(self, idx: int, item: MacroItem):
        self._apply_processing(idx, item, item.after_run, item.target_item, "성공 후 처리")

    def _apply_failure_run(self, idx: int, item: MacroItem):
        self._apply_processing(
            idx,
            item,
            item.failure_after_run,
            item.failure_target_item,
            "실패 후 처리",
        )

    def _reset_retry_state(self):
        self._retry_item_id = ""
        self._retry_failure_count = 0
        self._retry_due_at = 0.0

    def _prepare_retry_state(self, item: MacroItem):
        if self._retry_item_id != item.id:
            self._retry_item_id = item.id
            self._retry_failure_count = 0
            self._retry_due_at = 0.0

    def _retry_ready(self, item: MacroItem) -> bool:
        self._prepare_retry_state(item)
        return time.monotonic() >= self._retry_due_at

    def _handle_sequence_miss(self, idx: int, item: MacroItem, similarity: float):
        """현재 메인 이미지 인식 실패를 기록하고 재시도 또는 실패 후 처리를 수행한다."""
        self._prepare_retry_state(item)
        self._retry_failure_count += 1
        retries_used = max(0, self._retry_failure_count - 1)
        max_retries = max(-1, int(item.max_retries))

        # -1은 제한 없이 계속 재시도한다. 0 이상일 때만 실패 후 처리로 전환한다.
        if max_retries >= 0 and retries_used >= max_retries:
            self.log.emit(
                f"[MAIN] {item.name} 인식 실패 / 유사도 {similarity:.3f} / "
                f"최대 재시도 {max_retries}회 도달"
            )
            self._reset_retry_state()
            self._apply_failure_run(idx, item)
            return

        retry_no = retries_used + 1
        interval_ms = max(0, int(item.retry_interval_ms))
        self._retry_due_at = time.monotonic() + (interval_ms / 1000.0)
        retry_limit_text = "무제한" if max_retries == -1 else str(max_retries)
        self.log.emit(
            f"[MAIN] {item.name} 인식 실패 / 유사도 {similarity:.3f} / "
            f"{interval_ms}ms 후 재시도 {retry_no}/{retry_limit_text}"
        )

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
                            if lk == "sequence":
                                self._set_sequence_item_enabled(item, enabled)
                            else:
                                item.enabled = enabled
                                self.target_enabled_changed.emit(lk, "item", item.name, enabled)
                            changed += 1
            state = "활성화" if enabled else "비활성화"
            if changed:
                self.log.emit(f"[ACTION] {target_name} {state}")
            else:
                self.log.emit(f"[ACTION] 대상 없음: {target_name} ({state})")

    def _execute_item(self, list_name: str, item: MacroItem, similarity: float, center):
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
                if not self._retry_ready(item):
                    self.msleep(self.scan_delay_ms)
                    continue
                found, similarity, center = match_template(screen, item)
                if found and self._execute_item("sequence", item, similarity, center):
                    self._reset_retry_state()
                    self._apply_after_run(idx, item)
                elif not found:
                    self._handle_sequence_miss(idx, item, similarity)

                self.msleep(self.scan_delay_ms)

        except AdbError as exc:
            self.log.emit(f"[ERROR] {exc}")
        except Exception as exc:
            self.log.emit(f"[ERROR] 실행 중 예외: {exc}")
        finally:
            self.state_changed.emit("stopped")
            self.log.emit("[INFO] 매크로 실행 종료")
