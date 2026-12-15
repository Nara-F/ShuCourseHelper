"""Build a portable Windows x64 directory bundle and publish it as a ZIP."""

import shutil
import subprocess
import sys
import sysconfig
import tomllib
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory


PROJECT = Path(__file__).resolve().parents[2]
NAME = "ShuCourseHelper"


def verify_bundle(bundle: Path) -> None:
    # PyInstaller hooks supply the pywebview bridge, WebView2 SDK and .NET loaders.
    # The Evergreen WebView2 Runtime itself is installed by the user.
    internal = bundle / "_internal"
    for resource in (
        "shucoursehelper/web/index.html",
        "shucoursehelper/web/app.js",
        "shucoursehelper/web/styles.css",
        "webview/js/api.js",
        "webview/js/finish.js",
        "webview/lib/Microsoft.Web.WebView2.Core.dll",
        "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
        # pywebview probes all three directories when importing edgechromium.
        "webview/lib/runtimes/win-arm64/native/WebView2Loader.dll",
        "webview/lib/runtimes/win-x64/native/WebView2Loader.dll",
        "webview/lib/runtimes/win-x86/native/WebView2Loader.dll",
        "pythonnet/runtime/Python.Runtime.dll",
        "clr_loader/ffi/dlls/amd64/ClrLoader.dll",
    ):
        if not (internal / resource).is_file():
            raise FileNotFoundError(f"Windows 打包缺少资源：{resource}")
    # pythonnet loads Python.Runtime.dll with Assembly.LoadFrom, which .NET refuses when
    # the bundle path is classified as a remote location (for example after extracting a
    # downloaded ZIP). The runtime config next to the executable keeps that load working.
    if not (bundle / f"{NAME}.exe.config").is_file():
        raise FileNotFoundError(f"Windows 打包缺少资源：{NAME}.exe.config")


def copy_notices(bundle: Path) -> None:
    notices = bundle / "licenses"
    notices.mkdir()
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.is_file():
        shutil.copyfile(python_license, notices / "Python-LICENSE.txt")
    for name in (
        "pywebview", "bottle", "pythonnet", "clr_loader", "cffi", "pycparser",
        "typing_extensions", "setuptools", "packaging",
    ):
        for file in distribution(name).files or ():
            if file.name.upper().startswith("LICENSE"):
                shutil.copyfile(file.locate(), notices / f"{name}-{file.name}")
    shutil.copy(PROJECT / "packaging/proxy-tools-LICENSE.txt", notices)


def main() -> None:
    if sysconfig.get_platform() != "win-amd64":
        raise SystemExit("请在 Windows 上使用 x64 Python 构建")
    metadata = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
    version = metadata["project"]["version"]
    dist = PROJECT / "dist"
    dist.mkdir(exist_ok=True)
    artifact = dist / f"{NAME}-{version}-windows-x64.zip"

    # The extension is optional. PyInstaller follows recommender.py's import if built.
    subprocess.run([sys.executable, "setup.py", "build_ext", "--inplace"], cwd=PROJECT, check=True)
    with TemporaryDirectory(prefix=".win-", dir=dist) as workdir:
        output = Path(workdir) / "dist"
        subprocess.run(
            [
                sys.executable, "-m", "PyInstaller", "--name", NAME,
                "--onedir", "--windowed", "--noupx",
                "--specpath", workdir, "--workpath", str(Path(workdir) / "build"),
                "--distpath", str(output),
                "--add-data", f"{PROJECT / 'shucoursehelper/web'}:shucoursehelper/web",
                "--collect-data", "webview",
                "--exclude-module", "gi",
                "run.py",
            ],
            cwd=PROJECT,
            check=True,
        )
        bundle = output / NAME
        shutil.copy(PROJECT / "packaging/windows/ShuCourseHelper.exe.config", bundle)
        verify_bundle(bundle)
        copy_notices(bundle)
        shutil.copy(PROJECT / "README.md", bundle)
        archive = shutil.make_archive(str(output / NAME), "zip", output, NAME)
        Path(archive).replace(artifact)
    print(artifact)


if __name__ == "__main__":
    main()
