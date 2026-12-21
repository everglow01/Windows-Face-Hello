"""FaceHello 管理台入口。

锁屏解锁由已部署的 C++ Credential Provider 与 LocalSystem 认证服务完成。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, QTimer, QUrl, Qt, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFontDatabase,
    QIcon,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QPainterPath,
)
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.workers import (
    AuthWorker,
    CameraTestWorker,
    DiagnosticsWorker,
    EnrollWorker,
    SimilarityMonitorWorker,
    UpdateCheckWorker,
    UpdateDownloadWorker,
    WarmupWorker,
)
from app.dialogs import HotkeyDialog, TemplateLabelDialog, hotkey_text as _hotkey_text
from app.account_dialog import AccountDialog
from app.theme import (
    DANGER,
    ON_ACCENT,
    QSS_TOKENS,
    SUCCESS,
    TEXT,
    TEXT_ICON,
    TEXT_MUTED,
    WARNING,
)
from app.widgets import (
    PREVIEW_H,
    PREVIEW_W,
    CaptionButton,
    EnrollmentPreview,
    ModeSelector,
    console_icon,
    divider,
    page_label,
    ResizeHandle,
    SimilarityHistogram,
    preview_label as _preview_label,
    show_frame as _show_frame,
)
from face_hello.diagnostics import (
    DiagnosticReport,
    ServiceLogSnapshot,
    export_diagnostic_bundle,
    read_service_log,
    status_label,
)
from face_hello import config, cred_vault, probes
from face_hello.account_links import console_account_name
from face_hello.auth import AuthResult
from face_hello.camera import CameraSource, CameraSourceError, camera_source, describe_source
from face_hello.detector import FaceDetector
from face_hello.i18n import (
    save_auth_scope_mirror,
    save_hotkey_mirror,
    save_lang_mirror,
    save_unlock_start_mode_mirror,
    set_lang,
    tr,
)
from face_hello.store import FaceStore
from face_hello.updater import UpdateCandidate, UpdateError, UpdateErrorCode, verify_installer
from face_hello.version import display_version, get_build_info

_CONSOLE_MUTEX = None

_UPDATE_ERROR_KEYS = {
    UpdateErrorCode.NETWORK.value: "update_error_network",
    UpdateErrorCode.REMOTE_SERVICE.value: "update_error_remote_service",
    UpdateErrorCode.RATE_LIMIT.value: "update_error_rate_limit",
    UpdateErrorCode.INVALID_RELEASE.value: "update_error_invalid_release",
    UpdateErrorCode.UNSUPPORTED_MANIFEST.value: "update_error_unsupported_manifest",
    UpdateErrorCode.DISK_SPACE.value: "update_error_disk_space",
    UpdateErrorCode.DOWNLOAD.value: "update_error_download",
    UpdateErrorCode.VERIFY.value: "update_error_verify",
    UpdateErrorCode.CANCELLED.value: "update_cancelled",
}


def _update_error_key(code: str) -> str:
    return _UPDATE_ERROR_KEYS.get(code, "update_failed")


# 大号活体提示文字的基础样式(颜色随结果在内联追加)
_INSTR_BASE = f"font-size:18px;font-weight:600;padding:8px;color:{TEXT};"

# Win11 Fluent 浅色主题
FLUENT_QSS = """
* {
    font-family: __FONT_FAMILY__;
    font-size: __FONT_SIZE_BODY__;
    color: __TEXT__;
}
QWidget { background-color: __CANVAS__; }

QPushButton {
    background-color: __SURFACE__;
    border: 1px solid __BORDER_CONTROL__;
    border-radius: __RADIUS_CONTROL__;
    padding: 7px 16px;
}
QPushButton:hover { background-color: __SURFACE_HOVER__; border-color: __BORDER_CONTROL__; }
QPushButton:pressed { background-color: __SURFACE_PRESSED__; border-color: __BORDER_STRONG__; }
QPushButton:focus { border: 2px solid __WARNING__; padding: 6px 15px; }
QPushButton:default { background-color: __ACCENT_SUBTLE__; border: 1px solid __ACCENT_BORDER__; }
QPushButton:default:pressed { background-color: __SURFACE_PRESSED__; border-color: __BORDER_STRONG__; }
QPushButton:disabled { background-color: __SURFACE_DISABLED__; color: __TEXT_DISABLED__; border-color: __BORDER_DISABLED__; }

QPushButton#accent {
    background-color: __ACCENT__;
    border: 1px solid __ACCENT__;
    color: __ON_ACCENT__;
    font-weight: 600;
}
QPushButton#accent:hover { background-color: __ACCENT_HOVER__; border-color: __ACCENT_HOVER__; }
QPushButton#accent:pressed { background-color: __ACCENT_PRESSED__; border-color: __ACCENT_PRESSED__; }
QPushButton#accent:focus { border: 2px solid __ACCENT_DARK__; padding: 6px 15px; }
QPushButton#accent:default { background-color: __ACCENT__; border: 1px solid __ACCENT_BORDER_STRONG__; }
QPushButton#accent:default:pressed { background-color: __ACCENT_PRESSED__; border-color: __ACCENT_BORDER_STRONG__; }
QPushButton#accent:disabled { background-color: __ACCENT_DISABLED__; border-color: __ACCENT_DISABLED__; color: __ON_ACCENT_DISABLED__; }

QPushButton#danger {
    background-color: __SURFACE__;
    border: 1px solid __DANGER__;
    color: __DANGER__;
    font-weight: 600;
}
QPushButton#danger:hover { background-color: __DANGER_SURFACE_HOVER__; border-color: __DANGER_HOVER__; }
QPushButton#danger:pressed { background-color: __DANGER_SURFACE_PRESSED__; border-color: __DANGER_DARK__; }
QPushButton#danger:focus { border: 2px solid __DANGER_DARK__; padding: 6px 15px; }
QPushButton#danger:disabled { color: __TEXT_DISABLED__; border-color: __BORDER_DANGER_DISABLED__; background-color: __SURFACE_DISABLED__; }

QLineEdit, QSpinBox, QDoubleSpinBox {
    border-radius: __RADIUS_CONTROL__;
    padding: 6px 8px;
}

QSpinBox, QDoubleSpinBox { padding: 0px 2px 0px 8px; min-height: 32px; }
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border; width: 26px; height: 16px; margin-right: 1px;
    border: none; border-left: 1px solid #e7e0d6; background: #f5f2ec;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-position: top right; margin-top: 1px; border-top-right-radius: 5px;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-position: bottom right; margin-bottom: 1px; border-bottom-right-radius: 5px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background: #eee7dd; }
QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed,
QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed { background: #e7d7cb; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow,
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { width: 12px; height: 8px; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url("__UP_ARROW__"); }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url("__DOWN_ARROW__"); }
QSpinBox::up-arrow:off, QDoubleSpinBox::up-arrow:off { image: url("__MUTED_UP_ARROW__"); }
QSpinBox::down-arrow:off, QDoubleSpinBox::down-arrow:off { image: url("__MUTED_DOWN_ARROW__"); }

QTableWidget {
    border-radius: __RADIUS_CARD__;
}
QTableWidget::item { padding: 6px; }

QCheckBox { spacing: 8px; }
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    background: __SURFACE__;
    border: 1px solid __BORDER_CHECKBOX__;
    border-radius: __RADIUS_CHECKBOX__;
}
QCheckBox::indicator:hover { border-color: __ACCENT_DARK__; }
QCheckBox::indicator:checked {
    background: __WARNING__;
    border-color: __WARNING__;
    image: url("__CHECKBOX_CHECK__");
}
QCheckBox::indicator:disabled {
    background: __SIDEBAR__;
    border-color: __BORDER_STRONG__;
}

QLabel#pageTitle {
    font-size: __FONT_SIZE_PAGE__;
    font-weight: 700;
    color: __TEXT__;
}
QWidget#consolePage, QWidget#consolePage QWidget { background-color: #fcfbf8; }
QWidget#consolePage QLabel { background: transparent; }
QWidget#consolePage QLineEdit, QWidget#consolePage QSpinBox,
QWidget#consolePage QDoubleSpinBox { background: __SURFACE__; }
QWidget#consolePage QPushButton { background: __SURFACE__; }
QWidget#consolePage QPushButton:hover { background: __SURFACE_HOVER__; }
QWidget#consolePage QPushButton:disabled { background: __SURFACE_DISABLED__; }
QWidget#consolePage QPushButton#enrollPrimary {
    background: #a64d31; border-color: #954429; color: #fffaf5;
    font-weight: 600; padding: 10px 14px;
}
QWidget#consolePage QPushButton#enrollPrimary:hover { background: #91412a; }
QWidget#consolePage QPushButton#enrollPrimary:focus { border: 2px solid #67301d; }
QWidget#consolePage QPushButton#enrollPrimary:disabled { background: __ACCENT_DISABLED__; }
QWidget#consolePage QPushButton#modeChoice:checked {
    background: #f7e6db; color: #79371f; border-color: #b77d62; font-weight: 600;
}
QWidget#consolePage QFrame#pageDivider { background: #ded9cf; }
QWidget#consolePage QFrame#cameraIdle {
    background: #ede9df; border: 1px solid #d9d1c3; border-radius: 12px;
}
QWidget#consolePage QLabel#cameraLive { background: __TEXT__; }
QLabel#consoleTitle { font-size: 30px; font-weight: 700; }
QLabel#consoleSection { font-size: 18px; font-weight: 700; }
QLabel#previewTitle { font-size: 16px; font-weight: 600; }
QLabel#cameraCaption { font-size: 12px; color: __TEXT_MUTED__; }
QLabel#sectionTitle {
    font-size: __FONT_SIZE_SECTION__;
    font-weight: 600;
    color: __TEXT_SECONDARY__;
}
QLabel#h2 {
    font-size: 15px;
    font-weight: 600;
    color: __TEXT_HEADING__;
}
QLabel#hint { color: __TEXT_MUTED__; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: __SCROLLBAR__; border-radius: 5px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: __SCROLLBAR_HOVER__; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QWidget#sideBar {
    background: __SIDEBAR__;
    border-right: 1px solid __BORDER_SIDEBAR__;
}
QWidget#contentPanel {
    background: #fcfbf8;
}
QScrollArea#pageScroll, QWidget#pageScrollViewport, QWidget#scrollContent {
    background: transparent;
    border: none;
}
QWidget#rootWindow {
    background: transparent;
}
QWidget#resizeHandle {
    background: transparent;
}
QWidget#windowShell {
    background: __CANVAS__;
    border: 1px solid __BORDER_WINDOW__;
    border-radius: __RADIUS_WINDOW__;
}
QPushButton:checked { background-color: __ACCENT_SUBTLE__; border-color: __BORDER_SELECTED__; }
QPushButton:checked:pressed { background-color: __SURFACE_PRESSED__; border-color: __BORDER_STRONG__; }
QPushButton#navButton {
    background: transparent;
    border: 1px solid transparent;
    color: __TEXT_SECONDARY__;
    text-align: left;
    padding: 9px 12px;
    font-weight: 500;
}
QPushButton#navButton:hover {
    background: __SURFACE_SUBTLE__;
    border-color: __BORDER_SUBTLE__;
}
QPushButton#navButton:pressed {
    background: __SURFACE_CONTROL__;
    border-color: __BORDER_CONTROL__;
}
QPushButton#navButton:focus {
    border: 2px solid __WARNING__;
    padding: 8px 11px;
}
QPushButton#navButton:checked {
    background: __ACCENT_SUBTLE__;
    border-color: __BORDER_SELECTED__;
    color: __ACCENT_PRESSED__;
    font-weight: 600;
}
QPushButton#navButton:checked:pressed {
    background: __SURFACE_PRESSED__;
    border-color: __BORDER_STRONG__;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: __SURFACE__;
    border: 1px solid __BORDER_CONTROL__;
    selection-background-color: __ACCENT__;
    selection-color: __ON_ACCENT__;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 2px solid __WARNING__;
}
QTableWidget:focus { border: 2px solid __WARNING__; }
QCheckBox:focus { color: __ACCENT_DARK__; }
QTableWidget {
    background: __SURFACE__;
    border: 1px solid __BORDER__;
    gridline-color: __BORDER_SUBTLE__;
}
QTableWidget::item:selected { background: __SURFACE_SELECTED__; color: __TEXT__; }
QHeaderView::section {
    background: __SURFACE_SUBTLE__;
    color: __TEXT_MUTED__;
    border: none;
    border-bottom: 1px solid __BORDER__;
    padding: 8px;
    font-weight: 600;
}
QTableCornerButton::section { background: __SURFACE_SUBTLE__; border: none; }
QLabel#h2 { color: __TEXT__; }
QLabel#brand {
    font-size: __FONT_SIZE_BRAND__;
    font-weight: 700;
    color: __TEXT__;
    background: transparent;
}
QLabel#hint, QLabel#sideHint { color: __TEXT_MUTED__; }
QLabel#sideHint {
    font-size: __FONT_SIZE_HINT__;
    background: transparent;
}
QComboBox#sideCombo {
    background: __SIDEBAR__;
    border: 1px solid __BORDER_SIDEBAR_CONTROL__;
    padding: 5px 28px 5px 8px;
}
QComboBox#sideCombo:hover {
    background: __SIDEBAR_HOVER__;
    border-color: __BORDER_CONTROL__;
}
QComboBox#sideCombo::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border: none;
    background: transparent;
}
QComboBox#sideCombo::down-arrow {
    image: url(__COMBO_ARROW__);
    width: 10px;
    height: 10px;
}
QWidget#titleBar {
    background: #fcfbf8;
}
QPushButton#windowButton, QPushButton#windowCloseButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: __RADIUS_CARD__;
    padding: 0;
    min-width: 46px;
    min-height: 32px;
    color: __TEXT_MUTED__;
}
QPushButton#windowButton:hover {
    background: __WINDOW_BUTTON_HOVER__;
    border-color: transparent;
}
QPushButton#windowButton:pressed {
    background: __WINDOW_BUTTON_PRESSED__;
    border-color: transparent;
}
QPushButton#windowCloseButton:hover {
    background: __WINDOW_CLOSE_HOVER__;
    border-color: __WINDOW_CLOSE_HOVER__;
    color: __ON_ACCENT__;
}
QPushButton#windowCloseButton:pressed {
    background: __ACCENT_PRESSED__;
    border-color: __ACCENT_PRESSED__;
    color: __ON_ACCENT__;
}
QProgressBar {
    background: __SURFACE_SUBTLE__;
    border: 1px solid __BORDER_SIDEBAR__;
    border-radius: __RADIUS_PROGRESS__;
    height: 10px;
}
QProgressBar::chunk {
    background: __ACCENT__;
    border-radius: __RADIUS_PROGRESS__;
}
QScrollBar::handle:vertical { background: __BORDER_CONTROL__; }
QScrollBar::handle:vertical:hover { background: __BORDER_STRONG__; }
"""


def _make_arrow(path: str, up: bool, color: str) -> None:
    pm = QPixmap(48, 32)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(4, 4)
    painter.setPen(QPen(QColor(color), 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    ends, center = (5.5, 2.4) if up else (2.5, 5.6)
    stroke = QPainterPath(QPointF(2.2, ends))
    stroke.lineTo(6, center)
    stroke.lineTo(9.8, ends)
    painter.drawPath(stroke)
    painter.end()
    pm.save(path, "PNG")


def _make_combo_arrow(path: str) -> None:
    pm = QPixmap(12, 12)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QColor(TEXT_ICON)
    p.setPen(pen)
    p.drawLine(3, 5, 6, 8)
    p.drawLine(6, 8, 9, 5)
    p.end()
    pm.save(path, "PNG")


def _make_checkbox_check(path: str) -> None:
    pm = QPixmap(12, 12)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(ON_ACCENT), 2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawLine(2, 6, 5, 9)
    p.drawLine(5, 9, 10, 3)
    p.end()
    pm.save(path, "PNG")


def _themed_qss() -> str:
    """生成箭头图标到临时目录(纯 ASCII 路径),把其路径填进 QSS。"""
    import os
    import tempfile

    tmp = tempfile.gettempdir()
    up = os.path.join(tmp, "facehello_spin_up.png").replace("\\", "/")
    down = os.path.join(tmp, "facehello_spin_down.png").replace("\\", "/")
    combo = os.path.join(tmp, "facehello_combo_down.png").replace("\\", "/")
    check = os.path.join(tmp, "facehello_checkbox_check.png").replace("\\", "/")
    muted_up = os.path.join(tmp, "facehello_spin_up_muted.png").replace("\\", "/")
    muted_down = os.path.join(tmp, "facehello_spin_down_muted.png").replace("\\", "/")
    _make_arrow(up, True, "#665b50")
    _make_arrow(down, False, "#665b50")
    _make_arrow(muted_up, True, "#b2a89c")
    _make_arrow(muted_down, False, "#b2a89c")
    _make_combo_arrow(combo)
    _make_checkbox_check(check)
    qss = FLUENT_QSS
    for placeholder, value in QSS_TOKENS.items():
        qss = qss.replace(placeholder, value)
    return (
        qss
        .replace("__UP_ARROW__", up)
        .replace("__DOWN_ARROW__", down)
        .replace("__MUTED_UP_ARROW__", muted_up)
        .replace("__MUTED_DOWN_ARROW__", muted_down)
        .replace("__COMBO_ARROW__", combo)
        .replace("__CHECKBOX_CHECK__", check)
    )


def _resolve_camera_source(parent: QWidget, settings: dict) -> CameraSource | None:
    """在进入忙碌状态(禁用按钮)之前解析摄像头来源。

    URL 无效时弹出不含 URL 的提示并返回 None,调用方直接 return,按钮保持可用;
    否则异常会在 worker 创建前抛出,没有 failed 信号能把已禁用的按钮恢复。
    """
    try:
        return camera_source(settings)
    except CameraSourceError:
        QMessageBox.warning(parent, tr("tip"), tr("camera_url_invalid"))
        return None


def _url_may_contain_secret(url: str) -> bool:
    """URL 内嵌 userinfo、查询参数或 fragment 时视为可能含凭据,需遮蔽显示。"""
    return "@" in url or "?" in url or "#" in url


def _renewal_days_text(profile) -> str:
    days = profile.days_until_renewal
    if days < 0:
        return tr("renewal_overdue_days", days=-days)
    return tr("renewal_remaining_days", days=days)


def _scrollable_page(content: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setObjectName("pageScroll")
    scroll.viewport().setObjectName("pageScrollViewport")
    if not content.objectName():
        content.setObjectName("scrollContent")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(content)
    return scroll


def _configure_profile_table(table: QTableWidget) -> None:
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setTextElideMode(Qt.TextElideMode.ElideRight)


def _save_profile_edit(parent, store, operation, *args, **kwargs) -> bool:
    try:
        with store.edit_profiles():
            operation(*args, **kwargs)
    except Exception:
        QMessageBox.warning(parent, tr("failed_title"), tr("profile_save_failed"))
        return False
    return True


class EnrollTab(QWidget):
    def __init__(self, detector: FaceDetector, store: FaceStore):
        super().__init__()
        self.detector = detector
        self.store = store
        self.worker: EnrollWorker | None = None
        self._append = False  # 本次录入是「补录角度」(追加)还是「开始录入」(覆盖)

        self.name_edit = QLineEdit()
        # 预填当前 Windows 账户名:档案名必须等于该账户名,锁屏刷脸才能对上 LSA 密码 + KERB
        self.name_edit.setText(console_account_name())
        self.name_edit.setPlaceholderText(tr("win_account_name"))
        self.name_edit.setAccessibleName(tr("win_account_name"))
        self.start_btn = QPushButton(tr("start_enroll"))
        self.start_btn.clicked.connect(lambda: self._begin(append=False))
        self.append_btn = QPushButton(tr("add_angle"))  # 同名追加一条模板,覆盖更多角度/光照
        self.append_btn.clicked.connect(lambda: self._begin(append=True))
        self.preview = EnrollmentPreview()
        self.status = QLabel()
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        self.progress_bar = QProgressBar()  # 只在采到合格帧时推进,给实时反馈
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, self.store.get_settings()["enroll_samples"])
        self.progress_bar.setValue(0)

        # 已录入用户管理(原在「设置与安全」页,挪到此处:录入与管理同处一页)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            [tr("col_user"), tr("col_templates"), tr("col_enroll_date"),
             tr("col_days_until_renewal"), tr("col_status")]
        )
        _configure_profile_table(self.table)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setMaximumHeight(160)  # 约 3 行高度封顶,超出滚动,不顶坏布局
        self.table.itemSelectionChanged.connect(self._update_profile_actions)
        self.empty_users = QLabel(tr("enrolled_users_empty"))
        self.empty_users.setObjectName("hint")
        self.empty_users.setWordWrap(True)
        self.del_btn = QPushButton(tr("delete_selected"))
        self.del_btn.setObjectName("danger")
        self.del_btn.setEnabled(False)
        self.del_btn.clicked.connect(self._delete_selected)
        self.manage_btn = QPushButton(tr("manage_templates"))  # 删该用户下单条补录模板
        self.manage_btn.setEnabled(False)
        self.manage_btn.clicked.connect(self._manage_templates)
        self.links_btn = QPushButton(tr("linked_accounts"))
        self.links_btn.clicked.connect(self._manage_links)
        content = QWidget()
        content.setObjectName("consolePage")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(34, 10, 34, 24)
        layout.setSpacing(8)
        layout.addWidget(page_label("tab_enroll", "consoleTitle"))
        layout.addWidget(page_label("enroll_page_help"))
        layout.addSpacing(12)

        capture = QHBoxLayout()
        capture.setSpacing(26)
        capture.addWidget(self.preview, 2)
        account = QVBoxLayout()
        account.setSpacing(8)
        account.addWidget(page_label("enroll_action_title", "consoleSection"))
        account.addSpacing(4)
        account.addWidget(page_label("win_account_name"))
        account.addWidget(self.name_edit)
        account.addWidget(page_label("account_name_hint"))
        account.addSpacing(6)
        self.append_btn.setObjectName("enrollPrimary")
        account.addWidget(self.append_btn)
        account.addWidget(self.start_btn)
        account.addSpacing(10)
        account.addWidget(divider())
        account.addWidget(page_label("enroll_lighting_hint"))
        account.addWidget(self.status)
        account.addWidget(self.progress_bar)
        account.addStretch()
        capture.addLayout(account, 1)
        layout.addLayout(capture)
        layout.addSpacing(15)
        layout.addWidget(page_label("enrolled_users", "consoleSection"))
        layout.addWidget(divider())
        layout.addWidget(self.table)
        layout.addWidget(self.empty_users)
        actions = QHBoxLayout()
        actions.addWidget(self.manage_btn)
        actions.addWidget(self.links_btn)
        actions.addWidget(self.del_btn)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(_scrollable_page(content))
        self.progress_bar.hide()
        self.name_edit.textChanged.connect(self._update_enroll_actions)
        self.refresh()

    def _update_enroll_actions(self) -> None:
        profiles = self.store.list_profiles(account_name=self.name_edit.text().strip())
        existing = bool(profiles)
        conflict = len({p.person_id for p in profiles}) > 1
        self.append_btn.setVisible(existing and not conflict)
        action = "replace_conflicting_templates" if conflict else "replace_enroll"
        self.start_btn.setText(tr(action if existing else "start_enroll"))
        self.start_btn.setObjectName("replaceEnroll" if existing else "enrollPrimary")
        self.start_btn.setIcon(QIcon() if existing else console_icon("camera", ON_ACCENT, 17))
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)

    def _set_capturing(self, running: bool) -> None:
        self.preview.set_running(running)
        self.name_edit.setReadOnly(running)
        self.start_btn.setEnabled(not running)
        self.append_btn.setEnabled(not running)
        self.progress_bar.setVisible(running)

    def _begin(self, append: bool) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, tr("tip"), tr("enter_username"))
            return
        if self.store.profile_protected(name):
            QMessageBox.warning(self, tr("tip"), tr("link_protected"))
            return
        s = self.store.get_settings()
        source = _resolve_camera_source(self, s)
        if source is None:
            return
        samples = s["enroll_samples"]
        self._append = append
        self._set_capturing(True)
        self.status.setText(tr("opening_camera"))
        self.progress_bar.setRange(0, samples)
        self.progress_bar.setValue(0)
        self.worker = EnrollWorker(self.detector, samples, camera_index=source, append=append)
        self.worker.preview.connect(self.preview.show_frame)
        self.worker.guidance.connect(self._on_guidance)
        self.worker.finished_ok.connect(self._on_done)
        self.worker.failed.connect(self._on_fail)
        self.worker.start()

    def _on_guidance(self, key: str, collected: int, target: int) -> None:
        # 合格/采集态附带计数(进度条已直观显示,文字再点一下进度);其余为静态引导短语
        text = tr(key)
        if key in ("guidance_hold_still", "guidance_captured"):
            text = f"{text} ({collected}/{target})"
        self.status.setText(text)
        self.progress_bar.setValue(collected)

    def _on_done(self, embedding) -> None:
        name = self.name_edit.text().strip()
        default_label = tr("label_side") if self._append else tr("label_front")
        label = TemplateLabelDialog.prompt(self, default_label)
        self._set_capturing(False)
        if label is None:
            self.status.setText(tr("cancelled"))
            return
        if not _save_profile_edit(self, self.store, self.store.add_profile, name, embedding,
                                  replace=not self._append, label=label):
            return
        self.refresh()  # 录入完即时刷新本页用户表
        if self._append:
            n = len(self.store.list_profiles(account_name=name))
            self.status.setText(tr("enroll_appended", name=name, n=n))
        else:
            self.status.setText(tr("enrolled_ok", name=name))
            QMessageBox.information(self, tr("done_title"), tr("enroll_success", name=name))

    def _on_fail(self, msg: str) -> None:
        self.status.setText(tr("failed_fmt", msg=msg))
        self._set_capturing(False)

    def refresh(self) -> None:
        # 按名分组(保序去重):一行一个用户,显示模板数 / 最近录入 / 最快到期 / 状态
        groups: dict[str, list] = {}
        for p in self.store.list_profiles():
            groups.setdefault(p.name, []).append(p)
        self.table.setRowCount(len(groups))
        for r, (name, ps) in enumerate(groups.items()):
            latest = max(ps, key=lambda p: p.enroll_date)   # 最近录入的那条
            next_due = min(ps, key=lambda p: p.days_until_renewal)
            renewal_due = any(p.renewal_due for p in ps)
            status = tr("renewal_due_mark") if renewal_due else tr("renewal_current")
            cells = [name, str(len(ps)), latest.enroll_date.isoformat(),
                     _renewal_days_text(next_due), status]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(r, c, item)
        has_profiles = bool(groups)
        self.table.setVisible(has_profiles)
        self.empty_users.setVisible(not has_profiles)
        self.del_btn.setVisible(has_profiles)
        self.manage_btn.setVisible(has_profiles)
        self.links_btn.setVisible(has_profiles)
        self._update_enroll_actions()
        self._update_profile_actions()

    def _update_profile_actions(self) -> None:
        selected = self.table.currentRow() >= 0
        self.del_btn.setEnabled(selected)
        self.manage_btn.setEnabled(selected)
        self.links_btn.setEnabled(selected)

    def _manage_links(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            name = self.table.item(row, 0).text()
            AccountDialog(self.store, name, _is_admin(), self).exec()

    def _delete_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        name = self.table.item(row, 0).text()
        if self.store.profile_protected(name):
            QMessageBox.warning(self, tr("tip"), tr("link_protected"))
            return
        if QMessageBox.question(self, tr("confirm_title"), tr("delete_user_q", name=name)) == QMessageBox.Yes:
            _save_profile_edit(self, self.store, self.store.remove_profile, name)
            self.refresh()

    def _manage_templates(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return  # 同 _delete_selected:未选中用户则不动作
        name = self.table.item(row, 0).text()
        TemplateManagerDialog(self.store, name, self).exec()
        self.refresh()  # 弹窗里可能删过模板,刷新主表模板数


class TemplateManagerDialog(QDialog):
    """管理某用户的多条模板:列出 → 删单条。删到最后一条即移除该用户。"""

    def __init__(self, store: FaceStore, name: str, parent=None):
        super().__init__(parent)
        self.store = store
        self.name = name
        self.setWindowTitle(tr("templates_of", name=name))
        self.resize(560, 280)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            [tr("col_index"), tr("col_label"), tr("col_enroll_date"),
             tr("col_days_until_renewal"), tr("col_status")]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)

        edit_btn = QPushButton(tr("edit_label"))
        edit_btn.clicked.connect(self._edit_label)
        del_btn = QPushButton(tr("delete_template"))
        del_btn.setObjectName("danger")
        del_btn.clicked.connect(self._delete)
        close_btn = QPushButton(tr("close_btn"))
        close_btn.clicked.connect(self.accept)

        btn_row = QHBoxLayout()
        btn_row.addWidget(edit_btn)
        btn_row.addWidget(del_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(self.table)
        layout.addLayout(btn_row)

        self._load()

    def _templates(self) -> list:
        """该用户的模板,按录入顺序(与 store 内部顺序、序号 #1.. 一致)。"""
        return [p for p in self.store.list_profiles() if p.name == self.name]

    def _load(self) -> None:
        ps = self._templates()
        if not ps:
            self.accept()  # 已无模板(删光了)→ 关闭弹窗
            return
        self.table.setRowCount(len(ps))
        for r, p in enumerate(ps):
            status = tr("renewal_due_mark") if p.renewal_due else tr("renewal_current")
            cells = [f"#{r + 1}", p.label or tr("label_empty"),
                     p.enroll_date.isoformat(), _renewal_days_text(p), status]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(r, c, item)
        self.table.selectRow(0)

    def _edit_label(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.warning(self, tr("tip"), tr("select_template"))
            return
        ps = self._templates()
        if row >= len(ps):
            return
        label = TemplateLabelDialog.prompt(self, ps[row].label)
        if label is None:
            return
        _save_profile_edit(self, self.store, self.store.set_template_label, self.name, row, label)
        self._load()

    def _delete(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.warning(self, tr("tip"), tr("select_template"))
            return
        n = row + 1
        if self.store.profile_protected(self.name):
            QMessageBox.warning(self, tr("tip"), tr("link_protected"))
            return
        last = len(self._templates()) == 1
        key = "delete_last_template_q" if last else "delete_template_q"
        if QMessageBox.question(self, tr("confirm_title"), tr(key, name=self.name, n=n)) != QMessageBox.Yes:
            return
        _save_profile_edit(self, self.store, self.store.remove_template, self.name, row)
        self._load()


class AuthTab(QWidget):
    def __init__(self, detector: FaceDetector, store: FaceStore):
        super().__init__()
        self.detector = detector
        self.store = store
        self.worker: AuthWorker | None = None
        self.monitor: SimilarityMonitorWorker | None = None

        self.start_btn = QPushButton(tr("start_test_unlock"))
        self.start_btn.setObjectName("accent")
        self.start_btn.clicked.connect(self._start)
        self.monitor_btn = QPushButton(tr("live_compare"))
        self.monitor_btn.clicked.connect(self._toggle_monitor)
        self.preview = _preview_label()
        self.instruction = QLabel(tr("auth_idle_hint"))
        self.instruction.setAlignment(Qt.AlignCenter)
        self.instruction.setStyleSheet(_INSTR_BASE)
        self.histogram = SimilarityHistogram()

        btn_row = QHBoxLayout()
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.monitor_btn)
        btn_row.addStretch(1)

        panel = QWidget()
        panel.setMaximumWidth(900)
        panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(10)
        panel_layout.addLayout(btn_row)
        panel_layout.addWidget(self.preview, alignment=Qt.AlignCenter)
        panel_layout.addWidget(self.instruction)
        panel_layout.addWidget(self.histogram)

        center = QHBoxLayout()
        center.addStretch(1)
        center.addWidget(panel, 8)
        center.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.addStretch(1)
        layout.addLayout(center)
        layout.addStretch(1)

    def _start(self) -> None:
        if self.store.is_empty():
            QMessageBox.warning(self, tr("tip"), tr("no_enroll_warn"))
            return
        source = _resolve_camera_source(self, self.store.get_settings())
        if source is None:
            return
        self.start_btn.setEnabled(False)
        self.monitor_btn.setEnabled(False)
        self.instruction.setStyleSheet(_INSTR_BASE)
        self.instruction.setText(tr("preparing"))
        self.worker = AuthWorker(self.detector, self.store, camera_index=source)
        self.worker.preview.connect(lambda img: _show_frame(self.preview, img))
        self.worker.instruction.connect(self.instruction.setText)
        self.worker.finished_result.connect(self._on_result)
        self.worker.failed.connect(self._on_fail)
        self.worker.start()

    def _on_result(self, result: AuthResult) -> None:
        self.start_btn.setEnabled(True)
        self.monitor_btn.setEnabled(True)
        if result.success:
            self.instruction.setStyleSheet(_INSTR_BASE + f"color:{SUCCESS};")
            self.instruction.setText(tr("unlock_pass", name=result.name, sim=result.similarity))
        else:
            self.instruction.setStyleSheet(_INSTR_BASE + f"color:{DANGER};")
            self.instruction.setText(tr("unlock_reject", reason=result.reason))

    def _on_fail(self, msg: str) -> None:
        self.start_btn.setEnabled(True)
        self.monitor_btn.setEnabled(True)
        self.instruction.setText(tr("error_fmt", msg=msg))

    # --- 实时比对(诊断:逐帧相似度直方图,不跑活体/反欺骗,不解锁)---
    def _toggle_monitor(self) -> None:
        if self.monitor is not None:
            self.stop_monitor()
            return
        if self.store.is_empty():
            QMessageBox.warning(self, tr("tip"), tr("no_enroll_warn"))
            return
        source = _resolve_camera_source(self, self.store.get_settings())
        if source is None:
            return
        self.start_btn.setEnabled(False)
        self.monitor_btn.setText(tr("stop_compare"))
        self.instruction.setStyleSheet(_INSTR_BASE)
        self.instruction.setText(tr("hist_title"))
        self.histogram.set_threshold(self.store.get_settings()["match_threshold"])
        self.histogram.clear()
        self.monitor = SimilarityMonitorWorker(
            self.detector, self.store,
            camera_index=source,
            threshold=self.store.get_settings()["match_threshold"],
        )
        self.monitor.frame_ready.connect(self._on_monitor_frame)
        self.monitor.failed.connect(self._on_monitor_fail)
        self.monitor.finished.connect(self._on_monitor_finished)
        self.monitor.start()

    def stop_monitor(self) -> None:
        if self.monitor is None or self.monitor.stopping:
            return
        self.monitor.stop()
        self.monitor_btn.setText(tr("stopping_compare"))
        self.monitor_btn.setEnabled(False)

    @Slot(QImage, float)
    def _on_monitor_frame(self, image: QImage, similarity: float) -> None:
        if self.monitor is not None and not self.monitor.stopping:
            _show_frame(self.preview, image)
            self.histogram.add_sample(similarity)

    @Slot(str)
    def _on_monitor_fail(self, msg: str) -> None:
        if self.monitor is not None and not self.monitor.stopping:
            self.instruction.setText(tr("error_fmt", msg=msg))

    @Slot()
    def _on_monitor_finished(self) -> None:
        if self.monitor.stopping:
            self.instruction.setText(tr("auth_idle_hint"))
        self.monitor = None
        self.monitor_btn.setText(tr("live_compare"))
        self.monitor_btn.setEnabled(True)
        self.start_btn.setEnabled(True)


class SettingsTab(QWidget):
    def __init__(self, store: FaceStore):
        super().__init__()
        self.store = store
        self._update_check: UpdateCheckWorker | None = None
        self._update_download: UpdateDownloadWorker | None = None
        self._update_candidate: UpdateCandidate | None = None
        self._update_installer: Path | None = None

        s = self.store.get_settings()
        self.match_spin = self._dspin(0.0, 1.0, 0.01, s["match_threshold"])
        self.margin_spin = self._dspin(0.0, 0.5, 0.01, s.get("match_margin", 0.05))
        self.yaw_spin = self._dspin(5.0, 45.0, 1.0, s["yaw_threshold_deg"])
        self.blink_spin = QSpinBox()
        self.blink_spin.setRange(1, 5)
        self.blink_spin.setValue(s["required_blinks"])
        self.renewal_spin = QSpinBox()
        self.renewal_spin.setRange(1, 3650)
        self.renewal_spin.setValue(s["renew_days"])
        self.samples_spin = QSpinBox()
        self.samples_spin.setRange(3, 30)
        self.samples_spin.setValue(s["enroll_samples"])
        self.max_templates_spin = QSpinBox()
        self.max_templates_spin.setRange(1, 10)
        self.max_templates_spin.setValue(s.get("max_templates_per_name", 5))
        self.lockout_fails_spin = QSpinBox()
        self.lockout_fails_spin.setRange(0, 20)
        self.lockout_fails_spin.setValue(s.get("lockout_max_fails", 5))
        self.lockout_secs_spin = QSpinBox()
        self.lockout_secs_spin.setRange(0, 600)
        self.lockout_secs_spin.setValue(s.get("lockout_seconds", 30))
        self.camera_spin = QSpinBox()
        self.camera_spin.setRange(0, 10)
        self.camera_spin.setValue(int(s.get("camera_index", 0)))
        self.camera_url_edit = QLineEdit(str(s.get("camera_url", "") or ""))
        self.camera_url_edit.setPlaceholderText(tr("camera_url_placeholder"))
        # URL 内嵌账号密码、查询参数或 fragment 时遮蔽显示,避免截图/旁人看到;
        # 跟随内容变化更新(首次为空、之后才粘贴含密码的 URL 也要遮蔽)
        self.camera_url_edit.textChanged.connect(self._sync_camera_url_echo)
        self._sync_camera_url_echo(self.camera_url_edit.text())
        self.camera_user_edit = QLineEdit(str(s.get("camera_url_username", "") or ""))
        self.camera_user_edit.setPlaceholderText(tr("camera_user_placeholder"))
        self.camera_pass_edit = QLineEdit(str(s.get("camera_url_password", "") or ""))
        self.camera_pass_edit.setPlaceholderText(tr("camera_pass_placeholder"))
        self.camera_pass_edit.setEchoMode(QLineEdit.Password)
        self.face_unlock_check = QCheckBox(tr("face_unlock_enabled"))
        self.face_unlock_check.setChecked(s.get("face_unlock_enabled", True))
        self.face_unlock_logon_check = QCheckBox(tr("face_unlock_logon"))
        self.face_unlock_logon_check.setChecked(s.get("face_unlock_logon_enabled", True))
        self.face_unlock_workstation_check = QCheckBox(tr("face_unlock_workstation"))
        self.face_unlock_workstation_check.setChecked(
            s.get("face_unlock_workstation_enabled", True)
        )
        self.face_unlock_check.toggled.connect(self._update_auth_scope_controls)
        self.unlock_hotkey = str(s.get("unlock_hotkey", "") or "").upper()
        self.hotkey_value = QLineEdit(_hotkey_text(self.unlock_hotkey))
        self.hotkey_value.setReadOnly(True)
        self.hotkey_value.setFixedWidth(100)
        self.hotkey_set_btn = QPushButton(tr("hotkey_set_btn"))
        self.hotkey_set_btn.clicked.connect(self._set_hotkey)
        self.hotkey_clear_btn = QPushButton(tr("hotkey_clear_btn"))
        self.hotkey_clear_btn.clicked.connect(self._clear_hotkey)
        self.start_mode = ModeSelector(
            (("signin", "unlock_start_signin"), ("manual", "unlock_start_manual")), s["unlock_start_mode"]
        )
        self.camera_mode = ModeSelector(
            (("local", "camera_local"), ("stream", "camera_stream")), s["camera_source_mode"]
        )
        for sp in (self.match_spin, self.margin_spin, self.yaw_spin, self.blink_spin,
                   self.renewal_spin, self.samples_spin, self.max_templates_spin,
                   self.lockout_fails_spin, self.lockout_secs_spin, self.camera_spin):
            sp.setFixedWidth(100)  # 窄而对齐,消除右侧大留白
        self.camera_test_btn = QPushButton(tr("camera_test_btn"))
        self.camera_test_btn.clicked.connect(self._test_camera)
        self._cam_test: CameraTestWorker | None = None
        self.liveness_check = QCheckBox(tr("liveness_check"))
        self.liveness_check.setChecked(s["liveness_enabled"])
        self.antispoof_check = QCheckBox(tr("antispoof_check"))
        self.antispoof_check.setChecked(s.get("antispoof_enabled", True))
        self.multi_face_check = QCheckBox(tr("multi_face_protection"))
        self.multi_face_check.setChecked(s.get("multi_face_protection_enabled", False))

        # 数值等选项合并写入，串流字段离开输入框后再保存。
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(400)
        self._autosave_timer.timeout.connect(self._save_pending_settings)
        self._bindings = self._setting_bindings()
        self._saved_settings = self._read_settings()
        self._pending_settings = self._saved_settings
        self._mirrors_pending = False
        reset_btn = QPushButton(tr("reset_settings"))
        reset_btn.clicked.connect(self._reset_settings)
        self.autosave_status = QLabel(tr("settings_autosave_hint"))
        self.autosave_status.setObjectName("hint")
        self.autosave_status.setWordWrap(True)
        for _get, _set, changed in self._bindings.values():
            changed.connect(self._schedule_save)
        content = QWidget()
        content.setObjectName("consolePage")
        panel_layout = QVBoxLayout(content)
        panel_layout.setContentsMargins(34, 10, 34, 24)
        panel_layout.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(page_label("params_security", "consoleTitle"), 1)
        self.autosave_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.autosave_status, 1)
        panel_layout.addLayout(header)

        def section(key, action=None):
            panel_layout.addSpacing(9)
            heading = QHBoxLayout()
            heading.addWidget(page_label(key, "consoleSection"), 1)
            if action is not None:
                heading.addWidget(action)
            panel_layout.addLayout(heading)
            panel_layout.addWidget(divider())

        def row(label_key, *controls, stretch=False):
            container = QWidget()
            form = QHBoxLayout(container)
            form.setContentsMargins(0, 0, 0, 0)
            form.setSpacing(10)
            label = label_key if isinstance(label_key, QLabel) else QLabel(tr(label_key) if label_key else "")
            label.setWordWrap(True)
            label.setFixedWidth(148)
            label.setBuddy(controls[0])
            form.addWidget(label)
            for control in controls:
                form.addWidget(control)
            if not stretch:
                form.addStretch()
            panel_layout.addWidget(container)
            return container

        section("unlock_methods", self.face_unlock_check)
        row("unlock_start_mode_label", self.start_mode)
        self.mode_help = page_label("unlock_start_mode_help")
        row(None, self.mode_help, stretch=True)
        self.hotkey_row = row("unlock_hotkey_label", self.hotkey_value,
                              self.hotkey_set_btn, self.hotkey_clear_btn)
        row("face_unlock_scope_label", self.face_unlock_logon_check, self.face_unlock_workstation_check)
        self.start_mode.changed.connect(self._update_hotkey_controls)
        self._update_hotkey_controls()
        self._update_auth_scope_controls(self.face_unlock_check.isChecked())

        section("grp_camera")
        row("video_source", self.camera_mode)
        self.camera_spin.setFixedSize(88, 34)
        self.stream_url_row = row("camera_url_label", self.camera_url_edit, stretch=True)
        self.stream_auth_row = row("camera_auth_label", self.camera_user_edit,
                                   self.camera_pass_edit, stretch=True)
        self.device_label = page_label("camera_index_label", "formLabel")
        row(self.device_label, self.camera_spin, self.camera_test_btn)
        self.camera_mode.changed.connect(self._update_camera_controls)
        self._update_camera_controls()

        section("security_protection")
        for check, help_key in (
            (self.liveness_check, "liveness_help"),
            (self.antispoof_check, "antispoof_help"),
            (self.multi_face_check, "multi_face_help"),
        ):
            security_row = QHBoxLayout()
            check.setMinimumWidth(148)
            security_row.addWidget(check)
            security_row.addWidget(page_label(help_key), 1)
            panel_layout.addLayout(security_row)

        self.advanced_params_btn = QPushButton(tr("advanced_params_show"))
        self.advanced_params_btn.setCheckable(True)
        self.advanced_params_btn.setChecked(False)
        self.advanced_params_btn.clicked.connect(self._toggle_advanced_params)
        advanced_help = QLabel(tr("advanced_params_help"))
        advanced_help.setObjectName("hint")
        advanced_help.setWordWrap(True)

        advanced_grid = QGridLayout()
        advanced_grid.setHorizontalSpacing(10)
        advanced_grid.setVerticalSpacing(8)
        advanced_grid.setColumnStretch(4, 1)
        r = 0

        def group(title_key: str) -> None:
            nonlocal r
            h = QLabel(tr(title_key))
            h.setStyleSheet("color:#666;font-weight:600;margin-top:6px;")
            advanced_grid.addWidget(h, r, 0, 1, 4)
            r += 1

        def pair(l1: str, w1, l2: str, w2) -> None:
            nonlocal r
            advanced_grid.addWidget(QLabel(tr(l1)), r, 0)
            advanced_grid.addWidget(w1, r, 1)
            advanced_grid.addWidget(QLabel(tr(l2)), r, 2)
            advanced_grid.addWidget(w2, r, 3)
            r += 1

        group("grp_recognition")
        pair("match_threshold_label", self.match_spin, "match_margin_label", self.margin_spin)
        group("grp_liveness")
        pair("yaw_label", self.yaw_spin, "blink_count_label", self.blink_spin)
        group("grp_lockout")
        pair("lockout_fails_label", self.lockout_fails_spin, "lockout_secs_label", self.lockout_secs_spin)
        group("grp_enroll")
        pair("renewal_interval_label", self.renewal_spin, "samples_label", self.samples_spin)
        advanced_grid.addWidget(QLabel(tr("max_templates_label")), r, 0)
        advanced_grid.addWidget(self.max_templates_spin, r, 1)

        self.advanced_params_panel = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_params_panel)
        advanced_layout.setContentsMargins(0, 4, 0, 0)
        advanced_layout.setSpacing(6)
        advanced_layout.addWidget(advanced_help)
        advanced_layout.addLayout(advanced_grid)
        self.advanced_params_panel.hide()

        panel_layout.addStretch()
        panel_layout.addWidget(divider())
        self.update_status = QLabel()
        self.update_status.setWordWrap(True)
        self.update_status.hide()
        self.update_progress = QProgressBar()
        self.update_progress.setRange(0, 100)
        self.update_progress.hide()
        self.update_btn = QPushButton(tr("update_check"))
        self.update_btn.clicked.connect(self._check_update)
        self.update_download_btn = QPushButton(tr("update_download"))
        self.update_download_btn.clicked.connect(self._download_update)
        self.update_download_btn.hide()
        self.update_install_btn = QPushButton(tr("update_install"))
        self.update_install_btn.clicked.connect(self._install_update)
        self.update_install_btn.hide()
        footer = QHBoxLayout()
        footer.addWidget(self.advanced_params_btn)
        footer.addWidget(self.update_btn)
        footer.addStretch()
        footer.addWidget(reset_btn)
        panel_layout.addLayout(footer)
        panel_layout.addWidget(self.advanced_params_panel)
        panel_layout.addWidget(self.update_status)
        panel_layout.addWidget(self.update_progress)
        update_actions = QHBoxLayout()
        update_actions.addWidget(self.update_download_btn)
        update_actions.addWidget(self.update_install_btn)
        update_actions.addStretch()
        panel_layout.addLayout(update_actions)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(_scrollable_page(content))

    def _update_camera_controls(self) -> None:
        stream = self.camera_mode.value() == "stream"
        self.device_label.setText("" if stream else tr("camera_index_label"))
        self.camera_spin.setVisible(not stream)
        self.stream_url_row.setVisible(stream)
        self.stream_auth_row.setVisible(stream)

    def _update_auth_scope_controls(self, enabled: bool) -> None:
        self.face_unlock_logon_check.setEnabled(enabled)
        self.face_unlock_workstation_check.setEnabled(enabled)

    def _toggle_advanced_params(self, checked: bool) -> None:
        self.advanced_params_panel.setVisible(checked)
        key = "advanced_params_hide" if checked else "advanced_params_show"
        self.advanced_params_btn.setText(tr(key))

    @staticmethod
    def _dspin(lo, hi, step, val) -> QDoubleSpinBox:
        sp = QDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setValue(val)
        return sp

    def _check_update(self) -> None:
        if self._update_check is not None and self._update_check.isRunning():
            return
        self.update_btn.setEnabled(False)
        self.update_download_btn.hide()
        self.update_install_btn.hide()
        self._update_candidate = None
        self._update_installer = None
        self.update_status.show()
        self.update_status.setText(tr("update_checking"))
        self._update_check = UpdateCheckWorker()
        self._update_check.checked.connect(self._on_update_checked)
        self._update_check.failed.connect(self._on_update_failed)
        self._update_check.finished.connect(lambda: self.update_btn.setEnabled(True))
        self._update_check.start()

    def _on_update_checked(self, candidate: UpdateCandidate) -> None:
        self._update_candidate = candidate
        if candidate.is_newer is False:
            self.update_status.setText(tr("update_current", version=display_version()))
            return
        if candidate.is_newer is None:
            self.update_status.setText(tr("update_dev_available", version=str(candidate.version)))
        else:
            self.update_status.setText(tr("update_available", version=str(candidate.version)))
        self.update_download_btn.show()

    def _on_update_failed(self, code: str, _detail: str) -> None:
        self.update_status.setText(tr(_update_error_key(code)))

    def _download_update(self) -> None:
        if self._update_candidate is None:
            return
        self.update_btn.setEnabled(False)
        self.update_download_btn.setEnabled(False)
        self.update_progress.setValue(0)
        self.update_progress.show()
        self.update_status.setText(tr("update_downloading"))
        self._update_download = UpdateDownloadWorker(self._update_candidate)
        self._update_download.progress.connect(self._on_update_progress)
        self._update_download.downloaded.connect(self._on_update_downloaded)
        self._update_download.failed.connect(self._on_update_failed)
        self._update_download.finished.connect(self._on_update_download_finished)
        self._update_download.start()

    def _on_update_progress(self, downloaded: int, total: int) -> None:
        self.update_progress.setValue(int(downloaded * 100 / total) if total else 0)

    def _on_update_downloaded(self, path: str) -> None:
        self.update_progress.setValue(100)
        self._update_installer = Path(path)
        if config.IS_INSTALLED and get_build_info().signer_sha256:
            self.update_status.setText(tr("update_ready"))
            self.update_install_btn.show()
        else:
            self.update_status.setText(tr("update_downloaded", path=path))
        self.update_download_btn.setText(tr("update_download_again"))

    def _install_update(self) -> None:
        if (
            self._update_installer is None
            or self._update_candidate is None
            or not self._update_installer.is_file()
        ):
            return
        build_info = get_build_info()
        try:
            if not build_info.signer_sha256:
                raise UpdateError(UpdateErrorCode.VERIFY, "release build has no signer pin")
            verify_installer(
                self._update_installer,
                self._update_candidate,
                build_info.signer_sha256,
            )
        except Exception:  # noqa: BLE001 文件/签名平台 API 任一异常都必须 fail closed
            self._update_installer.unlink(missing_ok=True)
            self._update_installer = None
            self.update_install_btn.hide()
            self.update_status.setText(tr("update_error_verify"))
            return
        import ctypes

        shell_execute = ctypes.windll.shell32.ShellExecuteW
        shell_execute.restype = ctypes.c_void_p
        result = shell_execute(
            None,
            "runas",
            str(self._update_installer),
            f"/FaceHelloParentPID={os.getpid()}",
            str(self._update_installer.parent),
            1,
        )
        if int(result or 0) <= 32:
            QMessageBox.warning(
                self, tr("update_title"), tr("update_launch_failed", msg=int(result or 0))
            )
            return
        window = self.window()
        if window is not None:
            window.close()

    def _on_update_download_finished(self) -> None:
        self.update_btn.setEnabled(True)
        self.update_download_btn.setEnabled(True)

    def _setting_bindings(self) -> dict:
        """自动保存与恢复默认值共用的控件绑定。"""
        def spin(w):
            return (w.value, w.setValue, w.valueChanged)

        def check(w):
            return (w.isChecked, w.setChecked, w.toggled)

        def line(w, *, strip=False):
            getter = (lambda: w.text().strip()) if strip else w.text
            return (getter, w.setText, w.editingFinished)

        return {
            "liveness_enabled": check(self.liveness_check),
            "antispoof_enabled": check(self.antispoof_check),
            "multi_face_protection_enabled": check(self.multi_face_check),
            "match_threshold": spin(self.match_spin),
            "match_margin": spin(self.margin_spin),
            "yaw_threshold_deg": spin(self.yaw_spin),
            "required_blinks": spin(self.blink_spin),
            "renew_days": spin(self.renewal_spin),
            "enroll_samples": spin(self.samples_spin),
            "max_templates_per_name": spin(self.max_templates_spin),
            "lockout_max_fails": spin(self.lockout_fails_spin),
            "lockout_seconds": spin(self.lockout_secs_spin),
            "camera_index": spin(self.camera_spin),
            "camera_url": line(self.camera_url_edit, strip=True),
            "camera_url_username": line(self.camera_user_edit, strip=True),
            "camera_url_password": line(self.camera_pass_edit),
            "unlock_start_mode": (self.start_mode.value, self.start_mode.set_value,
                                  self.start_mode.changed),
            "camera_source_mode": (self.camera_mode.value, self.camera_mode.set_value,
                                   self.camera_mode.changed),
            "face_unlock_enabled": check(self.face_unlock_check),
            "face_unlock_logon_enabled": check(self.face_unlock_logon_check),
            "face_unlock_workstation_enabled": check(self.face_unlock_workstation_check),
        }

    def _schedule_save(self, *_args) -> None:
        self._pending_settings = self._read_settings()
        self.autosave_status.setText(tr("settings_save_pending"))
        self._autosave_timer.start()

    def _save_pending_settings(self) -> None:
        self._save(self._pending_settings)

    def _read_settings(self) -> dict:
        values = {key: get() for key, (get, _set, _changed) in self._bindings.items()}
        values["unlock_hotkey"] = self.unlock_hotkey
        return values

    def _save(self, values: dict | None = None) -> bool:
        self._autosave_timer.stop()
        if values is None:
            values = self._read_settings()
        changed = {key: value for key, value in values.items() if value != self._saved_settings[key]}
        if not changed and not self._mirrors_pending:
            if self.autosave_status.text() != tr("settings_autosaved"):
                self.autosave_status.setText(tr("settings_autosave_hint"))
            return True
        # 串流地址无效时保留上一份配置，且不在自动保存时弹窗。
        try:
            camera_source(values)
        except CameraSourceError:
            self.autosave_status.setText(tr("camera_url_invalid"))
            return False
        if changed:
            previous = self.store.get_settings()
            self.store.update_settings(**changed)
            try:
                self.store.save()
            except Exception:  # noqa: BLE001 文件或 DPAPI 出错时恢复共享 FaceStore 中的设置
                self.store.update_settings(**{key: previous[key] for key in changed})
                self.autosave_status.setText(tr("settings_save_failed"))
                return False
            self._saved_settings = values
            self._mirrors_pending |= bool(changed.keys() & {
                "unlock_hotkey", "unlock_start_mode", "face_unlock_enabled",
                "face_unlock_logon_enabled", "face_unlock_workstation_enabled",
            })
        if self._mirrors_pending:
            synced = (
                save_hotkey_mirror(values["unlock_hotkey"]),
                save_unlock_start_mode_mirror(values["unlock_start_mode"]),
                save_auth_scope_mirror(
                    values["face_unlock_enabled"],
                    values["face_unlock_logon_enabled"],
                    values["face_unlock_workstation_enabled"],
                ),
            )
            if not all(synced):
                self.autosave_status.setText(tr("unlock_start_sync_failed"))
                return False
            self._mirrors_pending = False
        self.autosave_status.setText(tr("settings_autosaved"))
        return True

    def _reset_settings(self) -> None:
        """确认后把本页所有设置恢复为 config.DEFAULTS 并立即保存;不动人脸库与 LSA 密码。"""
        answer = QMessageBox.question(self, tr("reset_settings"), tr("reset_settings_confirm"))
        if answer != QMessageBox.StandardButton.Yes:
            return
        for key, (_get, set_value, _changed) in self._bindings.items():
            set_value(config.DEFAULTS[key])
        self.unlock_hotkey = config.DEFAULTS["unlock_hotkey"]
        self.hotkey_value.setText(_hotkey_text(self.unlock_hotkey))
        self._save()

    def _update_hotkey_controls(self) -> None:
        manual = self.start_mode.value() == "manual"
        self.hotkey_row.setVisible(manual)
        self.mode_help.setText(tr("manual_mode_help" if manual else "unlock_start_mode_help"))

    def _set_hotkey(self) -> None:
        dlg = HotkeyDialog(self)
        if dlg.exec() == QDialog.Accepted:
            self.unlock_hotkey = dlg.value
            self.hotkey_value.setText(_hotkey_text(self.unlock_hotkey))
            self._schedule_save()

    def _clear_hotkey(self) -> None:
        self.unlock_hotkey = ""
        self.hotkey_value.setText(_hotkey_text(self.unlock_hotkey))
        self._schedule_save()

    def _sync_camera_url_echo(self, text: str) -> None:
        mode = (QLineEdit.Password if _url_may_contain_secret(text)
                else QLineEdit.Normal)
        if self.camera_url_edit.echoMode() != mode:
            self.camera_url_edit.setEchoMode(mode)

    def _test_camera(self) -> None:
        """用当前(未保存的)串流 URL 或索引抓一帧弹窗预览,确认是不是想要的那台摄像头。"""
        source = _resolve_camera_source(self, self._read_settings())
        if source is None:
            return
        self.camera_test_btn.setEnabled(False)  # 防重入
        self._cam_test = CameraTestWorker(source)
        self._cam_test.ok.connect(self._on_cam_test_ok)
        self._cam_test.failed.connect(lambda _e: self._on_cam_test_fail(describe_source(source)))
        self._cam_test.finished.connect(lambda: self.camera_test_btn.setEnabled(True))
        self._cam_test.start()

    def _on_cam_test_ok(self, img: QImage) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("camera_test_title"))
        lbl = QLabel()
        lbl.setFixedSize(PREVIEW_W // 2, PREVIEW_H // 2)
        lbl.setAlignment(Qt.AlignCenter)
        _show_frame(lbl, img)
        lay = QVBoxLayout(dlg)
        lay.addWidget(lbl)
        dlg.exec()

    def _on_cam_test_fail(self, idx: str) -> None:
        QMessageBox.warning(self, tr("camera_test_title"), tr("camera_test_fail", idx=idx))


def _is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _relaunch_elevated() -> bool:
    import ctypes

    shell_execute = ctypes.windll.shell32.ShellExecuteW
    shell_execute.restype = ctypes.c_void_p
    result = shell_execute(
        None, "runas", sys.executable, "-E -s -m app.main", str(config.INSTALL_ROOT), 1
    )
    return int(result or 0) > 32


def _run_service(*args: str) -> tuple[int, str]:
    """调 `python winservice_main.py <args>`(install/start/stop/remove)。需管理员。"""
    import subprocess

    flags = ["-E", "-s"] if config.IS_INSTALLED else []
    cmd = [sys.executable, *flags, str(config.ROOT / "winservice_main.py"), *args]
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def _service_status() -> str:
    try:
        st = probes.query_service().status
        key = probes.service_state_key(st)
        return tr(key) if key else tr("svc_code", st=st)
    except Exception:  # noqa: BLE001 多半是未安装
        return tr("svc_not_installed")


class ServiceTab(QWidget):
    """服务与凭据:设 LSA 解锁密码 + 安装/启停 LocalSystem 自启服务。需管理员。"""

    def __init__(self, store: FaceStore):
        super().__init__()
        self.store = store
        self.user = console_account_name()
        self.is_admin = _is_admin()
        self.diag_worker: DiagnosticsWorker | None = None
        self.diag_report: DiagnosticReport | None = None

        self.pwd_edit = QLineEdit()
        self.pwd_edit.setEchoMode(QLineEdit.Password)
        self.pwd_edit.setPlaceholderText(tr("unlock_pwd_placeholder"))
        save_pwd_btn = QPushButton(tr("save_unlock_pwd"))
        save_pwd_btn.setObjectName("accent")
        save_pwd_btn.clicked.connect(self._save_pwd)

        install_btn = QPushButton(tr("install_autostart"))
        install_btn.setObjectName("accent")
        install_btn.clicked.connect(self._install)
        start_btn = QPushButton(tr("btn_start"))
        start_btn.clicked.connect(lambda: self._svc_cmd("start"))
        stop_btn = QPushButton(tr("btn_stop"))
        stop_btn.clicked.connect(lambda: self._svc_cmd("stop"))
        remove_btn = QPushButton(tr("btn_uninstall"))
        remove_btn.setObjectName("danger")
        remove_btn.clicked.connect(self._remove)
        refresh_btn = QPushButton(tr("btn_refresh"))
        refresh_btn.clicked.connect(self._refresh_status)
        register_btn = QPushButton(tr("register_cp"))
        register_btn.setObjectName("accent")
        register_btn.clicked.connect(lambda: self._register_cp(unregister=False))
        unregister_btn = QPushButton(tr("unregister_cp"))
        unregister_btn.setObjectName("danger")
        unregister_btn.clicked.connect(lambda: self._register_cp(unregister=True))
        self.svc_status = QLabel("—")
        self.svc_status.setObjectName("hint")
        self.diag_run_btn = QPushButton(tr("diag_run"))
        self.diag_run_btn.setObjectName("accent")
        self.diag_run_btn.clicked.connect(self._run_diagnostics)
        self.diag_copy_btn = QPushButton(tr("diag_copy"))
        self.diag_copy_btn.setEnabled(False)
        self.diag_copy_btn.clicked.connect(self._copy_diagnostics)
        self.diag_summary = QLabel(tr("readiness_pending"))
        self.diag_summary.setObjectName("hint")
        self.diag_table = QTableWidget(0, 4)
        self.diag_table.setHorizontalHeaderLabels(
            [tr("diag_col_item"), tr("diag_col_status"), tr("diag_col_detail"), tr("diag_col_advice")]
        )
        self.diag_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.diag_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.diag_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.diag_table.setWordWrap(False)
        self.diag_table.setMinimumHeight(190)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(200)
        self.log_view.setMinimumHeight(180)
        self.log_view.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log_view.setPlainText(tr("diag_log_empty_tail"))
        self.log_summary = QLabel(tr("diag_log_pending"))
        self.log_summary.setObjectName("hint")
        self.log_summary.setWordWrap(True)
        self.log_refresh_btn = QPushButton(tr("diag_log_refresh"))
        self.log_refresh_btn.clicked.connect(self._refresh_log)
        self.log_open_btn = QPushButton(tr("diag_log_open_dir"))
        self.log_open_btn.clicked.connect(self._open_log_directory)
        self.diag_export_btn = QPushButton(tr("diag_export"))
        self.diag_export_btn.setEnabled(False)
        self.diag_export_btn.clicked.connect(self._export_diagnostics)

        # 这些动作都需管理员,非管理员时禁用
        self._admin_widgets = [
            self.pwd_edit, save_pwd_btn, install_btn, start_btn, stop_btn, remove_btn,
            register_btn, unregister_btn,
        ]

        account_lbl = QLabel(tr("current_account", user=self.user))
        account_lbl.setObjectName("hint")

        readiness_title = QLabel(tr("readiness_title"))
        readiness_title.setObjectName("h2")
        self.diag_summary.setText(tr("readiness_pending"))
        self.diag_summary.setWordWrap(True)

        unlock_title = QLabel(tr("unlock_config_title"))
        unlock_title.setObjectName("h2")
        unlock_help = QLabel(tr("unlock_config_help"))
        unlock_help.setObjectName("hint")
        unlock_help.setWordWrap(True)

        diag_title = QLabel(tr("diag_title"))
        diag_title.setObjectName("h2")
        log_title = QLabel(tr("diag_log_title"))
        log_title.setObjectName("h2")

        self.advanced_btn = QPushButton(tr("advanced_show"))
        self.advanced_btn.setCheckable(True)
        self.advanced_btn.setChecked(False)
        self.advanced_btn.clicked.connect(self._toggle_advanced)
        advanced_help = QLabel(tr("advanced_help"))
        advanced_help.setObjectName("hint")
        advanced_help.setWordWrap(True)
        service_title = QLabel(tr("service_maintenance_title"))
        service_title.setObjectName("h2")
        cp_title = QLabel(tr("cp_maintenance_title"))
        cp_title.setObjectName("h2")

        self.advanced_panel = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_panel)
        advanced_layout.setContentsMargins(0, 8, 0, 0)
        advanced_layout.setSpacing(8)
        advanced_layout.addWidget(advanced_help)
        advanced_layout.addWidget(service_title)
        svc_row = QHBoxLayout()
        for b in (install_btn, start_btn, stop_btn, remove_btn, refresh_btn):
            svc_row.addWidget(b)
        svc_row.addStretch(1)
        advanced_layout.addLayout(svc_row)
        advanced_layout.addWidget(self.svc_status)
        advanced_layout.addWidget(cp_title)
        cp_row = QHBoxLayout()
        cp_row.addWidget(register_btn)
        cp_row.addWidget(unregister_btn)
        cp_row.addStretch(1)
        advanced_layout.addLayout(cp_row)
        self.advanced_panel.hide()

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(20, 18, 20, 18)
        content_layout.setSpacing(8)
        content_layout.addWidget(account_lbl)
        if not self.is_admin:
            warn = QLabel(tr("admin_warn"))
            warn.setStyleSheet(f"color:{DANGER};")
            warn.setWordWrap(True)
            content_layout.addWidget(warn)

        content_layout.addSpacing(8)
        content_layout.addWidget(readiness_title)
        content_layout.addWidget(self.diag_summary)
        diag_row = QHBoxLayout()
        diag_row.addWidget(self.diag_run_btn)
        diag_row.addWidget(self.diag_copy_btn)
        diag_row.addStretch(1)
        content_layout.addLayout(diag_row)

        content_layout.addSpacing(12)
        content_layout.addWidget(unlock_title)
        content_layout.addWidget(unlock_help)
        pwd_row = QHBoxLayout()
        pwd_row.addWidget(self.pwd_edit, 1)
        pwd_row.addWidget(save_pwd_btn)
        content_layout.addLayout(pwd_row)

        content_layout.addSpacing(12)
        content_layout.addWidget(diag_title)
        content_layout.addWidget(self.diag_table)

        content_layout.addSpacing(12)
        content_layout.addWidget(log_title)
        content_layout.addWidget(self.log_summary)
        log_actions = QHBoxLayout()
        log_actions.addWidget(self.log_refresh_btn)
        log_actions.addWidget(self.log_open_btn)
        log_actions.addWidget(self.diag_export_btn)
        log_actions.addStretch(1)
        content_layout.addLayout(log_actions)
        content_layout.addWidget(self.log_view)

        content_layout.addSpacing(12)
        content_layout.addWidget(
            self.advanced_btn,
            alignment=Qt.AlignmentFlag.AlignLeft,
        )
        content_layout.addWidget(self.advanced_panel)
        content_layout.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(_scrollable_page(content))

        if not self.is_admin:
            for w in self._admin_widgets:
                w.setEnabled(False)
        self._refresh_status()

    def _toggle_advanced(self, checked: bool) -> None:
        self.advanced_panel.setVisible(checked)
        self.advanced_btn.setText(tr("advanced_hide" if checked else "advanced_show"))

    def _save_pwd(self) -> None:
        pwd = self.pwd_edit.text()
        if not pwd:
            QMessageBox.warning(self, tr("tip"), tr("enter_pwd"))
            return
        try:
            cred_vault.store_password(self.user, pwd)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, tr("failed_title"), tr("lsa_write_fail", e=e))
            return
        self.pwd_edit.clear()
        QMessageBox.information(self, tr("done_title"), tr("pwd_saved", user=self.user))

    def _svc_cmd(self, action: str) -> None:
        rc, out = _run_service(action)
        self._refresh_status()
        if rc != 0:
            QMessageBox.warning(self, action, out or tr("ret_code", action=action, rc=rc))

    def _install(self) -> None:
        # 注意:HandleCommandLine 要求选项在命令之前(--startup auto install)
        rc, out = _run_service("--startup", "auto", "install")
        if rc == 0:
            _run_service("start")
            self._refresh_status()
            QMessageBox.information(self, tr("install_title"), tr("install_ok"))
        else:
            self._refresh_status()
            QMessageBox.warning(self, tr("install_title"), out or tr("ret_code_simple", rc=rc))

    def _remove(self) -> None:
        _run_service("stop")
        rc, out = _run_service("remove")
        self._refresh_status()
        if rc != 0:
            QMessageBox.warning(self, tr("uninstall_title"), out or tr("ret_code_simple", rc=rc))

    def _register_cp(self, unregister: bool) -> None:
        """regsvr32 注册/反注册 CP DLL(锁屏磁贴)。安装包已自动做,此处供排错/手动刷新。"""
        import subprocess

        action = tr("act_unregister") if unregister else tr("act_register")
        dll = config.CP_DLL
        if not dll.exists():
            QMessageBox.warning(self, tr("dll_not_found_title"), tr("dll_not_found", dll=dll))
            return
        args = ["regsvr32", "/s"] + (["/u"] if unregister else []) + [str(dll)]
        p = subprocess.run(args, capture_output=True, text=True)
        if p.returncode == 0:
            QMessageBox.information(self, action, tr("cp_action_done", action=action))
        else:
            msg = (p.stdout + p.stderr).strip()
            QMessageBox.warning(self, action, msg or tr("regsvr_code", rc=p.returncode))

    def _refresh_status(self) -> None:
        self.svc_status.setText(tr("svc_status_prefix") + _service_status())

    def _run_diagnostics(self) -> None:
        self.diag_run_btn.setEnabled(False)
        self.diag_copy_btn.setEnabled(False)
        self.diag_export_btn.setEnabled(False)
        self.diag_report = None
        self.diag_table.setRowCount(0)
        lang = self.store.get_settings().get("language", "zh")
        self.diag_worker = DiagnosticsWorker(lang)
        self.diag_worker.progress.connect(self._on_diag_progress)
        self.diag_worker.done.connect(self._on_diag_done)
        self.diag_worker.finished.connect(self._on_diag_finished)
        self.diag_worker.start()

    def _on_diag_progress(self, step: str) -> None:
        self.diag_summary.setStyleSheet("")
        self.diag_summary.setText(tr("readiness_running", step=step))

    def _on_diag_done(self, report: DiagnosticReport) -> None:
        self.diag_report = report
        lang = self.store.get_settings().get("language", "zh")
        status = status_label(report.overall_status, lang)
        color = SUCCESS if report.overall_status == "ok" else DANGER
        self.diag_summary.setStyleSheet(f"color:{color};font-weight:600;")
        self.diag_summary.setText(tr("readiness_result", status=status))
        self._load_diag_table(report)
        self._show_log_snapshot(report.service_log)

    def _on_diag_finished(self) -> None:
        self.diag_worker = None
        self.diag_run_btn.setEnabled(True)
        ready = self.diag_report is not None
        self.diag_copy_btn.setEnabled(ready)
        self.diag_export_btn.setEnabled(ready and self.diag_report.service_log is not None)

    def _load_diag_table(self, report: DiagnosticReport) -> None:
        lang = self.store.get_settings().get("language", "zh")
        colors = {
            "ok": SUCCESS,
            "warn": WARNING,
            "fail": DANGER,
            "info": TEXT_MUTED,
        }
        self.diag_table.setRowCount(len(report.items))
        for row, item in enumerate(report.items):
            cells = [item.name, status_label(item.status, lang), item.detail, item.advice]
            for col, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                if col == 1:
                    cell.setForeground(QBrush(QColor(colors.get(item.status, TEXT_MUTED))))
                self.diag_table.setItem(row, col, cell)
        self.diag_table.resizeRowsToContents()

    def _show_log_snapshot(self, snapshot: ServiceLogSnapshot | None) -> None:
        if snapshot is None:
            self.log_summary.setText(tr("diag_log_pending"))
            self.log_view.setPlainText(tr("diag_log_empty_tail"))
            return
        self.log_summary.setText(
            tr(
                "diag_log_summary",
                path=snapshot.path,
                mtime=snapshot.modified_at.isoformat(sep=" ", timespec="seconds"),
                warnings=snapshot.warnings,
                errors=snapshot.errors,
            )
        )
        text = snapshot.tail or tr("diag_log_empty_tail")
        self.log_view.setPlainText(text)
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _refresh_log(self) -> None:
        try:
            snapshot = read_service_log()
        except FileNotFoundError:
            self.log_summary.setText(tr("diag_log_missing", path=config.DATA_DIR / "service.log"))
            self.log_view.setPlainText(tr("diag_log_empty_tail"))
            self.diag_export_btn.setEnabled(False)
        except OSError as exc:
            self.log_summary.setText(tr("diag_log_read_fail", e=exc))
            self.log_view.setPlainText(tr("diag_log_empty_tail"))
            self.diag_export_btn.setEnabled(False)
        else:
            self._show_log_snapshot(snapshot)
            if self.diag_report is not None:
                self.diag_report.service_log = snapshot
                self.diag_export_btn.setEnabled(True)

    def _open_log_directory(self) -> None:
        path = config.DATA_DIR
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(
                self, tr("diag_log_title"), tr("diag_log_open_fail", path=path)
            )

    def _export_diagnostics(self) -> None:
        if self.diag_report is None:
            return
        stamp = self.diag_report.started_at.strftime("%Y%m%d-%H%M%S")
        default = str(Path.home() / "Desktop" / tr("diag_export_default", time=stamp))
        selected, _ = QFileDialog.getSaveFileName(
            self, tr("diag_export"), default, tr("diag_export_filter")
        )
        if not selected:
            return
        try:
            stores = [self.store]
            if not self.store.is_current():
                stores.append(FaceStore(self.store.path).load())
            names = [p.name for store in stores for p in store.list_profiles()]
            names.extend(link.target_name for store in stores for link in store.account_links)
            path = export_diagnostic_bundle(
                Path(selected),
                self.diag_report,
                self.store.get_settings().get("language", "zh"),
                profile_names=names,
            )
        except Exception as exc:  # The latest store may also fail decryption or legacy decoding.
            QMessageBox.warning(
                self, tr("diag_export"), tr("diag_export_fail", e=exc)
            )
            return
        QMessageBox.information(
            self, tr("diag_export"), tr("diag_export_ok", path=path)
        )

    def _copy_diagnostics(self) -> None:
        if self.diag_report is None:
            return
        lang = self.store.get_settings().get("language", "zh")
        QApplication.clipboard().setText(self.diag_report.to_text(lang))
        QMessageBox.information(self, tr("diag_title"), tr("diag_copy_ok"))


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("rootWindow")
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._drag_pos: QPoint | None = None
        self._closing = False
        self._close_ready = False
        self.detector = FaceDetector()  # 惰性加载,首次推理时才载入模型
        self.store = FaceStore().load()
        # 建任何控件前先按持久化设置定语言;切换语言改的是设置,重启控制台后整体生效
        set_lang(self.store.get_settings().get("language", "zh"))
        self.setWindowTitle(tr("app_title"))

        self.enroll_tab = EnrollTab(self.detector, self.store)
        self.auth_tab = AuthTab(self.detector, self.store)
        self.service_tab = ServiceTab(self.store)
        self.settings_tab = SettingsTab(self.store)
        self.stack = QStackedWidget()
        for page in (self.enroll_tab, self.auth_tab, self.service_tab, self.settings_tab):
            self.stack.addWidget(page)

        self.lang_combo = QComboBox()
        self.lang_combo.addItem("中文", "zh")
        self.lang_combo.addItem("English", "en")
        self.lang_combo.setCurrentIndex(0 if self.store.get_settings().get("language", "zh") != "en" else 1)
        self.lang_combo.setToolTip("重启后生效 / Takes effect after restart")
        self.lang_combo.currentIndexChanged.connect(self._on_lang_changed)  # 连在 setCurrentIndex 之后,避免启动误触
        self.status_label = QLabel(tr("model_loading"))
        self.status_label.setStyleSheet(f"color:{WARNING};background:transparent;")

        self.nav_buttons: list[QPushButton] = []
        nav_col = QVBoxLayout()
        nav_col.setContentsMargins(0, 0, 0, 0)
        nav_col.setSpacing(6)
        for i, text in enumerate((tr("tab_enroll"), tr("tab_test"), tr("tab_service"), tr("tab_settings"))):
            btn = QPushButton(text.replace("&", "&&"))
            btn.setObjectName("navButton")
            btn.setCheckable(True)
            btn.setIcon(console_icon(("face", "test", "service", "settings")[i]))
            btn.setProperty("pageIndex", i)
            if i == 2:
                btn.setToolTip(tr("tab_service_tooltip"))
            btn.clicked.connect(self._on_nav_clicked)
            self.nav_buttons.append(btn)
            nav_col.addWidget(btn)
        self.nav_buttons[0].setChecked(True)

        brand = QLabel("FaceHello")
        brand.setObjectName("brand")
        self.status_label.setObjectName("sideHint")
        self.status_label.setWordWrap(True)

        sidebar = QWidget()
        sidebar.setObjectName("sideBar")
        sidebar.setFixedWidth(max(210, 36 + max(btn.sizeHint().width() for btn in self.nav_buttons)))
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(18, 28, 18, 16)
        side_layout.setSpacing(12)
        brand_row = QHBoxLayout()
        brand_icon = QLabel()
        brand_icon.setPixmap(console_icon("face", "#a64d31", 28).pixmap(28, 28))
        brand_icon.setStyleSheet("background:transparent")
        brand_row.addWidget(brand_icon)
        brand_row.addWidget(brand)
        brand_row.addStretch()
        side_layout.addLayout(brand_row)
        side_layout.addSpacing(10)
        side_layout.addLayout(nav_col)
        side_layout.addStretch(1)
        lang_label = QLabel(tr("console_language"))
        lang_label.setObjectName("sideHint")
        self.lang_combo.setObjectName("sideCombo")
        side_layout.addWidget(lang_label)
        side_layout.addWidget(self.lang_combo)
        side_layout.addWidget(self.status_label)

        content = QWidget()
        content.setObjectName("contentPanel")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.addWidget(self.stack)

        self.title_bar = QWidget()
        self.title_bar.setObjectName("titleBar")
        self.title_bar.setFixedHeight(32)
        self.title_bar.installEventFilter(self)
        min_btn = CaptionButton("min")
        max_btn = CaptionButton("max")
        close_btn = CaptionButton("close")
        self.max_btn = max_btn
        min_btn.clicked.connect(self.showMinimized)
        max_btn.clicked.connect(self._toggle_max_restore)
        close_btn.clicked.connect(self.close)

        title_layout = QHBoxLayout(self.title_bar)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(4)
        title_layout.addStretch(1)
        title_layout.addWidget(min_btn)
        title_layout.addWidget(max_btn)
        title_layout.addWidget(close_btn)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(sidebar)
        content_layout.setSpacing(0)
        content_layout.insertWidget(0, self.title_bar)
        body.addWidget(content, 1)

        shell = QWidget()
        shell.setObjectName("windowShell")
        shell_layout = QVBoxLayout(shell)
        shell_layout.setContentsMargins(1, 1, 1, 1)
        shell_layout.setSpacing(8)
        shell_layout.addLayout(body, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(shell)

        self._resize_handles = [
            ResizeHandle(self, Qt.Edge.TopEdge | Qt.Edge.LeftEdge, Qt.CursorShape.SizeFDiagCursor),
            ResizeHandle(self, Qt.Edge.TopEdge, Qt.CursorShape.SizeVerCursor),
            ResizeHandle(self, Qt.Edge.TopEdge | Qt.Edge.RightEdge, Qt.CursorShape.SizeBDiagCursor),
            ResizeHandle(self, Qt.Edge.RightEdge, Qt.CursorShape.SizeHorCursor),
            ResizeHandle(self, Qt.Edge.BottomEdge | Qt.Edge.RightEdge, Qt.CursorShape.SizeFDiagCursor),
            ResizeHandle(self, Qt.Edge.BottomEdge, Qt.CursorShape.SizeVerCursor),
            ResizeHandle(self, Qt.Edge.BottomEdge | Qt.Edge.LeftEdge, Qt.CursorShape.SizeBDiagCursor),
            ResizeHandle(self, Qt.Edge.LeftEdge, Qt.CursorShape.SizeHorCursor),
        ]
        self._layout_resize_handles()

        # 启动即后台预加载识别模型,把加载耗时挪出录入/解锁路径
        self._warmup = WarmupWorker(self.detector)
        self._warmup.ready.connect(self._on_ready)
        self._warmup.start()

        self._warn_renewal_due()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.title_bar:
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if event.type() == QEvent.MouseMove and self._drag_pos is not None:
                if event.buttons() & Qt.LeftButton:
                    if self.isMaximized():
                        self.showNormal()
                    self.move(event.globalPosition().toPoint() - self._drag_pos)
                    return True
            if event.type() == QEvent.MouseButtonRelease:
                self._drag_pos = None
                return True
            if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                self._toggle_max_restore()
                return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_resize_handles()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self._layout_resize_handles()

    def _layout_resize_handles(self) -> None:
        if not hasattr(self, "_resize_handles"):
            return
        w, h = self.width(), self.height()
        border = 8
        corner = 16
        geometries = [
            (0, 0, corner, corner),
            (corner, 0, max(0, w - corner * 2), border),
            (w - corner, 0, corner, corner),
            (w - border, corner, border, max(0, h - corner * 2)),
            (w - corner, h - corner, corner, corner),
            (corner, h - border, max(0, w - corner * 2), border),
            (0, h - corner, corner, corner),
            (0, corner, border, max(0, h - corner * 2)),
        ]
        visible = not self.isMaximized()
        for handle, geometry in zip(self._resize_handles, geometries):
            handle.setGeometry(*geometry)
            handle.setVisible(visible)
            if visible:
                handle.raise_()

    def _toggle_max_restore(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self.max_btn.set_kind("max")
        else:
            self.showMaximized()
            self.max_btn.set_kind("restore")

    def _on_nav_clicked(self) -> None:
        btn = self.sender()
        if not isinstance(btn, QPushButton):
            return
        index = int(btn.property("pageIndex"))
        self.stack.setCurrentIndex(index)
        for nav in self.nav_buttons:
            nav.setChecked(nav is btn)

    def _on_lang_changed(self) -> None:
        lang = self.lang_combo.currentData()
        previous = self.store.get_settings()["language"]
        self.store.update_settings(language=lang)
        try:
            self.store.save()
        except Exception:
            self.store.update_settings(language=previous)
            self.lang_combo.blockSignals(True)
            self.lang_combo.setCurrentIndex(self.lang_combo.findData(previous))
            self.lang_combo.blockSignals(False)
            QMessageBox.warning(self, tr("failed_title"), tr("settings_save_failed"))
            return
        save_lang_mirror(lang)  # 锁屏磁贴(C++ CP)据此切换;尽力而为
        # 双语提示:切换后当前进程仍是旧语言,故消息固定双语,两种用户都读得懂
        QMessageBox.information(
            self, "Language / 语言",
            "已切换,重启控制台后整体生效。\nSwitched. Restart the console to apply.",
        )

    def _on_ready(self) -> None:
        self.status_label.setText(tr("model_ready"))
        self.status_label.setStyleSheet(f"color:{SUCCESS};background:transparent;")

    def _warn_renewal_due(self) -> None:
        due = list(dict.fromkeys(
            p.name for p in self.store.list_profiles() if p.renewal_due
        ))
        if due:
            QMessageBox.warning(
                self, tr("renewal_due_title"),
                tr("renewal_due_body") + tr("list_sep").join(due),
            )

    def closeEvent(self, event) -> None:
        if self._close_ready:
            super().closeEvent(event)
            return
        if not self._closing and not self.settings_tab._save():
            answer = QMessageBox.question(
                self, tr("confirm_title"), tr("settings_close_unsaved"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        workers = self._active_workers()
        if not workers:
            super().closeEvent(event)
            return
        if not self._closing:
            self._closing = True
            self.setEnabled(False)
            for worker in workers:
                stop = getattr(worker, "stop", None)
                if stop is not None:
                    stop()
            QTimer.singleShot(100, self._finish_close)
        event.ignore()

    def _active_workers(self) -> list:
        workers = [
            self.enroll_tab.worker,
            self.auth_tab.worker,
            self.auth_tab.monitor,
            self.settings_tab._cam_test,
            self.settings_tab._update_check,
            self.settings_tab._update_download,
            self.service_tab.diag_worker,
            self._warmup,
        ]
        return [worker for worker in workers if worker is not None and worker.isRunning()]

    def _finish_close(self) -> None:
        if self._active_workers():
            QTimer.singleShot(100, self._finish_close)
            return
        self._close_ready = True
        self.close()


# 自定义应用图标:放 app/assets/facehello.ico(随 app/ 一起被安装器打包)。
# 缺文件则回退默认图标,不报错。
_ICON_PATH = Path(__file__).resolve().parent / "assets" / "facehello.ico"


def _app_icon() -> QIcon:
    """加载多尺寸 .ico。QIcon 读路径会带上全部尺寸(任务栏/高分屏才清晰);
    用 loadFromData 只会取首帧(16px)被放大糊掉。Qt 对 Unicode(中文)路径安全。
    缺文件返回空 QIcon(回退默认图标)。"""
    if not _ICON_PATH.exists():
        return QIcon()
    return QIcon(str(_ICON_PATH))


def _set_app_user_model_id() -> None:
    """让 Windows 任务栏按本应用分组并显示自定义图标,而非默认 python 图标。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FaceHello.Console")
    except Exception:  # noqa: BLE001 失败不致命
        pass


def _acquire_console_mutex() -> bool:
    global _CONSOLE_MUTEX
    if sys.platform != "win32":
        return True
    import ctypes

    handle = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\FaceHello.Console")
    if not handle:
        return False
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        ctypes.windll.kernel32.CloseHandle(handle)
        return False
    _CONSOLE_MUTEX = handle
    return True


def _initial_window_size(window: QWidget, preferred: QSize) -> QSize:
    window.ensurePolished()
    if window.layout() is not None:
        window.layout().activate()
    return preferred.expandedTo(window.sizeHint())


def main() -> None:
    _set_app_user_model_id()
    app = QApplication(sys.argv)
    app.setWindowIcon(_app_icon())  # 窗口 + 任务栏 + 所有对话框的默认图标
    app.setStyleSheet(_themed_qss())
    if config.IS_INSTALLED and not _is_admin():
        if not _relaunch_elevated():
            QMessageBox.warning(None, tr("failed_title"), tr("admin_console_required"))
        return
    if not _acquire_console_mutex():
        return
    win = MainWindow()
    win.setMinimumSize(1040, 640)
    win.resize(_initial_window_size(win, QSize(1180, 720)))
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
