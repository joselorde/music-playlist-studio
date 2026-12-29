"""
ytm_service.py — Motor partilhado para autenticação, backup, fusão, limpeza de duplicados,
deteção de faixas indisponíveis, ordenação e restauro no YouTube Music.
"""

from __future__ import annotations

import bisect
import csv
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

from ytmusicapi import YTMusic
from ytmusicapi.auth.browser import setup_browser
from ytmusicapi.helpers import get_authorization, initialize_headers, sapisid_from_cookie

from clean_ytm import (
    BATCH_SIZE,
    KEEP_MERGED_PREFIX,
    PROJECT_ROOT,
    chunked,
    find_duplicates_in_tracks,
    format_artists,
    get_fuzzy_key,
    is_api_success,
    is_system_playlist,
    normalize_fuzzy_token,
    normalize_playlist_name,
    serialize_track_for_backup,
)
from restore_ytm import VALID_PRIVACY, sanitize_playlist_title


def get_app_data_dir() -> Path:
    """
    Devolve a pasta onde browser.json e os backups são guardados:
      - Se YTM_DATA_DIR estiver definida (modo app Windows .exe), usa %LOCALAPPDATA%\\YTMPlaylistStudio.
      - Caso contrário (modo script local), usa a raiz do projeto.
    """
    env_dir = os.environ.get("YTM_DATA_DIR")
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    return PROJECT_ROOT


DATA_DIR = get_app_data_dir()
DEFAULT_AUTH_FILE = DATA_DIR / "browser.json"

ProgressCallback = Callable[[float, str], None]

UNAVAILABLE_TITLE_MARKERS = {
    "[deleted video]",
    "[private video]",
    "deleted video",
    "private video",
    "[vídeo eliminado]",
    "[vídeo privado]",
}


# ---------------------------------------------------------------------------
# 1. Autenticação Automática (Janela Login Google + Importação Firefox + Manual)
# ---------------------------------------------------------------------------

def build_and_save_auth_from_cookies(
    cookie_dict: dict[str, str],
    auth_path: Path = DEFAULT_AUTH_FILE,
) -> tuple[Path, int]:
    """
    Constrói um ficheiro browser.json 100% válido a partir de um dicionário de cookies
    do YouTube/Google (contendo __Secure-3PAPISID), testa a ligação (incluindo múltiplas
    contas authuser 0..3) e guarda no disco.
    Devolve (caminho_browser_json, num_playlists_amostra).
    """
    sapisid = cookie_dict.get("__Secure-3PAPISID") or cookie_dict.get("SAPISID")
    if not sapisid:
        raise ValueError("Sessão do YouTube Music não encontrada nos cookies (__Secure-3PAPISID em falta).")

    # Garantir que __Secure-3PAPISID fica logo no início e que nenhum caracter inválido quebra o SimpleCookie
    ordered_pairs: list[str] = [f"__Secure-3PAPISID={sapisid}"]
    if "SOCS" not in cookie_dict:
        ordered_pairs.append("SOCS=CAI")

    for name, value in cookie_dict.items():
        if name == "__Secure-3PAPISID" or not name or value is None:
            continue
        candidate = f"{name}={value}"
        test_cookie = SimpleCookie()
        try:
            test_cookie.load(candidate.replace('"', ""))
            if name in test_cookie:
                ordered_pairs.append(candidate)
        except Exception:
            continue

    cookie_header = "; ".join(ordered_pairs)
    # Validar que sapisid_from_cookie do ytmusicapi lê o valor exato
    if sapisid_from_cookie(cookie_header) != sapisid:
        cookie_header = f"__Secure-3PAPISID={sapisid}; SOCS=CAI"

    origin = "https://music.youtube.com"
    base = dict(initialize_headers())

    best_headers: dict[str, str] | None = None
    best_count = -1
    last_err: Exception | None = None

    # Testar x-goog-authuser 0, 1, 2 (caso o utilizador tenha mais do que uma conta Google na sessão)
    for auth_user in ("0", "1", "2"):
        headers = {
            **base,
            "authorization": get_authorization(f"{sapisid} {origin}"),
            "cookie": cookie_header,
            "origin": origin,
            "x-origin": origin,
            "x-goog-authuser": auth_user,
        }
        try:
            yt = YTMusic(headers)
            sample = yt.get_library_playlists(limit=10) or []
            if len(sample) > best_count:
                best_count = len(sample)
                best_headers = headers
            if len(sample) > 0:
                break
        except Exception as exc:
            last_err = exc

    if best_headers is None:
        raise RuntimeError(f"Cookies encontrados, mas o YouTube Music recusou a sessão: {last_err}")

    auth_path.parent.mkdir(parents=True, exist_ok=True)
    with auth_path.open("w", encoding="utf-8") as f:
        json.dump(best_headers, f, indent=4, sort_keys=True)

    return auth_path, max(best_count, 0)


def detect_firefox_profiles() -> list[Path]:
    """Procura perfis do Mozilla Firefox no Windows com ficheiro cookies.sqlite."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return []
    profiles_root = Path(appdata) / "Mozilla" / "Firefox" / "Profiles"
    if not profiles_root.is_dir():
        return []
    db_files = [p for p in profiles_root.glob("*/cookies.sqlite") if p.is_file()]
    db_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return db_files


def import_auth_from_firefox(auth_path: Path = DEFAULT_AUTH_FILE) -> tuple[bool, str]:
    """
    Importa automaticamente a sessão ativa do YouTube Music a partir do Firefox instalado
    (mesmo com o Firefox aberto, copiando cookies.sqlite + WAL para pasta temporária).
    """
    cookie_dbs = detect_firefox_profiles()
    if not cookie_dbs:
        return False, "Não foi encontrado nenhum perfil do Firefox neste computador."

    last_error = "Nenhuma sessão com login no YouTube Music encontrada nos perfis do Firefox."
    for db_path in cookie_dbs:
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_db = Path(tmp_dir) / "cookies.sqlite"
                shutil.copy2(db_path, tmp_db)
                # Copiar também ficheiros WAL/SHM caso o Firefox esteja aberto neste momento
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(db_path) + suffix)
                    if sidecar.is_file():
                        shutil.copy2(sidecar, Path(str(tmp_db) + suffix))

                conn = sqlite3.connect(str(tmp_db))
                try:
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT name, value FROM moz_cookies "
                        "WHERE host LIKE '%youtube.com' OR host LIKE '%google.com' "
                        "ORDER BY CASE WHEN host LIKE '%youtube.com' THEN 1 ELSE 0 END ASC, lastAccessed ASC"
                    )
                    rows = cur.fetchall()
                finally:
                    conn.close()

            # Dar prioridade aos cookies específicos de youtube.com sobre google.com
            cookie_dict: dict[str, str] = {}
            for name, val in rows:
                if name and val:
                    cookie_dict[str(name)] = str(val)

            if "__Secure-3PAPISID" not in cookie_dict:
                continue

            _, sample_count = build_and_save_auth_from_cookies(cookie_dict, auth_path)
            return True, f"Sessão importada automaticamente do Firefox ({db_path.parent.name})!"
        except Exception as exc:
            last_error = str(exc)

    return False, last_error


def launch_interactive_login_window(auth_path: Path = DEFAULT_AUTH_FILE) -> tuple[bool, str]:
    """
    Abre uma janela dedicada de Login do YouTube Music; assim que o utilizador inicia sessão,
    os cookies são capturados automaticamente e a janela fecha-se sozinha.
    Funciona tanto dentro do .exe único (em memória via pywebview) como em modo dev (subprocesso).
    """
    try:
        import webview
        if getattr(webview, "guilib", None) is not None and len(getattr(webview, "windows", [])) > 0:
            import time as _time

            login_url = (
                "https://accounts.google.com/ServiceLogin"
                "?ltmpl=music&service=youtube&continue=https%3A%2F%2Fmusic.youtube.com%2F"
            )
            state = {"captured": False, "closed": False}
            login_win = webview.create_window(
                title="Iniciar Sessão no YouTube Music (fecha-se automaticamente após entrares)",
                url=login_url,
                width=980,
                height=740,
                min_size=(720, 560),
                background_color="#0F0F0F",
            )
            if login_win is not None:
                def _on_closed() -> None:
                    state["closed"] = True

                login_win.events.closed += _on_closed
                _time.sleep(1.2)
                while not state["closed"] and not state["captured"]:
                    try:
                        cur_url = login_win.get_current_url() or ""
                        if "music.youtube.com" in cur_url and "accounts.google.com" not in cur_url:
                            raw_cookies = login_win.get_cookies() or []
                            c_dict: dict[str, str] = {}
                            for sc in raw_cookies:
                                for cname, morsel in sc.items():
                                    c_dict[cname] = morsel.value
                            if "__Secure-3PAPISID" in c_dict:
                                build_and_save_auth_from_cookies(c_dict, auth_path)
                                state["captured"] = True
                                login_win.destroy()
                                break
                    except Exception:
                        pass
                    _time.sleep(1.0)

                if state["captured"]:
                    return True, "Login concluído com sucesso!"
                return False, "A janela de login foi fechada antes de concluir o início de sessão."
    except Exception:
        pass

    launcher_exe = os.environ.get("YTM_LAUNCHER_EXE")
    if launcher_exe and Path(launcher_exe).is_file():
        cmd = [launcher_exe, "--login-window", str(auth_path)]
    elif getattr(sys, "frozen", False):
        cmd = [sys.executable, "--login-window", str(auth_path)]
    else:
        cmd = [sys.executable, str(PROJECT_ROOT / "desktop_main.py"), "--login-window", str(auth_path)]

    env = os.environ.copy()
    env["YTM_DATA_DIR"] = str(auth_path.parent)
    creation_flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

    proc = subprocess.run(cmd, env=env, creationflags=creation_flags, check=False)
    if proc.returncode == 0 and auth_path.is_file():
        ok, msg, _ = check_connection(auth_path)
        if ok:
            return True, "Login concluído com sucesso!"
        return False, msg
    if proc.returncode == 2:
        return False, "A janela de login foi fechada antes de concluir o início de sessão."
    return False, "Não foi possível concluir o login automático."


def logout_session(auth_path: Path = DEFAULT_AUTH_FILE) -> None:
    """Remove o ficheiro browser.json e perfil de login guardado."""
    if auth_path.is_file():
        auth_path.unlink()
    login_prof = auth_path.parent / "google_login_profile"
    if login_prof.is_dir():
        shutil.rmtree(login_prof, ignore_errors=True)

def _extract_headers_from_curl(raw_text: str) -> str | None:
    """
    Se o utilizador colar um comando 'Copy as cURL (bash)' ou 'Copy as cURL (cmd)',
    converte-o num bloco de headers 'chave: valor' compatível com setup_browser.
    """
    stripped = raw_text.strip()
    if not stripped.lower().startswith("curl "):
        return None

    # Normalizar continuações de linha bash (\) e cmd (^)
    cleaned = re.sub(r"\\\r?\n", " ", stripped)
    cleaned = re.sub(r"\^\r?\n", " ", cleaned)
    # Remover escapes específicos do Copy as cURL (cmd) do Windows (ex.: ^" -> ", ^% -> %)
    cleaned = cleaned.replace('^"', '"').replace("^^", "^").replace("^%", "%").replace("^&", "&")

    try:
        tokens = shlex.split(cleaned, posix=True)
    except ValueError:
        # Fallback por regex se shlex falhar com aspas complexas
        headers_lines: list[str] = []
        for match in re.finditer(r"(?:-H|--header)\s+(['\"])(.*?)\1", cleaned):
            headers_lines.append(match.group(2))
        for match in re.finditer(r"(?:-b|--cookie)\s+(['\"])(.*?)\1", cleaned):
            headers_lines.append(f"cookie: {match.group(2)}")
        return "\n".join(headers_lines) if headers_lines else None

    extracted: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-H", "--header") and i + 1 < len(tokens):
            extracted.append(tokens[i + 1])
            i += 2
            continue
        if tok in ("-b", "--cookie") and i + 1 < len(tokens):
            extracted.append(f"cookie: {tokens[i + 1]}")
            i += 2
            continue
        i += 1

    return "\n".join(extracted) if extracted else None


def save_browser_auth_from_text(raw_input: str, auth_path: Path = DEFAULT_AUTH_FILE) -> Path:
    """
    Aceita:
      1) JSON já formatado (ex.: conteúdo de browser.json),
      2) Comando 'Copy as cURL' copiado das DevTools, ou
      3) Request Headers brutos copiados do Chrome / Edge / Firefox.
    Guarda o resultado em `auth_path` (browser.json).
    """
    text = (raw_input or "").strip()
    if not text:
        raise ValueError("Cola primeiro os Request Headers (ou comando cURL) copiados do navegador.")

    # Caso 1: O utilizador colou diretamente um JSON válido
    if text.startswith("{") and text.endswith("}"):
        parsed = json.loads(text)
        lower_keys = {k.lower() for k in parsed}
        if "cookie" not in lower_keys:
            raise ValueError("O JSON colado não contém o campo 'cookie'.")
        if "x-goog-authuser" not in lower_keys:
            parsed["x-goog-authuser"] = "0"
        with auth_path.open("w", encoding="utf-8") as f:
            json.dump(parsed, f, indent=4, sort_keys=True)
        return auth_path

    # Caso 2: Comando cURL -> extrair headers
    curl_headers = _extract_headers_from_curl(text)
    headers_text = curl_headers if curl_headers else text

    # Garantir x-goog-authuser: 0 por defeito se o navegador não o enviou (conta única)
    if "x-goog-authuser" not in headers_text.lower():
        headers_text = headers_text.rstrip("\n") + "\nx-goog-authuser: 0\n"

    setup_browser(filepath=str(auth_path), headers_raw=headers_text)
    return auth_path


def get_yt_client(auth_path: Path = DEFAULT_AUTH_FILE) -> YTMusic:
    """Devolve instância autenticada de YTMusic."""
    if not auth_path.is_file():
        raise FileNotFoundError(f"Ficheiro '{auth_path.name}' não encontrado.")
    return YTMusic(str(auth_path))


def check_connection(auth_path: Path = DEFAULT_AUTH_FILE) -> tuple[bool, str, int]:
    """
    Testa se browser.json existe e consegue ler a biblioteca do utilizador.
    Devolve (sucesso, mensagem, amostra_playlists).
    """
    if not auth_path.is_file():
        return False, "Ficheiro browser.json ainda não configurado.", 0
    try:
        yt = YTMusic(str(auth_path))
        sample = yt.get_library_playlists(limit=5) or []
        return True, "Ligação ativa ao YouTube Music.", len(sample)
    except Exception as exc:
        return False, f"Falha na autenticação: {exc}", 0


# ---------------------------------------------------------------------------
# 2. Leitura da biblioteca e detalhes de playlists
# ---------------------------------------------------------------------------

def list_user_playlists(yt: YTMusic, include_unowned: bool = True) -> list[dict[str, Any]]:
    """Lista todas as playlists da biblioteca (excluindo playlists de sistema)."""
    raw = yt.get_library_playlists(limit=None) or []
    result: list[dict[str, Any]] = []
    for pl in raw:
        if is_system_playlist(pl):
            continue
        title = pl.get("title")
        if not title:
            continue
        if not include_unowned and pl.get("owned") is False:
            continue
        result.append(pl)
    return result


# ---------------------------------------------------------------------------
# 3. Backups e Restauro
# ---------------------------------------------------------------------------

def run_full_backup(
    yt: YTMusic,
    playlists: list[dict[str, Any]] | None = None,
    output_dir: Path = DATA_DIR,
    progress_cb: ProgressCallback | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Cria backup JSON + CSV completo com suporte a callback de progresso para a UI."""
    if playlists is None:
        playlists = list_user_playlists(yt, include_unowned=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"backup_ytm_{timestamp}.json"
    csv_path = output_dir / f"backup_ytm_{timestamp}.csv"

    total = max(len(playlists), 1)
    backup_playlists: list[dict[str, Any]] = []
    total_tracks = 0

    for idx, pl_summary in enumerate(playlists, start=1):
        pid = pl_summary["playlistId"]
        title = pl_summary.get("title") or "Sem Título"
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(playlists)}] A salvaguardar '{title}'...")

        detail = yt.get_playlist(pid, limit=None)
        tracks = detail.get("tracks") or []
        serialized = [serialize_track_for_backup(t) for t in tracks]
        total_tracks += len(serialized)

        backup_playlists.append(
            {
                "playlistId": pid,
                "title": detail.get("title") or title,
                "description": detail.get("description") or "",
                "privacy": detail.get("privacy") or "PRIVATE",
                "owned": detail.get("owned", pl_summary.get("owned", True)),
                "track_count": len(serialized),
                "tracks": serialized,
            }
        )

    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "total_playlists": len(backup_playlists),
        "total_tracks": total_tracks,
        "playlists": backup_playlists,
    }

    with json_path.open("w", encoding="utf-8") as f_json:
        json.dump(payload, f_json, ensure_ascii=False, indent=2)

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f_csv:
        writer = csv.writer(f_csv)
        writer.writerow(
            ["playlist_title", "playlist_id", "privacy", "track_number", "title", "artists", "videoId", "album", "duration"]
        )
        for pl in backup_playlists:
            for t_idx, tr in enumerate(pl["tracks"], start=1):
                writer.writerow(
                    [
                        pl["title"],
                        pl["playlistId"],
                        pl["privacy"],
                        t_idx,
                        tr["title"] or "",
                        tr["artists_display"] or "",
                        tr["videoId"] or "",
                        tr["album"] or "",
                        tr["duration"] or "",
                    ]
                )

    if progress_cb:
        progress_cb(1.0, f"Backup concluído ({len(backup_playlists)} playlists, {total_tracks} faixas).")

    return json_path, csv_path, payload


def list_local_backups(backup_dir: Path = DATA_DIR) -> list[dict[str, Any]]:
    """Lista os ficheiros backup_ytm_*.json existentes na pasta do projeto (mais recentes primeiro)."""
    files = sorted(backup_dir.glob("backup_ytm_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    entries: list[dict[str, Any]] = []
    for fpath in files:
        csv_candidate = fpath.with_suffix(".csv")
        try:
            with fpath.open("r", encoding="utf-8") as f:
                data = json.load(f)
            entries.append(
                {
                    "json_path": fpath,
                    "csv_path": csv_candidate if csv_candidate.is_file() else None,
                    "filename": fpath.name,
                    "created_at": data.get("created_at") or datetime.fromtimestamp(fpath.stat().st_mtime).isoformat(timespec="seconds"),
                    "total_playlists": data.get("total_playlists", len(data.get("playlists", []))),
                    "total_tracks": data.get("total_tracks", sum(len(p.get("tracks", [])) for p in data.get("playlists", []))),
                    "size_kb": round(fpath.stat().st_size / 1024, 1),
                }
            )
        except Exception:
            continue
    return entries


def restore_playlist_from_backup_data(
    yt: YTMusic,
    playlists_to_restore: list[dict[str, Any]],
    merge_into_one: bool = False,
    custom_title: str | None = None,
    privacy_override: str | None = None,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """Recria uma ou mais entradas de backup no YouTube Music."""
    created_results: list[dict[str, Any]] = []

    if merge_into_one and len(playlists_to_restore) > 1:
        seen_vids: set[str] = set()
        merged_tracks: list[dict[str, Any]] = []
        for pl in playlists_to_restore:
            for tr in pl.get("tracks") or []:
                vid = tr.get("videoId")
                if vid and vid not in seen_vids:
                    seen_vids.add(vid)
                    merged_tracks.append(tr)
        base = dict(playlists_to_restore[0])
        base["tracks"] = merged_tracks
        if custom_title:
            base["title"] = custom_title
        targets = [base]
    else:
        targets = playlists_to_restore

    for idx, pl in enumerate(targets, start=1):
        raw_title = custom_title or pl.get("title") or "Playlist Restaurada"
        if len(targets) > 1 and custom_title:
            raw_title = f"{custom_title} ({idx})"
        safe_title = sanitize_playlist_title(raw_title)

        priv = (privacy_override or pl.get("privacy") or "PRIVATE").upper()
        if priv not in VALID_PRIVACY:
            priv = "PRIVATE"

        vids = [tr["videoId"] for tr in (pl.get("tracks") or []) if tr.get("videoId")]
        if progress_cb:
            progress_cb(0.05, f"A criar playlist '{safe_title}'...")

        new_pid = yt.create_playlist(
            title=safe_title,
            description=pl.get("description") or "",
            privacy_status=priv,
        )
        if not isinstance(new_pid, str):
            raise RuntimeError(f"Erro ao criar playlist '{safe_title}': {new_pid}")

        batches = chunked(vids, BATCH_SIZE)
        added = 0
        for b_idx, batch in enumerate(batches, start=1):
            if progress_cb:
                progress_cb(
                    b_idx / max(len(batches), 1),
                    f"A adicionar lote {b_idx}/{len(batches)} em '{safe_title}'...",
                )
            resp = yt.add_playlist_items(new_pid, batch, duplicates=True)
            if is_api_success(resp):
                added += len(batch)

        created_results.append(
            {
                "title": safe_title,
                "new_playlist_id": new_pid,
                "tracks_added": added,
                "tracks_expected": len(vids),
            }
        )

    if progress_cb:
        progress_cb(1.0, "Restauro concluído com sucesso!")
    return created_results


# ---------------------------------------------------------------------------
# 4. Planeamento e execução de Fusão (Automática e Manual)
# ---------------------------------------------------------------------------

def build_merge_plan_for_group(
    yt: YTMusic,
    playlist_ids: list[str],
    fuzzy: bool = False,
    preferred_main_id: str | None = None,
) -> dict[str, Any] | None:
    """
    Carrega os detalhes de um conjunto de playlists e calcula:
      - playlist principal (a com mais faixas, ou `preferred_main_id` se especificado)
      - playlists secundárias
      - faixas únicas em falta para mover para a principal
    """
    details: list[dict[str, Any]] = []
    for pid in playlist_ids:
        detail = yt.get_playlist(pid, limit=None)
        if detail.get("owned", True) is False:
            continue
        detail["_playlistId"] = pid
        details.append(detail)

    if len(details) < 2:
        return None

    if preferred_main_id and any(d["_playlistId"] == preferred_main_id for d in details):
        main_detail = next(d for d in details if d["_playlistId"] == preferred_main_id)
        secondaries = [d for d in details if d["_playlistId"] != preferred_main_id]
    else:
        details.sort(key=lambda d: len(d.get("tracks") or []), reverse=True)
        main_detail = details[0]
        secondaries = details[1:]

    main_tracks = main_detail.get("tracks") or []
    seen_vids: set[str] = set()
    seen_fuzzy: set[tuple[str, str]] = set()

    for tr in main_tracks:
        vid = tr.get("videoId")
        if vid:
            seen_vids.add(vid)
        if fuzzy:
            fk = get_fuzzy_key(tr)
            if fk:
                seen_fuzzy.add(fk)

    missing_tracks: list[dict[str, Any]] = []
    skipped_no_vid = 0

    for sec in secondaries:
        sec_title = sec.get("title") or sec["_playlistId"]
        for tr in sec.get("tracks") or []:
            vid = tr.get("videoId")
            fk = get_fuzzy_key(tr) if fuzzy else None

            if (vid and vid in seen_vids) or (fuzzy and fk and fk in seen_fuzzy):
                continue
            if not vid:
                skipped_no_vid += 1
                continue

            missing_tracks.append(
                {
                    "title": tr.get("title") or "Sem título",
                    "artists": format_artists(tr),
                    "videoId": vid,
                    "source_playlist": sec_title,
                    "source_playlist_id": sec["_playlistId"],
                }
            )
            seen_vids.add(vid)
            if fuzzy and fk:
                seen_fuzzy.add(fk)

    return {
        "group_title": main_detail.get("title") or "Grupo",
        "main": {
            "playlistId": main_detail["_playlistId"],
            "title": main_detail.get("title") or "Sem título",
            "track_count": len(main_tracks),
        },
        "secondaries": [
            {
                "playlistId": s["_playlistId"],
                "title": s.get("title") or "Sem título",
                "track_count": len(s.get("tracks") or []),
            }
            for s in secondaries
        ],
        "missing_tracks": missing_tracks,
        "skipped_no_vid": skipped_no_vid,
    }


def scan_homonymous_merge_plans(
    yt: YTMusic,
    editable_playlists: list[dict[str, Any]],
    fuzzy: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """Encontra todos os grupos de playlists com o mesmo nome normalizado e gera os planos de fusão."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pl in editable_playlists:
        title = str(pl.get("title") or "")
        if title.upper().startswith(KEEP_MERGED_PREFIX):
            continue
        groups[normalize_playlist_name(title)].append(pl)

    collision_groups = [plist for _, plist in sorted(groups.items()) if len(plist) >= 2]
    plans: list[dict[str, Any]] = []
    total = max(len(collision_groups), 1)

    for idx, plist in enumerate(collision_groups, start=1):
        sample_title = plist[0].get("title") or "Sem título"
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(collision_groups)}] A analisar grupo '{sample_title}'...")
        plan = build_merge_plan_for_group(
            yt,
            playlist_ids=[p["playlistId"] for p in plist],
            fuzzy=fuzzy,
        )
        if plan:
            plans.append(plan)

    if progress_cb:
        progress_cb(1.0, "Análise de grupos concluída.")
    return plans


def execute_merge_plan(
    yt: YTMusic,
    plan: dict[str, Any],
    secondary_action: str = "delete",  # "delete" | "rename" | "keep"
    deduplicate_after: bool = True,
    fuzzy: bool = False,
    create_new_title: str | None = None,
    new_privacy: str = "PRIVATE",
) -> dict[str, Any]:
    """
    Executa um plano de fusão:
      - Se `create_new_title` for indicado, cria uma nova playlist com todas as faixas da principal + em falta.
      - Caso contrário, adiciona as faixas em falta à playlist principal em lotes de 50 (duplicates=False),
        confirma o sucesso e só depois apaga/renomeia/mantém as secundárias.
    """
    result = {
        "target_playlist_id": "",
        "target_title": "",
        "tracks_added": 0,
        "secondaries_deleted": 0,
        "secondaries_renamed": 0,
        "duplicates_removed": 0,
        "errors": [],
    }

    if create_new_title:
        safe_title = sanitize_playlist_title(create_new_title)
        main_detail = yt.get_playlist(plan["main"]["playlistId"], limit=None)
        main_vids = [t["videoId"] for t in (main_detail.get("tracks") or []) if t.get("videoId")]
        extra_vids = [t["videoId"] for t in plan["missing_tracks"] if t.get("videoId")]
        all_vids = list(dict.fromkeys(main_vids + extra_vids))

        new_pid = yt.create_playlist(title=safe_title, description="", privacy_status=new_privacy)
        if not isinstance(new_pid, str):
            result["errors"].append(f"Falha ao criar nova playlist '{safe_title}': {new_pid}")
            return result

        result["target_playlist_id"] = new_pid
        result["target_title"] = safe_title
        all_ok = True
        for batch in chunked(all_vids, BATCH_SIZE):
            resp = yt.add_playlist_items(new_pid, batch, duplicates=False)
            if is_api_success(resp):
                result["tracks_added"] += len(batch)
            else:
                all_ok = False
                result["errors"].append(f"Erro ao adicionar lote na nova playlist {new_pid}: {resp}")
                break
    else:
        main_id = plan["main"]["playlistId"]
        result["target_playlist_id"] = main_id
        result["target_title"] = plan["main"]["title"]

        missing_vids = [t["videoId"] for t in plan["missing_tracks"] if t.get("videoId")]
        all_ok = True
        for batch in chunked(missing_vids, BATCH_SIZE):
            resp = yt.add_playlist_items(main_id, batch, duplicates=False)
            if is_api_success(resp):
                result["tracks_added"] += len(batch)
            else:
                all_ok = False
                result["errors"].append(f"Erro ao adicionar faixas em {main_id}: {resp}")
                break

    # Só atua sobre as secundárias se todas as adições tiverem tido sucesso e nenhuma faixa ficou sem videoId
    if all_ok and plan.get("skipped_no_vid", 0) == 0:
        sources_to_process = list(plan["secondaries"])
        if create_new_title:
            sources_to_process = [plan["main"]] + sources_to_process

        for sec in sources_to_process:
            sec_id = sec["playlistId"]
            sec_title = sec["title"]
            if secondary_action == "delete":
                resp = yt.delete_playlist(sec_id)
                if is_api_success(resp) or resp:
                    result["secondaries_deleted"] += 1
                else:
                    result["errors"].append(f"Falha ao apagar {sec_id}: {resp}")
            elif secondary_action == "rename":
                new_t = sec_title if sec_title.upper().startswith(KEEP_MERGED_PREFIX) else f"{KEEP_MERGED_PREFIX}{sec_title}"
                resp = yt.edit_playlist(sec_id, title=new_t)
                if is_api_success(resp):
                    result["secondaries_renamed"] += 1
                else:
                    result["errors"].append(f"Falha ao renomear {sec_id}: {resp}")
    elif not all_ok:
        result["errors"].append("Playlists secundárias mantidas intactas por segurança devido a erro na adição.")

    if deduplicate_after and result["target_playlist_id"]:
        removed, errs = deduplicate_playlist_by_id(yt, result["target_playlist_id"], fuzzy=fuzzy)
        result["duplicates_removed"] += removed
        result["errors"].extend(errs)

    return result


# ---------------------------------------------------------------------------
# 5. Limpeza de Duplicados
# ---------------------------------------------------------------------------

def scan_duplicates_across_playlists(
    yt: YTMusic,
    playlists: list[dict[str, Any]],
    fuzzy: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """Procura faixas repetidas nas playlists indicadas e devolve lista detalhada para pré-visualização."""
    findings: list[dict[str, Any]] = []
    total = max(len(playlists), 1)

    for idx, pl in enumerate(playlists, start=1):
        pid = pl["playlistId"]
        title = pl.get("title") or "Sem título"
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(playlists)}] A verificar duplicados em '{title}'...")

        detail = yt.get_playlist(pid, limit=None)
        if detail.get("owned", True) is False:
            continue

        tracks = detail.get("tracks") or []
        dups, unremovable = find_duplicates_in_tracks(tracks, fuzzy=fuzzy)
        if dups or unremovable:
            findings.append(
                {
                    "playlistId": pid,
                    "title": detail.get("title") or title,
                    "track_count": len(tracks),
                    "duplicates": dups,
                    "unremovable_count": unremovable,
                }
            )

    if progress_cb:
        progress_cb(1.0, "Análise de duplicados concluída.")
    return findings


def remove_specific_items_from_playlist(
    yt: YTMusic,
    playlist_id: str,
    items: list[dict[str, str]],
) -> tuple[int, list[str]]:
    """Remove uma lista específica de itens {videoId, setVideoId} em lotes de 50."""
    valid_items = [
        {"videoId": it["videoId"], "setVideoId": it["setVideoId"]}
        for it in items
        if it.get("videoId") and it.get("setVideoId")
    ]
    removed = 0
    errors: list[str] = []
    for batch in chunked(valid_items, BATCH_SIZE):
        try:
            resp = yt.remove_playlist_items(playlist_id, batch)
            if is_api_success(resp):
                removed += len(batch)
            else:
                errors.append(f"Erro ao remover lote em {playlist_id}: {resp}")
        except Exception as exc:
            errors.append(f"Exceção ao remover lote em {playlist_id}: {exc}")
    return removed, errors


def deduplicate_playlist_by_id(
    yt: YTMusic,
    playlist_id: str,
    fuzzy: bool = False,
) -> tuple[int, list[str]]:
    """Re-lê uma playlist para obter setVideoIds frescos e remove todos os duplicados."""
    detail = yt.get_playlist(playlist_id, limit=None)
    if detail.get("owned", True) is False:
        return 0, []
    dups, _ = find_duplicates_in_tracks(detail.get("tracks") or [], fuzzy=fuzzy)
    if not dups:
        return 0, []
    return remove_specific_items_from_playlist(yt, playlist_id, dups)


# ---------------------------------------------------------------------------
# 6. Detetor de Músicas Indisponíveis & Ordenação de Faixas
# ---------------------------------------------------------------------------

def scan_unavailable_tracks(
    yt: YTMusic,
    playlists: list[dict[str, Any]],
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """Identifica faixas indisponíveis, bloqueadas, privadas ou eliminadas nas playlists."""
    unavailable_rows: list[dict[str, Any]] = []
    total = max(len(playlists), 1)

    for idx, pl in enumerate(playlists, start=1):
        pid = pl["playlistId"]
        pl_title = pl.get("title") or "Sem título"
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(playlists)}] A procurar indisponíveis em '{pl_title}'...")

        detail = yt.get_playlist(pid, limit=None)
        owned = detail.get("owned", True) is not False
        for pos, tr in enumerate(detail.get("tracks") or [], start=1):
            title = str(tr.get("title") or "").strip()
            vid = tr.get("videoId")
            set_vid = tr.get("setVideoId")
            is_avail = tr.get("isAvailable", True)

            reason = None
            if is_avail is False:
                reason = "Indisponível no YTM (isAvailable=False)"
            elif not vid:
                reason = "Sem videoId (removida/inválida)"
            elif title.lower() in UNAVAILABLE_TITLE_MARKERS:
                reason = f"Vídeo removido/privado ({title})"

            if reason:
                artists = format_artists(tr)
                query = f"{title} {artists}".strip()
                unavailable_rows.append(
                    {
                        "playlist_title": detail.get("title") or pl_title,
                        "playlist_id": pid,
                        "owned": owned,
                        "position": pos,
                        "title": title or "(Sem título)",
                        "artists": artists,
                        "reason": reason,
                        "videoId": vid or "",
                        "setVideoId": set_vid or "",
                        "can_remove": bool(owned and vid and set_vid),
                        "search_url": f"https://music.youtube.com/search?q={query.replace(' ', '+')}",
                    }
                )

    if progress_cb:
        progress_cb(1.0, "Pesquisa de músicas indisponíveis concluída.")
    return unavailable_rows


def sort_key_for_track(track: dict[str, Any], criterion: str) -> Any:
    """Devolve chave de ordenação para uma faixa consoante o critério escolhido."""
    title_key = normalize_fuzzy_token(track.get("title")) or "\uffff"
    artist_key = normalize_fuzzy_token(format_artists(track)) or "\uffff"
    album_obj = track.get("album")
    album_name = album_obj.get("name") if isinstance(album_obj, dict) else (str(album_obj) if album_obj else "")
    album_key = normalize_fuzzy_token(album_name) or "\uffff"
    duration_sec = int(track.get("duration_seconds") or 0)

    if criterion == "artist_title":
        return (artist_key, title_key)
    if criterion == "title":
        return (title_key, artist_key)
    if criterion == "album":
        return (album_key, artist_key, title_key)
    if criterion == "duration":
        return (duration_sec, artist_key, title_key)
    return (artist_key, title_key)


def _longest_increasing_subsequence_indices(seq: list[int]) -> set[int]:
    """Devolve os valores pertencentes a uma subsequência estritamente crescente máxima (LIS)."""
    if not seq:
        return set()
    tails: list[int] = []
    tail_idx: list[int] = []
    prev_idx = [-1] * len(seq)

    for i, val in enumerate(seq):
        pos = bisect.bisect_left(tails, val)
        if pos == len(tails):
            tails.append(val)
            tail_idx.append(i)
        else:
            tails[pos] = val
            tail_idx[pos] = i
        if pos > 0:
            prev_idx[i] = tail_idx[pos - 1]

    lis_values: set[int] = set()
    cur = tail_idx[-1]
    while cur != -1:
        lis_values.add(seq[cur])
        cur = prev_idx[cur]
    return lis_values


def reorder_playlist_tracks(
    yt: YTMusic,
    playlist_id: str,
    sorted_tracks: list[dict[str, Any]],
    mode: str = "in_place",  # "in_place" | "copy"
    copy_title: str | None = None,
    copy_privacy: str = "PRIVATE",
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """
    Ordena as faixas de uma playlist:
      - mode="in_place": usa `edit_playlist(moveItem=...)` apenas nos itens fora de ordem (otimizado com LIS),
        preservando 100% das faixas, datas de adição e o ID/link original da playlist sem nunca apagar nada.
      - mode="copy": cria uma nova playlist ordenada em segundos (lotes de 50).
    """
    if mode == "copy":
        safe_title = sanitize_playlist_title(copy_title or "Playlist Ordenada")
        vids = [t["videoId"] for t in sorted_tracks if t.get("videoId")]
        new_pid = yt.create_playlist(title=safe_title, description="", privacy_status=copy_privacy)
        if not isinstance(new_pid, str):
            raise RuntimeError(f"Erro ao criar cópia ordenada: {new_pid}")
        batches = chunked(vids, BATCH_SIZE)
        added = 0
        for b_idx, batch in enumerate(batches, start=1):
            if progress_cb:
                progress_cb(b_idx / max(len(batches), 1), f"A adicionar lote {b_idx}/{len(batches)}...")
            resp = yt.add_playlist_items(new_pid, batch, duplicates=True)
            if is_api_success(resp):
                added += len(batch)
        if progress_cb:
            progress_cb(1.0, "Cópia ordenada criada com sucesso!")
        return {"mode": "copy", "playlist_id": new_pid, "tracks_processed": added, "moves": 0}

    # Modo in_place: recarrega a playlist para garantir ordem atual e setVideoIds exatos
    detail = yt.get_playlist(playlist_id, limit=None)
    current_tracks = [t for t in (detail.get("tracks") or []) if t.get("setVideoId")]
    current_order = [t["setVideoId"] for t in current_tracks]

    desired_order = [t["setVideoId"] for t in sorted_tracks if t.get("setVideoId") in set(current_order)]
    if current_order == desired_order:
        if progress_cb:
            progress_cb(1.0, "A playlist já se encontra exatamente nesta ordem!")
        return {"mode": "in_place", "playlist_id": playlist_id, "tracks_processed": len(desired_order), "moves": 0}

    rank_in_desired = {svid: idx for idx, svid in enumerate(desired_order)}
    current_ranks = [rank_in_desired[svid] for svid in current_order if svid in rank_in_desired]
    keep_ranks = _longest_increasing_subsequence_indices(current_ranks)
    stationary_svids = {desired_order[r] for r in keep_ranks}

    # Simular a lista atual enquanto movemos apenas os elementos fora da LIS (do fim para o início)
    sim_list = [svid for svid in current_order if svid in rank_in_desired]
    moves_to_run: list[tuple[str, str | None]] = []

    # Percorrer desired_order da direita para a esquerda garante que o sucessor já está posicionado!
    for i in range(len(desired_order) - 1, -1, -1):
        svid = desired_order[i]
        if svid in stationary_svids:
            continue
        # Encontrar quem vem imediatamente a seguir na ordem final e que já está colocado à direita
        successor = desired_order[i + 1] if i + 1 < len(desired_order) else None
        sim_list.remove(svid)
        if successor is not None:
            succ_pos = sim_list.index(successor)
            sim_list.insert(succ_pos, svid)
            moves_to_run.append((svid, successor))
        else:
            # Para mover um item para a última posição: coloca-o antes do último e depois move o antigo último antes dele
            last_svid = sim_list[-1]
            sim_list.append(svid)
            moves_to_run.append((svid, last_svid))
            moves_to_run.append((last_svid, svid))

    total_moves = max(len(moves_to_run), 1)
    executed_moves = 0
    for m_idx, (svid, succ) in enumerate(moves_to_run, start=1):
        if progress_cb:
            progress_cb(
                m_idx / total_moves,
                f"A reordenar faixa {m_idx}/{len(moves_to_run)} na playlist...",
            )
        move_arg: str | tuple[str, str] = (svid, succ) if succ else svid
        resp = yt.edit_playlist(playlist_id, moveItem=move_arg)
        if is_api_success(resp):
            executed_moves += 1

    if progress_cb:
        progress_cb(1.0, f"Ordenação concluída ({executed_moves} movimentos efetuados)!")

    return {
        "mode": "in_place",
        "playlist_id": playlist_id,
        "tracks_processed": len(desired_order),
        "moves": executed_moves,
    }
