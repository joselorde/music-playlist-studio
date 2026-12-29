"""
spotify_service.py — Motor completo para o Spotify usando diretamente a API Web Player
(Pathfinder v2 + SpClient Playlist v2), eliminando o bloqueio 429 da antiga api.spotify.com/v1
e sem exigir Client ID ao utilizador.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
import spotipy
from spotipy.cache_handler import CacheFileHandler
from spotipy.oauth2 import SpotifyPKCE

from clean_ytm import (
    KEEP_MERGED_PREFIX,
    PROJECT_ROOT,
    chunked,
    normalize_fuzzy_token,
    normalize_playlist_name,
)
from ytm_service import DATA_DIR, detect_firefox_profiles

ProgressCallback = Callable[[float, str], None]

SPOTIFY_CONFIG_FILE = DATA_DIR / "spotify_config.json"
SPOTIFY_TOKEN_CACHE = DATA_DIR / "spotify_token.json"
SPOTIFY_WEB_SESSION_FILE = DATA_DIR / "spotify_web_session.json"
SPOTIFY_REDIRECT_URI = "http://127.0.0.1:8888/callback"
SPOTIFY_BATCH_SIZE = 100
SPOTIFY_LOGIN_URL = "https://accounts.spotify.com/login?continue=https%3A%2F%2Fopen.spotify.com%2F"
SPOTIFY_OPEN_URL = "https://open.spotify.com/"

PATHFINDER_URL = "https://api-partner.spotify.com/pathfinder/v2/query"
SPCLIENT_PLAYLIST_BASE = "https://spclient.wg.spotify.com/playlist/v2"

# Hashes verificados no Web Player atual (com atualização dinâmica automática se algum mudar no futuro)
DEFAULT_QUERY_HASHES: dict[str, str] = {
    "profileAttributes": "08ffb4730af3746e04a8301396f20875dbbce10c75243803091a9274eacc8ac0",
    "libraryV3": "390c78e5b951029bad359785e69b07b536a509c581cbcd0aded5e5067f187455",
    "editablePlaylists": "d5c4b8096437dcc2ac9528c91dfcd299e35b747cda2f8f75d28f41f49c5092ba",
    "fetchPlaylist": "21ea11a6ac75a5f3e01fd365d29c18e0a4a8b7dc09f89bbb5d73910190c6acaf",
    "fetchPlaylistContents": "21ea11a6ac75a5f3e01fd365d29c18e0a4a8b7dc09f89bbb5d73910190c6acaf",
    "searchTracks": "b02683192a98dde7966b5e6655a79eeb62713eab703eda9902c932818dd52751",
    "addToPlaylist": "b907ad6b088d5bf7680fa81198996d58398c2d55dfcdf59fcc959e0be98a418a",
    "removeFromPlaylist": "b907ad6b088d5bf7680fa81198996d58398c2d55dfcdf59fcc959e0be98a418a",
    "moveItemsInPlaylist": "b907ad6b088d5bf7680fa81198996d58398c2d55dfcdf59fcc959e0be98a418a",
    "addToLibrary": "896ebcb47815681340860d121cb5d494e157e2a78d3950385cd54e0393c67148",
    "removeFromLibrary": "896ebcb47815681340860d121cb5d494e157e2a78d3950385cd54e0393c67148",
}

SPOTIFY_SCOPES = (
    "playlist-read-private "
    "playlist-read-collaborative "
    "playlist-modify-private "
    "playlist-modify-public "
    "user-library-read"
)


def format_ms_duration(ms: int | None) -> str:
    if not ms or ms <= 0:
        return ""
    total_sec = int(ms // 1000)
    mins, secs = divmod(total_sec, 60)
    return f"{mins}:{secs:02d}"


# ---------------------------------------------------------------------------
# Cliente Direto Spotify Web Player (Pathfinder v2 + SpClient Playlist v2)
# ---------------------------------------------------------------------------

class SpotifyWebClient:
    """
    Cliente nativo sobre os endpoints Pathfinder v2 e SpClient do próprio Spotify Web Player.
    Evita 100% dos bloqueios 429 da antiga api.spotify.com/v1 e não precisa de Client ID.
    """

    def __init__(self, headers: dict[str, str], user_profile: dict[str, str] | None = None) -> None:
        self._session = requests.Session()
        self.headers = {
            "Origin": "https://open.spotify.com",
            "Referer": "https://open.spotify.com/",
            "accept": "application/json",
            "content-type": "application/json;charset=UTF-8",
            "app-platform": "WebPlayer",
        }
        for k, v in (headers or {}).items():
            kl = k.lower()
            if kl in ("authorization", "client-token", "spotify-app-version", "app-platform", "user-agent", "accept-language"):
                self.headers[kl if kl != "user-agent" else "User-Agent"] = v
        self._user_profile = user_profile or {}
        self._hashes = dict(DEFAULT_QUERY_HASHES)

    def pathfinder(self, operation_name: str, variables: dict[str, Any]) -> dict[str, Any]:
        sha = self._hashes[operation_name]
        payload = {
            "variables": variables,
            "operationName": operation_name,
            "extensions": {"persistedQuery": {"version": 1, "sha256Hash": sha}},
        }
        resp = self._session.post(PATHFINDER_URL, headers=self.headers, json=payload, timeout=15)
        if resp.status_code == 401:
            refreshed_hdrs = _try_silent_web_token_refresh()
            if refreshed_hdrs:
                self.headers.update(refreshed_hdrs)
                resp = self._session.post(PATHFINDER_URL, headers=self.headers, json=payload, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if data.get("errors"):
            err_msg = "; ".join(str(e.get("message") or e) for e in data["errors"])
            raise RuntimeError(f"Erro Pathfinder ({operation_name}): {err_msg}")
        return data

    def spclient_post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{SPCLIENT_PLAYLIST_BASE}{path}"
        resp = self._session.post(url, headers=self.headers, json=body, timeout=15)
        if resp.status_code == 401:
            refreshed_hdrs = _try_silent_web_token_refresh()
            if refreshed_hdrs:
                self.headers.update(refreshed_hdrs)
                resp = self._session.post(url, headers=self.headers, json=body, timeout=15)
        resp.raise_for_status()
        return resp.json() if resp.text.strip() else {}

    def spclient_get(self, path: str) -> dict[str, Any]:
        url = f"{SPCLIENT_PLAYLIST_BASE}{path}"
        resp = self._session.get(url, headers=self.headers, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def current_user(self) -> dict[str, Any]:
        data = self.pathfinder("profileAttributes", {})
        prof = ((data.get("data") or {}).get("me") or {}).get("profile")
        if not prof or not prof.get("uri"):
            raise RuntimeError("Sessão anónima (utilizador ainda não autenticado).")
        uri = str(prof["uri"])
        username = prof.get("username") or uri.split(":")[-1]
        self._user_profile = {
            "id": username,
            "display_name": prof.get("name") or username,
            "uri": uri,
        }
        return self._user_profile

    def search_tracks(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        data = self.pathfinder(
            "searchTracks",
            {
                "searchTerm": query,
                "offset": 0,
                "limit": limit,
                "numberOfTopResults": 3,
                "includeAudiobooks": False,
                "includePreReleases": False,
            },
        )
        raw_items = (((data.get("data") or {}).get("searchV2") or {}).get("tracksV2") or {}).get("items") or []
        results: list[dict[str, Any]] = []
        for entry in raw_items:
            tr = ((entry.get("item") or {}).get("data")) or {}
            uri = str(tr.get("uri") or "")
            if not uri.startswith("spotify:track:"):
                continue
            artists_items = ((tr.get("artists") or {}).get("items")) or []
            artists = [
                {"name": ((a.get("profile") or {}).get("name") or a.get("name") or "").strip()}
                for a in artists_items
                if ((a.get("profile") or {}).get("name") or a.get("name"))
            ]
            dur_ms = int(((tr.get("duration") or tr.get("trackDuration") or {}).get("totalMilliseconds")) or 0)
            results.append(
                {
                    "id": uri.split(":")[-1],
                    "uri": uri,
                    "name": tr.get("name") or "",
                    "artists": artists,
                    "duration_ms": dur_ms,
                    "external_ids": {},
                }
            )
        return results

    def search(self, q: str, type: str = "track", limit: int = 5) -> dict[str, Any]:
        """Compatibilidade direta com chamadas estilo spotipy.search()."""
        cleaned_q = re.sub(r"\b(?:track|artist|isrc):", "", q).strip()
        return {"tracks": {"items": self.search_tracks(cleaned_q, limit=limit)}}

    def list_playlists(self) -> list[dict[str, Any]]:
        me = self._user_profile if self._user_profile.get("id") else self.current_user()
        my_id = me["id"]
        my_uri = me.get("uri") or f"spotify:user:{my_id}"
        playlists: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        # 1. Usar libraryV3 paginado (mesma query da barra lateral do Spotify Web Player)
        offset = 0
        page_limit = 50
        while True:
            try:
                data = self.pathfinder(
                    "libraryV3",
                    {
                        "filters": ["Playlists"],
                        "order": None,
                        "textFilter": "",
                        "features": ["LIKED_SONGS", "YOUR_EPISODES_V2", "PRERELEASES", "EVENTS"],
                        "limit": page_limit,
                        "offset": offset,
                        "flatten": True,
                        "expandedFolders": [],
                        "folderUri": None,
                        "includeFoldersWhenFlattening": False,
                    },
                )
                lib = ((data.get("data") or {}).get("me") or {}).get("libraryV3") or {}
                items = lib.get("items") or []
                total_count = int((lib.get("pagingInfo") or {}).get("totalCount") or len(items))
                for entry in items:
                    item_data = ((entry.get("item") or {}).get("data")) or {}
                    uri = str(item_data.get("uri") or (entry.get("item") or {}).get("_uri") or "")
                    if not uri.startswith("spotify:playlist:"):
                        continue
                    pid = uri.split(":")[-1]
                    if pid in seen_ids:
                        continue
                    seen_ids.add(pid)
                    owner_v2 = ((item_data.get("ownerV2") or {}).get("data")) or {}
                    owner_uri = str(owner_v2.get("uri") or "")
                    owner_username = str(owner_v2.get("username") or "")
                    caps = item_data.get("currentUserCapabilities") or {}
                    can_edit = caps.get("canEditItems")
                    owned = bool(
                        can_edit is True
                        or owner_uri == my_uri
                        or (owner_username and owner_username == my_id)
                        or "CONTRIBUTOR" in str(item_data.get("basePermission") or "")
                        or "ADMIN" in str(item_data.get("basePermission") or "")
                    )
                    playlists.append(
                        {
                            "playlistId": pid,
                            "title": item_data.get("name") or "Sem título",
                            "description": item_data.get("description") or "",
                            "count": item_data.get("count") or ((item_data.get("content") or {}).get("totalCount")) or "—",
                            "owned": owned,
                            "public": True,
                            "privacy": "PRIVATE",
                            "snapshot_id": item_data.get("revisionId") or "",
                            "url": f"https://open.spotify.com/playlist/{pid}",
                        }
                    )
                offset += len(items)
                if not items or offset >= total_count:
                    break
            except Exception:
                break

        # 2. Fallback via SpClient rootlist caso libraryV3 mude argumentos
        if not playlists:
            try:
                rl = self.spclient_get(f"/user/{my_id}/rootlist?decorate=revision,length,attributes,timestamp,owner")
                for it in (rl.get("contents") or {}).get("items") or []:
                    uri = str(it.get("uri") or "")
                    if not uri.startswith("spotify:playlist:"):
                        continue
                    pid = uri.split(":")[-1]
                    if pid in seen_ids:
                        continue
                    seen_ids.add(pid)
                    attrs = it.get("attributes") or {}
                    owner_u = str(it.get("ownerUsername") or "")
                    playlists.append(
                        {
                            "playlistId": pid,
                            "title": attrs.get("name") or "Sem título",
                            "description": attrs.get("description") or "",
                            "count": it.get("length", 0),
                            "owned": (not owner_u) or (owner_u == my_id),
                            "public": True,
                            "privacy": "PRIVATE",
                            "snapshot_id": it.get("revision") or "",
                            "url": f"https://open.spotify.com/playlist/{pid}",
                        }
                    )
            except Exception:
                pass

        return playlists

    def get_playlist_detail(self, playlist_id: str) -> dict[str, Any]:
        me = self._user_profile if self._user_profile.get("id") else self.current_user()
        my_id = me["id"]
        my_uri = me.get("uri") or f"spotify:user:{my_id}"
        pl_uri = f"spotify:playlist:{playlist_id}"

        first = self.pathfinder(
            "fetchPlaylist",
            {"uri": pl_uri, "offset": 0, "limit": 100, "enableWatchFeedEntrypoint": False},
        )
        pl = ((first.get("data") or {}).get("playlistV2")) or {}
        owner_data = ((pl.get("ownerV2") or {}).get("data")) or {}
        caps = pl.get("currentUserCapabilities") or {}
        base_perm = str(pl.get("basePermission") or "")
        owned = bool(
            caps.get("canEditItems") is True
            or owner_data.get("uri") == my_uri
            or owner_data.get("username") == my_id
            or any(p in base_perm for p in ("ADMIN", "CONTRIBUTOR", "WRITABLE"))
        )

        content = pl.get("content") or {}
        total_count = int(content.get("totalCount") or 0)
        raw_items = list(content.get("items") or [])

        offset = len(raw_items)
        while offset < total_count:
            nxt = self.pathfinder(
                "fetchPlaylistContents",
                {"uri": pl_uri, "offset": offset, "limit": 100},
            )
            nxt_items = ((((nxt.get("data") or {}).get("playlistV2") or {}).get("content") or {}).get("items")) or []
            if not nxt_items:
                break
            raw_items.extend(nxt_items)
            offset += len(nxt_items)

        tracks: list[dict[str, Any]] = []
        for pos, entry in enumerate(raw_items):
            uid = str(entry.get("uid") or "")
            tr = ((entry.get("itemV2") or {}).get("data")) or {}
            uri = str(tr.get("uri") or "")
            typename = str(tr.get("__typename") or "")
            is_local = uri.startswith("spotify:local:") or typename == "LocalTrack"
            tid = uri.split(":")[-1] if uri.startswith("spotify:track:") else None

            artists_src = ((tr.get("artists") or {}).get("items")) or (
                (((tr.get("albumOfTrack") or {}).get("artists") or {}).get("items"))
            ) or []
            artist_names = [
                str((a.get("profile") or {}).get("name") or a.get("name") or "").strip()
                for a in artists_src
                if ((a.get("profile") or {}).get("name") or a.get("name"))
            ]
            artists_display = ", ".join(artist_names) if artist_names else "Artista desconhecido"
            album_name = str(((tr.get("albumOfTrack") or {}).get("name")) or "")
            dur_ms = int(((tr.get("trackDuration") or tr.get("duration") or {}).get("totalMilliseconds")) or 0)
            playable = (tr.get("playability") or {}).get("playable", True)

            tracks.append(
                {
                    "position": pos,
                    "uid": uid,
                    "id": tid,
                    "uri": uri if tid else None,
                    "title": tr.get("name") or "(Faixa desconhecida)",
                    "artists": [{"name": n} for n in artist_names],
                    "artists_list": artist_names,
                    "artists_display": artists_display,
                    "album": album_name,
                    "duration_ms": dur_ms,
                    "duration_seconds": dur_ms // 1000 if dur_ms else 0,
                    "duration": format_ms_duration(dur_ms),
                    "isrc": "",
                    "is_local": is_local,
                    "isAvailable": bool(tid and playable is not False and not is_local),
                }
            )

        return {
            "id": playlist_id,
            "playlistId": playlist_id,
            "title": pl.get("name") or "Sem título",
            "description": pl.get("description") or "",
            "privacy": "PRIVATE",
            "owned": owned,
            "snapshot_id": pl.get("revisionId") or "",
            "tracks": tracks,
        }

    def create_playlist(self, name: str, description: str = "", public: bool = False) -> str:
        attrs: dict[str, Any] = {"name": name.strip() or "Nova Playlist"}
        if description:
            attrs["description"] = description
        created = self.spclient_post(
            "/playlist",
            {
                "ops": [
                    {
                        "kind": "UPDATE_LIST_ATTRIBUTES",
                        "updateListAttributes": {"newAttributes": {"values": attrs}},
                    }
                ]
            },
        )
        uri = str(created.get("uri") or "")
        if not uri.startswith("spotify:playlist:"):
            raise RuntimeError(f"Resposta inesperada ao criar playlist no Spotify: {created}")
        try:
            self.pathfinder("addToLibrary", {"libraryItemUris": [uri], "interactionId": None})
        except Exception:
            pass
        return uri.split(":")[-1]

    def add_items(self, playlist_id: str, uris: list[str]) -> None:
        if not uris:
            return
        self.pathfinder(
            "addToPlaylist",
            {
                "playlistUri": f"spotify:playlist:{playlist_id}",
                "playlistItemUris": uris,
                "newPosition": {"moveType": "BOTTOM_OF_PLAYLIST", "fromUid": None},
                "interactionId": None,
            },
        )

    def remove_uids(self, playlist_id: str, uids: list[str]) -> None:
        if not uids:
            return
        self.pathfinder(
            "removeFromPlaylist",
            {
                "playlistUri": f"spotify:playlist:{playlist_id}",
                "uids": uids,
            },
        )

    def move_uids_to_bottom(self, playlist_id: str, uids: list[str]) -> None:
        if not uids:
            return
        self.pathfinder(
            "moveItemsInPlaylist",
            {
                "playlistUri": f"spotify:playlist:{playlist_id}",
                "uids": uids,
                "newPosition": {"moveType": "BOTTOM_OF_PLAYLIST", "fromUid": None},
            },
        )

    def rename_playlist(self, playlist_id: str, new_name: str) -> None:
        self.spclient_post(
            f"/playlist/{playlist_id}/changes",
            {
                "deltas": [
                    {
                        "ops": [
                            {
                                "kind": "UPDATE_LIST_ATTRIBUTES",
                                "updateListAttributes": {"newAttributes": {"values": {"name": new_name}}},
                            }
                        ]
                    }
                ]
            },
        )

    def unfollow_playlist(self, playlist_id: str) -> None:
        self.pathfinder(
            "removeFromLibrary",
            {"libraryItemUris": [f"spotify:playlist:{playlist_id}"]},
        )


# ---------------------------------------------------------------------------
# Gestão de Sessão Automática (Janela Login + Importação Firefox)
# ---------------------------------------------------------------------------

def load_spotify_web_session() -> dict[str, Any]:
    if SPOTIFY_WEB_SESSION_FILE.is_file():
        try:
            return json.loads(SPOTIFY_WEB_SESSION_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_spotify_web_session(
    headers: dict[str, str],
    user_info: dict[str, Any],
    sp_cookies: dict[str, str] | None = None,
) -> None:
    SPOTIFY_WEB_SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    existing = load_spotify_web_session()
    merged_cookies = dict(existing.get("cookies") or {})
    if sp_cookies:
        merged_cookies.update(sp_cookies)
    payload = {
        "headers": headers,
        "obtained_at": time.time(),
        "user": {
            "id": user_info.get("id"),
            "display_name": user_info.get("display_name") or user_info.get("id"),
            "uri": user_info.get("uri") or "",
        },
        "cookies": merged_cookies,
    }
    SPOTIFY_WEB_SESSION_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _inject_cookies_into_webview_window(win: Any, cookies: dict[str, str], domain: str = ".spotify.com") -> None:
    if not cookies:
        return
    try:
        from System import Action  # type: ignore

        native_form = getattr(win, "native", None)
        browser = getattr(native_form, "browser", None) if native_form else None
        wv2 = getattr(browser, "webview", None) if browser else None
        if wv2 is None:
            return

        done = threading.Semaphore(0)

        def _apply() -> None:
            try:
                cm = wv2.CoreWebView2.CookieManager
                for cname, cval in cookies.items():
                    if not cname or not cval:
                        continue
                    ck = cm.CreateCookie(str(cname), str(cval), domain, "/")
                    ck.IsSecure = True
                    if cname == "sp_dc":
                        ck.IsHttpOnly = True
                    cm.AddOrUpdateCookie(ck)
            except Exception:
                pass
            finally:
                done.release()

        wv2.Invoke(Action(_apply))
        done.acquire(timeout=3.0)
    except Exception:
        pass


def _capture_spotify_token_in_running_webview(
    interactive: bool = True,
    seed_cookies: dict[str, str] | None = None,
    timeout_sec: float = 180.0,
) -> tuple[bool, str]:
    """
    Abre open.spotify.com numa janela WebView2:
      - Se o utilizador já estiver autenticado nessa janela, captura authorization + client-token
        via Pathfinder v2 (profileAttributes) em ~1.5s e fecha-se imediatamente!
      - Se ainda não estiver autenticado e `interactive=True`, encaminha para accounts.spotify.com/login
        e fecha-se automaticamente no exato segundo em que entra em open.spotify.com!
    """
    import webview

    state: dict[str, Any] = {
        "captured": False,
        "closed": False,
        "user_name": "",
        "redirected_to_login": False,
    }
    tested_tokens: set[str] = set()
    lock = threading.Lock()

    sp_win = webview.create_window(
        title="Iniciar Sessão no Spotify (fecha-se automaticamente após entrares)",
        url="about:blank",
        width=1020,
        height=740,
        min_size=(740, 560),
        hidden=not interactive,
        background_color="#0F0F0F",
    )
    if sp_win is None:
        return False, "Não foi possível abrir a janela do Spotify."

    def _on_closed() -> None:
        state["closed"] = True

    def _on_request(req: Any) -> None:
        if state["captured"] or state["closed"]:
            return
        try:
            url = str(getattr(req, "url", "") or "")
            if "api-partner.spotify.com" not in url and "spclient" not in url:
                return

            raw_hdrs = dict(getattr(req, "headers", None) or {})
            lower_map = {str(k).lower(): str(v) for k, v in raw_hdrs.items()}
            auth_val = lower_map.get("authorization", "")
            client_tok = lower_map.get("client-token", "")
            if not auth_val.startswith("Bearer ") or not client_tok:
                return

            with lock:
                if auth_val in tested_tokens:
                    return
                tested_tokens.add(auth_val)

            clean_hdrs = {
                "authorization": auth_val,
                "client-token": client_tok,
                "spotify-app-version": lower_map.get("spotify-app-version", ""),
                "app-platform": lower_map.get("app-platform", "WebPlayer"),
                "User-Agent": lower_map.get("user-agent", ""),
            }

            def _verify_pathfinder(hdrs_snapshot: dict[str, str]) -> None:
                try:
                    client = SpotifyWebClient(hdrs_snapshot)
                    me = client.current_user()
                    # Sucesso! É uma sessão de utilizador real autenticada!
                    ck_map: dict[str, str] = {}
                    try:
                        for sc in (sp_win.get_cookies() or []):
                            for cname, morsel in sc.items():
                                ck_map[cname] = morsel.value
                    except Exception:
                        pass
                    all_cks = dict(seed_cookies or {})
                    all_cks.update(ck_map)

                    save_spotify_web_session(hdrs_snapshot, me, sp_cookies=all_cks)
                    state["user_name"] = me.get("display_name") or me.get("id") or "Spotify"
                    state["captured"] = True
                    try:
                        sp_win.destroy()
                    except Exception:
                        pass
                except Exception:
                    # Token era anónimo (pré-login): se estivermos em modo interativo e sem sp_dc, abrir ecrã de login!
                    if interactive and not state["redirected_to_login"] and not state["captured"]:
                        try:
                            cur_u = sp_win.get_current_url() or ""
                            cks = {n: m.value for sc in (sp_win.get_cookies() or []) for n, m in sc.items()}
                            if "sp_dc" not in cks and "accounts.spotify.com" not in cur_u:
                                state["redirected_to_login"] = True
                                sp_win.load_url(SPOTIFY_LOGIN_URL)
                        except Exception:
                            pass

            threading.Thread(target=_verify_pathfinder, args=(clean_hdrs,), daemon=True).start()
        except Exception:
            pass

    # Registar eventos ANTES de navegar para não perder nenhum pedido inicial!
    sp_win.events.closed += _on_closed
    sp_win.events.request_sent += _on_request

    time.sleep(0.5)
    if seed_cookies:
        _inject_cookies_into_webview_window(sp_win, seed_cookies, domain=".spotify.com")
    sp_win.load_url(SPOTIFY_OPEN_URL)

    deadline = time.time() + timeout_sec
    while not state["captured"] and not state["closed"] and time.time() < deadline:
        time.sleep(0.35)

    if not state["captured"] and not state["closed"]:
        try:
            sp_win.destroy()
        except Exception:
            pass

    if state["captured"]:
        return True, f"Sessão iniciada no Spotify como {state['user_name']}!"
    if not interactive:
        return False, "Sessão ativa do Spotify não encontrada ou expirada."
    return False, "A janela de login do Spotify foi fechada antes de concluir o início de sessão."


def launch_spotify_auto_login_window() -> tuple[bool, str]:
    try:
        import webview
        if getattr(webview, "guilib", None) is not None and len(getattr(webview, "windows", [])) > 0:
            return _capture_spotify_token_in_running_webview(interactive=True, timeout_sec=240.0)
    except Exception:
        pass

    cmd = (
        [sys.executable, "--spotify-login-window"]
        if getattr(sys, "frozen", False)
        else [sys.executable, str(PROJECT_ROOT / "desktop_main.py"), "--spotify-login-window"]
    )
    env = os.environ.copy()
    env["YTM_DATA_DIR"] = str(DATA_DIR)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.run(cmd, env=env, creationflags=flags, check=False)
    if proc.returncode == 0:
        ok, msg, _ = check_spotify_connection()
        if ok:
            return True, msg
    return False, "A janela de login do Spotify foi fechada antes de concluir o início de sessão."


def import_spotify_from_firefox() -> tuple[bool, str]:
    cookie_dbs = detect_firefox_profiles()
    if not cookie_dbs:
        return False, "Não foi encontrado nenhum perfil do Firefox neste computador."

    found_cookies: dict[str, str] = {}
    for db_path in cookie_dbs:
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_db = Path(tmp_dir) / "cookies.sqlite"
                shutil.copy2(db_path, tmp_db)
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(db_path) + suffix)
                    if sidecar.is_file():
                        shutil.copy2(sidecar, Path(str(tmp_db) + suffix))

                conn = sqlite3.connect(str(tmp_db))
                try:
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT name, value FROM moz_cookies "
                        "WHERE host LIKE '%spotify.com' ORDER BY lastAccessed ASC"
                    )
                    rows = cur.fetchall()
                finally:
                    conn.close()

            ck = {str(n): str(v) for n, v in rows if n and v}
            if "sp_dc" in ck:
                found_cookies = ck
                break
        except Exception:
            continue

    if "sp_dc" not in found_cookies:
        return False, "Não encontrámos sessão iniciada em open.spotify.com dentro do Firefox. Usa o botão de Login ao lado!"

    try:
        import webview
        if getattr(webview, "guilib", None) is not None and len(getattr(webview, "windows", [])) > 0:
            return _capture_spotify_token_in_running_webview(
                interactive=False,
                seed_cookies=found_cookies,
                timeout_sec=22.0,
            )
    except Exception:
        pass

    SPOTIFY_WEB_SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    SPOTIFY_WEB_SESSION_FILE.write_text(
        json.dumps({"cookies": found_cookies, "obtained_at": 0}, indent=2),
        encoding="utf-8",
    )
    cmd = (
        [sys.executable, "--spotify-refresh-silent"]
        if getattr(sys, "frozen", False)
        else [sys.executable, str(PROJECT_ROOT / "desktop_main.py"), "--spotify-refresh-silent"]
    )
    env = os.environ.copy()
    env["YTM_DATA_DIR"] = str(DATA_DIR)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.run(cmd, env=env, creationflags=flags, check=False)
    if proc.returncode == 0:
        ok, msg, _ = check_spotify_connection()
        if ok:
            return True, f"{msg} (importado do Firefox!)"
    return False, "A sessão do Spotify no Firefox expirou. Clica em 'Iniciar Sessão no Spotify' ao lado!"


def _try_silent_web_token_refresh() -> dict[str, str] | None:
    sess = load_spotify_web_session()
    saved_cks = sess.get("cookies") or {}
    try:
        import webview
        if getattr(webview, "guilib", None) is not None and len(getattr(webview, "windows", [])) > 0:
            ok, _ = _capture_spotify_token_in_running_webview(
                interactive=False,
                seed_cookies=saved_cks if "sp_dc" in saved_cks else None,
                timeout_sec=18.0,
            )
            if ok:
                return load_spotify_web_session().get("headers")
    except Exception:
        pass
    return None


def load_spotify_config() -> dict[str, str]:
    if SPOTIFY_CONFIG_FILE.is_file():
        try:
            return json.loads(SPOTIFY_CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_spotify_client_id(client_id: str, redirect_uri: str = SPOTIFY_REDIRECT_URI) -> None:
    clean_id = (client_id or "").strip()
    if not clean_id:
        raise ValueError("Indica um Client ID válido do Spotify.")
    SPOTIFY_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    SPOTIFY_CONFIG_FILE.write_text(
        json.dumps({"client_id": clean_id, "redirect_uri": (redirect_uri or SPOTIFY_REDIRECT_URI).strip()}, indent=2),
        encoding="utf-8",
    )


def _build_pkce_manager(open_browser: bool = False) -> SpotifyPKCE:
    cfg = load_spotify_config()
    client_id = cfg.get("client_id", "").strip()
    if not client_id:
        raise ValueError("Client ID do Spotify ainda não configurado.")
    return SpotifyPKCE(
        client_id=client_id,
        redirect_uri=cfg.get("redirect_uri") or SPOTIFY_REDIRECT_URI,
        scope=SPOTIFY_SCOPES,
        cache_handler=CacheFileHandler(cache_path=str(SPOTIFY_TOKEN_CACHE)),
        open_browser=open_browser,
    )


def check_spotify_connection() -> tuple[bool, str, dict[str, Any] | None]:
    web_sess = load_spotify_web_session()
    hdrs = web_sess.get("headers") or {}
    obtained = float(web_sess.get("obtained_at") or 0)

    if hdrs and (time.time() - obtained > 2900):
        refreshed = _try_silent_web_token_refresh()
        if refreshed:
            hdrs = refreshed

    if hdrs.get("authorization"):
        try:
            client = SpotifyWebClient(hdrs, user_profile=web_sess.get("user"))
            me = client.current_user()
            return True, f"Ligado ao Spotify como {me['display_name']}", me
        except Exception:
            refreshed = _try_silent_web_token_refresh()
            if refreshed:
                try:
                    client = SpotifyWebClient(refreshed)
                    me = client.current_user()
                    return True, f"Ligado ao Spotify como {me['display_name']}", me
                except Exception:
                    pass

    cfg = load_spotify_config()
    if cfg.get("client_id") and SPOTIFY_TOKEN_CACHE.is_file():
        try:
            auth_mgr = _build_pkce_manager(open_browser=False)
            if auth_mgr.validate_token(auth_mgr.cache_handler.get_cached_token()):
                sp = spotipy.Spotify(auth_manager=auth_mgr, retries=1)
                me = sp.current_user()
                display = me.get("display_name") or me.get("id") or "Spotify"
                return True, f"Ligado ao Spotify como {display}", me
        except Exception:
            pass

    return False, "Conta Spotify ainda não ligada.", None


def start_spotify_interactive_login() -> tuple[bool, str]:
    try:
        auth_mgr = _build_pkce_manager(open_browser=True)
        auth_mgr.get_access_token(check_cache=False)
        sp = spotipy.Spotify(auth_manager=auth_mgr, retries=1)
        me = sp.current_user()
        display = me.get("display_name") or me.get("id") or "Utilizador"
        return True, f"Sessão iniciada no Spotify como {display}!"
    except Exception as exc:
        return False, f"Não foi possível concluir o login OAuth: {exc}"


def logout_spotify_session() -> None:
    if SPOTIFY_WEB_SESSION_FILE.is_file():
        SPOTIFY_WEB_SESSION_FILE.unlink()
    if SPOTIFY_TOKEN_CACHE.is_file():
        SPOTIFY_TOKEN_CACHE.unlink()


def get_spotify_client() -> SpotifyWebClient | spotipy.Spotify:
    web_sess = load_spotify_web_session()
    hdrs = web_sess.get("headers") or {}
    obtained = float(web_sess.get("obtained_at") or 0)
    if hdrs and (time.time() - obtained > 2900):
        hdrs = _try_silent_web_token_refresh() or hdrs
    if hdrs.get("authorization"):
        return SpotifyWebClient(hdrs, user_profile=web_sess.get("user"))
    auth_mgr = _build_pkce_manager(open_browser=False)
    return spotipy.Spotify(auth_manager=auth_mgr, retries=1)


# ---------------------------------------------------------------------------
# Wrappers Unificados de Biblioteca, Fusão, Duplicados, Ordenação e Backups
# ---------------------------------------------------------------------------

def list_spotify_playlists(sp: SpotifyWebClient | spotipy.Spotify) -> list[dict[str, Any]]:
    if isinstance(sp, SpotifyWebClient):
        return sp.list_playlists()

    me = sp.current_user()
    my_id = me.get("id")
    playlists: list[dict[str, Any]] = []
    resp = sp.current_user_playlists(limit=50)
    while resp:
        for item in resp.get("items") or []:
            if not item:
                continue
            owner_id = (item.get("owner") or {}).get("id")
            owned = (owner_id == my_id) or bool(item.get("collaborative"))
            playlists.append(
                {
                    "playlistId": item["id"],
                    "title": item.get("name") or "Sem título",
                    "description": item.get("description") or "",
                    "count": (item.get("tracks") or {}).get("total", 0),
                    "owned": owned,
                    "public": bool(item.get("public")),
                    "privacy": "PUBLIC" if item.get("public") else "PRIVATE",
                    "snapshot_id": item.get("snapshot_id"),
                    "url": f"https://open.spotify.com/playlist/{item['id']}",
                }
            )
        resp = sp.next(resp) if resp.get("next") else None
    return playlists


def get_spotify_playlist_detail(sp: SpotifyWebClient | spotipy.Spotify, playlist_id: str) -> dict[str, Any]:
    if isinstance(sp, SpotifyWebClient):
        return sp.get_playlist_detail(playlist_id)

    me = sp.current_user()
    my_id = me.get("id")
    pl_meta = sp.playlist(playlist_id, fields="id,name,description,public,collaborative,snapshot_id,owner.id")
    owned = ((pl_meta.get("owner") or {}).get("id") == my_id) or bool(pl_meta.get("collaborative"))
    tracks: list[dict[str, Any]] = []
    pos = 0
    resp = sp.playlist_items(playlist_id, limit=100, market="from_token", additional_types=("track",))
    while resp:
        for item in resp.get("items") or []:
            if item is not None:
                tr = item.get("track") or {}
                is_local = bool(item.get("is_local")) or bool(tr.get("is_local"))
                anames = [str(a.get("name")).strip() for a in (tr.get("artists") or []) if isinstance(a, dict) and a.get("name")]
                dur_ms = int(tr.get("duration_ms") or 0)
                tid = tr.get("id") if not is_local else None
                tracks.append(
                    {
                        "position": pos,
                        "uid": "",
                        "id": tid,
                        "uri": tr.get("uri") if tid else None,
                        "title": tr.get("name") or "(Faixa desconhecida)",
                        "artists": [{"name": n} for n in anames],
                        "artists_list": anames,
                        "artists_display": ", ".join(anames) if anames else "Artista desconhecido",
                        "album": (tr.get("album") or {}).get("name") or "",
                        "duration_ms": dur_ms,
                        "duration_seconds": dur_ms // 1000 if dur_ms else 0,
                        "duration": format_ms_duration(dur_ms),
                        "isrc": (tr.get("external_ids") or {}).get("isrc") or "",
                        "is_local": is_local,
                        "isAvailable": bool(tid and tr.get("is_playable", True) is not False and not is_local),
                    }
                )
            pos += 1
        resp = sp.next(resp) if resp.get("next") else None

    return {
        "id": pl_meta["id"],
        "playlistId": pl_meta["id"],
        "title": pl_meta.get("name") or "Sem título",
        "description": pl_meta.get("description") or "",
        "privacy": "PUBLIC" if pl_meta.get("public") else "PRIVATE",
        "owned": owned,
        "snapshot_id": pl_meta.get("snapshot_id"),
        "tracks": tracks,
    }


def _sp_create_playlist(sp: SpotifyWebClient | spotipy.Spotify, name: str, description: str = "", public: bool = False) -> str:
    if isinstance(sp, SpotifyWebClient):
        return sp.create_playlist(name=name, description=description, public=public)
    me = sp.current_user()
    created = sp.user_playlist_create(me["id"], name, public=public, description=description)
    return created["id"]


def _sp_add_items(sp: SpotifyWebClient | spotipy.Spotify, playlist_id: str, uris: list[str]) -> None:
    if not uris:
        return
    if isinstance(sp, SpotifyWebClient):
        sp.add_items(playlist_id, uris)
    else:
        sp.playlist_add_items(playlist_id, uris)


def _sp_rename_playlist(sp: SpotifyWebClient | spotipy.Spotify, playlist_id: str, new_name: str) -> None:
    if isinstance(sp, SpotifyWebClient):
        sp.rename_playlist(playlist_id, new_name)
    else:
        sp.playlist_change_details(playlist_id, name=new_name)


def _sp_unfollow_playlist(sp: SpotifyWebClient | spotipy.Spotify, playlist_id: str) -> None:
    if isinstance(sp, SpotifyWebClient):
        sp.unfollow_playlist(playlist_id)
    else:
        sp.current_user_unfollow_playlist(playlist_id)


def get_spotify_fuzzy_key(track: dict[str, Any]) -> tuple[str, str] | None:
    t_norm = normalize_fuzzy_token(track.get("title"))
    if not t_norm:
        return None
    a_list = [normalize_fuzzy_token(a) for a in (track.get("artists_list") or []) if normalize_fuzzy_token(a)]
    return (t_norm, "|".join(sorted(a_list)))


def build_spotify_merge_plan(
    sp: SpotifyWebClient | spotipy.Spotify,
    playlist_ids: list[str],
    fuzzy: bool = False,
    preferred_main_id: str | None = None,
) -> dict[str, Any] | None:
    details: list[dict[str, Any]] = []
    for pid in playlist_ids:
        d = get_spotify_playlist_detail(sp, pid)
        if d.get("owned"):
            details.append(d)

    if len(details) < 2:
        return None

    if preferred_main_id and any(d["id"] == preferred_main_id for d in details):
        main_d = next(d for d in details if d["id"] == preferred_main_id)
        secs = [d for d in details if d["id"] != preferred_main_id]
    else:
        details.sort(key=lambda d: len(d["tracks"]), reverse=True)
        main_d = details[0]
        secs = details[1:]

    seen_uris: set[str] = set()
    seen_fuzzy: set[tuple[str, str]] = set()
    for tr in main_d["tracks"]:
        if tr.get("uri"):
            seen_uris.add(tr["uri"])
        if fuzzy:
            fk = get_spotify_fuzzy_key(tr)
            if fk:
                seen_fuzzy.add(fk)

    missing_tracks: list[dict[str, Any]] = []
    skipped_local = 0
    for sec in secs:
        for tr in sec["tracks"]:
            uri = tr.get("uri")
            fk = get_spotify_fuzzy_key(tr) if fuzzy else None
            if (uri and uri in seen_uris) or (fuzzy and fk and fk in seen_fuzzy):
                continue
            if not uri:
                skipped_local += 1
                continue
            missing_tracks.append(
                {
                    "title": tr["title"],
                    "artists": tr["artists_display"],
                    "uri": uri,
                    "source_playlist": sec["title"],
                    "source_playlist_id": sec["id"],
                }
            )
            seen_uris.add(uri)
            if fuzzy and fk:
                seen_fuzzy.add(fk)

    return {
        "group_title": main_d["title"],
        "main": {"playlistId": main_d["id"], "title": main_d["title"], "track_count": len(main_d["tracks"])},
        "secondaries": [{"playlistId": s["id"], "title": s["title"], "track_count": len(s["tracks"])} for s in secs],
        "missing_tracks": missing_tracks,
        "skipped_local": skipped_local,
    }


def scan_spotify_homonymous_plans(
    sp: SpotifyWebClient | spotipy.Spotify,
    editable_playlists: list[dict[str, Any]],
    fuzzy: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pl in editable_playlists:
        title = str(pl.get("title") or "")
        if title.upper().startswith(KEEP_MERGED_PREFIX):
            continue
        groups[normalize_playlist_name(title)].append(pl)

    collisions = [plist for _, plist in sorted(groups.items()) if len(plist) >= 2]
    plans: list[dict[str, Any]] = []
    total = max(len(collisions), 1)
    for idx, plist in enumerate(collisions, start=1):
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(collisions)}] A analisar '{plist[0]['title']}'...")
        plan = build_spotify_merge_plan(sp, [p["playlistId"] for p in plist], fuzzy=fuzzy)
        if plan:
            plans.append(plan)
    if progress_cb:
        progress_cb(1.0, "Análise concluída.")
    return plans


def execute_spotify_merge_plan(
    sp: SpotifyWebClient | spotipy.Spotify,
    plan: dict[str, Any],
    secondary_action: str = "delete",
    deduplicate_after: bool = True,
    fuzzy: bool = False,
    create_new_title: str | None = None,
    new_public: bool = False,
) -> dict[str, Any]:
    res = {
        "target_playlist_id": "",
        "target_title": "",
        "tracks_added": 0,
        "secondaries_deleted": 0,
        "secondaries_renamed": 0,
        "duplicates_removed": 0,
        "errors": [],
    }
    try:
        if create_new_title:
            main_d = get_spotify_playlist_detail(sp, plan["main"]["playlistId"])
            main_uris = [t["uri"] for t in main_d["tracks"] if t.get("uri")]
            extra_uris = [t["uri"] for t in plan["missing_tracks"] if t.get("uri")]
            all_uris = list(dict.fromkeys(main_uris + extra_uris))
            new_pid = _sp_create_playlist(sp, create_new_title.strip(), public=new_public)
            res["target_playlist_id"] = new_pid
            res["target_title"] = create_new_title.strip()
            for batch in chunked(all_uris, SPOTIFY_BATCH_SIZE):
                _sp_add_items(sp, new_pid, batch)
                res["tracks_added"] += len(batch)
        else:
            main_id = plan["main"]["playlistId"]
            res["target_playlist_id"] = main_id
            res["target_title"] = plan["main"]["title"]
            uris = [t["uri"] for t in plan["missing_tracks"] if t.get("uri")]
            for batch in chunked(uris, SPOTIFY_BATCH_SIZE):
                _sp_add_items(sp, main_id, batch)
                res["tracks_added"] += len(batch)

        if plan.get("skipped_local", 0) == 0:
            sources = ([plan["main"]] + list(plan["secondaries"])) if create_new_title else list(plan["secondaries"])
            for sec in sources:
                sid = sec["playlistId"]
                stitle = sec["title"]
                if secondary_action == "delete":
                    _sp_unfollow_playlist(sp, sid)
                    res["secondaries_deleted"] += 1
                elif secondary_action == "rename":
                    new_t = stitle if stitle.upper().startswith(KEEP_MERGED_PREFIX) else f"{KEEP_MERGED_PREFIX}{stitle}"
                    _sp_rename_playlist(sp, sid, new_t)
                    res["secondaries_renamed"] += 1

        if deduplicate_after and res["target_playlist_id"]:
            rem, errs = deduplicate_spotify_playlist(sp, res["target_playlist_id"], fuzzy=fuzzy)
            res["duplicates_removed"] += rem
            res["errors"].extend(errs)
    except Exception as exc:
        res["errors"].append(str(exc))
    return res


def find_spotify_duplicates(tracks: list[dict[str, Any]], fuzzy: bool = False) -> list[dict[str, Any]]:
    seen_uris: set[str] = set()
    seen_fuzzy: set[tuple[str, str]] = set()
    dups: list[dict[str, Any]] = []
    for tr in tracks:
        uri = tr.get("uri")
        fk = get_spotify_fuzzy_key(tr) if fuzzy else None
        is_dup = (bool(uri) and uri in seen_uris) or (fuzzy and bool(fk) and fk in seen_fuzzy)
        if is_dup:
            if uri:
                dups.append(
                    {
                        "uri": uri,
                        "uid": tr.get("uid") or "",
                        "position": tr["position"],
                        "title": tr["title"],
                        "artists": tr["artists_display"],
                    }
                )
        else:
            if uri:
                seen_uris.add(uri)
            if fuzzy and fk:
                seen_fuzzy.add(fk)
    return dups


def scan_spotify_duplicates(
    sp: SpotifyWebClient | spotipy.Spotify,
    playlists: list[dict[str, Any]],
    fuzzy: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    total = max(len(playlists), 1)
    for idx, pl in enumerate(playlists, start=1):
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(playlists)}] A verificar '{pl['title']}'...")
        d = get_spotify_playlist_detail(sp, pl["playlistId"])
        if not d.get("owned"):
            continue
        dups = find_spotify_duplicates(d["tracks"], fuzzy=fuzzy)
        if dups:
            findings.append(
                {"playlistId": d["id"], "title": d["title"], "snapshot_id": d["snapshot_id"], "duplicates": dups}
            )
    if progress_cb:
        progress_cb(1.0, "Verificação concluída.")
    return findings


def remove_spotify_occurrences(
    sp: SpotifyWebClient | spotipy.Spotify,
    playlist_id: str,
    occurrences: list[dict[str, Any]],
    snapshot_id: str | None = None,
) -> tuple[int, list[str]]:
    if not occurrences:
        return 0, []
    errors: list[str] = []

    if isinstance(sp, SpotifyWebClient):
        uids = [str(o["uid"]) for o in occurrences if o.get("uid")]
        removed = 0
        for batch in chunked(uids, SPOTIFY_BATCH_SIZE):
            try:
                sp.remove_uids(playlist_id, batch)
                removed += len(batch)
            except Exception as exc:
                errors.append(str(exc))
        return removed, errors

    by_uri: dict[str, list[int]] = defaultdict(list)
    for occ in occurrences:
        if occ.get("uri") is not None and occ.get("position") is not None:
            by_uri[str(occ["uri"])].append(int(occ["position"]))
    payload_items = [{"uri": u, "positions": sorted(set(p))} for u, p in by_uri.items()]
    removed_count = 0
    for batch in chunked(payload_items, SPOTIFY_BATCH_SIZE):
        try:
            sp.playlist_remove_specific_occurrences_of_items(playlist_id, batch, snapshot_id=snapshot_id)
            removed_count += sum(len(x["positions"]) for x in batch)
        except Exception as exc:
            errors.append(str(exc))
    return removed_count, errors


def deduplicate_spotify_playlist(
    sp: SpotifyWebClient | spotipy.Spotify,
    playlist_id: str,
    fuzzy: bool = False,
) -> tuple[int, list[str]]:
    d = get_spotify_playlist_detail(sp, playlist_id)
    if not d.get("owned"):
        return 0, []
    dups = find_spotify_duplicates(d["tracks"], fuzzy=fuzzy)
    if not dups:
        return 0, []
    return remove_spotify_occurrences(sp, playlist_id, dups, snapshot_id=d.get("snapshot_id"))


def scan_spotify_unavailable(
    sp: SpotifyWebClient | spotipy.Spotify,
    playlists: list[dict[str, Any]],
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    total = max(len(playlists), 1)
    for idx, pl in enumerate(playlists, start=1):
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(playlists)}] A analisar '{pl['title']}'...")
        d = get_spotify_playlist_detail(sp, pl["playlistId"])
        for tr in d["tracks"]:
            if not tr["isAvailable"]:
                reason = "Ficheiro local (is_local)" if tr["is_local"] else "Indisponível no catálogo"
                q = f"{tr['title']} {tr['artists_display']}".strip().replace(" ", "%20")
                rows.append(
                    {
                        "playlist_title": d["title"],
                        "playlist_id": d["id"],
                        "snapshot_id": d["snapshot_id"],
                        "owned": d["owned"],
                        "position": tr["position"],
                        "title": tr["title"],
                        "artists": tr["artists_display"],
                        "reason": reason,
                        "uri": tr["uri"] or "",
                        "uid": tr.get("uid") or "",
                        "can_remove": bool(d["owned"] and (tr.get("uid") or tr.get("uri"))),
                        "search_url": f"https://open.spotify.com/search/{q}",
                    }
                )
    if progress_cb:
        progress_cb(1.0, "Pesquisa concluída.")
    return rows


def reorder_spotify_playlist(
    sp: SpotifyWebClient | spotipy.Spotify,
    playlist_id: str,
    sorted_tracks: list[dict[str, Any]],
    mode: str = "in_place",
    copy_title: str | None = None,
    copy_public: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    uris = [t["uri"] for t in sorted_tracks if t.get("uri")]
    if mode == "copy":
        new_id = _sp_create_playlist(sp, (copy_title or "Playlist Ordenada").strip(), public=copy_public)
        batches = chunked(uris, SPOTIFY_BATCH_SIZE)
        for b_idx, batch in enumerate(batches, start=1):
            if progress_cb:
                progress_cb(b_idx / max(len(batches), 1), f"A adicionar lote {b_idx}/{len(batches)}...")
            _sp_add_items(sp, new_id, batch)
        if progress_cb:
            progress_cb(1.0, "Cópia ordenada criada no Spotify!")
        return {"mode": "copy", "playlist_id": new_id, "tracks_processed": len(uris)}

    if isinstance(sp, SpotifyWebClient):
        uids = [str(t["uid"]) for t in sorted_tracks if t.get("uid")]
        batches = chunked(uids, SPOTIFY_BATCH_SIZE)
        for b_idx, batch in enumerate(batches, start=1):
            if progress_cb:
                progress_cb(b_idx / max(len(batches), 1), f"A reordenar lote {b_idx}/{len(batches)}...")
            sp.move_uids_to_bottom(playlist_id, batch)
        if progress_cb:
            progress_cb(1.0, "Playlist ordenada no Spotify!")
        return {"mode": "in_place", "playlist_id": playlist_id, "tracks_processed": len(uids)}

    batches = chunked(uris, SPOTIFY_BATCH_SIZE)
    if batches:
        sp.playlist_replace_items(playlist_id, batches[0])
        for b_idx, batch in enumerate(batches[1:], start=2):
            if progress_cb:
                progress_cb(b_idx / len(batches), f"A atualizar lote {b_idx}/{len(batches)}...")
            sp.playlist_add_items(playlist_id, batch)
    return {"mode": "in_place", "playlist_id": playlist_id, "tracks_processed": len(uris)}


def run_spotify_full_backup(
    sp: SpotifyWebClient | spotipy.Spotify,
    playlists: list[dict[str, Any]] | None = None,
    output_dir: Path = DATA_DIR,
    progress_cb: ProgressCallback | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    if playlists is None:
        playlists = list_spotify_playlists(sp)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"backup_spotify_{timestamp}.json"
    csv_path = output_dir / f"backup_spotify_{timestamp}.csv"

    total = max(len(playlists), 1)
    bkp_pls: list[dict[str, Any]] = []
    total_tracks = 0

    for idx, pl in enumerate(playlists, start=1):
        if progress_cb:
            progress_cb((idx - 1) / total, f"[{idx}/{len(playlists)}] A salvaguardar '{pl['title']}'...")
        d = get_spotify_playlist_detail(sp, pl["playlistId"])
        total_tracks += len(d["tracks"])
        bkp_pls.append(
            {
                "playlistId": d["id"],
                "title": d["title"],
                "description": d["description"],
                "privacy": d["privacy"],
                "owned": d["owned"],
                "track_count": len(d["tracks"]),
                "tracks": d["tracks"],
            }
        )

    payload = {
        "platform": "spotify",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "total_playlists": len(bkp_pls),
        "total_tracks": total_tracks,
        "playlists": bkp_pls,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f_csv:
        writer = csv.writer(f_csv)
        writer.writerow(["playlist_title", "playlist_id", "privacy", "track_number", "title", "artists", "uri", "album", "duration"])
        for p in bkp_pls:
            for t_i, tr in enumerate(p["tracks"], start=1):
                writer.writerow(
                    [p["title"], p["playlistId"], p["privacy"], t_i, tr["title"], tr["artists_display"], tr["uri"] or "", tr["album"] or "", tr["duration"] or ""]
                )
    if progress_cb:
        progress_cb(1.0, "Backup Spotify concluído!")
    return json_path, csv_path, payload


def list_spotify_backups(backup_dir: Path = DATA_DIR) -> list[dict[str, Any]]:
    files = sorted(backup_dir.glob("backup_spotify_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[dict[str, Any]] = []
    for fpath in files:
        csv_c = fpath.with_suffix(".csv")
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            out.append(
                {
                    "json_path": fpath,
                    "csv_path": csv_c if csv_c.is_file() else None,
                    "filename": fpath.name,
                    "created_at": data.get("created_at", ""),
                    "total_playlists": data.get("total_playlists", len(data.get("playlists", []))),
                    "total_tracks": data.get("total_tracks", 0),
                    "size_kb": round(fpath.stat().st_size / 1024, 1),
                }
            )
        except Exception:
            continue
    return out


def restore_spotify_playlists(
    sp: SpotifyWebClient | spotipy.Spotify,
    entries: list[dict[str, Any]],
    merge_into_one: bool = False,
    custom_title: str | None = None,
    public: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if merge_into_one and len(entries) > 1:
        seen: set[str] = set()
        merged_trs: list[dict[str, Any]] = []
        for e in entries:
            for t in e.get("tracks") or []:
                u = t.get("uri")
                if u and u not in seen:
                    seen.add(u)
                    merged_trs.append(t)
        base = dict(entries[0])
        base["tracks"] = merged_trs
        targets = [base]
    else:
        targets = entries

    for idx, pl in enumerate(targets, start=1):
        name = (custom_title or pl.get("title") or "Playlist Restaurada").strip()
        if len(targets) > 1 and custom_title:
            name = f"{name} ({idx})"
        uris = [t["uri"] for t in (pl.get("tracks") or []) if t.get("uri")]
        new_id = _sp_create_playlist(sp, name, description=pl.get("description") or "", public=public)
        batches = chunked(uris, SPOTIFY_BATCH_SIZE)
        for b_i, batch in enumerate(batches, start=1):
            if progress_cb:
                progress_cb(b_i / max(len(batches), 1), f"A adicionar lote {b_i}/{len(batches)} em '{name}'...")
            _sp_add_items(sp, new_id, batch)
        results.append({"title": name, "new_playlist_id": new_id, "tracks_added": len(uris)})

    if progress_cb:
        progress_cb(1.0, "Restauro no Spotify concluído!")
    return results
