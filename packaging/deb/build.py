"""Assemble the Linux GTK desktop app and its Python dependencies as a .deb."""

import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory


PACKAGING = Path(__file__).resolve().parent
LINUX = PACKAGING.parent / "linux"
PROJECT = PACKAGING.parents[1]
PACKAGE = "shucoursehelper"


def main() -> None:
    metadata = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
    version = f"{metadata['project']['version']}-1"
    architecture = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    dist = PROJECT / "dist"
    dist.mkdir(exist_ok=True)
    artifact = dist / f"{PACKAGE}_{version}_{architecture}.deb"

    with TemporaryDirectory(prefix=".deb-", dir=dist) as workdir:
        work = Path(workdir)
        stage = work / "root"
        app_dir = stage / "usr/lib" / PACKAGE
        vendor = app_dir / "vendor"
        shutil.copytree(
            PROJECT / PACKAGE,
            app_dir / PACKAGE,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.so", "*.pyd", "*.cpp"),
        )
        shutil.copyfile(PROJECT / "run.py", app_dir / "run.py")
        subprocess.run(
            [
                sys.executable, "setup.py", "build_ext",
                "--build-lib", str(app_dir), "--build-temp", str(work / "native"),
            ],
            cwd=PROJECT,
            check=True,
        )
        if not (app_dir / PACKAGE / "_recommender_native.abi3.so").is_file():
            raise RuntimeError("C++ 扩展构建失败，请安装 C++17 编译器和 Python 开发头文件")

        subprocess.run(
            [
                sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                "--no-deps", "--no-compile", "--require-hashes", "--target", str(vendor),
                "-r", str(PACKAGING / "requirements.txt"),
            ],
            check=True,
        )
        # Linux GTK loads the JS bridge and Python modules. These assets target Windows and Android.
        shutil.rmtree(vendor / "webview/lib")
        shutil.rmtree(vendor / "bin", ignore_errors=True)
        for record in vendor.glob("*.dist-info/RECORD"):
            record.unlink()

        launcher = stage / "usr/bin" / PACKAGE
        launcher.parent.mkdir(parents=True)
        shutil.copyfile(LINUX / PACKAGE, launcher)
        applications = stage / "usr/share/applications"
        applications.mkdir(parents=True)
        desktop_name = f"{PACKAGE}.desktop"
        shutil.copyfile(LINUX / desktop_name, applications / desktop_name)
        docs = stage / "usr/share/doc" / PACKAGE
        docs.mkdir(parents=True)
        shutil.copyfile(PROJECT / "README.md", docs / "README.md")

        notices = ["ShuCourseHelper application sources\n\nCopyright: ShuCourseHelper contributors"]
        for name in ("pywebview", "bottle"):
            license_path = next(vendor.glob(f"{name}-*.dist-info/licenses/LICENSE"))
            notices.append(f"{name}\n\n{license_path.read_text(encoding='utf-8').strip()}")
        proxy_license = (PACKAGING.parent / "proxy-tools-LICENSE.txt").read_text(encoding="utf-8").strip()
        notices.append(f"proxy_tools\n\n{proxy_license}")
        (docs / "copyright").write_text("\n\n".join(notices) + "\n", encoding="utf-8")

        metadata_dir = stage / "DEBIAN"
        metadata_dir.mkdir()
        installed_bytes = sum(path.stat().st_size for path in (stage / "usr").rglob("*") if path.is_file())
        (metadata_dir / "control").write_text(
            f"Package: {PACKAGE}\n"
            f"Version: {version}\n"
            "Section: education\n"
            "Priority: optional\n"
            f"Architecture: {architecture}\n"
            "Maintainer: ShuCourseHelper <packaging@shucoursehelper.invalid>\n"
            f"Installed-Size: {(installed_bytes + 1023) // 1024}\n"
            "Depends: python3 (>= 3.10), python3-gi, python3-typing-extensions (>= 4.1), "
            "gir1.2-gtk-3.0, gir1.2-webkit2-4.1 (>= 2.40), ca-certificates, libstdc++6\n"
            "Recommends: fonts-noto-cjk, pkexec | policykit-1\n"
            "Description: Shanghai University course planning assistant\n"
            " Preview weekly schedules and course conflicts, with an embedded portal\n"
            " for signing in and importing classes. Uses GTK and WebKitGTK.\n",
            encoding="utf-8",
        )
        for path in stage.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        stage.chmod(0o755)
        launcher.chmod(0o755)

        pending_artifact = work / artifact.name
        subprocess.run(
            ["dpkg-deb", "--root-owner-group", "--build", str(stage), str(pending_artifact)],
            check=True,
        )
        pending_artifact.replace(artifact)

    print(artifact)


if __name__ == "__main__":
    main()
