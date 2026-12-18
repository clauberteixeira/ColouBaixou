"""Janela principal do ColouBaixô: prévia, fila de downloads e pasta de destino."""

import io
import logging
import os
import queue
import subprocess
import threading
import time
import tkinter
import webbrowser
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image

from ytdl.about import APP_NAME, AUTHOR, AUTHOR_URL, REPO_URL, VERSION
from ytdl.clip import Clip, clip_label
from ytdl.config import Config, load_config, remember_playlist, remember_window, save_config
from ytdl.description import save_description
from ytdl.downloader import Job, cleanup_stale_temp, fetch_info, fetch_oembed
from ytdl.errors import (BOT_BLOCK, INVALID_LINK, NO_NODE_WARNING, Cancelled, DownloadError, FriendlyError,
                         tools_error)
from ytdl.hardware import max_parallel, prefers_fast_mode
from ytdl.history import DownloadHistory, already_downloaded
from ytdl.formats import VideoInfo, available_heights, format_duration, plan_video, quality_label, quality_options
from ytdl.net import urlopen
from ytdl.paths import app_data_dir, resource_dir
from ytdl.playlist import PlaylistEntry, thumb_url
from ytdl.progress import Progress
from ytdl.playlist_window import PlaylistWindow, ask_playlist
from ytdl.queue_model import Kind, QueueModel, Status
from ytdl.queue_view import KIND_LABEL, ROW_THUMB, QueueView
from ytdl.settings import SettingsWindow
from ytdl.tools import Tools, load_tools, update_ytdlp
from ytdl.trim_window import TrimWindow
from ytdl.updater import Release, check_latest, download_installer, install_args
from ytdl.windowing import app_size, center_on_screen
from ytdl.urls import canonical_url, extract_playlist_id, extract_video_id, extract_video_ids, should_autofill

log = logging.getLogger("ytdl")

APP_TITLE = APP_NAME
BEST = "Melhor disponível"
THUMB_SIZE = (160, 90)
DEBOUNCE_MS = 400
POLL_MS = 100
PAD = 16
RED = ("#d93025", "#d93025")
RED_HOVER = ("#b3261e", "#b3261e")
BLUE = ("#1a73e8", "#1a73e8")
BLUE_HOVER = ("#1558b0", "#1558b0")
GRAY = ("gray75", "gray30")
GRAY_HOVER = ("gray65", "gray40")
ERROR_COLOR = ("#c5221f", "#f28b82")
MUTED = ("gray35", "gray65")
GENERIC_ERROR = FriendlyError("Não foi possível baixar este vídeo. Tente atualizar o programa.", True)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        icon = resource_dir() / "assets" / "icon.ico"
        if icon.exists():
            self.after(250, lambda: self.iconbitmap(str(icon)))  # o CTk troca o ícone ao abrir
        self.settings = load_config()
        width, height = self.settings.window_size or (840, 680)
        self.geometry(f"{width}x{height}")
        self.minsize(690, 540)  # cabem todos os botões, até "Atualizar motor"
        center_on_screen(self, width, height)
        if self.settings.maximized:
            self.after(0, self.state, "zoomed")  # antes de abrir, o mainloop do CTk desfaz

        self.events: queue.Queue = queue.Queue()
        self.tools: Tools | None = None
        self.info: VideoInfo | None = None
        self.url: str | None = None  # link canônico do vídeo em prévia
        self.quality_map: dict[str, int | None] = {}
        self.model = QueueModel()
        self.history = DownloadHistory()
        self.default_kind: Kind = self.settings.default_kind
        self.jobs: dict[int, tuple[Job, threading.Thread]] = {}  # item_id → download em andamento
        self.paused = False
        self.last_file: Path | None = None
        self._debounce_id = None
        self._preview_token = 0
        self._last_clip: str | None = None
        self._thumb = None  # mantém a referência da imagem viva
        self._settings_window: SettingsWindow | None = None
        self._trim_window: TrimWindow | None = None
        self._previews: dict[str, Path] = {}  # cópias leves já baixadas para escolher trecho
        self._asked_playlist: str | None = None
        self.release: Release | None = None  # nova versão do programa, se houver
        self._updating = False
        self._wrap_width = 0
        self._detail_requests: queue.Queue = queue.Queue()
        self._thumb_requests: queue.Queue = queue.Queue()

        self._build()
        self._set_buttons(False)
        self._render_queue()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<FocusIn>", lambda e: self._autofill())
        self.bind("<Configure>", self._wrap_labels)
        self.after(POLL_MS, self._poll)
        self._status("Preparando componentes…")
        self._background(self._prepare_tools)
        self._background(self._thumb_worker)
        self._background(lambda: self.events.put(("app_update", check_latest(VERSION))))

    # --- montagem da tela ---------------------------------------------

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        pad = {"padx": PAD}

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", pady=(16, 4), **pad)
        top.grid_columnconfigure(0, weight=1)
        self.entry = ctk.CTkEntry(top, placeholder_text="Cole um ou vários links do YouTube aqui…", height=36)
        self.entry.grid(row=0, column=0, sticky="ew")
        self.entry.bind("<KeyRelease>", lambda e: self._schedule_check())
        self.entry.bind("<<Paste>>", self._on_paste)
        ctk.CTkButton(top, text="⚙", width=36, height=36, font=ctk.CTkFont(size=20),
                      command=self.open_settings).grid(row=0, column=1, padx=(8, 0))

        # faixa "nova versão disponível" (só aparece quando há atualização)
        self.banner = ctk.CTkFrame(top, fg_color=("#e8f0fe", "#1e3a5f"))
        self.banner.grid_columnconfigure(0, weight=1)
        self.banner_label = ctk.CTkLabel(self.banner, text="", anchor="w")
        self.banner_label.grid(row=0, column=0, sticky="ew", padx=12, pady=6)
        self.banner_notes = ctk.CTkButton(self.banner, text="Ver novidades", width=110, height=28, fg_color="transparent",
                                          border_width=1, text_color=("gray10", "gray90"),
                                          command=lambda: webbrowser.open(self.release.notes_url))
        self.banner_notes.grid(row=0, column=1, padx=(0, 8))
        self.banner_btn = ctk.CTkButton(self.banner, text="Atualizar agora", width=130, height=28,
                                        command=self.start_update)
        self.banner_btn.grid(row=0, column=2, padx=(0, 8))

        self.folder_label = ctk.CTkLabel(self, text="", anchor="w", justify="left", text_color=MUTED)
        self.folder_label.grid(row=1, column=0, sticky="ew", pady=(0, 2), **pad)
        self._show_folder()

        self.preview = ctk.CTkFrame(self)
        self.preview.grid(row=2, column=0, sticky="ew", pady=4, **pad)
        self.preview.grid_columnconfigure(1, weight=1)
        self.thumb_label = ctk.CTkLabel(self.preview, text="", width=THUMB_SIZE[0], height=THUMB_SIZE[1])
        self.thumb_label.grid(row=0, column=0, rowspan=4, padx=12, pady=12)
        self.title_label = ctk.CTkLabel(self.preview, text="", font=ctk.CTkFont(size=15, weight="bold"),
                                        anchor="w", justify="left", wraplength=480)
        self.title_label.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=(12, 0))
        self.meta_label = ctk.CTkLabel(self.preview, text="", anchor="w", justify="left", text_color=MUTED,
                                       wraplength=480)
        self.meta_label.grid(row=1, column=1, sticky="ew", padx=(0, 12))
        self.quality_menu = ctk.CTkOptionMenu(self.preview, values=[BEST], width=240)
        self.quality_menu.grid(row=2, column=1, sticky="w", padx=(0, 12), pady=(4, 4))
        # no lugar do menu de qualidade enquanto a consulta completa não termina
        self.loading_bar = ctk.CTkProgressBar(self.preview, mode="indeterminate", width=240)
        self.loading_bar.grid(row=2, column=1, sticky="w", padx=(0, 12), pady=(14, 14))
        self.loading_bar.grid_remove()
        self.trim_btn = ctk.CTkButton(self.preview, text="✂ Baixar só um trecho…", width=240, fg_color=GRAY,
                                      text_color=("gray10", "gray90"), hover_color=GRAY_HOVER,
                                      command=self._open_trim)
        self.trim_btn.grid(row=3, column=1, sticky="w", padx=(0, 12), pady=(0, 12))
        self.preview.grid_remove()

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=3, column=0, sticky="w", pady=4, **pad)
        self.mp4_btn = ctk.CTkButton(buttons, text="⬇ MP4", width=110, height=36, fg_color=RED,
                                     hover_color=RED_HOVER, command=lambda: self._add_preview("video"))
        self.mp3_btn = ctk.CTkButton(buttons, text="♪ MP3", width=110, height=36, fg_color=BLUE,
                                     hover_color=BLUE_HOVER, command=lambda: self._add_preview("audio"))
        self.folder_btn = ctk.CTkButton(buttons, text="📁 Abrir pasta", width=130, height=36, fg_color=GRAY,
                                        text_color=("gray10", "gray90"), hover_color=GRAY_HOVER,
                                        command=self._open_folder)
        self.choose_btn = ctk.CTkButton(buttons, text="📂 Escolher pasta", width=140, height=36, fg_color=GRAY,
                                        text_color=("gray10", "gray90"), hover_color=GRAY_HOVER,
                                        command=self._choose_folder)
        self.update_btn = ctk.CTkButton(buttons, text="Atualizar motor", width=130, height=36,
                                        command=self._update_engine)
        for i, b in enumerate((self.mp4_btn, self.mp3_btn, self.folder_btn, self.choose_btn)):
            b.grid(row=0, column=i, padx=(0, 8))

        self.status_label = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=720)
        self.status_label.grid(row=4, column=0, sticky="ew", **pad)
        self._normal_text_color = self.status_label.cget("text_color")

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=5, column=0, sticky="ew", pady=(8, 2), **pad)
        header.grid_columnconfigure(0, weight=1)
        self.queue_title = ctk.CTkLabel(header, text="Fila", anchor="w", font=ctk.CTkFont(weight="bold"))
        self.queue_title.grid(row=0, column=0, sticky="w")
        self.desc_check = ctk.CTkCheckBox(header, text="Salvar descrição (.txt)", command=self._on_save_description)
        if self.settings.save_description:
            self.desc_check.select()
        self.desc_check.grid(row=0, column=1, padx=(0, 16))
        ctk.CTkLabel(header, text="Formato para os próximos:", text_color=MUTED).grid(row=0, column=2, padx=(0, 6))
        self.kind_switch = ctk.CTkSegmentedButton(header, values=["MP4", "MP3"], command=self._on_default_kind)
        self.kind_switch.set(KIND_LABEL[self.default_kind])
        self.kind_switch.grid(row=0, column=3)

        self.queue_view = QueueView(self, on_toggle=self._on_toggle, on_kind=self._on_item_kind,
                                    on_remove=self._on_remove, on_open=self._on_open_item,
                                    on_cancel=self._on_cancel_item)
        self.queue_view.grid(row=6, column=0, sticky="nsew", **pad)
        self.grid_rowconfigure(6, weight=1)

        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=7, column=0, sticky="ew", pady=(6, 4), **pad)
        self.release_btn = ctk.CTkButton(actions, text="Baixar selecionados", height=32, command=self._release)
        self.cancel_all_btn = ctk.CTkButton(actions, text="Cancelar tudo", width=110, height=32, fg_color=GRAY,
                                            text_color=("gray10", "gray90"), hover_color=GRAY_HOVER,
                                            command=self._cancel_all)
        self.clear_btn = ctk.CTkButton(actions, text="Limpar finalizados", width=130, height=32, fg_color=GRAY,
                                       text_color=("gray10", "gray90"), hover_color=GRAY_HOVER,
                                       command=self._clear_finished)
        self.resume_btn = ctk.CTkButton(actions, text="▶ Continuar fila", width=130, height=32, command=self._resume)
        self.cancel_all_btn.grid(row=0, column=1, padx=(0, 8))
        self.clear_btn.grid(row=0, column=2)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=8, column=0, sticky="e", pady=(0, 8), **pad)
        small = ctk.CTkFont(size=11)
        for column, (text, url) in enumerate(((f"{APP_NAME} {VERSION}", REPO_URL), (" · Desenvolvido por ", None),
                                              (AUTHOR, AUTHOR_URL))):
            label = ctk.CTkLabel(footer, text=text, font=small, text_color=MUTED)
            label.grid(row=0, column=column)
            if url:
                label.configure(cursor="hand2")
                label.bind("<Button-1>", lambda e, u=url: webbrowser.open(u))

    # --- utilidades de tela -------------------------------------------

    def _status(self, text: str, error: bool = False) -> None:
        self.status_label.configure(text=text, text_color=ERROR_COLOR if error else self._normal_text_color)

    def _wrap_labels(self, event) -> None:
        """Os textos longos quebram na largura atual da janela, em vez de sumir na borda."""
        width = app_size(self)[0] - 2 * PAD
        if event.widget is not self or width == self._wrap_width:
            return
        self._wrap_width = width
        self.folder_label.configure(wraplength=width)
        self.status_label.configure(wraplength=width)
        self.title_label.configure(wraplength=width - THUMB_SIZE[0] - 3 * 12)
        self.meta_label.configure(wraplength=width - THUMB_SIZE[0] - 3 * 12)

    def _clear_status(self) -> None:
        self._status("" if self.tools.js_runtime else NO_NODE_WARNING)

    def _set_buttons(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.mp4_btn.configure(state=state)
        self.mp3_btn.configure(state=state)

    def _show_update_button(self, show: bool) -> None:
        if show:
            self.update_btn.grid(row=0, column=4, padx=(0, 8))
        else:
            self.update_btn.grid_remove()

    @property
    def fast(self) -> bool:
        """Computador mais simples: "Melhor disponível" evita conversões demoradas."""
        return bool(self.tools) and prefers_fast_mode(self.tools.hw_encoder)

    def _show_folder(self) -> None:
        self.folder_label.configure(text=f"📁 Salvando em: {self.settings.base_dir}")

    def _background(self, fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()

    def _poll(self) -> None:
        try:
            drain_events(self.events, lambda kind, payload: getattr(self, f"_on_{kind}")(payload))
        finally:
            self.after(POLL_MS, self._poll)

    def report_callback_exception(self, exc, val, tb) -> None:
        # no .exe (--windowed) não há stderr: registra no log em vez de sumir
        log.error("erro na interface", exc_info=(exc, val, tb))

    # --- componentes --------------------------------------------------

    def _prepare_tools(self) -> None:
        try:
            cleanup_stale_temp(app_data_dir() / "tmp")
            self.events.put(("tools_ready", load_tools()))
        except Exception as exc:  # sem internet na primeira vez, ffmpeg ausente…
            log.exception("falha ao preparar ferramentas")
            self.events.put(("tools_failed", str(exc)))

    def _on_tools_ready(self, tools: Tools) -> None:
        self.tools = self._with_login(tools)
        self._clear_status()
        self._background(self._silent_update)
        self._background(self._detail_worker)
        self._autofill()
        self._check_entry()
        self.pump_queue()

    def _on_tools_failed(self, message: str) -> None:
        self._status(tools_error(message), True)

    def _silent_update(self) -> None:
        try:
            exe, _ = update_ytdlp(self.tools.ytdlp)
            self.events.put(("engine", exe))
        except Exception:
            log.info("atualização automática não foi possível agora")

    def _on_engine(self, exe: Path) -> None:
        """Motor novo em outra pasta: vale para as próximas consultas e downloads."""
        if self.tools and exe != self.tools.ytdlp:
            log.info("motor de download agora em %s", exe)
            self.tools = replace(self.tools, ytdlp=exe)

    def _update_engine(self) -> None:
        if not self.tools:
            return
        self._show_update_button(False)
        self._status("Atualizando o motor de download…")

        def work():
            try:
                self.events.put(("updated", update_ytdlp(self.tools.ytdlp)))  # (exe, versão)
            except Exception:
                self.events.put(("update_failed", None))

        self._background(work)

    def _on_updated(self, payload: tuple[Path, str]) -> None:
        exe, version = payload
        self._on_engine(exe)
        self._status(f"Motor de download atualizado ({version}). Tente de novo.")

    def _on_update_failed(self, _) -> None:
        self._status("Não foi possível atualizar agora. Tente mais tarde.", True)

    # --- atualização do próprio programa --------------------------------

    def _on_app_update(self, release: Release | None) -> None:
        self.release = release
        if release:
            self.banner_label.configure(text=f"🎉 Nova versão {release.version} do {APP_NAME} disponível!")
            self.banner.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))

    def start_update(self) -> None:
        if not self.release or self._updating:
            return
        if self.jobs and not messagebox.askyesno(
                APP_TITLE, "Há downloads em andamento. Atualizar agora vai cancelá-los. Continuar?", parent=self):
            return
        self._updating = True
        self.banner_btn.configure(state="disabled")
        self.banner_label.configure(text="Baixando a atualização… 0%")
        release = self.release

        def work():
            try:
                path = download_installer(release, app_data_dir() / "tmp" / "update",
                                          on_progress=lambda pct: self.events.put(("app_update_progress", pct)))
                self.events.put(("app_update_ready", path))
            except Exception:
                log.exception("falha ao baixar a atualização")
                self.events.put(("app_update_failed", None))

        self._background(work)

    def _on_app_update_progress(self, pct: float) -> None:
        self.banner_label.configure(text=f"Baixando a atualização… {round(pct)}%")

    def _on_app_update_failed(self, _) -> None:
        self._updating = False
        self.banner_btn.configure(state="normal")
        self.banner_label.configure(text="Não foi possível baixar a atualização agora. Tente de novo mais tarde.")

    def _on_app_update_ready(self, installer: Path) -> None:
        self.banner_label.configure(text="Instalando a atualização… o programa vai abrir de novo sozinho.")
        self.update()
        self.model.cancel_all()
        self._stop_all_jobs()
        # o instalador fecha este programa, atualiza e reabre (ver [Run] em installer/ColouBaixou.iss)
        subprocess.Popen(install_args(installer), close_fds=True,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        self._save_window()
        self.destroy()

    # --- link e prévia ------------------------------------------------

    def _autofill(self) -> None:
        if not self.tools:
            return
        try:
            clip = self.clipboard_get()
        except tkinter.TclError:
            return
        if clip == self._last_clip:
            return
        self._last_clip = clip
        if should_autofill(clip, self.entry.get(), busy=False):
            self.entry.delete(0, "end")
            self.entry.insert(0, clip.strip())
            self._check_entry()

    def _on_paste(self, _event=None):
        try:
            clip = self.clipboard_get()
        except tkinter.TclError:
            return None
        if len(extract_video_ids(clip)) >= 2:
            self._add_many(clip)
            return "break"
        self._schedule_check()
        return None

    def _schedule_check(self) -> None:
        if self._debounce_id:
            self.after_cancel(self._debounce_id)
        self._debounce_id = self.after(DEBOUNCE_MS, self._check_entry)

    def _check_entry(self) -> None:
        self._debounce_id = None
        if not self.tools:
            return
        text = self.entry.get().strip()
        if len(extract_video_ids(text)) >= 2:
            self.entry.delete(0, "end")
            self._add_many(text)
            return
        video_id = extract_video_id(text)
        playlist_id = extract_playlist_id(text)
        if playlist_id and text != self._asked_playlist:
            self._asked_playlist = text  # pergunta uma vez por link
            if video_id is None or ask_playlist(self) == "playlist":
                self._open_playlist(text, playlist_id, video_id)
                if video_id is None:
                    return
        if not text:
            self._clear_preview()
            self._clear_status()
        elif video_id is None and playlist_id:
            return
        elif video_id is None:
            self._clear_preview()
            self._status(INVALID_LINK.message, True)
        elif canonical_url(video_id) != self.url:
            self._load_preview(canonical_url(video_id))

    def _open_playlist(self, url: str, playlist_id: str, preselect: str | None) -> None:
        PlaylistWindow(self, self.tools, url, playlist_id, preselect, self.default_kind, self._add_playlist,
                       is_downloaded=lambda e, kind: self.downloaded_path(e.video_id, kind, e.channel, e.title) is not None,
                       size=self.settings.playlist_size, on_close=self._save_playlist_window)

    def _add_playlist(self, entries: list[PlaylistEntry], kind: Kind) -> None:
        self._remember_kind(kind)
        added, duplicates, downloaded = self.add_to_queue(
            [(e.video_id, {"title": e.title, "channel": e.channel, "duration": e.duration}) for e in entries],
            kind, Status.QUEUED)
        message = f"{added} vídeos adicionados à fila."
        if duplicates:
            message += f" ({duplicates} já estavam na fila)"
        if downloaded:
            message += f" ({downloaded} já tinham sido baixados)"
        self._status(message)
        self.pump_queue()

    def _clear_preview(self) -> None:
        self._preview_token += 1
        self.info = self.url = None
        self.preview.grid_remove()
        self._set_loading(False)
        self._set_buttons(False)

    def _set_loading(self, on: bool) -> None:
        """Cartão já visível, mas qualidades ainda chegando: barra animada no lugar do menu."""
        if on:
            self.quality_menu.grid_remove()
            self.loading_bar.grid()
            self.loading_bar.start()
        else:
            self.loading_bar.stop()
            self.loading_bar.grid_remove()
            self.quality_menu.grid()
        self.trim_btn.configure(state="disabled" if on else "normal")

    def _load_preview(self, url: str) -> None:
        self._clear_preview()
        self.url = url
        token = self._preview_token
        video_id = extract_video_id(url)
        self._show_update_button(False)
        self._clear_status()
        # mostra o cartão na hora: em PC mais simples a consulta completa leva dezenas de segundos
        self.title_label.configure(text="Carregando informações do vídeo…")
        self._show_thumb(None)
        self._set_loading(True)
        self.preview.grid()
        self._tick_loading(token, time.monotonic())

        def basic():
            # consulta leve (título + miniatura), bem mais rápida que a do yt-dlp
            image = _download_image(thumb_url(video_id), THUMB_SIZE)
            try:
                names = fetch_oembed(video_id)
            except DownloadError:
                names = None  # a consulta completa explica o erro
            self.events.put(("preview_basic", (token, names, image)))

        def work():
            try:
                info = fetch_info(self.tools, url,
                                  on_wait=lambda s: self.events.put(("preview_wait", (token, s))),
                                  cancelled=lambda: token != self._preview_token)  # colou outro link
                self.events.put(("preview", (token, info)))
            except Cancelled:
                pass
            except DownloadError as exc:
                self.events.put(("preview_failed", (token, exc.friendly)))
            except Exception:
                log.exception("falha na prévia")
                self.events.put(("preview_failed", (token, FriendlyError(
                    "Não foi possível carregar este vídeo. Tente atualizar o programa.", True))))

        self._background(basic)
        self._background(work)

    def _tick_loading(self, token: int, started: float) -> None:
        """Contador de segundos no cartão: mostra que o programa não travou."""
        if token != self._preview_token or self.info or not self.url:
            return
        self.meta_label.configure(text=loading_text(int(time.monotonic() - started)))
        self.after(1000, self._tick_loading, token, started)

    def _show_thumb(self, image: Image.Image | None) -> None:
        self._thumb = ctk.CTkImage(light_image=image, dark_image=image, size=THUMB_SIZE) if image else None
        self.thumb_label.configure(image=self._thumb)

    def _on_preview_basic(self, payload) -> None:
        token, names, image = payload
        if token != self._preview_token:
            return
        if image:
            self._show_thumb(image)
        if names and not self.info:
            self.title_label.configure(text=names[0])

    def _on_preview_wait(self, payload) -> None:
        token, seconds = payload
        if token == self._preview_token:
            self._status(f"Aguardando {seconds} s para consultar o YouTube (evita o bloqueio por excesso de pedidos)…")

    def _on_preview(self, payload) -> None:
        token, info = payload
        if token != self._preview_token:
            return
        self.info = info
        self.quality_map = quality_options(info, fast=self.fast)
        top = quality_label(available_heights(info)[0])
        labels = list(self.quality_map)
        self.quality_menu.configure(values=labels)
        self.quality_menu.set(labels[0])
        self.title_label.configure(text=info.title)
        self.meta_label.configure(text=f"{info.channel} · {format_duration(info.duration)} · até {top}")
        self._set_loading(False)
        self._set_buttons(True)
        self._clear_status()

    def _on_preview_failed(self, payload) -> None:
        token, friendly = payload
        if token != self._preview_token:
            return
        self.url = None
        self.preview.grid_remove()
        self._set_loading(False)
        self._status(friendly.message, True)
        self._show_update_button(friendly.suggest_update)

    # --- fila: entrada de itens -----------------------------------------

    def downloaded_path(self, video_id: str, kind: Kind, channel: str | None, title: str | None) -> Path | None:
        return already_downloaded(self.history, self.settings.base_dir, video_id, kind, channel, title)

    def add_to_queue(self, entries: list[tuple[str, dict]], kind: Kind, status: Status) -> tuple[int, int, int]:
        """Adiciona itens; devolve (adicionados, repetidos na fila, já baixados antes)."""
        added = duplicates = downloaded = 0
        for video_id, fields in entries:
            if self.downloaded_path(video_id, kind, fields.get("channel"), fields.get("title")):
                downloaded += 1
                continue
            item = self.model.add(video_id, kind, status, **fields)
            if item is None:
                duplicates += 1
                continue
            added += 1
            self._thumb_requests.put(video_id)
            if item.title is None:
                self._detail_requests.put((item.id, video_id))
        self._render_queue()
        return added, duplicates, downloaded

    def _open_trim(self) -> None:
        if not self.info:
            return
        if self._trim_window and self._trim_window.winfo_exists():
            if self._trim_window.info.id == self.info.id:
                self._trim_window.focus()
                return
            self._trim_window.close()
        self._trim_window = TrimWindow(self, self.tools, self.info, app_data_dir() / "tmp" / "trecho",
                                       self._previews, self._add_preview)

    def _add_preview(self, kind: Kind, clip: Clip | None = None, info: VideoInfo | None = None) -> None:
        info = info or self.info
        if not info:
            return
        self._remember_kind(kind)
        # a qualidade escolhida na prévia só vale para o vídeo que está nela
        res = self.quality_map.get(self.quality_menu.get()) if kind == "video" and info is self.info else None
        # trecho: cada parte é um arquivo novo, então não confere o que já foi baixado
        existing = None if clip else self.downloaded_path(info.id, kind, info.channel, info.title)
        if existing:
            self.last_file = existing  # "Abrir pasta" mostra o arquivo
            self._status(f"Você já baixou este vídeo em {'MP4' if kind == 'video' else 'MP3'}. "
                         "Clique em 📁 Abrir pasta para ver o arquivo.")
            return
        added, _, _ = self.add_to_queue(
            [(info.id, {"title": info.title, "channel": info.channel, "duration": info.duration,
                        "info": info, "res": res, "clip": clip})], kind, Status.QUEUED)
        self._show_update_button(False)
        part = f" (trecho {clip_label(clip)})" if clip else ""
        self._status(f"Adicionado à fila: {info.title}{part}" if added else "Já está na fila.")
        self.pump_queue()

    def _add_many(self, text: str) -> None:
        ids = extract_video_ids(text)
        pieces = [p for p in text.split() if "youtu" in p.lower() or "://" in p]
        unrecognized = sum(1 for p in pieces if extract_video_id(p) is None)
        added, duplicates, downloaded = self.add_to_queue([(v, {}) for v in ids], self.default_kind, Status.REVIEW)
        message = f"{added} links adicionados para revisão: desmarque o que não quiser e clique em Baixar selecionados."
        if duplicates:
            message += f" ({duplicates} já estavam na fila)"
        if downloaded:
            message += f" {downloaded} já tinham sido baixados (ignorados)."
        if unrecognized:
            message += f" {unrecognized} links não reconhecidos."
        self._status(message)

    # --- fila: ações do usuário -------------------------------------------

    def _on_default_kind(self, label: str) -> None:
        self._remember_kind("audio" if label == "MP3" else "video")

    def _on_save_description(self) -> None:
        self.settings = replace(self.settings, save_description=bool(self.desc_check.get()))
        self._save_settings()

    def _remember_kind(self, kind: Kind) -> None:
        """O último formato escolhido ou usado já vem marcado da próxima vez."""
        self.default_kind = kind
        self.kind_switch.set(KIND_LABEL[kind])
        self.settings = replace(self.settings, default_kind=kind)
        self._save_settings()

    def _on_toggle(self, item_id: int, checked: bool) -> None:
        self.model.set_checked(item_id, checked)
        self._render_queue()

    def _on_item_kind(self, item_id: int, kind: Kind) -> None:
        if not self.model.set_kind(item_id, kind):
            self._status("Este vídeo já está na fila nesse formato.", True)
        self._render_queue()

    def _on_remove(self, item_id: int) -> None:
        item = self.model.remove(item_id)
        if item and item.id in self.jobs:
            self.jobs[item.id][0].cancel()
        self._render_queue()

    def _on_cancel_item(self, item_id: int) -> None:
        if self.model.cancel(item_id) and item_id in self.jobs:
            self.jobs[item_id][0].cancel()
        self._render_queue()

    def _on_open_item(self, item_id: int) -> None:
        item = self.model.get(item_id)
        if item and item.status == Status.DONE and item.path and item.path.exists():
            subprocess.Popen(f'explorer /select,"{item.path}"')

    def _release(self) -> None:
        self.model.release_checked()
        self._render_queue()
        self.pump_queue()

    def _cancel_all(self) -> None:
        for item in self.model.cancel_all():
            if item.id in self.jobs:
                self.jobs[item.id][0].cancel()
        self._render_queue()

    def _clear_finished(self) -> None:
        self.model.clear_finished()
        self._render_queue()

    def _render_queue(self) -> None:
        self.queue_view.render(self.model.items)
        self.queue_title.configure(text=f"Fila ({len(self.model.items)})")
        pending = self.model.review_checked_count()
        if pending:
            self.release_btn.configure(text=f"Baixar selecionados ({pending})")
            self.release_btn.grid(row=0, column=0, padx=(0, 8))
        else:
            self.release_btn.grid_remove()
        if self.paused:
            self.resume_btn.grid(row=0, column=3, padx=(8, 0))
        else:
            self.resume_btn.grid_remove()

    # --- fila: execução ---------------------------------------------------

    def _resume(self) -> None:
        self.paused = False
        self._status("Continuando a fila…")
        self._render_queue()
        self.pump_queue()

    def pump_queue(self) -> None:
        """Começa downloads até o limite do computador (enquanto um converte, os próximos já baixam)."""
        if not self.tools:
            return
        while not self.paused and len(self.jobs) < max_parallel(self.tools.hw_encoder):
            if not self._start_next():
                break
        self._render_queue()

    def _start_next(self) -> bool:
        item = self.model.next_item()
        # barreira 2: confere de novo na hora de começar (algo pode ter sido baixado enquanto esperava)
        while item is not None and not item.clip and (
                existing := self.downloaded_path(item.video_id, item.kind, item.channel, item.title)):
            self.model.mark_previously_downloaded(item.id, existing)
            item = self.model.next_item()
        if item is None:
            return False
        self.model.start(item.id)
        item_id, video_id, kind, info, res, clip = item.id, item.video_id, item.kind, item.info, item.res, item.clip
        base = self.settings.base_dir  # a pasta vale a partir do início de cada item
        job = Job(self.tools, app_data_dir() / "tmp", lambda p: self.events.put(("q_progress", (item_id, p))))
        tools, fast, history = self.tools, self.fast, self.history
        with_description = self.settings.save_description  # vale o que estava marcado no início do item

        def work(info=info):
            url = canonical_url(video_id)
            try:
                if info is None:
                    info = fetch_info(tools, url, cancelled=lambda: job.cancelled, on_wait=lambda s: self.events.put(
                        ("q_progress", (item_id, Progress("wait", None, None, None, s)))))
                    self.events.put(("q_info", (item_id, info)))
                # barreira 3: agora com título e canal reais, o arquivo já existe?
                existing = None if clip else already_downloaded(history, base, video_id, kind, info.channel, info.title)
                if existing:
                    self.events.put(("q_previously", (item_id, existing)))
                    return
                if kind == "video":
                    path = job.run_video(url, info, plan_video(info, res, fast=fast), base, clip)
                else:
                    path = job.run_audio(url, info, base, clip)
                if with_description:
                    save_description(path, info)
                self.events.put(("q_done", (item_id, path)))
            except Cancelled:
                self.events.put(("q_cancelled", item_id))
            except DownloadError as exc:
                self.events.put(("q_failed", (item_id, exc.friendly)))
            except Exception:
                log.exception("falha inesperada no download")
                self.events.put(("q_failed", (item_id, GENERIC_ERROR)))

        worker = threading.Thread(target=work, daemon=True)
        self.jobs[item_id] = (job, worker)
        worker.start()
        return True

    def _stop_all_jobs(self) -> None:
        for job, _ in self.jobs.values():
            job.cancel()
        for _, worker in list(self.jobs.values()):
            worker.join(timeout=5)

    def _on_q_previously(self, payload) -> None:
        item_id, path = payload
        item = self.model.get(item_id)
        if item:
            item.status, item.path, item.previously, item.progress = Status.DONE, path, True, None
            self._status(f"Pulado: “{item.title}” já tinha sido baixado.")
        self._job_finished(item_id)

    def _job_finished(self, item_id: int) -> None:
        self.jobs.pop(item_id, None)
        self._render_queue()
        self.pump_queue()

    def _on_q_progress(self, payload) -> None:
        item_id, progress = payload
        item = self.model.get(item_id)
        if item and item.status == Status.DOWNLOADING:
            item.progress = progress
            self.queue_view.update_item(item)

    def _on_q_info(self, payload) -> None:
        item_id, info = payload
        if item := self.model.get(item_id):
            item.info, item.title, item.channel, item.duration = info, info.title, info.channel, info.duration
            self._check_previously(item)
            self.queue_view.update_item(item)

    def _on_q_done(self, payload) -> None:
        item_id, path = payload
        if (item := self.model.get(item_id)) and not item.clip:  # um trecho não conta como o vídeo inteiro
            self.history.record(item.video_id, item.kind, path)
        self.model.finish(item_id, path)
        self.last_file = path
        self._job_finished(item_id)

    def _on_q_failed(self, payload) -> None:
        item_id, friendly = payload
        if friendly == BOT_BLOCK:
            # bloqueio vale para todos os vídeos: pausa em vez de marcar a fila inteira como erro
            self.model.requeue(item_id)
            self.paused = True
            self._status("O YouTube bloqueou temporariamente os downloads desta internet. "
                         "A fila foi pausada; tente continuar daqui a algum tempo.", True)
        else:
            self.model.fail(item_id, friendly.message)
            self._show_update_button(friendly.suggest_update)
        self._job_finished(item_id)

    def _on_q_cancelled(self, item_id: int) -> None:
        self.model.mark_cancelled(item_id)
        self._job_finished(item_id)

    # --- trabalhadores em segundo plano -----------------------------------

    def _detail_worker(self) -> None:
        """Busca título/canal dos itens colados, um por vez."""
        while True:
            item_id, video_id = self._detail_requests.get()
            try:
                # consulta leve primeiro: poupa extrações do yt-dlp (o YouTube bloqueia excesso)
                basic = fetch_oembed(video_id)
                if basic:
                    self.events.put(("q_basic", (item_id, basic)))
                    continue
                info = fetch_info(self.tools, canonical_url(video_id))
                self.events.put(("q_info", (item_id, info)))
            except DownloadError as exc:
                self.events.put(("q_info_failed", (item_id, exc.friendly.message)))
            except Exception:
                log.exception("falha ao buscar detalhes")
                self.events.put(("q_info_failed", (item_id, GENERIC_ERROR.message)))

    def _on_q_basic(self, payload) -> None:
        item_id, (title, channel) = payload
        if item := self.model.get(item_id):
            item.title, item.channel = title, channel
            self._check_previously(item)
            self.queue_view.update_item(item)

    def _check_previously(self, item) -> None:
        """Link colado: com título e canal em mãos, vê se o arquivo já está na pasta."""
        if item.status in (Status.REVIEW, Status.QUEUED):
            path = self.downloaded_path(item.video_id, item.kind, item.channel, item.title)
            if path:
                self.model.mark_previously_downloaded(item.id, path)
                self._render_queue()

    def _on_q_info_failed(self, payload) -> None:
        item_id, message = payload
        item = self.model.get(item_id)
        if item and item.status in (Status.REVIEW, Status.QUEUED):
            self.model.fail(item_id, message)
            self._render_queue()

    def _thumb_worker(self) -> None:
        seen: set[str] = set()
        while True:
            video_id = self._thumb_requests.get()
            if video_id in seen:
                continue
            seen.add(video_id)
            image = _download_image(thumb_url(video_id), ROW_THUMB)
            if image:
                self.events.put(("thumb", (video_id, image)))

    def _on_thumb(self, payload) -> None:
        video_id, image = payload
        self.queue_view.set_thumb(video_id, image)

    # --- pasta e configurações ----------------------------------------

    def _choose_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, initialdir=self.settings.base_dir,
                                         title="Escolha a pasta onde salvar")
        if chosen:
            config = replace(self.settings, base_dir=Path(chosen))
            save_config(config)
            self._on_settings_saved(config)

    def _open_folder(self) -> None:
        if self.last_file and self.last_file.exists():
            subprocess.Popen(f'explorer /select,"{self.last_file}"')
            return
        base = self.settings.base_dir
        base.mkdir(parents=True, exist_ok=True)
        os.startfile(base)

    def open_settings(self) -> None:
        if self._settings_window and self._settings_window.winfo_exists():
            self._settings_window.focus()
            return
        self._settings_window = SettingsWindow(self, self.tools, release=self.release, on_update=self.start_update,
                                               login=self.settings.youtube_login, on_login=self._set_login)

    def _set_login(self, on: bool) -> None:
        self.settings = replace(self.settings, youtube_login=on)
        self._save_settings()
        if self.tools:
            self.tools = self._with_login(self.tools)  # vale para as próximas consultas

    def _with_login(self, tools: Tools) -> Tools:
        return replace(tools, cookies_browser="firefox" if self.settings.youtube_login else None)

    def _on_settings_saved(self, config: Config) -> None:
        self.settings = config
        self.last_file = None
        self._show_folder()

    def _save_settings(self) -> None:
        try:
            save_config(self.settings)
        except OSError:
            log.exception("não foi possível salvar as configurações")

    def _save_window(self) -> None:
        self.settings = remember_window(self.settings, self.state(), app_size(self))
        self._save_settings()

    def _save_playlist_window(self, state: str, size: tuple[int, int]) -> None:
        self.settings = remember_playlist(self.settings, state, size)
        self._save_settings()

    def _on_close(self) -> None:
        if self.jobs:
            if not messagebox.askyesno(APP_TITLE, "Há downloads em andamento. Fechar e cancelar?", parent=self):
                return
            self._stop_all_jobs()
        if self._trim_window and self._trim_window.winfo_exists():
            self._trim_window.close()  # para o som e a cópia leve que estiver baixando
        self._save_window()
        self.destroy()


def drain_events(q: queue.Queue, handle) -> None:
    """Processa os eventos que já chegaram; um handler com erro não derruba os demais.

    Os que chegam enquanto isso ficam para a próxima volta, e do progresso de cada download só
    o último conta: o yt-dlp manda ~120 por segundo e, sem isso, a tela parava de responder.
    """
    batch = []
    for _ in range(q.qsize()):
        try:
            batch.append(q.get_nowait())
        except queue.Empty:
            break
    latest = {payload[0]: i for i, (kind, payload) in enumerate(batch) if kind == "q_progress"}
    for i, (kind, payload) in enumerate(batch):
        if kind == "q_progress" and latest[payload[0]] != i:
            continue
        try:
            handle(kind, payload)
        except Exception:
            log.exception("erro ao tratar o evento %s", kind)


def loading_text(seconds: int) -> str:
    """Linha do cartão enquanto as qualidades chegam; o contador só aparece se demorar."""
    text = "Buscando as qualidades disponíveis…"
    if seconds >= 3:
        text += f" {seconds} s"
    if seconds >= 15:
        text += " · em PCs mais simples pode levar até 1 minuto"
    return text


def _download_image(url: str | None, size: tuple[int, int]) -> Image.Image | None:
    if not url:
        return None
    try:
        with urlopen(url, timeout=15) as resp:
            image = Image.open(io.BytesIO(resp.read())).convert("RGB")
        return image.resize(size, Image.LANCZOS)
    except Exception:
        log.warning("miniatura indisponível: %s", url)
        return None


def _setup_logging() -> None:
    folder = app_data_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(folder / "app.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def main() -> None:
    _setup_logging()
    ctk.set_appearance_mode("system")
    App().mainloop()
