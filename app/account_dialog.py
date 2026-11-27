"""人脸录入页的本机账户关联管理。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QVBoxLayout,
)

from face_hello import account_links
from face_hello.i18n import tr
from face_hello.store import FaceStore


class AccountDialog(QDialog):
    def __init__(self, store: FaceStore, name: str, is_admin: bool, parent=None):
        super().__init__(parent)
        self.store = store
        self.person_id = next(p.person_id for p in store.list_profiles() if p.name == name)
        self.setWindowTitle(tr("linked_accounts"))
        self.resize(520, 300)
        layout = QVBoxLayout(self)
        help_text = QLabel(tr("link_help", name=name))
        help_text.setTextFormat(Qt.TextFormat.PlainText)
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        form = QFormLayout()
        layout.addLayout(form)
        self.owner_pwd = QLineEdit()
        self.owner_pwd.setEchoMode(QLineEdit.Password)
        self.target_name = QLineEdit()
        self.target_pwd = QLineEdit()
        self.target_pwd.setEchoMode(QLineEdit.Password)
        self.finished.connect(self.owner_pwd.clear)
        self.finished.connect(self.target_pwd.clear)
        self.finished.connect(self.deleteLater)
        form.addRow(tr("link_owner_pwd"), self.owner_pwd)
        form.addRow(tr("link_target_name"), self.target_name)
        form.addRow(tr("link_target_pwd"), self.target_pwd)
        self.add_btn = QPushButton(tr("link_add"))
        self.add_btn.clicked.connect(self._add)
        form.addRow("", self.add_btn)
        self.linked = QComboBox()
        self.linked.setPlaceholderText(tr("link_none"))
        form.addRow(tr("linked_accounts"), self.linked)
        buttons = QHBoxLayout()
        self.remove_btn = QPushButton(tr("link_remove"))
        self.remove_btn.clicked.connect(self._remove)
        close_btn = QPushButton(tr("close_btn"))
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(self.remove_btn)
        buttons.addStretch()
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)
        self.is_admin = is_admin
        if is_admin:
            try:
                account_links.recover_pending(store)
            except Exception:
                layout.addWidget(QLabel(tr("link_cleanup_failed")))
        else:
            layout.addWidget(QLabel(tr("link_admin")))
        self.add_btn.setEnabled(is_admin)
        for field in (self.owner_pwd, self.target_name, self.target_pwd):
            field.setEnabled(is_admin)
        self._refresh()

    def _refresh(self):
        self.linked.clear()
        for link in self.store.account_links:
            if link.person_id == self.person_id and not link.pending:
                self.linked.addItem(f"{link.target_name} ({link.target_sid})", link.target_sid)
        self.linked.setCurrentIndex(self.linked.count() - 1)
        self.remove_btn.setEnabled(self.is_admin and self.linked.currentIndex() >= 0)

    def _add(self):
        self._apply(account_links.link_account, self.target_name.text().strip(), self.target_pwd.text())

    def _remove(self):
        if QMessageBox.question(self, tr("confirm_title"),
                                tr("link_remove_q", account=self.linked.currentText())) == QMessageBox.Yes:
            self._apply(account_links.unlink_account, self.linked.currentData())

    def _apply(self, action, *args):
        password = self.owner_pwd.text()
        self.owner_pwd.clear()
        self.target_pwd.clear()
        try:
            action(self.store, self.person_id, password, *args)
        except account_links.LinkError as exc:
            QMessageBox.warning(self, tr("failed_title"), tr(str(exc)))
        except Exception:
            QMessageBox.warning(self, tr("failed_title"), tr("link_save_failed"))
        else:
            self.target_name.clear()
        finally:
            self._refresh()
