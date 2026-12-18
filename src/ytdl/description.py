"""Descrição do vídeo num .txt ao lado do arquivo baixado (mesmo nome, mesma pasta)."""

import logging
from pathlib import Path

from ytdl.formats import VideoInfo, format_duration
from ytdl.urls import canonical_url

log = logging.getLogger("ytdl")


def description_text(info: VideoInfo) -> str:
    raw = info.raw or {}
    lines = [f"Título: {info.title}", f"Canal: {info.channel}"]
    date = raw.get("upload_date") or ""  # "AAAAMMDD"
    if len(date) == 8 and date.isdigit():
        lines.append(f"Publicado em: {date[6:]}/{date[4:6]}/{date[:4]}")
    if info.duration:
        lines.append(f"Duração: {format_duration(info.duration)}")
    lines.append(f"Link: {canonical_url(info.id)}")
    body = (raw.get("description") or "").strip() or "(o vídeo não tem descrição)"
    return "\n".join(lines) + "\n\n----- Descrição -----\n\n" + body + "\n"


def save_description(media: Path, info: VideoInfo) -> Path | None:
    """Grava o .txt; uma falha aqui não estraga o download que já deu certo."""
    path = media.with_suffix(".txt")
    try:
        # utf-8 com BOM e CRLF: o Bloco de Notas antigo também abre com acentos certos
        with open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(description_text(info))
        return path
    except OSError:
        log.exception("não foi possível salvar a descrição em %s", path)
        return None
