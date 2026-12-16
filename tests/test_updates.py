"""Update checks, staging and installation without network or elevated privileges."""

import hashlib
import io
import json
import zipfile
from unittest.mock import Mock

import pytest

from shucoursehelper import updates
from shucoursehelper.storage import CourseStorage


@pytest.fixture
def updater(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "_package", lambda: "deb")
    monkeypatch.setattr(updates.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(updates, "__version__", "1.4.9")
    return updates.DesktopUpdates(CourseStorage(tmp_path / "test.db"))


def releases(monkeypatch, *, tag="v1.4.10", digest=None, package=b"test", **extra):
    data = dict(tag_name=tag, assets=[dict(
        name="shucoursehelper_1.4.10-1_amd64.deb", size=4,
        digest=digest or "sha256:" + hashlib.sha256(b"test").hexdigest(),
    )], **extra)
    fetch = Mock(side_effect=lambda url: io.BytesIO(
        json.dumps(data).encode() if url == updates._LATEST else package
    ))
    monkeypatch.setattr(updates, "_open", fetch)
    return fetch


def test_manual_check_auto_opt_in_and_install_after_exit(updater, monkeypatch):
    fetch = releases(monkeypatch)
    install = Mock()
    monkeypatch.setattr(updates, "_install", install)
    assert updater.check_updates()["installable"]
    assert fetch.call_count == 1
    assert updater.set_auto_update(True)
    assert updater.check_updates("startup")["staged"]
    assert fetch.call_args.args[0].endswith("/download/v1.4.10/shucoursehelper_1.4.10-1_amd64.deb")
    install.assert_not_called()
    assert updater.check_updates()["staged"] and fetch.call_count == 3
    _, path = updater.pending
    updater.install_on_exit()
    install.assert_called_once_with("deb", path)
    assert not path.exists()


def test_source_checkout_never_installs(updater, monkeypatch):
    updater.kind = ""
    fetch = releases(monkeypatch)
    assert not updater.set_auto_update(True)
    updater.check_updates("startup")
    fetch.assert_not_called()
    assert updater.check_updates("install")["newer"]
    assert not updater.pending and fetch.call_count == 1


@pytest.mark.parametrize("failure", [
    {"digest": "bad"}, {"package": b"oops"}, {"package": b"truncated"},
    {"tag": "v1.4.10/../bad"}, {"prerelease": True}, {"draft": True},
])
def test_invalid_releases_never_stage(updater, monkeypatch, failure):
    releases(monkeypatch, **failure)
    assert updater.check_updates("install")["error"]
    assert not updater.pending


def test_install_rechecks_download(updater, monkeypatch):
    releases(monkeypatch)
    install = Mock()
    monkeypatch.setattr(updates, "_install", install)
    assert updater.check_updates("install")["staged"]
    updater.pending[1].write_bytes(b"oops")
    with pytest.raises(ValueError, match="取消安装"):
        updater.install_on_exit()
    install.assert_not_called()


def test_no_downgrade_and_automatic_check_throttled(updater, monkeypatch):
    fetch = releases(monkeypatch, tag="v1.3.10")
    assert not updater.check_updates("install").get("newer")
    updater.check_updates("startup")
    assert fetch.call_count == 1


@pytest.mark.parametrize("url", ["http://github.com/pkg", "https://github.com.example.org/pkg"])
def test_redirect_rejected(url):
    with pytest.raises(ValueError):
        updates._Redirect().redirect_request(None, None, 302, "", {}, url)


def test_windows_archive_validation(tmp_path):
    archive = tmp_path / "test.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("ShuCourseHelper/../escape", b"unsafe")
    with pytest.raises(ValueError):
        updates._unpack_windows(archive)
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("ShuCourseHelper/ShuCourseHelper.exe", b"app")
        z.writestr("ShuCourseHelper/_internal/library", b"library")
    updates._unpack_windows(archive)
    assert (tmp_path / "ShuCourseHelper/ShuCourseHelper.exe").read_bytes() == b"app"


@pytest.mark.parametrize("kind,tool", [("deb", "apt-get"), ("arch", "pacman")])
def test_linux_uses_system_authorization(kind, tool, tmp_path, monkeypatch):
    run = Mock()
    monkeypatch.setattr(updates.subprocess, "run", run)
    path = tmp_path / "package file"
    updates._install(kind, path)
    command, = run.call_args.args
    assert command[:2] == ["/usr/bin/pkexec", "/usr/bin/" + tool]
    assert command[-1] == str(path)


def test_exit_with_active_selection_does_not_install(updater, monkeypatch):
    releases(monkeypatch)
    install = Mock()
    monkeypatch.setattr(updates, "_install", install)
    assert updater.check_updates("install")["staged"]
    _, path = updater.pending
    updater.install_on_exit(busy=True)
    assert not path.exists()
    install.assert_not_called()
