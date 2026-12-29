#!/usr/bin/env python3
"""
uninstaller.py — Desinstalador oficial para Windows 11 (Uninstall.exe).
Remove atalhos, registo em 'Aplicações instaladas' e ficheiros da aplicação.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import winreg
from pathlib import Path

APP_DISPLAY_NAME = "YouTube Music - Gestor de Playlists"
UNINSTALL_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\YTMPlaylistStudio"
SHORTCUT_NAME = "YouTube Music - Gestor de Playlists.lnk"

MB_YESNO = 0x04
MB_ICONQUESTION = 0x20
MB_ICONINFORMATION = 0x40
IDYES = 6


def msgbox(text: str, title: str = APP_DISPLAY_NAME, flags: int = MB_ICONINFORMATION) -> int:
    return int(ctypes.windll.user32.MessageBoxW(0, text, title, flags))


def get_special_folder(csidl: int) -> Path:
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(0, csidl, 0, 0, buf)
    return Path(buf.value)


def main() -> None:
    silent = "--silent" in sys.argv

    if getattr(sys, "frozen", False):
        install_dir = Path(sys.executable).resolve().parent
    else:
        install_dir = Path(__file__).resolve().parent

    if not silent:
        ans = msgbox(
            f"Desejas desinstalar '{APP_DISPLAY_NAME}' do teu computador?",
            title=f"Desinstalar {APP_DISPLAY_NAME}",
            flags=MB_YESNO | MB_ICONQUESTION,
        )
        if ans != IDYES:
            return

    # Encerrar aplicação caso esteja aberta
    subprocess.run(
        ["taskkill", "/F", "/T", "/IM", "YTMPlaylistStudio.exe"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )

    # Remover atalhos do Ambiente de Trabalho (CSIDL_DESKTOPDIRECTORY = 0x10) e Menu Iniciar (CSIDL_PROGRAMS = 0x02)
    desktop_lnk = get_special_folder(0x10) / SHORTCUT_NAME
    startmenu_lnk = get_special_folder(0x02) / SHORTCUT_NAME
    for lnk in (desktop_lnk, startmenu_lnk):
        try:
            if lnk.exists():
                lnk.unlink()
        except Exception:
            pass

    # Remover entrada nas Definições > Aplicações instaladas do Windows 11
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY)
    except OSError:
        pass

    # Perguntar se quer apagar também os dados/backups em %LOCALAPPDATA%\YTMPlaylistStudio
    local_app_data = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    user_data_dir = local_app_data / "YTMPlaylistStudio"
    if not silent and user_data_dir.is_dir():
        del_data = msgbox(
            f"Queres também apagar as credenciais (browser.json) e backups guardados em:\n{user_data_dir}?\n\n"
            "(Escolhe 'Não' se quiseres conservar os teus backups.)",
            title=f"Dados de {APP_DISPLAY_NAME}",
            flags=MB_YESNO | MB_ICONQUESTION,
        )
        if del_data == IDYES:
            shutil.rmtree(user_data_dir, ignore_errors=True)

    # Agendar remoção da própria pasta de instalação após o fecho deste executável
    if getattr(sys, "frozen", False) and install_dir.is_dir():
        cmd = f'ping 127.0.0.1 -n 3 > nul & rmdir /s /q "{install_dir}"'
        subprocess.Popen(
            ["cmd.exe", "/c", cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    if not silent:
        msgbox(f"{APP_DISPLAY_NAME} foi desinstalado com sucesso.", flags=MB_ICONINFORMATION)


if __name__ == "__main__":
    main()
