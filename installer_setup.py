#!/usr/bin/env python3
"""
installer_setup.py — Assistente de Instalação para Windows 11 (Setup_YTM_Playlist_Studio.exe).

Instala a aplicação em %LOCALAPPDATA%\\Programs\\YTMPlaylistStudio, cria atalhos no Menu Iniciar e
Ambiente de Trabalho, e regista o desinstalador nas Definições > Aplicações instaladas do Windows 11.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import winreg
import zipfile

APP_DISPLAY_NAME = "Music Playlist Studio (YouTube Music & Spotify)"
APP_VERSION = "2.0.0"
APP_PUBLISHER = "Music Playlist Studio"
UNINSTALL_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\YTMPlaylistStudio"
SHORTCUT_NAME = "Music Playlist Studio.lnk"


def enable_high_dpi() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def get_bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def get_default_install_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "Programs" / "YTMPlaylistStudio"


def get_special_folder(csidl: int) -> Path:
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(0, csidl, 0, 0, buf)
    return Path(buf.value)


def create_windows_shortcut(shortcut_path: Path, target_exe: Path, icon_path: Path, description: str) -> None:
    """Cria atalho .lnk nativo do Windows usando WScript.Shell."""
    ps_script = (
        f"$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{str(shortcut_path).replace(chr(39), chr(39)*2)}'); "
        f"$s.TargetPath = '{str(target_exe).replace(chr(39), chr(39)*2)}'; "
        f"$s.WorkingDirectory = '{str(target_exe.parent).replace(chr(39), chr(39)*2)}'; "
        f"$s.IconLocation = '{str(icon_path).replace(chr(39), chr(39)*2)},0'; "
        f"$s.Description = '{description.replace(chr(39), chr(39)*2)}'; "
        f"$s.Save()"
    )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )


def register_windows_uninstaller(install_dir: Path, exe_path: Path, uninstaller_path: Path, size_kb: int) -> None:
    """Regista a aplicação nas Definições > Aplicações > Aplicações instaladas do Windows 11."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_DISPLAY_NAME)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, APP_PUBLISHER)
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, str(exe_path))
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{uninstaller_path}"')
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, max(size_kb, 1))


def perform_installation(
    install_dir: Path,
    create_desktop: bool = True,
    create_start_menu: bool = True,
    progress_cb=None,
) -> Path:
    bundle_dir = get_bundle_dir()
    payload_zip = bundle_dir / "payload.zip"
    if not payload_zip.is_file():
        raise FileNotFoundError(f"Pacote de instalação interno não encontrado: {payload_zip}")

    if progress_cb:
        progress_cb(5, "A encerrar instâncias anteriores (se abertas)...")

    subprocess.run(
        ["taskkill", "/F", "/T", "/IM", "YTMPlaylistStudio.exe"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    time.sleep(1.0)

    if install_dir.exists():
        for _ in range(5):
            shutil.rmtree(install_dir, ignore_errors=True)
            if not install_dir.exists():
                break
            time.sleep(0.5)
    install_dir.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    with zipfile.ZipFile(payload_zip, "r") as zf:
        members = zf.infolist()
        total = max(len(members), 1)
        for idx, member in enumerate(members, start=1):
            zf.extract(member, install_dir)
            total_bytes += member.file_size
            if progress_cb and (idx % 25 == 0 or idx == total):
                pct = 10 + int(75 * (idx / total))
                progress_cb(pct, f"A instalar ficheiros ({idx}/{total})...")

    target_exe = install_dir / "YTMPlaylistStudio.exe"
    uninstall_exe = install_dir / "Uninstall.exe"
    icon_file = install_dir / "app_icon.ico"
    if not icon_file.is_file():
        icon_file = target_exe

    if progress_cb:
        progress_cb(88, "A criar atalhos no Windows 11...")

    if create_start_menu:
        start_lnk = get_special_folder(0x02) / SHORTCUT_NAME
        create_windows_shortcut(start_lnk, target_exe, icon_file, APP_DISPLAY_NAME)

    if create_desktop:
        desktop_lnk = get_special_folder(0x10) / SHORTCUT_NAME
        create_windows_shortcut(desktop_lnk, target_exe, icon_file, APP_DISPLAY_NAME)

    if progress_cb:
        progress_cb(95, "A registar nas Aplicações instaladas do Windows 11...")

    register_windows_uninstaller(
        install_dir=install_dir,
        exe_path=target_exe,
        uninstaller_path=uninstall_exe,
        size_kb=total_bytes // 1024,
    )

    if progress_cb:
        progress_cb(100, "Instalação concluída com sucesso!")

    return target_exe


class SetupWizardApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"Instalador — {APP_DISPLAY_NAME}")
        self.root.configure(bg="#141416")

        icon_candidate = get_bundle_dir() / "app_icon.ico"
        if icon_candidate.is_file():
            try:
                self.root.iconbitmap(default=str(icon_candidate))
            except Exception:
                pass

        self.install_dir_var = tk.StringVar(value=str(get_default_install_dir()))
        self.desktop_var = tk.BooleanVar(value=True)
        self.startmenu_var = tk.BooleanVar(value=True)
        self.launch_after_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="Pronto para instalar no Windows 11.")
        self.installed_exe: Path | None = None

        self._build_ui()

        # Ajustar automaticamente ao DPI real do ecrã (100%, 125%, 150%, 200%) sem nunca cortar os botões!
        self.root.update_idletasks()
        req_w = max(self.root.winfo_reqwidth() + 40, 660)
        req_h = self.root.winfo_reqheight() + 24
        scr_w = self.root.winfo_screenwidth()
        scr_h = self.root.winfo_screenheight()
        pos_x = max((scr_w - req_w) // 2, 20)
        pos_y = max((scr_h - req_h) // 2, 20)
        self.root.geometry(f"{req_w}x{req_h}+{pos_x}+{pos_y}")
        self.root.minsize(req_w, req_h)
        self.root.resizable(True, True)
        self.root.bind("<Return>", lambda _e: self._start_install())

    def _build_ui(self) -> None:
        header = tk.Frame(self.root, bg="#1E1E22", padx=24, pady=18)
        header.pack(fill="x", side="top")

        tk.Label(
            header,
            text="🎵 Music Playlist Studio",
            font=("Segoe UI Semibold", 15),
            fg="#FFFFFF",
            bg="#1E1E22",
        ).pack(anchor="w")
        tk.Label(
            header,
            text=f"YouTube Music & Spotify • Instalador Windows 11 (v{APP_VERSION})",
            font=("Segoe UI", 9),
            fg="#A8A8B3",
            bg="#1E1E22",
        ).pack(anchor="w", pady=(3, 0))

        # Empacotar o rodapé (side="bottom") ANTES do corpo central garante que os botões estão sempre visíveis!
        footer = tk.Frame(self.root, bg="#1E1E22", padx=24, pady=14)
        footer.pack(fill="x", side="bottom")

        self.cancel_btn = tk.Button(
            footer,
            text="Cancelar",
            command=self.root.destroy,
            font=("Segoe UI", 10),
            bg="#29292E",
            fg="#FFFFFF",
            relief="flat",
            padx=18,
            pady=6,
            cursor="hand2",
        )
        self.cancel_btn.pack(side="right", padx=(10, 0))

        self.install_btn = tk.Button(
            footer,
            text="✅ Instalar Agora",
            command=self._start_install,
            font=("Segoe UI Semibold", 10),
            bg="#FF0033",
            fg="#FFFFFF",
            activebackground="#D9002B",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=24,
            pady=6,
            cursor="hand2",
        )
        self.install_btn.pack(side="right")

        body = tk.Frame(self.root, bg="#141416", padx=24, pady=18)
        body.pack(fill="both", expand=True)

        tk.Label(
            body,
            text="Pasta de instalação:",
            font=("Segoe UI", 10),
            fg="#E1E1E6",
            bg="#141416",
        ).pack(anchor="w")

        dir_row = tk.Frame(body, bg="#141416")
        dir_row.pack(fill="x", pady=(5, 14))
        self.dir_entry = tk.Entry(
            dir_row,
            textvariable=self.install_dir_var,
            font=("Segoe UI", 9),
            bg="#202024",
            fg="#F1F1F1",
            insertbackground="#FFFFFF",
            relief="flat",
        )
        self.dir_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        self.browse_btn = tk.Button(
            dir_row,
            text="Procurar...",
            command=self._choose_dir,
            font=("Segoe UI", 9),
            bg="#29292E",
            fg="#FFFFFF",
            activebackground="#3A3A42",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
        )
        self.browse_btn.pack(side="right")

        cb_style = {
            "font": ("Segoe UI", 10),
            "bg": "#141416",
            "fg": "#E1E1E6",
            "selectcolor": "#202024",
            "activebackground": "#141416",
            "activeforeground": "#FFFFFF",
        }
        tk.Checkbutton(body, text="Criar atalho no Ambiente de Trabalho", variable=self.desktop_var, **cb_style).pack(anchor="w", pady=2)
        tk.Checkbutton(body, text="Criar atalho no Menu Iniciar do Windows 11", variable=self.startmenu_var, **cb_style).pack(anchor="w", pady=2)
        tk.Checkbutton(body, text="Iniciar a aplicação ao concluir a instalação", variable=self.launch_after_var, **cb_style).pack(anchor="w", pady=2)

        self.progress = ttk.Progressbar(body, orient="horizontal", mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(18, 6))

        tk.Label(
            body,
            textvariable=self.status_var,
            font=("Segoe UI", 9),
            fg="#A8A8B3",
            bg="#141416",
        ).pack(anchor="w")

    def _choose_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.install_dir_var.get())
        if chosen:
            self.install_dir_var.set(str(Path(chosen) / "YTMPlaylistStudio"))

    def _start_install(self) -> None:
        self.install_btn.config(state="disabled")
        self.browse_btn.config(state="disabled")
        target_dir = Path(self.install_dir_var.get().strip())

        def worker() -> None:
            try:
                exe = perform_installation(
                    install_dir=target_dir,
                    create_desktop=self.desktop_var.get(),
                    create_start_menu=self.startmenu_var.get(),
                    progress_cb=lambda pct, msg: self.root.after(0, self._update_progress, pct, msg),
                )
                self.installed_exe = exe
                self.root.after(0, self._on_finished)
            except Exception as exc:
                self.root.after(0, lambda: messagebox.showerror("Erro na Instalação", str(exc)))
                self.root.after(0, lambda: self.install_btn.config(state="normal"))

        threading.Thread(target=worker, daemon=True).start()

    def _update_progress(self, pct: int, msg: str) -> None:
        self.progress["value"] = pct
        self.status_var.set(msg)

    def _on_finished(self) -> None:
        if self.launch_after_var.get() and self.installed_exe and self.installed_exe.is_file():
            subprocess.Popen([str(self.installed_exe)], cwd=str(self.installed_exe.parent))
        else:
            messagebox.showinfo(
                "Instalação Concluída",
                f"{APP_DISPLAY_NAME} foi instalado com sucesso!\n\n"
                "Podes abri-lo a partir do Menu Iniciar ou do Ambiente de Trabalho.",
            )
        self.root.destroy()


def main() -> None:
    if "--silent" in sys.argv:
        perform_installation(get_default_install_dir(), create_desktop=True, create_start_menu=True)
        return

    enable_high_dpi()
    root = tk.Tk()
    SetupWizardApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
