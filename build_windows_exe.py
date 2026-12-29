#!/usr/bin/env python3
"""
build_windows_exe.py — Compila e empacota:
  1) dist/YTMPlaylistStudio/YTMPlaylistStudio.exe (Aplicação nativa Windows 11 sem consola)
  2) Uninstall.exe (Desinstalador integrado no Windows 11)
  3) Setup_YTM_Playlist_Studio.exe (Instalador completo de ficheiro único para Windows 11)
E executa um teste automático de arranque do .exe compilado!
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from generate_icon import build_icon

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
APP_DIST = DIST_DIR / "YTMPlaylistStudio"


def run_step(cmd: list[str], desc: str) -> None:
    print(f"\n=== {desc} ===", flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def smoke_test_compiled_exe(exe_path: Path) -> None:
    print(f"\n=== Teste automático do executável compilado: {exe_path} ===", flush=True)
    port = find_free_port()
    proc = subprocess.Popen(
        [str(exe_path), "--run-server", str(port)],
        cwd=str(exe_path.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        health_url = f"http://127.0.0.1:{port}/_stcore/health"
        deadline = time.time() + 40.0
        ok = False
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                    body = resp.read().decode("utf-8", errors="ignore").strip()
                    if resp.status == 200 and "ok" in body.lower():
                        ok = True
                        break
            except Exception:
                time.sleep(0.4)
        if not ok:
            raise RuntimeError("O servidor interno do YTMPlaylistStudio.exe não respondeu ao healthcheck dentro de 40s.")
        print(f"[OK] Healthcheck passou na porta {port} ('ok')!", flush=True)
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def main() -> None:
    icon_path = build_icon()
    pyinstaller_cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean"]

    uninst_exe = BUILD_DIR / "uninst_dist" / "Uninstall.exe"
    if not uninst_exe.is_file():
        # 1. Compilar Uninstall.exe (--onefile)
        run_step(
            pyinstaller_cmd
            + [
                "--onefile",
                "--noconsole",
                "--name=Uninstall",
                f"--icon={icon_path}",
                "--distpath",
                str(BUILD_DIR / "uninst_dist"),
                "--workpath",
                str(BUILD_DIR / "uninst_work"),
                "--specpath",
                str(BUILD_DIR),
                str(ROOT / "uninstaller.py"),
            ],
            "1/4 A compilar Uninstall.exe",
        )

    # 2. Compilar YTMPlaylistStudio.exe (--onedir, arranque ultra-rápido)
    run_step(
        pyinstaller_cmd
        + [
            "--onedir",
            "--noconsole",
            "--name=YTMPlaylistStudio",
            f"--icon={icon_path}",
            f"--add-data={ROOT / 'app_ytm.py'};.",
            f"--add-data={ROOT / 'ytm_service.py'};.",
            f"--add-data={ROOT / 'spotify_service.py'};.",
            f"--add-data={ROOT / 'transfer_service.py'};.",
            f"--add-data={ROOT / 'clean_ytm.py'};.",
            f"--add-data={ROOT / 'restore_ytm.py'};.",
            f"--add-data={icon_path};.",
            "--hidden-import=ytm_service",
            "--hidden-import=spotify_service",
            "--hidden-import=transfer_service",
            "--hidden-import=clean_ytm",
            "--hidden-import=restore_ytm",
            "--hidden-import=sqlite3",
            "--collect-all=streamlit",
            "--collect-all=ytmusicapi",
            "--collect-all=spotipy",
            "--collect-all=webview",
            "--copy-metadata=streamlit",
            "--copy-metadata=ytmusicapi",
            "--copy-metadata=spotipy",
            "--copy-metadata=altair",
            "--copy-metadata=pandas",
            "--distpath",
            str(DIST_DIR),
            "--workpath",
            str(BUILD_DIR / "app_work"),
            "--specpath",
            str(BUILD_DIR),
            str(ROOT / "desktop_main.py"),
        ],
        "2/4 A compilar aplicação nativa YTMPlaylistStudio.exe",
    )
    shutil.copy2(uninst_exe, APP_DIST / "Uninstall.exe")
    shutil.copy2(icon_path, APP_DIST / "app_icon.ico")

    # Testar o executável compilado antes de empacotar no instalador!
    smoke_test_compiled_exe(APP_DIST / "YTMPlaylistStudio.exe")

    # 3. Criar payload.zip comprimido para embutir no instalador
    payload_zip = BUILD_DIR / "payload.zip"
    print(f"\n=== 3/4 A comprimir pacote da aplicação ({payload_zip}) ===", flush=True)
    with zipfile.ZipFile(payload_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in APP_DIST.rglob("*"):
            if file_path.is_file():
                zf.write(file_path, file_path.relative_to(APP_DIST))

    # 4. Compilar Setup_YTM_Playlist_Studio.exe (instalador único na raiz do projeto)
    run_step(
        pyinstaller_cmd
        + [
            "--onefile",
            "--noconsole",
            "--name=Setup_YTM_Playlist_Studio",
            f"--icon={icon_path}",
            f"--add-data={payload_zip};.",
            f"--add-data={icon_path};.",
            "--distpath",
            str(ROOT),
            "--workpath",
            str(BUILD_DIR / "setup_work"),
            "--specpath",
            str(BUILD_DIR),
            str(ROOT / "installer_setup.py"),
        ],
        "4/4 A compilar instalador Setup_YTM_Playlist_Studio.exe",
    )

    setup_exe = ROOT / "Setup_YTM_Playlist_Studio.exe"
    size_mb = round(setup_exe.stat().st_size / (1024 * 1024), 1)
    print(f"\n[SUCESSO TOTAL] Instalador gerado: {setup_exe} ({size_mb} MB)", flush=True)


if __name__ == "__main__":
    main()
