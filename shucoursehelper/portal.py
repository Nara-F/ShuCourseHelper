"""Shared state and UI-thread dispatch for the native portal views."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import Future, TimeoutError as FutureTimeout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from typing import TypeVar

from .portal_failover import primary_entry
from .shu_bridge import restorable_portal_url

_T = TypeVar("_T")
_logger = logging.getLogger(__name__)


class PortalPane:
    def __init__(
        self, portal_url: str, profile: Path, post: Callable[[Callable[[], None]], object]
    ) -> None:
        self.visible = False
        self._started = False
        self._ui_thread = get_ident()
        self._post = post
        self._portal_url = portal_url
        self._last_page_file = profile / "last-page"
        self._entry_url = self._restore_entry_url()
        self.backup_enabled: Callable[[], bool] = lambda: False

    def open_backup(self) -> None:
        raise NotImplementedError

    def _handle_page_failure(self, url: str, status: int, *, network_error: bool = False) -> bool:
        # Only the main document belongs here. The bridge handles its own APIs.
        unavailable = status in (404, 408) or 500 <= status < 600 or (not status and network_error)
        if unavailable and primary_entry(url) and self.backup_enabled():
            self.open_backup()
            return True
        return False

    def _restore_entry_url(self) -> str:
        try:
            last_page = self._last_page_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return self._portal_url
        except (OSError, UnicodeError):
            _logger.warning("无法读取上次的教务页面")
            return self._portal_url
        return restorable_portal_url(self._portal_url, last_page) or self._portal_url

    def _save_entry_url(self, page_url: str) -> None:
        entry_url = restorable_portal_url(self._portal_url, page_url)
        if entry_url is None or entry_url == self._entry_url:
            return

        # Close before replacing on Windows. A private file in the same directory
        # keeps the previous entry intact if writing or replacement fails.
        try:
            with TemporaryDirectory(dir=self._last_page_file.parent) as folder:
                pending = Path(folder) / "last-page"
                pending.write_text(entry_url, encoding="utf-8")
                pending.chmod(0o600)
                pending.replace(self._last_page_file)
        except OSError:
            _logger.warning("无法保存上次的教务页面")
        else:
            self._entry_url = entry_url

    def _on_ui(self, action: Callable[[], _T]) -> _T:
        if get_ident() == self._ui_thread:
            return action()

        result: Future[_T] = Future()

        def dispatch() -> None:
            if result.set_running_or_notify_cancel():
                try:
                    result.set_result(action())
                except Exception as exc:
                    result.set_exception(exc)

        self._post(dispatch)
        try:
            return result.result(timeout=5)
        except FutureTimeout:
            result.cancel()
            raise TimeoutError("教务界面响应超时") from None

    def _check_script_thread(self) -> None:
        if get_ident() == self._ui_thread:
            raise RuntimeError("教务脚本需要在后台执行")
        if not self._started:
            raise RuntimeError("请先进入教务页")
