#!/usr/bin/env python3
"""
build_standalone_exe.py — Gera um ÚNICO ficheiro executável autónomo para Windows 11:
  - Music_Playlist_Studio.exe (100% standalone, podes copiar para qualquer pasta ou Ambiente de Trabalho!)
E atualiza também o Setup_YTM_Playlist_Studio.exe.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from generate_icon import build_icon

ROOT = Path(__file__).resolve().parent
BUILD_DIR = ROOT / "build"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def smoke_test_single_exe(exe_path: Path) -> None:
    print(f"\n=== Teste automático do ficheiro único: {exe_path} ===", flush=True)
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
        deadline = time.time() + 45.0
        ok = False
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                    body = resp.read().decode("utf-8", errors="ignore").strip()
                    if resp.status == 200 and "ok" in body.lower():
                        ok = True
                        break
            except Exception:
                time.sleep(0.5)
        if not ok:
            raise RuntimeError("Music_Playlist_Studio.exe não respondeu ao healthcheck em 45s.")
        print(f"[OK] Music_Playlist_Studio.exe arrancou e passou no healthcheck na porta {port}!", flush=True)
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def main() -> None:
    subprocess.run(
        ["taskkill", "/F", "/T", "/IM", "Music_Playlist_Studio.exe"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    time.sleep(0.5)
    icon_path = build_icon()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--noconsole",
        "--name=Music_Playlist_Studio",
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
        str(ROOT),
        "--workpath",
        str(BUILD_DIR / "single_work"),
        "--specpath",
        str(BUILD_DIR),
        str(ROOT / "desktop_main.py"),
    ]
    print("=== A compilar ficheiro único Music_Playlist_Studio.exe para Windows 11 ===", flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    exe_out = ROOT / "Music_Playlist_Studio.exe"
    smoke_test_single_exe(exe_out)

    size_mb = round(exe_out.stat().st_size / (1024 * 1024), 1)
    print(f"\n[PRONTO] App .exe única criada: {exe_out} ({size_mb} MB)", flush=True)


if __name__ == "__main__":
    main()
