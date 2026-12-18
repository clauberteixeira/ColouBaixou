"""Localiza, baixa e atualiza as ferramentas externas (yt-dlp, ffmpeg, node/deno)."""

import logging
import os
import shutil
import subprocess
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ytdl.net import urlopen
from ytdl.paths import app_data_dir, resource_dir
from ytdl.updater import parse_version

YTDLP_LATEST = "https://github.com/yt-dlp/yt-dlp/releases/latest"
YTDLP_ZIP_URL = "https://github.com/yt-dlp/yt-dlp/releases/download/{}/yt-dlp_win.zip"
DIR_PREFIX = "ytdlp-"  # bin/ytdlp-2026.12.12/yt-dlp.exe
DENO_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
log = logging.getLogger("ytdl")
NO_WINDOW = subprocess.CREATE_NO_WINDOW


@dataclass(frozen=True)
class Tools:
    ytdlp: Path
    ffmpeg_dir: Path
    node: Path | None
    hw_encoder: str | None = None  # "nvenc", "qsv", "amf" ou None (só processador)
    deno: Path | None = None  # usado quando não há Node.js
    cookies_browser: str | None = None  # "firefox" quando o login do YouTube está ligado

    @property
    def js_runtime(self) -> str | None:
        """Valor de --js-runtimes do yt-dlp."""
        if self.node:
            return f"node:{self.node}"
        if self.deno:
            return f"deno:{self.deno}"
        return None


def run_quiet(args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(a) for a in args], capture_output=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW, timeout=timeout,
    )


def find_ffmpeg_dir() -> Path | None:
    bundled = resource_dir() / "ffmpeg"
    if (bundled / "ffmpeg.exe").exists():
        return bundled
    found = shutil.which("ffmpeg")
    return Path(found).parent if found else None


def find_node() -> Path | None:
    found = shutil.which("node")
    return Path(found) if found else None


def _urlretrieve(url: str, dest: Path) -> None:
    with urlopen(url, timeout=60) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)


def _ytdlp_dirs(bin_dir: Path) -> list[Path]:
    """Pastas do yt-dlp já instaladas, da versão mais nova para a mais velha."""
    dirs = [d for d in bin_dir.glob(DIR_PREFIX + "*") if (d / "yt-dlp.exe").exists()]
    return sorted(dirs, key=lambda d: parse_version(d.name[len(DIR_PREFIX):]) or (0,), reverse=True)


def ensure_ytdlp(bin_dir: Path, download: Callable[[str, Path], None] = _urlretrieve,
                 bundled: Path | None = None, latest: Callable[[], str] = lambda: latest_ytdlp_tag()) -> Path:
    dirs = _ytdlp_dirs(bin_dir)
    if dirs:
        return dirs[0] / "yt-dlp.exe"
    # versão antiga (arquivo único), já atualizada; a próxima atualização troca pela pasta
    legacy = bin_dir / "yt-dlp.exe"
    if legacy.exists():
        return legacy
    # vai junto no instalador: abrir o programa pela primeira vez não depende da internet
    bundled = bundled or resource_dir() / "ytdlp" / "yt-dlp.exe"
    if bundled.exists():
        return bundled
    return install_ytdlp(bin_dir, latest(), download)


def install_ytdlp(bin_dir: Path, tag: str, download: Callable[[str, Path], None] = _urlretrieve) -> Path:
    """Instala o yt-dlp em pasta (abre ~1 s mais rápido que o .exe único, que se descompacta a cada uso).

    Cada versão fica na sua pasta: quem está baixando com a anterior não é atrapalhado.
    """
    final = bin_dir / f"{DIR_PREFIX}{tag}"
    if (final / "yt-dlp.exe").exists():
        return final / "yt-dlp.exe"
    bin_dir.mkdir(parents=True, exist_ok=True)
    archive = bin_dir / "yt-dlp_win.zip.part"
    part = bin_dir / f"{DIR_PREFIX}{tag}.part"
    try:
        download(YTDLP_ZIP_URL.format(tag), archive)
        shutil.rmtree(part, ignore_errors=True)
        with zipfile.ZipFile(archive) as z:
            z.extractall(part)
        if not (part / "yt-dlp.exe").exists():
            raise RuntimeError("o pacote do yt-dlp veio sem o yt-dlp.exe")
        shutil.rmtree(final, ignore_errors=True)  # resto de uma instalação interrompida
        part.rename(final)
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(part, ignore_errors=True)
    return final / "yt-dlp.exe"


def remove_old_ytdlp(bin_dir: Path, keep: Path) -> None:
    """Apaga as versões que não são a atual, menos as que algum download ainda está usando."""
    for old in [*bin_dir.glob(DIR_PREFIX + "*"), *bin_dir.glob("_apagar-*")]:
        if old == keep or not old.is_dir():
            continue
        trash = old if old.name.startswith("_apagar-") else old.with_name("_apagar-" + old.name)
        try:
            if trash != old:
                old.rename(trash)  # o Windows recusa renomear pasta com programa aberto dentro
        except OSError:
            continue
        shutil.rmtree(trash, ignore_errors=True)
    try:
        (bin_dir / "yt-dlp.exe").unlink(missing_ok=True)
    except OSError:
        pass  # em uso agora; fica para a próxima


def latest_ytdlp_tag(opener=urlopen) -> str:
    """Versão estável mais nova, pelo redirecionamento do GitHub (sem o limite de consultas da API)."""
    with opener(urllib.request.Request(YTDLP_LATEST, method="HEAD"), timeout=15) as resp:
        tag = resp.geturl().rstrip("/").rsplit("/", 1)[-1]
    if parse_version(tag) is None:
        raise RuntimeError(f"versão do yt-dlp inesperada: {tag}")
    return tag


def ensure_deno(bin_dir: Path, download: Callable[[str, Path], None] = _urlretrieve) -> Path:
    """Baixa o Deno (runtime JS do yt-dlp) para PCs sem Node.js."""
    exe = bin_dir / "deno.exe"
    if exe.exists():
        return exe
    bin_dir.mkdir(parents=True, exist_ok=True)
    archive = bin_dir / "deno.zip.part"
    part = bin_dir / "deno.exe.part"
    try:
        download(DENO_URL, archive)
        with zipfile.ZipFile(archive) as z, z.open("deno.exe") as src, open(part, "wb") as out:
            shutil.copyfileobj(src, out)
        part.replace(exe)
    finally:
        archive.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
    return exe


def find_deno(bin_dir: Path) -> Path | None:
    local = bin_dir / "deno.exe"
    if local.exists():
        return local
    found = shutil.which("deno")
    return Path(found) if found else None


def ytdlp_version(ytdlp: Path) -> str:
    return run_quiet([ytdlp, "--version"], timeout=60).stdout.strip()


def update_ytdlp(current: Path, bin_dir: Path | None = None, latest: Callable[[], str] = lambda: latest_ytdlp_tag(),
                 download: Callable[[str, Path], None] = _urlretrieve,
                 version: Callable[[Path], str] = lambda exe: ytdlp_version(exe)) -> tuple[Path, str]:
    """Deixa o yt-dlp na versão mais nova; devolve (yt-dlp.exe a usar daqui em diante, versão).

    Levanta exceção se não conseguir (sem internet, GitHub fora do ar…).
    """
    bin_dir = bin_dir or app_data_dir() / "bin"
    tag = latest()
    installed = version(current)  # também "aquece" o yt-dlp: a primeira consulta sai mais rápida
    in_folder = current.parent.name.startswith(DIR_PREFIX)
    if in_folder or current.parent != bin_dir:  # na pasta nova ou a que veio com o programa
        if (parse_version(installed) or (0,)) >= parse_version(tag):
            return current, installed
    exe = install_ytdlp(bin_dir, tag, download)
    remove_old_ytdlp(bin_dir, keep=exe.parent)
    return exe, tag


def load_tools() -> Tools:
    ytdlp = ensure_ytdlp(app_data_dir() / "bin")
    if ytdlp.parent.name.startswith(DIR_PREFIX):
        remove_old_ytdlp(ytdlp.parent.parent, keep=ytdlp.parent)
    ffmpeg_dir = find_ffmpeg_dir()
    if ffmpeg_dir is None:
        raise RuntimeError("FFmpeg não encontrado.")
    from ytdl.hardware import detect_hw_encoder  # evita import circular (hardware usa run_quiet)

    # YTDL_NO_NODE / YTDL_NO_HW simulam um computador sem Node.js / sem aceleração (testes)
    node = None if os.environ.get("YTDL_NO_NODE") else find_node()
    deno = None
    if node is None:
        bin_dir = app_data_dir() / "bin"
        deno = find_deno(bin_dir)
        if deno is None:
            try:
                deno = ensure_deno(bin_dir)
            except Exception:
                log.exception("não foi possível baixar o Deno")
    hw = None if os.environ.get("YTDL_NO_HW") else detect_hw_encoder(ffmpeg_dir / "ffmpeg.exe")
    return Tools(ytdlp=ytdlp, ffmpeg_dir=ffmpeg_dir, node=node, hw_encoder=hw, deno=deno)
