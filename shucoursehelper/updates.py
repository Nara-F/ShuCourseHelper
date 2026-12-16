"""Desktop updates from stable GitHub releases. Never touch a source checkout."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import zipfile
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__
from .storage import CourseStorage

_REPO = "Nara-F/ShuCourseHelper"
_RELEASES = f"https://github.com/{_REPO}/releases"
_LATEST = f"https://api.github.com/repos/{_REPO}/releases/latest"
_MAX_SIZE = 200 * 1024 * 1024


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.netloc not in {
            "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com",
        }:
            raise ValueError("更新下载地址异常")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str):
    req = Request(url, headers={"User-Agent": f"ShuCourseHelper/{__version__}"})
    return build_opener(_Redirect()).open(req, timeout=12)


def _package() -> str:
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        return "windows"
    if sys.platform.startswith("linux") and Path(__file__).resolve().parents[1] == Path("/usr/lib/shucoursehelper"):
        if Path("/usr/bin/pacman").exists():
            return "arch"
        if Path("/usr/bin/apt-get").exists():
            return "deb"
    return ""


def _asset_name(kind: str, version: str) -> str:
    arch = platform.machine().lower()
    if kind == "windows":
        return f"ShuCourseHelper-{version}-windows-x64.zip"
    if kind == "deb":
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
        return f"shucoursehelper_{version}-1_{arch}.deb"
    if kind == "arch":
        return f"shucoursehelper-{version}-1-{arch}.pkg.tar.zst"
    return ""


def _newer(version: str) -> bool:
    return tuple(map(int, version.split("."))) > tuple(map(int, __version__.split(".")))


@dataclass(frozen=True)
class Asset:
    version: str
    name: str
    digest: str
    size: int

    def download(self, directory: Path) -> Path:
        path = directory / self.name
        with _open(f"{_RELEASES}/download/v{self.version}/{self.name}") as response, path.open("xb") as out:
            size = 0
            checksum = hashlib.sha256()
            while chunk := response.read(256 * 1024):
                size += len(chunk)
                if size > self.size:
                    raise ValueError("更新包大小异常")
                checksum.update(chunk)
                out.write(chunk)
        if size != self.size or checksum.hexdigest() != self.digest:
            raise ValueError("更新包 SHA-256 校验失败")
        return path


def latest(kind: str) -> tuple[str, Asset | None]:
    with _open(_LATEST) as response:
        release = json.loads(response.read(1024 * 1024))
    tag = release["tag_name"]
    if release.get("draft") or release.get("prerelease") or not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise ValueError("未找到正式版本")
    version = tag[1:]
    if not _newer(version):
        return version, None
    name = _asset_name(kind, version)
    for item in release.get("assets", []):
        if name and item.get("name") == name:
            digest = item.get("digest") or ""
            size = item.get("size")
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest) or not isinstance(size, int) or not 0 < size <= _MAX_SIZE:
                raise ValueError("缺少可校验的正式安装包")
            return version, Asset(version, name, digest[7:], size)
    return version, None


def _unpack_windows(archive: Path) -> None:
    with zipfile.ZipFile(archive) as bundle:
        if sum(entry.file_size for entry in bundle.infolist()) > 4 * _MAX_SIZE:
            raise ValueError("解压体积异常")
        for entry in bundle.infolist():
            parts = entry.filename.rstrip("/").split("/")
            if parts[0] != "ShuCourseHelper" or any(
                not part or part.endswith((" ", ".")) or ":" in part or "\\" in part for part in parts
            ):
                raise ValueError("更新包路径异常")
        bundle.extractall(archive.parent)
    root = archive.parent / "ShuCourseHelper"
    if not (root / "ShuCourseHelper.exe").is_file() or not (root / "_internal").is_dir():
        raise ValueError("Windows 更新包不完整")


# Only replace shipped components. Preserve the portable user's DB, session
# directory and other files. On error restore each component already moved.
_WINDOWS_SWAP = r"""
$ErrorActionPreference = 'Stop'
$stage = $env:SHU_STAGE
$root = Split-Path -Parent $stage
$src = Join-Path $stage 'ShuCourseHelper'
$old = Join-Path $stage 'previous'
$null = New-Item -ItemType Directory -Path $old
$done = @()
try {
    $app = Get-Process -Id ([int]$env:SHU_PID) -ErrorAction SilentlyContinue
    if ($app -and !$app.WaitForExit(30000)) { throw '应用未退出' }
    foreach ($name in @('_internal','ShuCourseHelper.exe.config','licenses','README.md','ShuCourseHelper.exe')) {
        $dest = Join-Path $root $name
        $new = Join-Path $src $name
        if (!(Test-Path -LiteralPath $new)) { continue }
        if (Test-Path -LiteralPath $dest) { Move-Item -LiteralPath $dest -Destination $old }
        $done = @($name) + $done
        Move-Item -LiteralPath $new -Destination $dest
    }
} catch {
    foreach ($name in $done) {
        $dest = Join-Path $root $name
        $original = Join-Path $old $name
        if (Test-Path -LiteralPath $dest) { Move-Item -LiteralPath $dest -Destination $src }
        if (Test-Path -LiteralPath $original) { Move-Item -LiteralPath $original -Destination $root }
    }
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show('更新未完成，已恢复原版本。请关闭其他实例后重试。','ShuCourseHelper')
    exit 1
}
Remove-Item -LiteralPath $stage -Recurse -Force
"""


def _install(kind: str, path: Path) -> None:
    if kind == "windows":
        _unpack_windows(path)
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.Popen(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_SWAP],
            env={**os.environ, "SHU_STAGE": str(path.parent), "SHU_PID": str(os.getpid())},
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        command = {
            "deb": ["/usr/bin/apt-get", "-y", "--no-remove", "install"],
            "arch": ["/usr/bin/pacman", "-U", "--needed", "--noconfirm"],
        }[kind]
        subprocess.run(["/usr/bin/pkexec", *command, str(path)], check=True)


class DesktopUpdates:
    def __init__(self, storage: CourseStorage):
        self.storage = storage
        self.kind = _package()
        self.pending: tuple[Asset, Path] | None = None
        self.lock = threading.Lock()

    def open_releases(self) -> bool:
        return webbrowser.open(f"{_RELEASES}/latest")

    def set_auto_update(self, enabled: bool) -> bool:
        self.storage.set_setting("auto_update", "1" if enabled is True and self.kind else "0")
        return self.storage.get_setting("auto_update") == "1"

    def check_updates(self, action: str = "check") -> dict:
        auto = self.storage.get_setting("auto_update") == "1" and bool(self.kind)
        info = dict(current=__version__, auto=auto, packaged=bool(self.kind))
        if not self.lock.acquire(blocking=False):
            return dict(info, busy=True, message="正在检查或下载更新…")
        try:
            if self.pending:
                return dict(info, staged=True, message=f"v{self.pending[0].version} 已校验，退出后安装")
            if action == "startup":
                if self.storage.get_setting("update_failed") == "1":
                    self.storage.set_setting("update_failed", "0")
                    return dict(info, failed=True, message="上次未能安装更新，请检查系统授权或从发布页手动安装")
                last = float(self.storage.get_setting("update_checked", "0"))
                if not self.kind or 0 <= time.time() - last < 86400:
                    return info
            version, asset = latest(self.kind)
            if not _newer(version):
                self.storage.set_setting("update_checked", str(time.time()))
                return dict(info, message="当前已是最新版本")
            if not asset:
                return dict(info, newer=True, message=f"发现 v{version}，当前环境请从发布页手动更新")
            if action != "install" and not (action == "startup" and auto):
                return dict(info, newer=True, installable=True, message=f"发现新版本 v{version}")
            base = Path(sys.executable).parent if self.kind == "windows" else None
            stage = Path(tempfile.mkdtemp(prefix=".shu-update-", dir=base))
            try:
                path = asset.download(stage)
            except Exception:
                shutil.rmtree(stage, ignore_errors=True)
                raise
            self.pending = asset, path
            return dict(info, staged=True, message=f"v{version} 已校验，退出后安装")
        except (KeyError, TypeError, ValueError, OSError, HTTPException) as exc:
            return dict(info, error=True, message=f"更新检查或下载失败，请稍后重试（{exc}）")
        finally:
            self.lock.release()

    def install_on_exit(self, *, busy: bool = False) -> None:
        if not self.pending:
            return
        asset, path = self.pending
        handed_off = False
        try:
            if busy:
                return
            if path.stat().st_size != asset.size or hashlib.sha256(path.read_bytes()).hexdigest() != asset.digest:
                raise ValueError("更新包已变化，取消安装")
            _install(self.kind, path)
            handed_off = self.kind == "windows"
        finally:
            self.pending = None
            if not handed_off:
                shutil.rmtree(path.parent, ignore_errors=True)
