from __future__ import annotations

import copy
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

import cv2
from PySide6.QtCore import Qt, QRect, QPoint, QSize, Signal, QSettings, QFile, QIODevice
from PySide6.QtGui import QBrush, QAction, QIcon, QKeySequence, QPainter, QPen, QColor, QPixmap, QImage, QIntValidator, QDoubleValidator, QShortcut
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QInputDialog,
    QListWidget,
    QListWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QSlider,
    QSpinBox,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QHeaderView,
)

from .adb_backend import AdbBackend, AdbError
from .engine import MacroEngineThread
from .image_io import imwrite_unicode
from .models import MacroAction, MacroItem, MacroProject

ROLE_DATA = Qt.UserRole + 1
ACTION_CLIPBOARD_PREFIX = "CS_IMAGE_MACRO_ACTION:"


def cv_to_qpixmap(image) -> QPixmap:
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    h, w, ch = rgb.shape
    qimg = QImage(rgb.data, w, h, ch * w, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(qimg)


class LogWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("실행 로그")
        self.resize(760, 460)
        layout = QVBoxLayout(self)
        self.edit = QTextEdit(readOnly=True)
        layout.addWidget(self.edit)
        row = QHBoxLayout()
        clear_btn = QPushButton("로그 지우기")
        clear_btn.clicked.connect(self.edit.clear)
        close_btn = QPushButton("닫기")
        close_btn.clicked.connect(self.close)
        row.addStretch(1)
        row.addWidget(clear_btn)
        row.addWidget(close_btn)
        layout.addLayout(row)

    def append(self, text: str):
        self.edit.append(text)


class ImageViewer(QDialog):
    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("이미지 보기")
        self.resize(650, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(os.path.basename(path)))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        label = QLabel(alignment=Qt.AlignCenter)
        pix = QPixmap(path)
        label.setPixmap(pix)
        label.setMinimumSize(pix.size())
        scroll.setWidget(label)
        layout.addWidget(scroll, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("닫기")
        btn.clicked.connect(self.close)
        row.addWidget(btn)
        layout.addLayout(row)


class RegionLabel(QLabel):
    selection_changed = Signal(QRect)

    def __init__(self, pixmap: QPixmap, original_size: QSize, parent=None):
        super().__init__(parent)
        self.original_size = original_size
        self.display_pixmap = pixmap
        self.setPixmap(pixmap)
        self.setFixedSize(pixmap.size())
        self.start_pos: QPoint | None = None
        self.end_pos: QPoint | None = None
        self.setCursor(Qt.CrossCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.start_pos = event.position().toPoint()
            self.end_pos = self.start_pos
            self.update()

    def mouseMoveEvent(self, event):
        if self.start_pos is not None:
            self.end_pos = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.start_pos is not None:
            self.end_pos = event.position().toPoint()
            rect = self.display_rect()
            self.selection_changed.emit(rect)
            self.update()

    def display_rect(self) -> QRect:
        if self.start_pos is None or self.end_pos is None:
            return QRect()
        return QRect(self.start_pos, self.end_pos).normalized().intersected(self.rect())

    def original_rect(self) -> tuple[int, int, int, int] | None:
        rect = self.display_rect()
        if rect.width() < 2 or rect.height() < 2:
            return None
        sx = self.original_size.width() / self.width()
        sy = self.original_size.height() / self.height()
        return (
            int(rect.x() * sx),
            int(rect.y() * sy),
            int(rect.width() * sx),
            int(rect.height() * sy),
        )

    def paintEvent(self, event):
        super().paintEvent(event)
        rect = self.display_rect()
        if not rect.isNull():
            painter = QPainter(self)
            painter.setPen(QPen(QColor(30, 125, 255), 2))
            painter.setBrush(QColor(30, 125, 255, 35))
            painter.drawRect(rect)


class RegionDialog(QDialog):
    def __init__(self, image, title="영역 선택", parent=None):
        super().__init__(parent)
        self.image = image
        self.result_rect = None
        self.setWindowTitle(title)
        h, w = image.shape[:2]
        pix = cv_to_qpixmap(image)
        max_w, max_h = 1100, 720
        scaled = pix.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.region_label = RegionLabel(scaled, QSize(w, h))

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("마우스로 원하는 영역을 드래그하세요."))
        scroll = QScrollArea()
        scroll.setWidget(self.region_label)
        scroll.setWidgetResizable(False)
        layout.addWidget(scroll, 1)
        self.info = QLabel("선택 영역: -")
        layout.addWidget(self.info)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept_selection)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.region_label.selection_changed.connect(self._selection_changed)
        self.resize(min(max_w + 80, 1200), min(max_h + 140, 860))

    def _selection_changed(self, _):
        rect = self.region_label.original_rect()
        if rect:
            self.info.setText(f"선택 영역: X {rect[0]} / Y {rect[1]} / W {rect[2]} / H {rect[3]}")

    def accept_selection(self):
        rect = self.region_label.original_rect()
        if not rect:
            QMessageBox.warning(self, "영역 선택", "먼저 영역을 드래그하세요.")
            return
        self.result_rect = rect
        self.accept()


class ScreenPointLabel(QLabel):
    points_changed = Signal()

    def __init__(self, pixmap: QPixmap, original_size: QSize, max_points: int = 1, parent=None):
        super().__init__(parent)
        self.original_size = original_size
        self.display_pixmap = pixmap
        self.max_points = max(1, max_points)
        self.points: list[tuple[int, int]] = []
        self.setPixmap(pixmap)
        self.setFixedSize(pixmap.size())
        self.setCursor(Qt.CrossCursor)

    def set_points(self, points: list[tuple[int, int]]):
        self.points = list(points[: self.max_points])
        self.update()
        self.points_changed.emit()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        p = event.position().toPoint()
        if not self.rect().contains(p):
            return
        sx = self.original_size.width() / max(1, self.width())
        sy = self.original_size.height() / max(1, self.height())
        original = (
            max(0, min(self.original_size.width() - 1, int(p.x() * sx))),
            max(0, min(self.original_size.height() - 1, int(p.y() * sy))),
        )
        if self.max_points == 1:
            self.points = [original]
        else:
            if len(self.points) >= self.max_points:
                self.points = [original]
            else:
                self.points.append(original)
        self.update()
        self.points_changed.emit()

    def _display_point(self, point: tuple[int, int]) -> QPoint:
        x, y = point
        sx = self.width() / max(1, self.original_size.width())
        sy = self.height() / max(1, self.original_size.height())
        return QPoint(round(x * sx), round(y * sy))

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.points:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(255, 70, 70), 3))
        if len(self.points) >= 2:
            painter.drawLine(self._display_point(self.points[0]), self._display_point(self.points[1]))
        for index, point in enumerate(self.points):
            dp = self._display_point(point)
            painter.setBrush(QColor(255, 70, 70, 170))
            painter.drawEllipse(dp, 7, 7)
            painter.drawText(dp + QPoint(10, -10), "S" if index == 0 and self.max_points > 1 else ("E" if index == 1 else "●"))


class PointPickerDialog(QDialog):
    def __init__(self, image, point_count: int = 1, initial_points: list[tuple[int, int]] | None = None, parent=None):
        super().__init__(parent)
        self.point_count = max(1, point_count)
        self.result_points: list[tuple[int, int]] = []
        self.setWindowTitle("좌표 선택")
        h, w = image.shape[:2]
        pix = cv_to_qpixmap(image)
        max_w, max_h = 1100, 720
        scaled = pix.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.point_label = ScreenPointLabel(scaled, QSize(w, h), self.point_count)
        if initial_points:
            self.point_label.set_points(initial_points)

        layout = QVBoxLayout(self)
        guide = "원하는 위치를 화면에서 클릭하세요." if self.point_count == 1 else "시작 위치를 클릭한 뒤 끝 위치를 클릭하세요. 다시 클릭하면 처음부터 선택합니다."
        layout.addWidget(QLabel(guide))
        scroll = QScrollArea()
        scroll.setWidget(self.point_label)
        scroll.setWidgetResizable(False)
        layout.addWidget(scroll, 1)
        self.info = QLabel("선택 좌표: -")
        layout.addWidget(self.info)
        row = QHBoxLayout()
        clear_btn = QPushButton("선택 초기화")
        clear_btn.clicked.connect(lambda: self.point_label.set_points([]))
        row.addWidget(clear_btn)
        row.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept_points)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        layout.addLayout(row)
        self.point_label.points_changed.connect(self.update_info)
        self.update_info()
        self.resize(min(max_w + 80, 1200), min(max_h + 150, 880))

    def update_info(self):
        points = self.point_label.points
        if not points:
            self.info.setText("선택 좌표: -")
        elif self.point_count == 1:
            self.info.setText(f"선택 좌표: ({points[0][0]}, {points[0][1]})")
        elif len(points) == 1:
            self.info.setText(f"시작: ({points[0][0]}, {points[0][1]}) / 끝: 선택 대기")
        else:
            self.info.setText(f"시작: ({points[0][0]}, {points[0][1]}) → 끝: ({points[1][0]}, {points[1][1]})")

    def accept_points(self):
        if len(self.point_label.points) < self.point_count:
            QMessageBox.warning(self, "좌표 선택", "필요한 위치를 화면에서 모두 선택하세요.")
            return
        self.result_points = list(self.point_label.points[: self.point_count])
        self.accept()


class RoiNumberDialog(QDialog):
    """X/Y/W/H를 각각 입력하는 보조 ROI 입력 창."""

    def __init__(self, roi: tuple[int, int, int, int] | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("검색 범위 숫자 입력")
        self.setModal(True)
        self.result_roi: tuple[int, int, int, int] | None = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        values = roi or (0, 0, 0, 0)
        self.edits: list[QLineEdit] = []
        validator = QIntValidator(0, 100000, self)
        for label, value in zip(("X", "Y", "W", "H"), values):
            edit = QLineEdit(str(int(value)))
            edit.setValidator(validator)
            edit.selectAll()
            self.edits.append(edit)
            form.addRow(label, edit)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept_values)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(330, 230)

    def accept_values(self):
        try:
            x, y, w, h = [int((edit.text() or "0").strip()) for edit in self.edits]
        except ValueError:
            QMessageBox.warning(self, "검색 범위", "X, Y, W, H에는 숫자만 입력하세요.")
            return
        if w <= 0 or h <= 0:
            QMessageBox.warning(self, "검색 범위", "W와 H는 1 이상이어야 합니다.")
            return
        self.result_roi = (x, y, w, h)
        self.accept()


class ActionKindDelegate(QStyledItemDelegate):
    """비활성 액션을 상위 창의 스타일시트와 무관하게 회색으로 표시한다."""

    def paint(self, painter, option, index):
        if not (index.flags() & Qt.ItemIsEnabled):
            painter.save()
            painter.fillRect(option.rect, QColor("#F3F4F6"))
            painter.setPen(QColor("#9CA3AF"))
            painter.drawText(
                option.rect.adjusted(9, 0, -9, 0),
                Qt.AlignLeft | Qt.AlignVCenter,
                str(index.data(Qt.DisplayRole) or ""),
            )
            painter.restore()
            return
        super().paint(painter, option, index)


class ActionDialog(QDialog):
    LABELS = {
        "click_center": "이미지 중앙 클릭",
        "click_xy": "좌표 클릭",
        "hold": "홀드",
        "swipe": "스와이프 / 드래그",
        "wait": "대기",
        "keyevent": "키 입력",
        "text": "텍스트 입력",
        "enable_target": "활성화",
        "disable_target": "비활성화",
    }

    KEY_EVENTS = [
        ("뒤로가기", 4),
        ("홈", 3),
        ("엔터", 66),
        ("메뉴", 82),
        ("최근 앱", 187),
        ("삭제 / 백스페이스", 67),
        ("탭", 61),
        ("ESC", 111),
        ("볼륨 +", 24),
        ("볼륨 -", 25),
        ("전원", 26),
        ("방향키 위", 19),
        ("방향키 아래", 20),
        ("방향키 왼쪽", 21),
        ("방향키 오른쪽", 22),
        ("방향키 확인", 23),
    ]
    KEY_NAMES_BY_CODE = {code: name for name, code in KEY_EVENTS}

    def __init__(self, action: MacroAction | None = None, backend: AdbBackend | None = None,
                 target_options=None, parent=None, allow_target_toggle: bool = True):
        super().__init__(parent)
        self.backend = backend
        self.target_options = list(target_options or [])
        self.allow_target_toggle = allow_target_toggle
        self.setWindowTitle("액션 설정")
        self.resize(460, 320)
        self.action = copy.deepcopy(action) if action else MacroAction("click_center", {})
        p = self.action.params
        self.points: list[tuple[int, int]] = []
        if self.action.type in ("click_xy", "hold"):
            self.points = [(int(p.get("x", 0)), int(p.get("y", 0)))]
        elif self.action.type == "swipe":
            self.points = [
                (int(p.get("x1", 0)), int(p.get("y1", 0))),
                (int(p.get("x2", 0)), int(p.get("y2", 0))),
            ]

        layout = QVBoxLayout(self)
        self.form = QFormLayout()
        self.kind = QComboBox()
        self.kind.setObjectName("actionKindCombo")
        self.kind.setItemDelegate(ActionKindDelegate(self.kind))
        self._last_allowed_kind_index = 0
        for key, label in self.LABELS.items():
            restricted = not self.allow_target_toggle and key in ("enable_target", "disable_target")
            self.kind.addItem(label, key)
            if restricted:
                option = self.kind.model().item(self.kind.count() - 1)
                # 단순 선택 제한만으로는 상위 스타일시트 때문에 비활성 색상이
                # 적용되지 않을 수 있다. 아이템 역할/실제 팝업 그림을 모두 지정한다.
                option.setEnabled(False)
                option.setForeground(QBrush(QColor("#9CA3AF")))
                option.setBackground(QBrush(QColor("#F3F4F6")))
                option.setToolTip("메인에서는 활성화/비활성화 액션을 선택할 수 없습니다.")
        self.form.addRow("액션", self.kind)

        self.coord_widget = QWidget()
        coord_layout = QHBoxLayout(self.coord_widget)
        coord_layout.setContentsMargins(0, 0, 0, 0)
        self.coord_label = QLabel("-")
        self.coord_pick = QPushButton("화면에서 위치 선택")
        coord_layout.addWidget(self.coord_label, 1)
        coord_layout.addWidget(self.coord_pick)
        self.form.addRow("위치", self.coord_widget)

        self.duration = QSpinBox(); self.duration.setRange(0, 600000); self.duration.setSuffix(" ms"); self.duration.setValue(500)
        self.duration.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.form.addRow("시간", self.duration)

        self.key_combo = QComboBox()
        for name, code in self.KEY_EVENTS:
            self.key_combo.addItem(name, code)
        self.form.addRow("키 입력", self.key_combo)

        self.text_input = QLineEdit()
        self.form.addRow("텍스트", self.text_input)

        self.target_combo = QComboBox()
        self.target_combo.setEditable(True)
        self.target_combo.setInsertPolicy(QComboBox.NoInsert)
        for option in self.target_options:
            display = str(option.get("display") or option.get("name") or "")
            self.target_combo.addItem(display, option)
        if self.target_combo.completer() is not None:
            self.target_combo.completer().setCaseSensitivity(Qt.CaseInsensitive)
            self.target_combo.completer().setFilterMode(Qt.MatchContains)
            self.target_combo.completer().setCompletionMode(QCompleter.PopupCompletion)
        if self.target_combo.lineEdit() is not None:
            self.target_combo.lineEdit().setPlaceholderText("리스트 이름 검색")
        self.form.addRow("대상", self.target_combo)
        layout.addLayout(self.form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept_action)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        idx = self.kind.findData(self.action.type)
        self.kind.setCurrentIndex(max(0, idx))
        self.duration.setValue(int(p.get("duration_ms", 500)))
        keycode = int(p.get("keycode", 4))
        key_idx = self.key_combo.findData(keycode)
        if key_idx < 0:
            fallback_name = str(p.get("key_name") or f"키 {keycode}")
            self.key_combo.addItem(fallback_name, keycode)
            key_idx = self.key_combo.count() - 1
        self.key_combo.setCurrentIndex(key_idx)
        self.text_input.setText(str(p.get("text", "")))
        target_name = str(p.get("target_name", ""))
        target_type = str(p.get("target_type", "item"))
        target_list = str(p.get("list_kind", ""))
        if target_name:
            found_idx = -1
            for i in range(self.target_combo.count()):
                data = self.target_combo.itemData(i) or {}
                if (str(data.get("name", "")).casefold() == target_name.casefold()
                        and str(data.get("type", "item")) == target_type
                        and (not target_list or str(data.get("list_kind", "")) == target_list)):
                    found_idx = i
                    break
            if found_idx >= 0:
                self.target_combo.setCurrentIndex(found_idx)
            else:
                self.target_combo.setCurrentText(target_name)
        self.kind.currentIndexChanged.connect(self._enforce_allowed_kind)
        self.kind.currentIndexChanged.connect(self.update_visibility)
        self.coord_pick.clicked.connect(self.pick_coordinates)
        self.update_visibility()
        self.update_coord_label()

    def _enforce_allowed_kind(self, index: int):
        """키보드, 휠 또는 프로그램 호출로 비활성 액션이 선택되는 것까지 차단한다."""
        if index < 0:
            return
        if not self.allow_target_toggle and self.kind.itemData(index) in ("enable_target", "disable_target"):
            self.kind.setCurrentIndex(self._last_allowed_kind_index)
            return
        self._last_allowed_kind_index = index

    def _set_row_visible(self, field, visible: bool):
        field.setVisible(visible)
        label = self.form.labelForField(field)
        if label is not None:
            label.setVisible(visible)

    def update_visibility(self):
        kind = self.kind.currentData()
        self._set_row_visible(self.coord_widget, kind in ("click_xy", "hold", "swipe"))
        self._set_row_visible(self.duration, kind in ("hold", "swipe", "wait"))
        self._set_row_visible(self.key_combo, kind == "keyevent")
        self._set_row_visible(self.text_input, kind == "text")
        self._set_row_visible(self.target_combo, kind in ("enable_target", "disable_target"))
        self.coord_pick.setText("시작/끝 위치 선택" if kind == "swipe" else "화면에서 위치 선택")
        if kind in ("click_xy", "hold") and len(self.points) > 1:
            self.points = self.points[:1]
        self.update_coord_label()

    def update_coord_label(self):
        kind = self.kind.currentData()
        if kind == "swipe":
            if len(self.points) >= 2:
                self.coord_label.setText(f"({self.points[0][0]}, {self.points[0][1]}) → ({self.points[1][0]}, {self.points[1][1]})")
            elif len(self.points) == 1:
                self.coord_label.setText(f"시작 ({self.points[0][0]}, {self.points[0][1]}) / 끝 미지정")
            else:
                self.coord_label.setText("시작/끝 위치 미지정")
        elif kind in ("click_xy", "hold"):
            if self.points:
                self.coord_label.setText(f"({self.points[0][0]}, {self.points[0][1]})")
            else:
                self.coord_label.setText("위치 미지정")
        else:
            self.coord_label.setText("-")

    def pick_coordinates(self):
        if self.backend is None:
            QMessageBox.warning(self, "좌표 선택", "ADB 백엔드가 준비되지 않았습니다.")
            return
        try:
            screen = self.backend.screencap()
        except Exception as exc:
            QMessageBox.warning(self, "좌표 선택", f"먼저 앱플레이어에 연결하세요.\n\n{exc}")
            return
        kind = self.kind.currentData()
        count = 2 if kind == "swipe" else 1
        initial = self.points[:count] if self.points else None
        dialog = PointPickerDialog(screen, count, initial, self)
        if dialog.exec() == QDialog.Accepted:
            self.points = dialog.result_points
            self.update_coord_label()

    def accept_action(self):
        kind = self.kind.currentData()
        if not self.allow_target_toggle and kind in ("enable_target", "disable_target"):
            QMessageBox.warning(self, "액션 설정", "메인에서는 활성화/비활성화 액션을 선택할 수 없습니다.")
            return
        need = 2 if kind == "swipe" else (1 if kind in ("click_xy", "hold") else 0)
        if need and len(self.points) < need:
            QMessageBox.warning(self, "액션 설정", "화면에서 위치를 먼저 선택하세요.")
            return
        if kind in ("enable_target", "disable_target"):
            if self._selected_target() is None:
                QMessageBox.warning(self, "액션 설정", "활성화/비활성화할 리스트 항목 또는 폴더를 선택하세요.")
                return
        self.accept()

    def _selected_target(self):
        text_value = self.target_combo.currentText().strip()
        data = self.target_combo.currentData()
        if isinstance(data, dict) and self.target_combo.currentIndex() >= 0:
            display = str(data.get("display") or data.get("name") or "")
            if not text_value or text_value.casefold() == display.casefold():
                return data
        key = text_value.casefold()
        if not key:
            return None
        exact = []
        for option in self.target_options:
            if str(option.get("name", "")).strip().casefold() == key or str(option.get("display", "")).strip().casefold() == key:
                exact.append(option)
        return exact[0] if len(exact) == 1 else None

    def get_action(self) -> MacroAction:
        kind = self.kind.currentData()
        p = {}
        if kind in ("click_xy", "hold"):
            p.update(x=self.points[0][0], y=self.points[0][1])
        if kind == "hold":
            p["duration_ms"] = self.duration.value()
        elif kind == "swipe":
            p.update(
                x1=self.points[0][0], y1=self.points[0][1],
                x2=self.points[1][0], y2=self.points[1][1],
                duration_ms=self.duration.value(),
            )
        elif kind == "wait":
            p["duration_ms"] = self.duration.value()
        elif kind == "keyevent":
            p["keycode"] = int(self.key_combo.currentData())
            p["key_name"] = self.key_combo.currentText()
        elif kind == "text":
            p["text"] = self.text_input.text()
        elif kind in ("enable_target", "disable_target"):
            target = self._selected_target() or {}
            p["target_name"] = str(target.get("name", self.target_combo.currentText().strip()))
            p["target_type"] = str(target.get("type", "item"))
            p["list_kind"] = str(target.get("list_kind", ""))
        return MacroAction(kind, p)


class ActionListWidget(QListWidget):
    order_changed = Signal()
    edit_requested = Signal()
    copy_requested = Signal()
    paste_requested = Signal()
    delete_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._summary_func = lambda action: ""
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.open_context_menu)
        self.itemDoubleClicked.connect(lambda *_: self.edit_requested.emit())

    def dropEvent(self, event):
        super().dropEvent(event)
        self.renumber()
        self.order_changed.emit()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy) and self.currentItem():
            self.copy_requested.emit()
            return
        if event.matches(QKeySequence.Paste):
            self.paste_requested.emit()
            return
        if event.key() == Qt.Key_Delete and self.currentItem():
            self.delete_requested.emit()
            return
        super().keyPressEvent(event)

    def open_context_menu(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return
        self.setCurrentItem(item)
        menu = QMenu(self)
        edit = menu.addAction("수정")
        copy_action = menu.addAction("복사\tCtrl+C")
        paste_action = menu.addAction("붙여넣기\tCtrl+V")
        menu.addSeparator()
        delete = menu.addAction("삭제\tDelete")
        chosen = menu.exec(self.mapToGlobal(pos))
        if chosen == edit:
            self.edit_requested.emit()
        elif chosen == copy_action:
            self.copy_requested.emit()
        elif chosen == paste_action:
            self.paste_requested.emit()
        elif chosen == delete:
            self.delete_requested.emit()

    def _item_text(self, row: int, action: MacroAction) -> str:
        label = ActionDialog.LABELS.get(action.type, action.type)
        summary = self._summary_func(action)
        return f"{row + 1}.  {label}    {summary}"

    def renumber(self):
        for row in range(self.count()):
            item = self.item(row)
            data = item.data(ROLE_DATA)
            if not data:
                continue
            action = MacroAction.from_dict(copy.deepcopy(data))
            item.setText(self._item_text(row, action))

    def set_actions(self, actions: list[MacroAction], summary_func):
        self._summary_func = summary_func
        self.blockSignals(True)
        self.clear()
        for row, action in enumerate(actions):
            item = QListWidgetItem(self._item_text(row, action))
            item.setData(ROLE_DATA, action.to_dict())
            item.setToolTip("드래그해서 실행 순서를 변경할 수 있습니다.")
            self.addItem(item)
        self.blockSignals(False)

    def actions(self) -> list[MacroAction]:
        result = []
        for row in range(self.count()):
            data = self.item(row).data(ROLE_DATA)
            if data:
                result.append(MacroAction.from_dict(copy.deepcopy(data)))
        return result


class MacroTreeWidget(QTreeWidget):
    current_macro_changed = Signal()
    data_changed = Signal()

    FOLDER_ROLE = Qt.UserRole + 2
    ROW_COL = 0
    NAME_COL = 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.name_available_callback = None
        self.list_kind = ""  # sequence | always
        self.setColumnCount(2)
        self.setHeaderHidden(True)
        self.header().setSectionResizeMode(self.ROW_COL, QHeaderView.Fixed)
        self.header().setSectionResizeMode(self.NAME_COL, QHeaderView.Stretch)
        self.header().setMinimumSectionSize(46)
        self.setColumnWidth(self.ROW_COL, 46)
        # 트리 들여쓰기/펼침 화살표는 이름 열에 표시하고,
        # 첫 번째 행번호 열은 폴더/자식 여부와 무관하게 고정한다.
        self.setTreePosition(self.NAME_COL)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setDragEnabled(True)
        self.viewport().setAcceptDrops(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setEditTriggers(QAbstractItemView.EditKeyPressed)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.open_context_menu)
        self.itemChanged.connect(self._item_changed)
        self.currentItemChanged.connect(lambda *_: self.current_macro_changed.emit())
        self.itemDoubleClicked.connect(self._double_clicked)
        self.setIndentation(12)

    @classmethod
    def _is_folder(cls, item: QTreeWidgetItem | None) -> bool:
        return bool(item and item.data(cls.NAME_COL, cls.FOLDER_ROLE) == "folder")

    def count(self) -> int:
        total = 0
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            total += 1
            total += top.childCount()
        return total

    def iter_macro_items(self):
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            if self._is_folder(top):
                for j in range(top.childCount()):
                    child = top.child(j)
                    if not self._is_folder(child):
                        yield child
            else:
                yield top

    def macro_names(self) -> list[str]:
        return [item.text(self.NAME_COL).strip() for item in self.iter_macro_items()]

    def _enforce_single_enabled(self, preferred_item: QTreeWidgetItem | None = None) -> bool:
        """메인에서는 폴더 위치와 관계없이 체크된 매크로를 최대 하나로 유지한다."""
        if self.list_kind != "sequence":
            return False
        checked = [
            item for item in self.iter_macro_items()
            if item.checkState(self.NAME_COL) == Qt.Checked
        ]
        if len(checked) <= 1:
            return False
        keep = preferred_item if preferred_item in checked else checked[0]
        old_blocked = self.blockSignals(True)
        try:
            for item in checked:
                if item is keep:
                    continue
                item.setCheckState(self.NAME_COL, Qt.Unchecked)
                data = copy.deepcopy(item.data(self.NAME_COL, ROLE_DATA) or {})
                if data:
                    data["enabled"] = False
                    item.setData(self.NAME_COL, ROLE_DATA, data)
        finally:
            self.blockSignals(old_blocked)
        return True

    def renumber_rows(self):
        old_blocked = self.blockSignals(True)
        try:
            # 행번호는 항상 첫 번째 열에 고정한다. 트리 계층 표시는 NAME_COL에 둔다.
            self.header().setSectionResizeMode(self.ROW_COL, QHeaderView.Fixed)
            self.setColumnWidth(self.ROW_COL, 46)
            self.setTreePosition(self.NAME_COL)
            number = 1
            for i in range(self.topLevelItemCount()):
                top = self.topLevelItem(i)
                top.setText(self.ROW_COL, str(number))
                top.setTextAlignment(self.ROW_COL, Qt.AlignCenter)
                top.setForeground(self.ROW_COL, QColor("#111827"))
                top.setSizeHint(self.ROW_COL, QSize(46, 46))
                number += 1
                if self._is_folder(top):
                    for j in range(top.childCount()):
                        child = top.child(j)
                        child.setText(self.ROW_COL, str(number))
                        child.setTextAlignment(self.ROW_COL, Qt.AlignCenter)
                        child.setForeground(self.ROW_COL, QColor("#111827"))
                        child.setSizeHint(self.ROW_COL, QSize(46, 46))
                        number += 1
        finally:
            self.blockSignals(old_blocked)

    def _unique_folder_name(self, base="새 폴더") -> str:
        # 폴더/이미지/빈 항목은 메인+우선 감지 전체에서 하나의 이름 공간을 사용한다.
        return self.unique_macro_name(base)

    def _is_macro_name_available(self, name: str, exclude_item: QTreeWidgetItem | None = None) -> bool:
        name = name.strip()
        if not name:
            return False
        if callable(self.name_available_callback):
            return bool(self.name_available_callback(self, exclude_item, name))
        key = name.casefold()
        for item in self.iter_macro_items():
            if item is exclude_item:
                continue
            if item.text(self.NAME_COL).strip().casefold() == key:
                return False
        return True

    def unique_macro_name(self, base: str, exclude_item: QTreeWidgetItem | None = None) -> str:
        base = (base or "새 항목").strip() or "새 항목"
        if self._is_macro_name_available(base, exclude_item):
            return base
        idx = 2
        while not self._is_macro_name_available(f"{base}_{idx}", exclude_item):
            idx += 1
        return f"{base}_{idx}"

    def find_folder(self, name: str) -> QTreeWidgetItem | None:
        for i in range(self.topLevelItemCount()):
            item = self.topLevelItem(i)
            if self._is_folder(item) and item.text(self.NAME_COL) == name:
                return item
        return None

    def current_folder_name(self) -> str:
        item = self.currentItem()
        if item is None:
            return ""
        if self._is_folder(item):
            return item.text(self.NAME_COL)
        parent = item.parent()
        if parent and self._is_folder(parent):
            return parent.text(self.NAME_COL)
        return ""

    def add_folder(self, name="새 폴더", edit=True):
        name = self._unique_folder_name(name)
        item = QTreeWidgetItem(["", name])
        item.setData(self.NAME_COL, self.FOLDER_ROLE, "folder")
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable | Qt.ItemIsDropEnabled | Qt.ItemIsUserCheckable)
        item.setCheckState(self.NAME_COL, Qt.Checked)
        item.setIcon(self.NAME_COL, self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon))
        self.addTopLevelItem(item)
        item.setExpanded(True)
        self.setCurrentItem(item)
        self.renumber_rows()
        if edit:
            self.editItem(item, self.NAME_COL)
        self.data_changed.emit()
        return item

    def _make_macro_item(self, macro: MacroItem) -> QTreeWidgetItem:
        item = QTreeWidgetItem(["", macro.name])
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable | Qt.ItemIsUserCheckable | Qt.ItemIsDragEnabled)
        item.setCheckState(self.NAME_COL, Qt.Checked if macro.enabled else Qt.Unchecked)
        item.setData(self.NAME_COL, ROLE_DATA, macro.to_dict())
        if macro.item_type == "image" and macro.image_path and os.path.exists(macro.image_path):
            pix = QPixmap(macro.image_path).scaled(52, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            item.setIcon(self.NAME_COL, QIcon(pix))
            item.setToolTip(self.NAME_COL, macro.image_path)
        else:
            item.setIcon(self.NAME_COL, self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
            item.setToolTip(self.NAME_COL, "이미지 검사 없이 차례가 오면 즉시 액션을 실행합니다.")
        item.setSizeHint(self.NAME_COL, QSize(120, 46))
        return item

    def add_macro(self, macro: MacroItem, folder: str | None = None):
        macro.name = self.unique_macro_name(macro.name)
        folder_name = (folder if folder is not None else macro.folder).strip()
        item = self._make_macro_item(macro)
        if folder_name:
            folder_item = self.find_folder(folder_name)
            if folder_item is None:
                folder_item = self.add_folder(folder_name, edit=False)
            folder_item.addChild(item)
            folder_item.setExpanded(True)
        else:
            self.addTopLevelItem(item)
        self._enforce_single_enabled(preferred_item=item)
        self.setCurrentItem(item)
        self.renumber_rows()
        return item

    def macros(self) -> list[MacroItem]:
        result: list[MacroItem] = []
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            if self._is_folder(top):
                folder_name = top.text(self.NAME_COL)
                for j in range(top.childCount()):
                    child = top.child(j)
                    data = copy.deepcopy(child.data(self.NAME_COL, ROLE_DATA) or {})
                    if not data:
                        continue
                    data["name"] = child.text(self.NAME_COL)
                    data["enabled"] = child.checkState(self.NAME_COL) == Qt.Checked
                    data["folder"] = folder_name
                    data["folder_enabled"] = top.checkState(self.NAME_COL) == Qt.Checked
                    if self.list_kind == "always":
                        data["after_run"] = "none"
                        data["target_item"] = ""
                        data["failure_after_run"] = "none"
                        data["failure_target_item"] = ""
                    result.append(MacroItem.from_dict(data))
            else:
                data = copy.deepcopy(top.data(self.NAME_COL, ROLE_DATA) or {})
                if not data:
                    continue
                data["name"] = top.text(self.NAME_COL)
                data["enabled"] = top.checkState(self.NAME_COL) == Qt.Checked
                data["folder"] = ""
                data["folder_enabled"] = True
                if self.list_kind == "always":
                    data["after_run"] = "none"
                    data["target_item"] = ""
                    data["failure_after_run"] = "none"
                    data["failure_target_item"] = ""
                result.append(MacroItem.from_dict(data))
        return result

    def layout_data(self) -> list[dict]:
        layout: list[dict] = []
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            if self._is_folder(top):
                ids = []
                for j in range(top.childCount()):
                    data = top.child(j).data(self.NAME_COL, ROLE_DATA) or {}
                    if data.get("id"):
                        ids.append(data["id"])
                layout.append({"type": "folder", "name": top.text(self.NAME_COL), "enabled": top.checkState(self.NAME_COL) == Qt.Checked, "items": ids})
            else:
                data = top.data(self.NAME_COL, ROLE_DATA) or {}
                if data.get("id"):
                    layout.append({"type": "item", "id": data["id"]})
        return layout

    def load_macros(self, macros: list[MacroItem], layout: list[dict] | None = None):
        # 로딩 중 itemChanged가 저장된 이름/메타데이터를 덮어쓰지 않도록 신호를 막는다.
        old_blocked = self.blockSignals(True)
        try:
            self.clear()
            for macro in macros:
                if self.list_kind == "always":
                    macro.after_run = "none"
                    macro.target_item = ""
                    macro.failure_after_run = "none"
                    macro.failure_target_item = ""
                elif macro.after_run == "none":
                    macro.after_run = "next_step"
                    macro.target_item = ""
                if self.list_kind == "sequence" and macro.failure_after_run == "none":
                    macro.failure_after_run = "next_step"
                    macro.failure_target_item = ""
            by_id = {str(m.id): m for m in macros}
            used: set[str] = set()
            if layout:
                for entry in layout:
                    kind = entry.get("type")
                    if kind == "folder":
                        folder_name = str(entry.get("name") or "폴더")
                        folder = QTreeWidgetItem(["", folder_name])
                        folder.setData(self.NAME_COL, self.FOLDER_ROLE, "folder")
                        folder.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable | Qt.ItemIsDropEnabled | Qt.ItemIsUserCheckable)
                        folder.setCheckState(self.NAME_COL, Qt.Checked if bool(entry.get("enabled", True)) else Qt.Unchecked)
                        folder.setIcon(self.NAME_COL, self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon))
                        self.addTopLevelItem(folder)
                        for item_id in entry.get("items", []):
                            macro = by_id.get(str(item_id))
                            if macro is None:
                                continue
                            used.add(str(macro.id))
                            child = self._make_macro_item(macro)
                            child.setText(self.NAME_COL, macro.name)
                            child.setData(self.NAME_COL, ROLE_DATA, macro.to_dict())
                            folder.addChild(child)
                        folder.setExpanded(True)
                    elif kind == "item":
                        macro = by_id.get(str(entry.get("id")))
                        if macro is None:
                            continue
                        used.add(str(macro.id))
                        item = self._make_macro_item(macro)
                        item.setText(self.NAME_COL, macro.name)
                        item.setData(self.NAME_COL, ROLE_DATA, macro.to_dict())
                        self.addTopLevelItem(item)
            for macro in macros:
                if str(macro.id) in used:
                    continue
                item = self._make_macro_item(macro)
                item.setText(self.NAME_COL, macro.name)
                item.setData(self.NAME_COL, ROLE_DATA, macro.to_dict())
                if macro.folder:
                    folder = self.find_folder(macro.folder)
                    if folder is None:
                        folder = QTreeWidgetItem(["", macro.folder])
                        folder.setData(self.NAME_COL, self.FOLDER_ROLE, "folder")
                        folder.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable | Qt.ItemIsDropEnabled | Qt.ItemIsUserCheckable)
                        folder.setCheckState(self.NAME_COL, Qt.Checked if macro.folder_enabled else Qt.Unchecked)
                        folder.setIcon(self.NAME_COL, self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon))
                        self.addTopLevelItem(folder)
                        folder.setExpanded(True)
                    folder.addChild(item)
                else:
                    self.addTopLevelItem(item)
            # 기존 프로젝트에 체크된 메인 항목이 여러 개 있으면 표시 순서상 첫 항목만 유지한다.
            self._enforce_single_enabled()
            self.renumber_rows()
            self.clearSelection()
            self.setCurrentItem(None)
        finally:
            self.blockSignals(old_blocked)

    def folder_names(self) -> list[str]:
        return [
            self.topLevelItem(i).text(self.NAME_COL).strip()
            for i in range(self.topLevelItemCount())
            if self._is_folder(self.topLevelItem(i))
        ]

    def select_macro_by_id(self, macro_id: str) -> bool:
        macro_id = str(macro_id or "")
        if not macro_id:
            return False
        for item in self.iter_macro_items():
            data = item.data(self.NAME_COL, ROLE_DATA) or {}
            if str(data.get("id", "")) == macro_id:
                parent = item.parent()
                if parent is not None:
                    parent.setExpanded(True)
                self.setCurrentItem(item)
                item.setSelected(True)
                self.scrollToItem(item, QAbstractItemView.PositionAtCenter)
                return True
        return False

    def set_target_enabled(self, target_type: str, target_name: str, enabled: bool) -> bool:
        key = (target_name or "").strip().casefold()
        if not key:
            return False
        old_blocked = self.blockSignals(True)
        changed = False
        try:
            if target_type == "folder":
                for i in range(self.topLevelItemCount()):
                    item = self.topLevelItem(i)
                    if self._is_folder(item) and item.text(self.NAME_COL).strip().casefold() == key:
                        item.setCheckState(self.NAME_COL, Qt.Checked if enabled else Qt.Unchecked)
                        changed = True
                        break
            else:
                for item in self.iter_macro_items():
                    if item.text(self.NAME_COL).strip().casefold() == key:
                        item.setCheckState(self.NAME_COL, Qt.Checked if enabled else Qt.Unchecked)
                        data = copy.deepcopy(item.data(self.NAME_COL, ROLE_DATA) or {})
                        if data:
                            data["enabled"] = enabled
                            item.setData(self.NAME_COL, ROLE_DATA, data)
                        if enabled:
                            self._enforce_single_enabled(preferred_item=item)
                        changed = True
                        break
        finally:
            self.blockSignals(old_blocked)
        if changed:
            self.data_changed.emit()
        return changed

    def current_macro(self) -> MacroItem | None:
        item = self.currentItem()
        if item is None or self._is_folder(item):
            return None
        data = copy.deepcopy(item.data(self.NAME_COL, ROLE_DATA) or {})
        if not data:
            return None
        data["name"] = item.text(self.NAME_COL)
        data["enabled"] = item.checkState(self.NAME_COL) == Qt.Checked
        parent = item.parent()
        data["folder"] = parent.text(self.NAME_COL) if parent and self._is_folder(parent) else ""
        data["folder_enabled"] = parent.checkState(self.NAME_COL) == Qt.Checked if parent and self._is_folder(parent) else True
        return MacroItem.from_dict(data)

    def update_current_macro(self, macro: MacroItem):
        item = self.currentItem()
        if item is None or self._is_folder(item):
            return
        item.setData(self.NAME_COL, ROLE_DATA, macro.to_dict())
        item.setText(self.NAME_COL, macro.name)
        item.setCheckState(self.NAME_COL, Qt.Checked if macro.enabled else Qt.Unchecked)
        if macro.enabled:
            self._enforce_single_enabled(preferred_item=item)
        if macro.item_type == "image" and macro.image_path and os.path.exists(macro.image_path):
            pix = QPixmap(macro.image_path).scaled(52, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            item.setIcon(self.NAME_COL, QIcon(pix))
            item.setToolTip(self.NAME_COL, macro.image_path)
        self.renumber_rows()
        self.data_changed.emit()

    def _normalize_completion_for_list(self):
        """목록 성격에 맞게 성공/실패 후 처리 값을 강제 정리한다."""
        old_blocked = self.blockSignals(True)
        try:
            for item in self.iter_macro_items():
                data = copy.deepcopy(item.data(self.NAME_COL, ROLE_DATA) or {})
                if not data:
                    continue
                if self.list_kind == "always":
                    data["after_run"] = "none"
                    data["target_item"] = ""
                    data["failure_after_run"] = "none"
                    data["failure_target_item"] = ""
                elif data.get("after_run") == "none":
                    # 메인에는 "아무것도 안 함" 옵션이 없으므로 우선 감지에서 넘어온 항목을 기본값으로 전환한다.
                    data["after_run"] = "next_step"
                    data["target_item"] = ""
                if self.list_kind == "sequence" and data.get("failure_after_run") == "none":
                    data["failure_after_run"] = "next_step"
                    data["failure_target_item"] = ""
                item.setData(self.NAME_COL, ROLE_DATA, data)
        finally:
            self.blockSignals(old_blocked)

    def dropEvent(self, event):
        source = event.source()
        super().dropEvent(event)
        # 메인/우선 감지 간 이동 시 해당 목록의 성공/실패 후 처리 규칙에 맞게 값을 정리한다.
        if isinstance(source, MacroTreeWidget) and source is not self:
            moved = self.currentItem()
            if moved is not None and not self._is_folder(moved):
                data = copy.deepcopy(moved.data(self.NAME_COL, ROLE_DATA) or {})
                if data:
                    if self.list_kind == "always":
                        data["after_run"] = "none"
                        data["target_item"] = ""
                        data["failure_after_run"] = "none"
                        data["failure_target_item"] = ""
                    elif self.list_kind == "sequence" and source.list_kind == "always":
                        data["after_run"] = "next_step"
                        data["target_item"] = ""
                        data["failure_after_run"] = "next_step"
                        data["failure_target_item"] = ""
                    parent = moved.parent()
                    data["folder"] = parent.text(self.NAME_COL) if parent and self._is_folder(parent) else ""
                    moved.setData(self.NAME_COL, ROLE_DATA, data)
            self._normalize_completion_for_list()
        # 다른 목록에서 드롭한 항목도 메인에서 하나만 체크되도록 한다.
        preferred = None
        if isinstance(source, MacroTreeWidget) and source is not self:
            moved = self.currentItem()
            if moved is not None and not self._is_folder(moved):
                preferred = moved
        self._enforce_single_enabled(preferred_item=preferred)
        self.expandAll()
        self.renumber_rows()
        self.data_changed.emit()
        self.current_macro_changed.emit()
        if isinstance(source, MacroTreeWidget) and source is not self:
            source.renumber_rows()
            source.data_changed.emit()
            source.current_macro_changed.emit()

    def rename_item(self, item: QTreeWidgetItem | None):
        if item is None:
            return
        current_name = item.text(self.NAME_COL).strip()
        title = "폴더 이름 변경" if self._is_folder(item) else "이름 변경"
        name, ok = QInputDialog.getText(self, title, "새 이름", QLineEdit.Normal, current_name)
        if not ok:
            return
        requested = (name or "").strip()
        if not requested:
            return
        final_name = self.unique_macro_name(requested, item)
        item.setText(self.NAME_COL, final_name)
        self.setCurrentItem(item)

    def keyPressEvent(self, event):
        item = self.currentItem()
        if event.key() == Qt.Key_F2 and item:
            self.rename_item(item)
            return
        if event.key() == Qt.Key_Delete and item:
            self._delete_item(item)
            return
        super().keyPressEvent(event)

    def _item_changed(self, item: QTreeWidgetItem, column: int):
        if column != self.NAME_COL:
            return
        if self._is_folder(item):
            requested = item.text(self.NAME_COL).strip() or "폴더"
            final_name = self.unique_macro_name(requested, item)
            if item.text(self.NAME_COL) != final_name:
                self.blockSignals(True)
                item.setText(self.NAME_COL, final_name)
                self.blockSignals(False)
            for j in range(item.childCount()):
                child = item.child(j)
                data = copy.deepcopy(child.data(self.NAME_COL, ROLE_DATA) or {})
                if data:
                    data["folder"] = final_name
                    child.setData(self.NAME_COL, ROLE_DATA, data)
            self.data_changed.emit()
            self.current_macro_changed.emit()
            return

        data = item.data(self.NAME_COL, ROLE_DATA)
        if isinstance(data, dict):
            data = copy.deepcopy(data)
            old_name = str(data.get("name", "")).strip()
            requested = item.text(self.NAME_COL).strip() or old_name or "새 항목"
            new_name = self.unique_macro_name(requested, item)
            if item.text(self.NAME_COL) != new_name:
                self.blockSignals(True)
                item.setText(self.NAME_COL, new_name)
                self.blockSignals(False)
            data["enabled"] = item.checkState(self.NAME_COL) == Qt.Checked
            if data["enabled"]:
                self._enforce_single_enabled(preferred_item=item)
            data["name"] = new_name
            parent = item.parent()
            data["folder"] = parent.text(self.NAME_COL) if parent and self._is_folder(parent) else ""
            item.setData(self.NAME_COL, ROLE_DATA, data)
            self.data_changed.emit()
            self.current_macro_changed.emit()

    def _double_clicked(self, item: QTreeWidgetItem, _column=1):
        if self._is_folder(item):
            item.setExpanded(not item.isExpanded())
            return
        data = item.data(self.NAME_COL, ROLE_DATA) or {}
        if data.get("item_type") == "image" and data.get("image_path") and os.path.exists(data.get("image_path")):
            viewer = ImageViewer(data["image_path"], self)
            viewer.exec()

    def _delete_item(self, item: QTreeWidgetItem):
        if item.parent():
            item.parent().removeChild(item)
        else:
            index = self.indexOfTopLevelItem(item)
            if index >= 0:
                self.takeTopLevelItem(index)
        self.renumber_rows()
        self.data_changed.emit()
        self.current_macro_changed.emit()

    def open_context_menu(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return
        self.setCurrentItem(item)
        menu = QMenu(self)
        rename = menu.addAction("이름 변경\tF2")
        if self._is_folder(item):
            menu.addSeparator()
            delete = menu.addAction("폴더 삭제\tDelete")
            chosen = menu.exec(self.viewport().mapToGlobal(pos))
            if chosen == rename:
                self.rename_item(item)
            elif chosen == delete:
                self._delete_item(item)
            return

        data = item.data(self.NAME_COL, ROLE_DATA) or {}
        view = None
        if data.get("item_type") == "image":
            view = menu.addAction("이미지 보기")
        menu.addSeparator()
        duplicate = menu.addAction("복제")
        delete = menu.addAction("삭제\tDelete")
        action = menu.exec(self.viewport().mapToGlobal(pos))
        if action == rename:
            self.rename_item(item)
        elif view is not None and action == view:
            self._double_clicked(item)
        elif action == duplicate:
            cloned = copy.deepcopy(data)
            cloned["id"] = MacroItem(name="tmp").id
            cloned["name"] = self.unique_macro_name(f"{cloned.get('name','항목')} 복사본")
            macro = MacroItem.from_dict(cloned)
            parent = item.parent()
            macro.folder = parent.text(self.NAME_COL) if parent and self._is_folder(parent) else ""
            new_item = self._make_macro_item(macro)
            if parent:
                parent.insertChild(parent.indexOfChild(item) + 1, new_item)
            else:
                self.insertTopLevelItem(self.indexOfTopLevelItem(item) + 1, new_item)
            self._enforce_single_enabled(preferred_item=new_item)
            self.setCurrentItem(new_item)
            self.renumber_rows()
            self.data_changed.emit()
        elif action == delete:
            self._delete_item(item)


# backwards-compatible type alias used by controller annotations
MacroListWidget = MacroTreeWidget


class AdbSettingsDialog(QDialog):
    def __init__(self, backend: AdbBackend, player_key: str, parent=None):
        super().__init__(parent)
        self.backend = backend
        self.player_key = player_key
        self.setWindowTitle("ADB 설정")
        self.resize(660, 280)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.mode = QComboBox()
        self.mode.addItem("자동 검색", "auto")
        self.mode.addItem("직접 지정", "manual")
        form.addRow("ADB 방식", self.mode)

        path_row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(r"예: C:\Android\platform-tools\adb.exe")
        self.browse_btn = QPushButton("찾아보기")
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.browse_btn)
        form.addRow("ADB 실행 파일", path_row)

        self.candidates = QComboBox()
        self.candidates.setMinimumWidth(460)
        self.search_btn = QPushButton("다시 검색")
        cand_row = QHBoxLayout()
        cand_row.addWidget(self.candidates, 1)
        cand_row.addWidget(self.search_btn)
        form.addRow("검색 결과", cand_row)
        layout.addLayout(form)

        self.info = QLabel(
            "자동 검색은 프로그램에 포함된 ADB → 실행 중인 앱플레이어 폴더 → 일반 설치 폴더 → PATH 순서로 찾습니다.\n"
            "배포 시 tools\\adb\\ 폴더에 platform-tools의 adb.exe와 관련 DLL을 함께 넣으면 자동으로 사용합니다."
        )
        self.info.setWordWrap(True)
        self.info.setObjectName("Muted")
        layout.addWidget(self.info)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept_settings)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.browse_btn.clicked.connect(self.browse)
        self.search_btn.clicked.connect(self.search)
        self.candidates.currentIndexChanged.connect(self.apply_candidate)
        self.mode.currentIndexChanged.connect(self.update_enabled)

        if backend.manual_adb_path:
            self.mode.setCurrentIndex(self.mode.findData("manual"))
            self.path_edit.setText(backend.manual_adb_path)
        else:
            self.mode.setCurrentIndex(self.mode.findData("auto"))
            if backend.adb_path:
                self.path_edit.setText(backend.adb_path)
        self.search()
        self.update_enabled()

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "adb.exe 선택", self.path_edit.text(), "ADB executable (adb.exe *.exe);;All files (*)")
        if path:
            self.mode.setCurrentIndex(self.mode.findData("manual"))
            self.path_edit.setText(path)

    def search(self):
        self.candidates.clear()
        candidates = self.backend.find_adb_candidates(self.player_key)
        for path, source in candidates:
            self.candidates.addItem(f"{source}  |  {path}", path)
        if candidates:
            self.candidates.setCurrentIndex(0)
            if self.mode.currentData() == "auto":
                self.path_edit.setText(candidates[0][0])
        else:
            self.candidates.addItem("검색된 ADB가 없습니다.", "")

    def apply_candidate(self, _index):
        path = self.candidates.currentData()
        if path and self.mode.currentData() == "auto":
            self.path_edit.setText(path)

    def update_enabled(self):
        manual = self.mode.currentData() == "manual"
        self.path_edit.setReadOnly(not manual)
        self.browse_btn.setEnabled(manual)

    def accept_settings(self):
        if self.mode.currentData() == "manual":
            path = self.path_edit.text().strip()
            if not path or not os.path.isfile(path):
                QMessageBox.warning(self, "ADB 설정", "유효한 adb.exe(또는 앱플레이어 ADB 실행 파일)를 지정하세요.")
                return
        self.accept()

    def result_settings(self) -> tuple[str, str]:
        return self.mode.currentData(), self.path_edit.text().strip()


class PlayerSettingsDialog(QDialog):
    """앱플레이어 종류와 ADB endpoint 선택 창."""
    def __init__(self, backend: AdbBackend, player_key: str = "auto", endpoint: str = "", parent=None):
        super().__init__(parent)
        self.backend = backend
        self._original_player = backend.player_key
        self.setWindowTitle("앱플 설정")
        self.resize(470, 190)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.player_combo = QComboBox()
        for key, label in AdbBackend.player_choices():
            self.player_combo.addItem(label, key)
        idx = self.player_combo.findData(player_key)
        self.player_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.device_combo = QComboBox()
        self.device_combo.setEditable(True)
        self.device_combo.setInsertPolicy(QComboBox.NoInsert)
        self.device_combo.setMinimumWidth(260)
        self.refresh_btn = QPushButton("새로고침")
        device_row = QHBoxLayout()
        device_row.setContentsMargins(0, 0, 0, 0)
        device_row.setSpacing(4)
        device_row.addWidget(self.device_combo, 1)
        device_row.addWidget(self.refresh_btn)
        form.addRow("앱플레이어", self.player_combo)
        form.addRow("연결 디바이스", device_row)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject_settings)
        layout.addWidget(buttons)
        self.player_combo.currentIndexChanged.connect(lambda *_: self.refresh_devices(silent=True))
        self.refresh_btn.clicked.connect(lambda: self.refresh_devices(silent=False))
        self.refresh_devices(silent=True, preserve_endpoint=endpoint)

    def selected_player_key(self) -> str:
        return str(self.player_combo.currentData() or "auto")

    def refresh_devices(self, silent=False, preserve_endpoint: str | None = None):
        current = preserve_endpoint if preserve_endpoint is not None else self.device_combo.currentText().strip()
        try:
            key = self.selected_player_key()
            self.backend.set_player(key)
            devices = self.backend.list_devices()
            presets = self.backend.suggested_endpoints(key)
            merged = []
            for endpoint in devices + presets:
                if endpoint and endpoint not in merged:
                    merged.append(endpoint)
            self.device_combo.blockSignals(True)
            self.device_combo.clear()
            self.device_combo.addItems(merged)
            if current:
                if current not in merged:
                    self.device_combo.addItem(current)
                self.device_combo.setCurrentText(current)
            elif merged:
                self.device_combo.setCurrentIndex(0)
            self.device_combo.blockSignals(False)
            if not silent:
                QMessageBox.information(self, "앱플 설정", f"연결된 디바이스 {len(devices)}개 / 후보 {len(merged)}개를 찾았습니다.")
        except Exception as exc:
            if current:
                self.device_combo.setCurrentText(current)
            if not silent:
                QMessageBox.warning(self, "앱플 설정", str(exc))

    def reject_settings(self):
        self.backend.set_player(self._original_player)
        self.reject()

    def result_settings(self) -> tuple[str, str]:
        return self.selected_player_key(), self.device_combo.currentText().strip()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CS Image Macro")
        self.backend = AdbBackend()
        self.settings = QSettings("CSImageMacro", "CS Image Macro")
        self.engine: MacroEngineThread | None = None
        self.project_path: str | None = None
        self.project_folder: str | None = None
        self.log_window = LogWindow(self)
        self._updating_properties = False
        self._copied_action: MacroAction | None = None
        self.player_key: str = "auto"
        self.device_endpoint: str = ""
        self._build_ui()
        self._apply_style()
        self._load_app_settings()
        self.refresh_devices(silent=True)
        self._resize_to_minimum()

    def _resize_to_minimum(self):
        """Start the main window at the smallest usable size defined by the UI."""
        hint = self.minimumSizeHint()
        form_min = self.form.minimumSize() if hasattr(self, "form") else QSize(680, 650)
        width = max(hint.width(), form_min.width())
        height = max(hint.height(), form_min.height())
        self.resize(width, height)

    def _build_ui(self):
        ui_path = Path(__file__).resolve().parent / "ui" / "main_window.ui"
        if not ui_path.exists():
            raise RuntimeError(f"UI 파일을 찾을 수 없습니다: {ui_path}")

        loader = QUiLoader()
        loader.registerCustomWidget(MacroTreeWidget)
        loader.registerCustomWidget(ActionListWidget)
        ui_file = QFile(str(ui_path))
        if not ui_file.open(QIODevice.ReadOnly):
            raise RuntimeError(f"UI 파일을 열 수 없습니다: {ui_path}")
        try:
            form = loader.load(ui_file, self)
        finally:
            ui_file.close()
        if form is None:
            raise RuntimeError(f"UI 파일 로드 실패: {loader.errorString()}")

        self.form = form
        self.setCentralWidget(form)

        def w(cls, name):
            obj = form.findChild(cls, name)
            if obj is None:
                raise RuntimeError(f"UI 위젯 누락: {name}")
            return obj

        self.connect_btn = w(QPushButton, "connectButton")
        self.player_settings_btn = w(QPushButton, "playerSettingsButton")
        self.adb_btn = w(QPushButton, "adbButton")

        self.start_btn = w(QPushButton, "startButton")
        self.pause_btn = w(QPushButton, "pauseButton")
        self.stop_btn = w(QPushButton, "stopButton")
        self.capture_btn = w(QPushButton, "captureButton")
        self.new_btn = w(QPushButton, "newButton")
        self.save_btn = w(QPushButton, "saveButton")
        self.load_btn = w(QPushButton, "loadButton")
        self.log_btn = w(QPushButton, "logButton")
        self.help_btn = w(QPushButton, "helpButton")
        self.project_label = None

        self.body_splitter = w(QSplitter, "bodySplitter")
        self.sequence_list = w(MacroTreeWidget, "sequenceList")
        self.always_list = w(MacroTreeWidget, "alwaysList")
        self.seq_add_empty = w(QPushButton, "seqAddEmptyButton")
        self.seq_add_folder = w(QPushButton, "seqAddFolderButton")
        self.always_add_empty = w(QPushButton, "alwaysAddEmptyButton")
        self.always_add_folder = w(QPushButton, "alwaysAddFolderButton")
        self.sequence_list.name_available_callback = self.is_macro_name_available
        self.always_list.name_available_callback = self.is_macro_name_available
        self.sequence_list.list_kind = "sequence"
        self.always_list.list_kind = "always"

        self.selection_label = w(QLabel, "selectionLabel")
        self.action_add = w(QPushButton, "actionAddButton")
        self.action_edit = w(QPushButton, "actionEditButton")
        self.action_copy = w(QPushButton, "actionCopyButton")
        self.action_del = w(QPushButton, "actionDeleteButton")
        self.action_list = w(ActionListWidget, "actionList")

        self.retry_interval_spin = w(QSpinBox, "retryIntervalSpin")
        self.retry_interval_label = w(QLabel, "retryIntervalLabel")
        self.max_retries_spin = w(QSpinBox, "maxRetriesSpin")
        self.max_retries_label = w(QLabel, "maxRetriesLabel")
        self.threshold_spin = w(QLineEdit, "thresholdSpin")
        self.roi_edit = w(QLineEdit, "roiEdit")
        self.roi_input_btn = w(QPushButton, "roiInputButton")
        self.roi_select_btn = w(QPushButton, "roiSelectButton")
        self.after_run_combo = w(QComboBox, "afterRunCombo")
        self.target_item_combo = w(QComboBox, "targetItemCombo")
        self.after_run_label = w(QLabel, "afterRunLabel")
        self.target_item_label = w(QLabel, "targetItemLabel")
        self.failure_after_run_combo = w(QComboBox, "failureAfterRunCombo")
        self.failure_target_item_combo = w(QComboBox, "failureTargetItemCombo")
        self.failure_after_run_label = w(QLabel, "failureAfterRunLabel")
        self.failure_target_item_label = w(QLabel, "failureTargetItemLabel")

        # 숫자 입력 필드는 키보드 입력 중심으로 사용하고 +/- 스핀 버튼은 숨긴다.
        self.retry_interval_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.max_retries_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        threshold_validator = QDoubleValidator(0.5, 1.0, 6, self)
        threshold_validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        self.threshold_spin.setValidator(threshold_validator)

        # 앱플레이어와 연결 디바이스는 "앱플 설정" 창에서 편집한다.
        misc_layout = form.findChild(QGridLayout, "miscLayout")
        if misc_layout is not None:
            misc_layout.setColumnStretch(1, 1)
        self.after_run_combo.clear()
        self.after_run_combo.addItem("다음 단계로 이동", "next_step")
        self.after_run_combo.addItem("대상 이미지로 이동", "target_image")
        self.after_run_combo.setCurrentIndex(self.after_run_combo.findData("next_step"))

        self.failure_after_run_combo.clear()
        self.failure_after_run_combo.addItem("다음 단계로 이동", "next_step")
        self.failure_after_run_combo.addItem("대상 이미지로 이동", "target_image")
        self.failure_after_run_combo.setCurrentIndex(self.failure_after_run_combo.findData("next_step"))

        for combo in (self.target_item_combo, self.failure_target_item_combo):
            combo.setInsertPolicy(QComboBox.NoInsert)
            if combo.completer() is not None:
                combo.completer().setCaseSensitivity(Qt.CaseInsensitive)
                combo.completer().setFilterMode(Qt.MatchContains)
                combo.completer().setCompletionMode(QCompleter.PopupCompletion)

        # 연결 바와 하단 액션 바는 높이를 고정하고, 창 높이 변경은 body 영역에서만 흡수한다.
        for object_name in (
            "appPlayerTitle", "connectButton", "playerSettingsButton", "adbButton",
            "startButton", "pauseButton", "stopButton", "captureButton",
            "newButton", "saveButton", "loadButton", "logButton", "helpButton",
        ):
            obj = form.findChild(QWidget, object_name)
            if obj is not None:
                if isinstance(obj, QPushButton):
                    obj.setMinimumHeight(26)
                    obj.setMaximumHeight(26)
                else:
                    obj.setMinimumHeight(28)
                    obj.setMaximumHeight(28)

        # root 순서: topConnection / body / 5px spacer / topAction
        root_layout = form.layout()
        if root_layout is not None and root_layout.count() >= 4:
            root_layout.setStretch(0, 0)
            root_layout.setStretch(1, 1)
            root_layout.setStretch(2, 0)
            root_layout.setStretch(3, 0)

        self.body_splitter.setSizes([280, 380])
        self.body_splitter.setStretchFactor(0, 0)
        self.body_splitter.setStretchFactor(1, 1)

        # signals
        self.connect_btn.clicked.connect(self.connect_device)
        self.player_settings_btn.clicked.connect(self.show_player_settings)
        self.adb_btn.clicked.connect(self.show_adb_settings)
        self.start_btn.clicked.connect(self.start_macro)
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.stop_btn.clicked.connect(self.stop_macro)
        self.capture_btn.clicked.connect(lambda: self.capture_into_list(self.sequence_list))
        self.new_btn.clicked.connect(self.new_macro)
        self.save_btn.clicked.connect(self.save_project)
        self.load_btn.clicked.connect(self.load_project)
        self.log_btn.clicked.connect(self.show_log)
        self.help_btn.clicked.connect(self.show_help)

        self.seq_add_empty.clicked.connect(lambda: self.add_empty(self.sequence_list))
        self.seq_add_folder.clicked.connect(lambda: self.add_folder(self.sequence_list))
        self.always_add_empty.clicked.connect(lambda: self.add_empty(self.always_list))
        self.always_add_folder.clicked.connect(lambda: self.add_folder(self.always_list))

        for lst in (self.sequence_list, self.always_list):
            lst.current_macro_changed.connect(lambda l=lst: self.on_selection_changed(l))
            lst.data_changed.connect(self.mark_dirty)
        self.sequence_list.data_changed.connect(self.refresh_target_item_options)

        self.action_add.clicked.connect(self.add_action)
        self.action_edit.clicked.connect(self.edit_action)
        self.action_copy.clicked.connect(self.copy_action)
        self.action_del.clicked.connect(self.delete_action)
        self.action_list.edit_requested.connect(self.edit_action)
        self.action_list.copy_requested.connect(self.copy_action)
        self.action_list.paste_requested.connect(self.paste_action)
        self.action_list.delete_requested.connect(self.delete_action)
        self.action_list.order_changed.connect(self.apply_action_order)

        # 다른 이미지를 선택한 직후 포커스가 트리에 있어도 Ctrl+V가 동작하도록
        # 창 범위 붙여넣기 단축키를 둔다. 텍스트 입력 필드에서는 일반 붙여넣기를 우선한다.
        self.action_paste_shortcut = QShortcut(QKeySequence.Paste, self)
        self.action_paste_shortcut.setContext(Qt.WindowShortcut)
        self.action_paste_shortcut.activated.connect(self.paste_action_shortcut)

        self.retry_interval_spin.valueChanged.connect(self.save_properties)
        self.max_retries_spin.valueChanged.connect(self.save_properties)
        self.threshold_spin.editingFinished.connect(self.save_threshold_text)
        self.after_run_combo.currentIndexChanged.connect(self.on_after_run_changed)
        self.failure_after_run_combo.currentIndexChanged.connect(self.on_after_run_changed)
        self.target_item_combo.currentIndexChanged.connect(self.save_properties)
        self.failure_target_item_combo.currentIndexChanged.connect(self.save_properties)
        if self.target_item_combo.lineEdit() is not None:
            self.target_item_combo.lineEdit().editingFinished.connect(self.save_properties)
        if self.failure_target_item_combo.lineEdit() is not None:
            self.failure_target_item_combo.lineEdit().editingFinished.connect(self.save_properties)
        self.roi_edit.editingFinished.connect(self.save_roi_text)
        self.roi_input_btn.clicked.connect(self.input_roi_numbers)
        self.roi_select_btn.clicked.connect(self.select_roi)

        self.pause_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self.update_after_run_controls()

    def _apply_style(self):
        # Main layout/style lives in ui/main_window.ui so it can be edited in Qt Designer.
        if hasattr(self, "form") and self.form.styleSheet():
            self.setStyleSheet(self.form.styleSheet())

    def active_list(self) -> MacroListWidget | None:
        if self.sequence_list.hasFocus() or self.sequence_list.currentItem() is not None and self.sequence_list.currentItem().isSelected():
            return self.sequence_list
        if self.always_list.hasFocus() or self.always_list.currentItem() is not None and self.always_list.currentItem().isSelected():
            return self.always_list
        return None

    def on_selection_changed(self, source: MacroListWidget):
        if source.currentItem() is not None:
            other = self.always_list if source is self.sequence_list else self.sequence_list
            if other.currentItem() is not None:
                other.blockSignals(True); other.clearSelection(); other.setCurrentItem(None); other.blockSignals(False)
        self.load_properties()

    def current_macro_and_list(self):
        if self.sequence_list.currentItem() is not None:
            return self.sequence_list.current_macro(), self.sequence_list
        if self.always_list.currentItem() is not None:
            return self.always_list.current_macro(), self.always_list
        return None, None

    def is_macro_name_available(self, source_list: MacroListWidget, exclude_item: QTreeWidgetItem | None, name: str) -> bool:
        key = (name or "").strip().casefold()
        if not key:
            return False

        # 트리 간 Drag&Drop 중에는 Qt가 같은 매크로를 아주 잠깐 양쪽 트리에
        # 동시에 보이게 할 수 있다. 객체 주소가 달라도 같은 id면 이동 중인
        # 동일 항목이므로 이름 중복으로 판단하지 않는다.
        exclude_id = ""
        if exclude_item is not None and not source_list._is_folder(exclude_item):
            exclude_data = exclude_item.data(MacroTreeWidget.NAME_COL, ROLE_DATA) or {}
            exclude_id = str(exclude_data.get("id", ""))

        def is_same_macro(item: QTreeWidgetItem) -> bool:
            if item is exclude_item:
                return True
            if not exclude_id:
                return False
            data = item.data(MacroTreeWidget.NAME_COL, ROLE_DATA) or {}
            return str(data.get("id", "")) == exclude_id

        for lst in (self.sequence_list, self.always_list):
            for i in range(lst.topLevelItemCount()):
                top = lst.topLevelItem(i)
                if not is_same_macro(top):
                    if top.text(MacroTreeWidget.NAME_COL).strip().casefold() == key:
                        return False
                if lst._is_folder(top):
                    for j in range(top.childCount()):
                        child = top.child(j)
                        if is_same_macro(child):
                            continue
                        if child.text(MacroTreeWidget.NAME_COL).strip().casefold() == key:
                            return False
        return True

    def normalize_all_names(self):
        used: set[str] = set()
        for tree in (self.sequence_list, self.always_list):
            old_blocked = tree.blockSignals(True)
            try:
                for i in range(tree.topLevelItemCount()):
                    top = tree.topLevelItem(i)
                    visual_items = [top]
                    if tree._is_folder(top):
                        visual_items.extend(top.child(j) for j in range(top.childCount()))
                    for item in visual_items:
                        base = item.text(MacroTreeWidget.NAME_COL).strip() or ("폴더" if tree._is_folder(item) else "새 항목")
                        candidate = base
                        n = 2
                        while candidate.casefold() in used:
                            candidate = f"{base}_{n}"
                            n += 1
                        used.add(candidate.casefold())
                        item.setText(MacroTreeWidget.NAME_COL, candidate)
                        if not tree._is_folder(item):
                            data = copy.deepcopy(item.data(MacroTreeWidget.NAME_COL, ROLE_DATA) or {})
                            if data:
                                data["name"] = candidate
                                item.setData(MacroTreeWidget.NAME_COL, ROLE_DATA, data)
                for i in range(tree.topLevelItemCount()):
                    folder = tree.topLevelItem(i)
                    if tree._is_folder(folder):
                        folder_name = folder.text(MacroTreeWidget.NAME_COL)
                        for j in range(folder.childCount()):
                            child = folder.child(j)
                            data = copy.deepcopy(child.data(MacroTreeWidget.NAME_COL, ROLE_DATA) or {})
                            if data:
                                data["folder"] = folder_name
                                child.setData(MacroTreeWidget.NAME_COL, ROLE_DATA, data)
                tree.renumber_rows()
            finally:
                tree.blockSignals(old_blocked)

    def refresh_target_item_options(self):
        if not hasattr(self, "target_item_combo"):
            return
        values = []
        seen = set()
        for macro in self.sequence_list.macros():
            if macro.item_type != "image":
                continue
            value = (macro.name or "").strip()
            key = value.casefold()
            if value and key not in seen:
                seen.add(key)
                values.append(value)

        for combo in (self.target_item_combo, self.failure_target_item_combo):
            current = combo.currentText().strip()
            combo.blockSignals(True)
            try:
                combo.clear()
                combo.addItem("")
                combo.addItems(values)
                combo.setCurrentText(current)
                if combo.lineEdit() is not None:
                    combo.lineEdit().setPlaceholderText("메인 이미지 이름 검색")
                completer = combo.completer()
                if completer is not None:
                    completer.setCaseSensitivity(Qt.CaseInsensitive)
                    completer.setFilterMode(Qt.MatchContains)
                    completer.setCompletionMode(QCompleter.PopupCompletion)
            finally:
                combo.blockSignals(False)

    def on_after_run_changed(self, *_):
        if self._updating_properties:
            return
        self.update_after_run_controls()
        self.save_properties()

    def update_after_run_controls(self):
        macro, lst = self.current_macro_and_list()
        is_main = macro is not None and lst is self.sequence_list
        success_target_mode = is_main and self.after_run_combo.currentData() == "target_image"
        failure_target_mode = is_main and self.failure_after_run_combo.currentData() == "target_image"
        self.target_item_combo.setEnabled(success_target_mode)
        self.target_item_label.setEnabled(success_target_mode)
        self.failure_target_item_combo.setEnabled(failure_target_mode)
        self.failure_target_item_label.setEnabled(failure_target_mode)

    def _load_app_settings(self):
        self.player_key = str(self.settings.value("player/type", "auto") or "auto")
        if self.player_key not in AdbBackend.PLAYER_LABELS:
            self.player_key = "auto"
        self.device_endpoint = str(self.settings.value("player/endpoint", "") or "")
        self.backend.set_player(self.player_key)
        mode = self.settings.value("adb/mode", "auto")
        path = self.settings.value("adb/path", "")
        if mode == "manual" and path and os.path.isfile(path):
            try:
                self.backend.set_manual_adb_path(path)
            except Exception:
                self.backend.set_manual_adb_path(None)
        else:
            self.backend.set_manual_adb_path(None)
        self.update_adb_status()

    def update_adb_status(self):
        self.adb_btn.setToolTip(self.backend.adb_status())

    def show_player_settings(self):
        dlg = PlayerSettingsDialog(self.backend, self.player_key, self.device_endpoint, self)
        if dlg.exec() != QDialog.Accepted:
            self.backend.set_player(self.player_key)
            return
        self.player_key, self.device_endpoint = dlg.result_settings()
        self.backend.set_player(self.player_key)
        self.settings.setValue("player/type", self.player_key)
        self.settings.setValue("player/endpoint", self.device_endpoint)
        self.update_adb_status()
        self.write_log(f"[INFO] 앱플 설정: {AdbBackend.PLAYER_LABELS.get(self.player_key, self.player_key)} / {self.device_endpoint or '(미지정)'}")

    def show_adb_settings(self):
        self.backend.set_player(self.selected_player_key())
        dlg = AdbSettingsDialog(self.backend, self.selected_player_key(), self)
        if dlg.exec() != QDialog.Accepted:
            return
        mode, path = dlg.result_settings()
        try:
            if mode == "manual":
                self.backend.set_manual_adb_path(path)
                self.settings.setValue("adb/mode", "manual")
                self.settings.setValue("adb/path", path)
            else:
                self.backend.set_manual_adb_path(None)
                self.backend.set_player(self.selected_player_key())
                self.settings.setValue("adb/mode", "auto")
                self.settings.remove("adb/path")
            self.update_adb_status()
            self.refresh_devices(silent=True)
            self.write_log(f"[INFO] ADB 설정: {self.backend.adb_status()}")
        except Exception as exc:
            QMessageBox.critical(self, "ADB 설정", str(exc))

    def selected_player_key(self) -> str:
        return self.player_key or "auto"

    def refresh_devices(self, silent=False):
        try:
            self.backend.set_player(self.selected_player_key())
            devices = self.backend.list_devices()
            self.update_adb_status()
            presets = self.backend.suggested_endpoints(self.selected_player_key())
            merged = []
            for endpoint in devices + presets:
                if endpoint and endpoint not in merged:
                    merged.append(endpoint)
            if not self.device_endpoint and merged:
                self.device_endpoint = merged[0]
            if not silent:
                player_name = AdbBackend.PLAYER_LABELS.get(self.selected_player_key(), self.selected_player_key())
                self.write_log(f"[INFO] {player_name} endpoint 후보 {len(merged)}개 (연결된 디바이스 {len(devices)}개)")
            return merged
        except Exception as exc:
            self.update_adb_status()
            if not silent:
                QMessageBox.warning(self, "ADB", str(exc))
            return []

    def connect_device(self):
        if not self.device_endpoint:
            self.refresh_devices(silent=True)
        endpoint = self.device_endpoint.strip()
        player_name = AdbBackend.PLAYER_LABELS.get(self.selected_player_key(), self.selected_player_key())
        try:
            self.backend.set_player(self.selected_player_key())
            device = self.backend.connect(endpoint)
            self.device_endpoint = device.serial
            self.settings.setValue("player/type", self.player_key)
            self.settings.setValue("player/endpoint", self.device_endpoint)
            self.update_adb_status()
            self.write_log(f"[INFO] {player_name} 연결 완료: {device.serial}")
            QMessageBox.information(self, "연결", f"앱플레이어: {player_name}\n연결되었습니다.\n{device.serial}")
        except Exception as exc:
            QMessageBox.critical(self, "연결 실패", str(exc))

    def update_project_label(self):
        # 파일 경로는 창 제목으로만 표시하고 topAction 영역에는 별도 텍스트를 두지 않는다.
        return

    def _choose_project_file(self) -> bool:
        start_dir = self.project_folder or self.settings.value("project/last_folder", "") or os.getcwd()
        default_name = datetime.now().strftime("macro_%Y%m%d_%H%M%S.imacro")
        default_path = str(Path(start_dir) / default_name)
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "새 매크로 파일 저장",
            default_path,
            "Image Macro (*.imacro);;JSON (*.json)",
        )
        if not path:
            return False
        suffix = Path(path).suffix.lower()
        if not suffix:
            path += ".imacro"
        self.project_path = os.path.abspath(path)
        self.project_folder = str(Path(self.project_path).resolve().parent)
        os.makedirs(self.project_folder, exist_ok=True)
        self.settings.setValue("project/last_folder", self.project_folder)
        self.update_project_label()
        return True

    def ensure_project_folder(self) -> bool:
        if self.project_path and self.project_folder and os.path.isdir(self.project_folder):
            return True
        return self._choose_project_file()

    def new_macro(self):
        if self.engine and self.engine.isRunning():
            QMessageBox.warning(self, "새 매크로", "실행 중인 매크로를 먼저 정지하세요.")
            return
        if self.sequence_list.count() or self.always_list.count():
            answer = QMessageBox.question(
                self,
                "새 매크로",
                "현재 목록을 비우고 새 매크로를 시작합니다.\n필요한 내용은 먼저 저장했는지 확인하세요.\n\n계속할까요?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        previous_path = self.project_path
        previous_folder = self.project_folder
        if not self._choose_project_file():
            return
        if os.path.exists(self.project_path):
            answer = QMessageBox.question(
                self,
                "매크로 파일 존재",
                f"같은 이름의 파일이 이미 있습니다. 덮어쓸까요?\n\n{self.project_path}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                self.project_path = previous_path
                self.project_folder = previous_folder
                self.update_project_label()
                return
        self.sequence_list.clear()
        self.always_list.clear()
        self.load_properties()
        self.setWindowTitle(f"CS Image Macro - {Path(self.project_path).name}")
        self.save_project(silent=True)
        self.statusBar().showMessage(f"새 매크로 파일: {self.project_path}", 4000)

    @staticmethod
    def _safe_file_stem(name: str) -> str:
        stem = Path(name.strip()).stem
        stem = re.sub(r'[<>:"/\\|?*]+', "_", stem).strip().rstrip(".")
        return stem or "img"

    def _unique_path_in_project(self, filename: str) -> str:
        assert self.project_folder
        base = Path(filename)
        stem = self._safe_file_stem(base.name)
        suffix = base.suffix.lower() or ".png"
        candidate = Path(self.project_folder) / f"{stem}{suffix}"
        index = 1
        while candidate.exists():
            candidate = Path(self.project_folder) / f"{stem}_{index}{suffix}"
            index += 1
        return str(candidate)

    def _copy_image_into_project(self, source_path: str) -> str:
        if not self.ensure_project_folder():
            return ""
        source = Path(source_path).resolve()
        folder = Path(self.project_folder).resolve()
        try:
            source.relative_to(folder)
            return str(source)
        except ValueError:
            pass
        dest = self._unique_path_in_project(source.name)
        shutil.copy2(str(source), dest)
        return os.path.abspath(dest)

    def _localize_all_images(self):
        if not self.project_folder:
            return
        for lst in (self.sequence_list, self.always_list):
            for item in lst.iter_macro_items():
                data = copy.deepcopy(item.data(MacroTreeWidget.NAME_COL, ROLE_DATA) or {})
                if data.get("item_type") != "image" or not data.get("image_path"):
                    continue
                source = data["image_path"]
                if not os.path.exists(source):
                    continue
                localized = self._copy_image_into_project(source)
                if localized and localized != source:
                    data["image_path"] = localized
                    item.setData(MacroTreeWidget.NAME_COL, ROLE_DATA, data)
                    if os.path.exists(localized):
                        pix = QPixmap(localized).scaled(52, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                        item.setIcon(MacroTreeWidget.NAME_COL, QIcon(pix))
                        item.setToolTip(MacroTreeWidget.NAME_COL, localized)

    def add_image_from_file(self, target: MacroListWidget):
        if not self.ensure_project_folder():
            return
        path, _ = QFileDialog.getOpenFileName(self, "이미지 추가", "", "Images (*.png *.jpg *.jpeg *.bmp)")
        if not path:
            return
        local_path = self._copy_image_into_project(path)
        if not local_path:
            return
        macro = MacroItem(name=Path(local_path).stem, item_type="image", image_path=local_path, actions=[MacroAction("click_center", {}), MacroAction("wait", {"duration_ms": 200})], after_run=("next_step" if target is self.sequence_list else "none"))
        item = target.add_macro(macro, folder=target.current_folder_name())
        target.setCurrentItem(item)
        self.save_project(silent=True)

    def capture_into_list(self, target: MacroListWidget):
        if not self.ensure_project_folder():
            return
        try:
            screen = self.backend.screencap()
        except Exception as exc:
            QMessageBox.warning(self, "화면 캡처", f"먼저 ADB 디바이스에 연결하세요.\n\n{exc}")
            return
        dialog = RegionDialog(screen, "부분 이미지 캡처", self)
        if dialog.exec() != QDialog.Accepted:
            return
        x, y, w, h = dialog.result_rect
        crop = screen[y:y+h, x:x+w]

        default_name = datetime.now().strftime("img_%Y%m%d_%H%M%S")
        name, ok = QInputDialog.getText(
            self,
            "캡처 이미지 이름",
            f"파일 이름\n저장 폴더: {self.project_folder}",
            QLineEdit.Normal,
            default_name,
        )
        if not ok:
            return
        stem = self._safe_file_stem(name or default_name)
        path = self._unique_path_in_project(f"{stem}.png")
        if not imwrite_unicode(path, crop):
            QMessageBox.critical(self, "이미지 저장 실패", f"이미지를 저장하지 못했습니다.\n{path}")
            return

        # 캡처 좌표를 이미지별 기본 검색 범위(ROI)로 저장한다.
        macro = MacroItem(
            name=Path(path).stem,
            item_type="image",
            image_path=os.path.abspath(path),
            roi=(x, y, w, h),
            actions=[MacroAction("click_center", {}), MacroAction("wait", {"duration_ms": 200})],
            after_run=("next_step" if target is self.sequence_list else "none"),
        )
        item = target.add_macro(macro, folder=target.current_folder_name())
        target.setCurrentItem(item)
        self.save_project(silent=True)
        self.statusBar().showMessage(f"캡처 저장: {path} / ROI=({x}, {y}, {w}, {h})", 5000)

    def add_empty(self, target: MacroListWidget):
        if not self.ensure_project_folder():
            return
        # 빈 항목은 이미지 판정 없이 즉시 성공하는 단계다.
        # 기본 액션을 짧은 대기로 두어 생성 즉시 실제 실행 동작이 보이고,
        # 메인 목록에서는 대기 후 다음 단계로 정상 진행한다.
        macro = MacroItem(
            name="빈 항목",
            item_type="empty",
            image_path="",
            actions=[MacroAction("wait", {"duration_ms": 500})],
            after_run=("next_step" if target is self.sequence_list else "none"),
        )
        folder_name = target.current_folder_name()
        item = target.add_macro(macro, folder=folder_name)
        target.setCurrentItem(item)
        self.mark_dirty()
        self.save_project(silent=True)
        self.statusBar().showMessage("빈 항목 추가됨 — 이미지 확인 없이 500ms 대기 후 다음 액션/단계로 진행합니다.", 4000)

    def add_folder(self, target: MacroListWidget):
        if not self.ensure_project_folder():
            return
        default_name = target._unique_folder_name("새 폴더")
        name, ok = QInputDialog.getText(self, "폴더 추가", "폴더 이름", QLineEdit.Normal, default_name)
        if not ok:
            return
        name = (name or "").strip()
        if not name:
            name = default_name
        # 같은 이름이 이미 있으면 트리 쪽에서 안전하게 고유 이름으로 보정한다.
        item = target.add_folder(name, edit=False)
        target.setCurrentItem(item)
        self.mark_dirty()
        self.save_project(silent=True)
        self.statusBar().showMessage(f"폴더 추가됨: {item.text(MacroTreeWidget.NAME_COL)}", 3000)

    def _roi_to_text(self, roi) -> str:
        if not roi:
            return ""
        x, y, w, h = roi
        return f"{int(x)},{int(y)},{int(w)},{int(h)}"

    def _parse_roi_text(self, text: str, show_error: bool = False):
        value = (text or "").strip()
        if not value:
            return None
        parts = [part.strip() for part in value.split(",")]
        if len(parts) != 4:
            if show_error:
                QMessageBox.warning(self, "검색 범위", "검색 범위는 X,Y,W,H 형식으로 입력하세요.\n예: 100,200,300,80")
            return False
        try:
            x, y, w, h = [int(part) for part in parts]
        except ValueError:
            if show_error:
                QMessageBox.warning(self, "검색 범위", "검색 범위에는 숫자만 입력하세요.")
            return False
        if min(x, y) < 0 or w <= 0 or h <= 0:
            if show_error:
                QMessageBox.warning(self, "검색 범위", "X/Y는 0 이상, W/H는 1 이상이어야 합니다.")
            return False
        return (x, y, w, h)

    def load_properties(self):
        macro, lst = self.current_macro_and_list()
        self._updating_properties = True
        try:
            if macro is None:
                self.selection_label.setText("선택된 항목 없음")
                self.action_list.clear()
                self.refresh_target_item_options()
                self.target_item_combo.setCurrentText("")
                self.failure_target_item_combo.setCurrentText("")
                self.roi_edit.setText("")
                self.set_property_enabled(False)
                return
            self.selection_label.setText(macro.name)
            self.retry_interval_spin.setValue(max(0, int(macro.retry_interval_ms)))
            self.max_retries_spin.setValue(max(-1, int(macro.max_retries)))
            self.threshold_spin.setText(self._format_decimal(macro.threshold))
            self.roi_edit.setText(self._roi_to_text(macro.roi))
            if lst is self.sequence_list:
                mode_index = self.after_run_combo.findData(macro.after_run or "next_step")
                fallback_index = self.after_run_combo.findData("next_step")
                self.after_run_combo.setCurrentIndex(mode_index if mode_index >= 0 else fallback_index)
                self.after_run_combo.setPlaceholderText("")

                failure_mode_index = self.failure_after_run_combo.findData(macro.failure_after_run or "next_step")
                failure_fallback_index = self.failure_after_run_combo.findData("next_step")
                self.failure_after_run_combo.setCurrentIndex(
                    failure_mode_index if failure_mode_index >= 0 else failure_fallback_index
                )
                self.failure_after_run_combo.setPlaceholderText("")
            else:
                # 우선 감지는 액션 완료/실패 후 메인 포인터를 변경하지 않는다.
                macro.after_run = "none"
                macro.target_item = ""
                macro.failure_after_run = "none"
                macro.failure_target_item = ""
                self.after_run_combo.setCurrentIndex(-1)
                self.after_run_combo.setPlaceholderText("아무것도 안 함")
                self.failure_after_run_combo.setCurrentIndex(-1)
                self.failure_after_run_combo.setPlaceholderText("아무것도 안 함")
            self.refresh_target_item_options()
            self.target_item_combo.setCurrentText(macro.target_item or "")
            self.failure_target_item_combo.setCurrentText(macro.failure_target_item or "")
            self.render_actions(macro.actions)
            self.set_property_enabled(
                True,
                image=(macro.item_type == "image"),
                sequence=(lst is self.sequence_list),
            )
            self.update_after_run_controls()
        finally:
            self._updating_properties = False

    def set_property_enabled(self, enabled: bool, image: bool = True, sequence: bool = False):
        for widget in (self.action_add, self.action_edit, self.action_copy, self.action_del):
            widget.setEnabled(enabled)
        for widget in (
            self.retry_interval_spin,
            self.retry_interval_label,
            self.max_retries_spin,
            self.max_retries_label,
            self.threshold_spin,
            self.roi_edit,
            self.roi_input_btn,
            self.roi_select_btn,
        ):
            widget.setEnabled(enabled and image)
        self.after_run_combo.setEnabled(enabled and sequence)
        self.after_run_label.setEnabled(enabled and sequence)
        self.failure_after_run_combo.setEnabled(enabled and sequence)
        self.failure_after_run_label.setEnabled(enabled and sequence)
        success_target_mode = enabled and sequence and self.after_run_combo.currentData() == "target_image"
        failure_target_mode = enabled and sequence and self.failure_after_run_combo.currentData() == "target_image"
        self.target_item_combo.setEnabled(success_target_mode)
        self.target_item_label.setEnabled(success_target_mode)
        self.failure_target_item_combo.setEnabled(failure_target_mode)
        self.failure_target_item_label.setEnabled(failure_target_mode)

    @staticmethod
    def _format_decimal(value: float) -> str:
        text = f"{float(value):.6f}".rstrip("0").rstrip(".")
        return text or "0"

    def save_threshold_text(self):
        if self._updating_properties:
            return
        macro, _ = self.current_macro_and_list()
        if macro is None:
            return
        text = self.threshold_spin.text().strip()
        try:
            value = float(text)
        except ValueError:
            value = macro.threshold
        if not 0.5 <= value <= 1.0:
            value = macro.threshold
        self._updating_properties = True
        try:
            # QLineEdit로 직접 입력받아 소수 입력 중 0이 자동으로 붙는 QDoubleSpinBox 동작을 피한다.
            self.threshold_spin.setText(self._format_decimal(value))
        finally:
            self._updating_properties = False
        self.save_properties()

    def save_roi_text(self):
        if self._updating_properties:
            return
        macro, lst = self.current_macro_and_list()
        if macro is None or lst is None or macro.item_type != "image":
            return
        parsed = self._parse_roi_text(self.roi_edit.text(), show_error=True)
        if parsed is False:
            self._updating_properties = True
            try:
                self.roi_edit.setText(self._roi_to_text(macro.roi))
            finally:
                self._updating_properties = False
            return
        macro.roi = parsed
        lst.update_current_macro(macro)
        self.mark_dirty()

    def save_properties(self, *_):
        if self._updating_properties:
            return
        macro, lst = self.current_macro_and_list()
        if macro is None or lst is None:
            return
        try:
            threshold = float(self.threshold_spin.text().strip())
        except ValueError:
            threshold = macro.threshold
        if 0.5 <= threshold <= 1.0:
            macro.threshold = threshold
        if macro.item_type == "image":
            macro.retry_interval_ms = max(0, int(self.retry_interval_spin.value()))
            macro.max_retries = max(-1, int(self.max_retries_spin.value()))
            parsed = self._parse_roi_text(self.roi_edit.text(), show_error=False)
            if parsed is not False:
                macro.roi = parsed
        if lst is self.sequence_list:
            macro.after_run = str(self.after_run_combo.currentData() or "next_step")
            macro.target_item = self.target_item_combo.currentText().strip() if macro.after_run == "target_image" else ""
            macro.failure_after_run = str(self.failure_after_run_combo.currentData() or "next_step")
            macro.failure_target_item = (
                self.failure_target_item_combo.currentText().strip()
                if macro.failure_after_run == "target_image"
                else ""
            )
        else:
            macro.after_run = "none"
            macro.target_item = ""
            macro.failure_after_run = "none"
            macro.failure_target_item = ""
        macro.actions = self.current_actions_from_list(macro.actions)
        lst.update_current_macro(macro)
        self.mark_dirty()

    def render_actions(self, actions: list[MacroAction]):
        self.action_list.set_actions(actions, self.action_summary)

    def current_actions_from_list(self, fallback=None):
        actions = self.action_list.actions()
        return actions if actions or fallback is None else fallback

    def action_summary(self, action: MacroAction):
        p = action.params
        if action.type == "click_center": return "감지 이미지 중심"
        if action.type == "click_xy": return f"({p.get('x',0)}, {p.get('y',0)})"
        if action.type == "hold": return f"({p.get('x',0)}, {p.get('y',0)}) / {p.get('duration_ms',1000)}ms"
        if action.type == "swipe": return f"({p.get('x1',0)},{p.get('y1',0)}) → ({p.get('x2',0)},{p.get('y2',0)}) / {p.get('duration_ms',300)}ms"
        if action.type == "wait": return f"{p.get('duration_ms',500)}ms"
        if action.type == "keyevent":
            code = int(p.get("keycode", 4))
            return str(p.get("key_name") or ActionDialog.KEY_NAMES_BY_CODE.get(code, f"키 {code}"))
        if action.type == "text": return str(p.get('text',''))
        if action.type in ("enable_target", "disable_target"):
            return str(p.get("target_name", ""))
        return str(p)

    def action_target_options(self):
        options = []
        for list_kind, label, tree in (("sequence", "메인", self.sequence_list), ("always", "우선 감지", self.always_list)):
            for item in tree.iter_macro_items():
                name = item.text(MacroTreeWidget.NAME_COL).strip()
                if name:
                    options.append({"display": name, "name": name, "type": "item", "list_kind": list_kind})
            for folder_name in tree.folder_names():
                if folder_name:
                    options.append({
                        "display": folder_name,
                        "name": folder_name,
                        "type": "folder",
                        "list_kind": list_kind,
                    })
        return options

    def add_action(self):
        macro, lst = self.current_macro_and_list()
        if macro is None:
            return
        dlg = ActionDialog(
            backend=self.backend, target_options=self.action_target_options(),
            parent=self, allow_target_toggle=(lst is not self.sequence_list),
        )
        if dlg.exec() == QDialog.Accepted:
            macro.actions.append(dlg.get_action())
            lst.update_current_macro(macro)
            self.load_properties()
            self.action_list.setCurrentRow(self.action_list.count() - 1)
            self.mark_dirty()

    def edit_action(self, *_):
        macro, lst = self.current_macro_and_list()
        row = self.action_list.currentRow()
        if macro is None or row < 0 or row >= len(macro.actions):
            return
        dlg = ActionDialog(
            macro.actions[row], backend=self.backend, target_options=self.action_target_options(),
            parent=self, allow_target_toggle=(lst is not self.sequence_list),
        )
        if dlg.exec() == QDialog.Accepted:
            macro.actions[row] = dlg.get_action()
            lst.update_current_macro(macro)
            self.load_properties()
            self.action_list.setCurrentRow(row)
            self.mark_dirty()

    def copy_action(self):
        macro, _lst = self.current_macro_and_list()
        row = self.action_list.currentRow()
        if macro is None or row < 0 or row >= len(macro.actions):
            return
        self._copied_action = copy.deepcopy(macro.actions[row])
        payload = ACTION_CLIPBOARD_PREFIX + json.dumps(self._copied_action.to_dict(), ensure_ascii=False)
        QApplication.clipboard().setText(payload)
        self.statusBar().showMessage("액션을 복사했습니다. 다른 이미지에서도 Ctrl+V로 붙여넣을 수 있습니다.", 3000)

    def _action_from_clipboard(self) -> MacroAction | None:
        text = QApplication.clipboard().text() or ""
        if text.startswith(ACTION_CLIPBOARD_PREFIX):
            try:
                data = json.loads(text[len(ACTION_CLIPBOARD_PREFIX):])
                if isinstance(data, dict):
                    return MacroAction.from_dict(data)
            except Exception:
                pass
        return copy.deepcopy(self._copied_action) if self._copied_action is not None else None

    def paste_action_shortcut(self):
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QAbstractSpinBox)):
            return
        self.paste_action()

    def paste_action(self):
        macro, lst = self.current_macro_and_list()
        if macro is None or lst is None:
            return
        action = self._action_from_clipboard()
        if action is None:
            self.statusBar().showMessage("복사된 액션이 없습니다.", 2500)
            return
        if lst is self.sequence_list and action.type in ("enable_target", "disable_target"):
            self.statusBar().showMessage("메인에는 활성화/비활성화 액션을 추가할 수 없습니다.", 3000)
            return
        row = self.action_list.currentRow()
        insert_at = row + 1 if 0 <= row < len(macro.actions) else len(macro.actions)
        macro.actions.insert(insert_at, copy.deepcopy(action))
        lst.update_current_macro(macro)
        self.load_properties()
        self.action_list.setCurrentRow(insert_at)
        self.mark_dirty()
        self.statusBar().showMessage("액션을 붙여넣었습니다.", 2500)

    def delete_action(self):
        macro, lst = self.current_macro_and_list()
        row = self.action_list.currentRow()
        if macro is None or row < 0 or row >= len(macro.actions):
            return
        macro.actions.pop(row)
        lst.update_current_macro(macro)
        self.load_properties()
        if self.action_list.count():
            self.action_list.setCurrentRow(min(row, self.action_list.count() - 1))
        self.mark_dirty()

    def apply_action_order(self):
        macro, lst = self.current_macro_and_list()
        if macro is None or lst is None:
            return
        macro.actions = self.action_list.actions()
        lst.update_current_macro(macro)
        self.render_actions(macro.actions)
        self.mark_dirty()

    def input_roi_numbers(self):
        macro, lst = self.current_macro_and_list()
        if macro is None or lst is None or macro.item_type != "image":
            return
        dlg = RoiNumberDialog(macro.roi, self)
        if dlg.exec() == QDialog.Accepted and dlg.result_roi:
            macro.roi = dlg.result_roi
            lst.update_current_macro(macro)
            self.load_properties()
            self.mark_dirty()

    def select_roi(self):
        macro, lst = self.current_macro_and_list()
        if macro is None or macro.item_type != "image": return
        try: screen = self.backend.screencap()
        except Exception as exc:
            QMessageBox.warning(self, "ROI", f"먼저 디바이스에 연결하세요.\n\n{exc}"); return
        dlg = RegionDialog(screen, "검색 범위(ROI) 선택", self)
        if dlg.exec() == QDialog.Accepted:
            macro.roi = dlg.result_rect
            lst.update_current_macro(macro); self.load_properties(); self.mark_dirty()

    def build_project(self) -> MacroProject:
        project_name = Path(self.project_path).stem if self.project_path else "프로젝트"
        return MacroProject(
            name=project_name,
            sequence=self.sequence_list.macros(),
            always=self.always_list.macros(),
            adb_endpoint=self.device_endpoint.strip(),
            player_type=self.selected_player_key(),
            scan_delay_ms=250,
            sequence_layout=self.sequence_list.layout_data(),
            always_layout=self.always_list.layout_data(),
        )

    def _project_dict_for_save(self) -> dict:
        project = self.build_project()
        data = project.to_dict()
        if not self.project_folder:
            return data
        root = Path(self.project_folder).resolve()
        for group_name in ("sequence", "always"):
            for item in data.get(group_name, []):
                image_path = item.get("image_path")
                if not image_path:
                    continue
                try:
                    rel = Path(image_path).resolve().relative_to(root)
                    item["image_path"] = rel.as_posix()
                except (ValueError, OSError):
                    item["image_path"] = image_path
        return data

    def save_project(self, silent=False):
        # 매크로 파일과 관련 이미지는 매크로 파일이 위치한 폴더를 기준으로 관리한다.
        if not self.ensure_project_folder():
            return
        self._localize_all_images()
        try:
            with open(self.project_path, "w", encoding="utf-8") as f:
                json.dump(self._project_dict_for_save(), f, ensure_ascii=False, indent=2)
        except Exception as exc:
            QMessageBox.critical(self, "저장 실패", str(exc))
            return
        self.settings.setValue("project/last_folder", self.project_folder)
        self.update_project_label()
        self.setWindowTitle(f"CS Image Macro - {Path(self.project_path).name}")
        if not silent:
            self.statusBar().showMessage(f"저장됨: {self.project_path}", 3000)

    def load_project(self):
        start_dir = self.settings.value("project/last_folder", "") or os.getcwd()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "매크로 불러오기",
            str(start_dir),
            "Image Macro (*.imacro *.json);;Image Macro (*.imacro);;JSON (*.json)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            project = MacroProject.from_dict(data)
        except Exception as exc:
            QMessageBox.critical(self, "불러오기 실패", str(exc))
            return

        folder = Path(path).resolve().parent
        for macro in project.sequence + project.always:
            if macro.item_type == "image" and macro.image_path and not os.path.isabs(macro.image_path):
                macro.image_path = str((folder / macro.image_path).resolve())

        # 이전 버전의 next_item 값은 MacroItem.from_dict에서 target_item으로 이관된다.
        # 과거 프로젝트가 이미지 파일명/스템을 사용했다면 현재 목록의 표시 이름으로 변환한다.
        name_lookup = {m.name.strip().casefold(): m.name for m in project.sequence if m.name.strip()}
        legacy_lookup = {}
        for target in project.sequence:
            if target.image_path:
                base = os.path.basename(target.image_path).strip()
                stem = os.path.splitext(base)[0]
                if base:
                    legacy_lookup[base.casefold()] = target.name
                if stem:
                    legacy_lookup[stem.casefold()] = target.name
        def normalize_target_name(value: str) -> str:
            target = (value or "").strip()
            if not target:
                return ""
            key = target.casefold()
            if key in name_lookup:
                return name_lookup[key]
            if key in legacy_lookup:
                return legacy_lookup[key]
            return target

        for macro in project.sequence:
            macro.target_item = normalize_target_name(macro.target_item)
            macro.failure_target_item = normalize_target_name(macro.failure_target_item)

        self.project_folder = str(folder)
        self.project_path = str(Path(path).resolve())
        self.settings.setValue("project/last_folder", self.project_folder)
        self.update_project_label()

        self.sequence_list.load_macros(project.sequence, project.sequence_layout)
        self.always_list.load_macros(project.always, project.always_layout)
        self.normalize_all_names()
        self.player_key = project.player_type if project.player_type in AdbBackend.PLAYER_LABELS else "auto"
        self.device_endpoint = project.adb_endpoint or ""
        self.backend.set_player(self.player_key)
        self.settings.setValue("player/type", self.player_key)
        self.settings.setValue("player/endpoint", self.device_endpoint)
        self.refresh_devices(silent=True)
        self.setWindowTitle(f"CS Image Macro - {Path(self.project_path).name}")
        self.load_properties()
        self.statusBar().showMessage(f"불러옴: {self.project_path}", 3000)

    def start_macro(self):
        if self.engine and self.engine.isRunning(): return
        if self.backend.device is None:
            try:
                if not self.device_endpoint:
                    self.refresh_devices(silent=True)
                self.backend.connect(self.device_endpoint.strip())
            except Exception as exc:
                QMessageBox.warning(self, "실행", f"디바이스 연결에 실패했습니다.\n\n{exc}"); return
        project = self.build_project()
        self.engine = MacroEngineThread(self.backend, project.sequence, project.always, project.scan_delay_ms, self)
        self.engine.log.connect(self.write_log)
        self.engine.state_changed.connect(self.on_engine_state)
        self.engine.target_enabled_changed.connect(self.on_target_enabled_changed)
        self.engine.current_step_changed.connect(self.on_current_step_changed)
        self.engine.start()

    def toggle_pause(self):
        if not self.engine or not self.engine.isRunning(): return
        pause = self.pause_btn.text().startswith("Ⅱ")
        self.engine.set_paused(pause)
        self.pause_btn.setText("▶ 계속" if pause else "Ⅱ 일시정지")

    def stop_macro(self):
        if self.engine and self.engine.isRunning():
            self.engine.request_stop()
            self.engine.wait(2000)

    def on_engine_state(self, state: str):
        running = state in ("running", "paused")
        # 기본 상태는 일반 버튼 색상. 실행 중일 때만 강조색을 적용한다.
        self.start_btn.setProperty("running", running)
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)
        self.start_btn.update()
        self.start_btn.setEnabled(not running)
        self.pause_btn.setEnabled(running)
        self.stop_btn.setEnabled(running)
        if state == "stopped":
            self.pause_btn.setText("Ⅱ 일시정지")

    def on_target_enabled_changed(self, list_kind: str, target_type: str, target_name: str, enabled: bool):
        tree = self.sequence_list if list_kind == "sequence" else self.always_list if list_kind == "always" else None
        if tree is not None:
            tree.set_target_enabled(target_type, target_name, enabled)

    def show_log(self):
        self.log_window.show(); self.log_window.raise_(); self.log_window.activateWindow()

    def on_current_step_changed(self, item_id: str):
        # 메인에서 현재 검사 중인 단계를 실제 선택 상태로 보여준다.
        self.sequence_list.select_macro_by_id(item_id)

    def show_help(self):
        help_path = Path(__file__).resolve().parent / "ui" / "help.txt"
        try:
            text = help_path.read_text(encoding="utf-8-sig").strip()
        except Exception as exc:
            QMessageBox.warning(self, "사용법", f"사용법 파일을 읽지 못했습니다.\n{help_path}\n\n{exc}")
            return
        QMessageBox.information(self, "사용법", text or "사용법 내용이 비어 있습니다.")

    def write_log(self, text: str):
        self.log_window.append(text)
        self.statusBar().showMessage(text, 2500)

    def mark_dirty(self):
        if not self.windowTitle().endswith(" *"):
            self.setWindowTitle(self.windowTitle() + " *")

    def closeEvent(self, event):
        if self.engine and self.engine.isRunning():
            self.engine.request_stop(); self.engine.wait(1500)
        super().closeEvent(event)
