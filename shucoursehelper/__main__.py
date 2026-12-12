"""Entry point for ShuCourseHelper desktop GUI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .app import launch_app


def main() -> None:
    parser = argparse.ArgumentParser(description="ShuCourseHelper · SHU 本研一体化选课轻量 GUI 助手")
    parser.add_argument("--db", type=Path, default=None, help="指定 SQLite 数据库路径")
    parser.add_argument("--debug", action="store_true", help="开启 WebView DevTools 调试")
    args = parser.parse_args()
    try:
        launch_app(db_path=args.db, debug=args.debug)
    except Exception as exc:
        if args.debug and sys.stderr is not None:
            raise
        message = f"启动失败：{exc}"
        if sys.platform == "win32" and sys.stderr is None:
            from ctypes import windll

            windll.user32.MessageBoxW(None, message, "ShuCourseHelper", 0x10)
        raise SystemExit(message) from exc


if __name__ == "__main__":
    main()
