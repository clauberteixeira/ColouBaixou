import zipfile
from pathlib import Path

import pytest

from ytdl.tools import (DENO_URL, YTDLP_ZIP_URL, ensure_deno, ensure_ytdlp, install_ytdlp, latest_ytdlp_tag,
                        remove_old_ytdlp, update_ytdlp)


def _zip_with(url_log, files=("yt-dlp.exe", "_internal/python.dll")):
    """Download falso: grava um yt-dlp_win.zip com os arquivos pedidos."""
    def fake(url, dest):
        url_log.append(url)
        with zipfile.ZipFile(dest, "w") as z:
            for name in files:
                z.writestr(name, b"bin")
    return fake


def test_ensure_ytdlp_installs_the_folder_version_when_missing(tmp_path):
    urls = []
    exe = ensure_ytdlp(tmp_path, download=_zip_with(urls), bundled=tmp_path / "nao-tem.exe",
                       latest=lambda: "2026.12.12")
    assert exe == tmp_path / "ytdlp-2026.12.12" / "yt-dlp.exe" and exe.exists()
    assert (exe.parent / "_internal" / "python.dll").exists()
    assert urls == [YTDLP_ZIP_URL.format("2026.12.12")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ytdlp-2026.12.12"]  # sem .part nem .zip


def test_ensure_ytdlp_prefers_the_newest_folder(tmp_path):
    for v in ("2026.9.1", "2026.12.12", "2026.10.30"):
        (tmp_path / f"ytdlp-{v}").mkdir()
        (tmp_path / f"ytdlp-{v}" / "yt-dlp.exe").write_bytes(b"x")
    (tmp_path / "yt-dlp.exe").write_bytes(b"antigo")
    assert ensure_ytdlp(tmp_path, download=lambda *a: pytest.fail("não deveria baixar")) == \
        tmp_path / "ytdlp-2026.12.12" / "yt-dlp.exe"


def test_ensure_ytdlp_keeps_the_old_single_file_until_the_update(tmp_path):
    # quem já usava o programa tem aqui a versão atualizada pelo yt-dlp -U
    bundled = tmp_path / "yt-dlp-do-programa.exe"
    bundled.write_bytes(b"velho")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "yt-dlp.exe").write_bytes(b"novo")
    assert ensure_ytdlp(bin_dir, bundled=bundled) == bin_dir / "yt-dlp.exe"


def test_ensure_ytdlp_uses_copy_inside_the_program_without_internet(tmp_path):
    bundled = tmp_path / "yt-dlp-do-programa.exe"
    bundled.write_bytes(b"exe")
    p = ensure_ytdlp(tmp_path / "bin", download=lambda *a: pytest.fail("não deveria baixar"), bundled=bundled,
                     latest=lambda: pytest.fail("não deveria consultar"))
    assert p == bundled


def test_failed_install_leaves_nothing(tmp_path):
    def boom(url, dest):
        dest.write_bytes(b"meio")
        raise OSError("rede")

    with pytest.raises(OSError):
        install_ytdlp(tmp_path, "2026.12.12", download=boom)
    assert not any(tmp_path.iterdir())


def test_package_without_the_exe_is_refused(tmp_path):
    with pytest.raises(RuntimeError):
        install_ytdlp(tmp_path, "2026.12.12", download=_zip_with([], files=("leia-me.txt",)))
    assert not any(tmp_path.iterdir())


def test_update_skips_when_already_latest(tmp_path):
    exe = tmp_path / "ytdlp-2026.12.12" / "yt-dlp.exe"
    got = update_ytdlp(exe, tmp_path, latest=lambda: "2026.12.12",
                       download=lambda *a: pytest.fail("não deveria baixar"), version=lambda e: "2026.12.12")
    assert got == (exe, "2026.12.12")


def test_update_installs_new_folder_and_removes_the_old_one(tmp_path):
    old = tmp_path / "ytdlp-2026.11.1"
    old.mkdir()
    (old / "yt-dlp.exe").write_bytes(b"x")
    exe, version = update_ytdlp(old / "yt-dlp.exe", tmp_path, latest=lambda: "2026.12.12",
                                download=_zip_with([]), version=lambda e: "2026.11.01")
    assert (exe, version) == (tmp_path / "ytdlp-2026.12.12" / "yt-dlp.exe", "2026.12.12")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ytdlp-2026.12.12"]


def test_update_moves_the_old_single_file_to_a_folder(tmp_path):
    (tmp_path / "yt-dlp.exe").write_bytes(b"x")
    exe, _ = update_ytdlp(tmp_path / "yt-dlp.exe", tmp_path, latest=lambda: "2026.12.12",
                          download=_zip_with([]), version=lambda e: "2026.12.12")  # mesma versão, mas lenta
    assert exe == tmp_path / "ytdlp-2026.12.12" / "yt-dlp.exe"
    assert not (tmp_path / "yt-dlp.exe").exists()


def test_folder_in_use_is_kept(tmp_path, monkeypatch):
    busy = tmp_path / "ytdlp-2026.11.1"
    busy.mkdir()
    keep = tmp_path / "ytdlp-2026.12.12"
    keep.mkdir()
    real_rename = Path.rename

    def rename(self, target):
        if self == busy:
            raise PermissionError("em uso")  # como o Windows faz com um download rodando
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    remove_old_ytdlp(tmp_path, keep=keep)
    assert busy.exists() and keep.exists()


class _Resp:
    def __init__(self, url):
        self.url = url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_latest_tag_comes_from_the_redirect():
    assert latest_ytdlp_tag(lambda req, timeout: _Resp(
        "https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12")) == "2026.12.12"
    with pytest.raises(RuntimeError):
        latest_ytdlp_tag(lambda req, timeout: _Resp("https://github.com/login"))


def _fake_deno_zip(url, dest):
    import zipfile
    assert url == DENO_URL
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("deno.exe", b"deno-binary")


def test_ensure_deno_downloads_and_extracts(tmp_path):
    exe = ensure_deno(tmp_path, download=_fake_deno_zip)
    assert exe == tmp_path / "deno.exe" and exe.read_bytes() == b"deno-binary"
    assert not list(tmp_path.glob("*.zip*"))


def test_ensure_deno_skips_when_present(tmp_path):
    (tmp_path / "deno.exe").write_bytes(b"x")
    ensure_deno(tmp_path, download=lambda *a: pytest.fail("não deveria baixar"))


def test_ensure_deno_failure_leaves_nothing(tmp_path):
    def boom(url, dest):
        dest.write_bytes(b"meio")
        raise OSError("rede")
    with pytest.raises(OSError):
        ensure_deno(tmp_path, download=boom)
    assert not any(tmp_path.iterdir())
