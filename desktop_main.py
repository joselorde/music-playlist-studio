#!/usr/bin/env python3
"""
desktop_main.py — Aplicação nativa autónoma Windows 11 (Music_Playlist_Studio.exe).

Corre o motor Streamlit numa thread interna (sem processos filhos nem janelas de consola)
e apresenta a interface numa janela nativa WebView2 do Windows 11.
"""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

APP_TITLE = "Music Playlist Studio — YouTube Music & Spotify"
APP_UMID = "MusicPlaylistStudio.DesktopApp.2.0"
LOGIN_URL = (
    "https://accounts.google.com/ServiceLogin"
    "?ltmpl=music&service=youtube&continue=https%3A%2F%2Fmusic.youtube.com%2F"
)
MODERN_EDGE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"
)


def setup_data_dir_and_logs() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    data_dir = Path(os.environ.get("YTM_DATA_DIR") or (Path(local_app_data) / "YTMPlaylistStudio"))
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["YTM_DATA_DIR"] = str(data_dir)

    log_file_path = data_dir / "app.log"
    if sys.stdout is None or sys.stderr is None:
        log_handle = open(log_file_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        if sys.stdout is None:
            sys.stdout = log_handle
        if sys.stderr is None:
            sys.stderr = log_handle
    return data_dir


def get_bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_streamlit_in_background_thread(port: int) -> threading.Thread:
    """Arranca o servidor Streamlit numa thread daemon dentro do próprio processo .exe."""
    bundle_dir = get_bundle_dir()
    app_script = bundle_dir / "app_ytm.py"
    if str(bundle_dir) not in sys.path:
        sys.path.insert(0, str(bundle_dir))

    os.environ["STREAMLIT_GLOBAL_DEVELOPMENT_MODE"] = "false"
    os.environ["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"

    def _server_worker() -> None:
        from streamlit import config as st_config
        from streamlit.web import bootstrap

        # Desativar registo de sinais UNIX/Win na thread secundária
        bootstrap._set_up_signal_handler = lambda _srv: None

        flags = {
            "server_port": port,
            "server_address": "127.0.0.1",
            "server_headless": True,
            "browser_gatherUsageStats": False,
            "global_developmentMode": False,
            "theme_base": "dark",
            "theme_primaryColor": "#FF0033",
            "theme_backgroundColor": "#0F0F0F",
            "theme_secondaryBackgroundColor": "#1D1D1D",
            "theme_textColor": "#F1F1F1",
        }
        bootstrap.load_config_options(flag_options=flags)
        st_config.set_option("server.port", port)
        st_config.set_option("server.address", "127.0.0.1")
        st_config.set_option("server.headless", True)
        st_config.set_option("browser.gatherUsageStats", False)
        st_config.set_option("global.developmentMode", False)

        bootstrap.run(str(app_script), is_hello=False, args=[], flag_options=flags)

    t = threading.Thread(target=_server_worker, name="StreamlitServerThread", daemon=True)
    t.start()
    return t


def run_streamlit_server_cli(port: int) -> None:
    """Modo CLI auxiliar para testes automáticos (--run-server <port>)."""
    start_streamlit_in_background_thread(port)
    while True:
        time.sleep(1.0)


def run_google_login_window_cli(auth_file: Path, data_dir: Path) -> None:
    """Modo CLI auxiliar (--login-window) quando corrido fora do .exe."""
    bundle_dir = get_bundle_dir()
    if str(bundle_dir) not in sys.path:
        sys.path.insert(0, str(bundle_dir))

    import webview
    from ytm_service import build_and_save_auth_from_cookies

    state = {"captured": False, "closed": False}
    storage_dir = data_dir / "google_login_profile"
    storage_dir.mkdir(parents=True, exist_ok=True)

    window = webview.create_window(
        title="Iniciar Sessão no YouTube Music (fecha-se automaticamente após entrares)",
        url=LOGIN_URL,
        width=980,
        height=740,
        min_size=(720, 560),
        background_color="#0F0F0F",
    )

    window.events.closed += lambda: state.__setitem__("closed", True)

    def _poll() -> None:
        time.sleep(1.5)
        while not state["closed"] and not state["captured"]:
            try:
                cur_url = window.get_current_url() or ""
                if "music.youtube.com" in cur_url and "accounts.google.com" not in cur_url:
                    c_dict = {
                        name: morsel.value
                        for sc in (window.get_cookies() or [])
                        for name, morsel in sc.items()
                    }
                    if "__Secure-3PAPISID" in c_dict:
                        build_and_save_auth_from_cookies(c_dict, auth_file)
                        state["captured"] = True
                        window.destroy()
                        return
            except Exception:
                pass
            time.sleep(1.0)

    webview.start(_poll, gui="edgechromium", private_mode=False, storage_path=str(storage_dir), user_agent=MODERN_EDGE_UA)
    sys.exit(0 if state["captured"] else 2)


def wait_for_server(port: int, timeout: float = 35.0) -> bool:
    url = f"http://127.0.0.1:{port}/_stcore/health"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


SPLASH_HTML = """<!DOCTYPE html>
<html lang="pt">
<head>
<meta charset="utf-8">
<style>
  body {
    margin: 0; height: 100vh; display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    background: #0F0F0F; color: #F1F1F1;
    font-family: 'Segoe UI Variable', 'Segoe UI', system-ui, sans-serif;
    user-select: none;
  }
  .logos { display: flex; gap: 16px; margin-bottom: 24px; }
  .logo-ytm {
    width: 68px; height: 68px; border-radius: 50%;
    background: #FF0033; display: flex; align-items: center; justify-content: center;
    box-shadow: 0 0 32px rgba(255, 0, 51, 0.45);
  }
  .logo-sp {
    width: 68px; height: 68px; border-radius: 50%;
    background: #1DB954; display: flex; align-items: center; justify-content: center;
    box-shadow: 0 0 32px rgba(29, 185, 84, 0.40);
    font-size: 30px; font-weight: bold; color: #0F0F0F;
  }
  .play {
    width: 0; height: 0;
    border-top: 13px solid transparent;
    border-bottom: 13px solid transparent;
    border-left: 22px solid #FFFFFF;
    margin-left: 4px;
  }
  h2 { margin: 0 0 8px 0; font-weight: 600; font-size: 22px; }
  p { margin: 0 0 24px 0; color: #9E9E9E; font-size: 14px; }
  .spinner {
    width: 34px; height: 34px;
    border: 3px solid rgba(255, 255, 255, 0.14);
    border-top-color: #FF0033;
    border-right-color: #1DB954;
    border-radius: 50%;
    animation: spin 0.85s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  <div class="logos">
    <div class="logo-ytm"><div class="play"></div></div>
    <div class="logo-sp">♫</div>
  </div>
  <h2>Music Playlist Studio</h2>
  <p>YouTube Music &amp; Spotify — a iniciar...</p>
  <div class="spinner"></div>
</body>
</html>
"""


def launch_desktop_ui(data_dir: Path) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_UMID)
        except Exception:
            pass

    port = find_free_port()
    start_streamlit_in_background_thread(port)

    target_url = f"http://127.0.0.1:{port}"
    webview_profile = data_dir / "webview_profile"
    webview_profile.mkdir(parents=True, exist_ok=True)

    try:
        import webview

        webview.settings["ALLOW_DOWNLOADS"] = True
        master_win = webview.create_window(
            title=APP_TITLE,
            html=SPLASH_HTML,
            width=1360,
            height=870,
            min_size=(980, 640),
            background_color="#0F0F0F",
            text_select=True,
        )

        # Quando a janela principal fecha, encerra o processo imediatamente
        master_win.events.closed += lambda: os._exit(0)

        def _connect_when_ready() -> None:
            # Aplicar ícone duplo YTM+Spotify diretamente na barra de título nativa WinForms
            try:
                icon_file = get_bundle_dir() / "app_icon.ico"
                if icon_file.is_file() and getattr(master_win, "native", None) is not None:
                    from System.Drawing import Icon  # type: ignore
                    from System import Action  # type: ignore

                    form = master_win.native
                    form.Invoke(Action(lambda: setattr(form, "Icon", Icon(str(icon_file)))))
            except Exception:
                pass

            if wait_for_server(port, timeout=40.0):
                master_win.load_url(target_url)
            else:
                master_win.load_html(
                    "<body style='background:#0F0F0F;color:#fff;font-family:Segoe UI;padding:40px'>"
                    "<h3>Erro ao iniciar o motor interno.</h3>"
                    "<p>Consulta %LOCALAPPDATA%\\YTMPlaylistStudio\\app.log</p>"
                    "</body>"
                )

        webview.start(
            _connect_when_ready,
            gui="edgechromium",
            private_mode=False,
            storage_path=str(webview_profile),
            user_agent=MODERN_EDGE_UA,
        )
    except Exception:
        if wait_for_server(port, timeout=40.0):
            edge_paths = [
                Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
                / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
                / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ]
            edge_exe = next((p for p in edge_paths if p.is_file()), None)
            if edge_exe:
                proc = subprocess.Popen([str(edge_exe), f"--app={target_url}"])
                proc.wait()
    finally:
        os._exit(0)


def run_spotify_cli_mode(interactive: bool, data_dir: Path) -> None:
    """Modo auxiliar para login/renovação Spotify quando executado fora da janela principal."""
    bundle_dir = get_bundle_dir()
    if str(bundle_dir) not in sys.path:
        sys.path.insert(0, str(bundle_dir))

    import webview
    from spotify_service import _capture_spotify_token_in_running_webview, load_spotify_web_session

    webview_profile = data_dir / "webview_profile"
    webview_profile.mkdir(parents=True, exist_ok=True)
    result_code = {"code": 2}

    holder = webview.create_window(
        title="Spotify Auth Helper",
        url="about:blank",
        width=200,
        height=200,
        hidden=True,
    )

    def _worker() -> None:
        seed = (load_spotify_web_session().get("cookies") or {}) if not interactive else None
        ok, _ = _capture_spotify_token_in_running_webview(
            interactive=interactive,
            seed_cookies=seed,
            timeout_sec=240.0 if interactive else 20.0,
        )
        result_code["code"] = 0 if ok else 2
        try:
            holder.destroy()
        except Exception:
            pass

    webview.start(
        _worker,
        gui="edgechromium",
        private_mode=False,
        storage_path=str(webview_profile),
        user_agent=MODERN_EDGE_UA,
    )
    sys.exit(result_code["code"])


def main() -> None:
    data_dir = setup_data_dir_and_logs()
    if len(sys.argv) >= 3 and sys.argv[1] == "--run-server":
        run_streamlit_server_cli(int(sys.argv[2]))
    elif len(sys.argv) >= 2 and sys.argv[1] == "--login-window":
        auth_target = Path(sys.argv[2]) if len(sys.argv) >= 3 else (data_dir / "browser.json")
        run_google_login_window_cli(auth_target, data_dir)
    elif len(sys.argv) >= 2 and sys.argv[1] == "--spotify-login-window":
        run_spotify_cli_mode(interactive=True, data_dir=data_dir)
    elif len(sys.argv) >= 2 and sys.argv[1] == "--spotify-refresh-silent":
        run_spotify_cli_mode(interactive=False, data_dir=data_dir)
    else:
        launch_desktop_ui(data_dir)


if __name__ == "__main__":
    main()
