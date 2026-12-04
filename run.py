#!/usr/bin/env python3
"""Entry point for ShuCourseHelper desktop GUI."""

from __future__ import annotations

import argparse
from pathlib import Path

from shucoursehelper.app import launch_app


def main() -> None:
    parser = argparse.ArgumentParser(description="ShuCourseHelper · SHU 本研一体化选课轻量 GUI 助手")
    parser.add_argument("--db", type=Path, default=None, help="SQLite 数据库路径（默认 ./data/shucoursehelper.sqlite3）")
    parser.add_argument("--debug", action="store_true", help="开启 WebView DevTools 调试")
    args = parser.parse_args()
    launch_app(db_path=args.db, debug=args.debug)


if __name__ == "__main__":
    main()
