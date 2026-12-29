"""
transfer_service.py — Motor universal de:
  1. Transferência cruzada de playlists entre YouTube Music ↔ Spotify (incluindo links públicos do Spotify sem login)
  2. Injeção de playlists a partir de ficheiros (.CSV, .TXT, .M3U/.M3U8, .JSON) ou texto colado ("Artista - Música")
  3. Exportação universal de playlists para .CSV, .M3U8, .TXT e .JSON
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from difflib import SequenceMatcher
import io
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests
import spotipy
from ytmusicapi import YTMusic

from clean_ytm import (
    BATCH_SIZE,
    chunked,
    format_artists,
    is_api_success,
    normalize_fuzzy_token,
)
from restore_ytm import sanitize_playlist_title
from spotify_service import (
    SPOTIFY_BATCH_SIZE,
    SpotifyWebClient,
    _sp_add_items,
    _sp_create_playlist,
    format_ms_duration,
    get_spotify_playlist_detail,
)

ProgressCallback = Callable[[float, str], None]

PENALTY_KEYWORDS = ("karaoke", "tribute", "8d audio", "nightcore", "ringtone", "instrumental version", "cover version")


# ---------------------------------------------------------------------------
# 1. Parsers Universais de Entrada (CSV, TXT, M3U/M3U8, JSON, Link Público Spotify)
# ---------------------------------------------------------------------------

def _decode_bytes_flexible(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _pick_col(row_lower: dict[str, str], candidates: tuple[str, ...]) -> str:
    for c in candidates:
        if c in row_lower and row_lower[c].strip():
            return row_lower[c].strip()
    return ""


def parse_tracks_from_csv_bytes(raw_bytes: bytes) -> tuple[list[dict[str, Any]], list[str]]:
    """
    Lê qualquer ficheiro CSV de músicas (Exportify, Soundiiz, TuneMyMusic, Excel ou backups desta app).
    Devolve (lista_faixas, nomes_playlists_presentes_no_csv).
    """
    text = _decode_bytes_flexible(raw_bytes)
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except Exception:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","

    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    tracks: list[dict[str, Any]] = []
    playlist_names: list[str] = []
    seen_pls: set[str] = set()

    title_cols = ("title", "track name", "track", "song", "name", "título", "titulo", "música", "musica", "faixa")
    artist_cols = ("artists", "artist name(s)", "artist", "artist name", "artista", "artistas", "banda", "autor")
    album_cols = ("album", "album name", "álbum")
    vid_cols = ("videoid", "video_id", "youtube_id", "yt_id")
    uri_cols = ("uri", "track uri", "spotify_uri", "spotify id", "spotify_id")
    isrc_cols = ("isrc",)
    pl_cols = ("playlist_title", "playlist", "playlist name", "nome_playlist")

    for row in reader:
        if not row:
            continue
        row_lower = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
        title = _pick_col(row_lower, title_cols)
        artists = _pick_col(row_lower, artist_cols)
        vid = _pick_col(row_lower, vid_cols)
        uri = _pick_col(row_lower, uri_cols)
        if uri and not uri.startswith("spotify:track:") and re.fullmatch(r"[A-Za-z0-9]{22}", uri):
            uri = f"spotify:track:{uri}"

        if not title and not vid and not uri:
            continue

        pl_name = _pick_col(row_lower, pl_cols)
        if pl_name and pl_name not in seen_pls:
            seen_pls.add(pl_name)
            playlist_names.append(pl_name)

        tracks.append(
            {
                "title": title or "(Sem título)",
                "artists": artists,
                "album": _pick_col(row_lower, album_cols),
                "isrc": _pick_col(row_lower, isrc_cols),
                "videoId": vid,
                "uri": uri,
                "playlist_group": pl_name,
            }
        )
    return tracks, playlist_names


def parse_tracks_from_text(raw_text: str, order: str = "artist_first") -> list[dict[str, Any]]:
    """
    Converte linhas coladas pelo utilizador (ex.: 'Queen - Bohemian Rhapsody', links YouTube ou links Spotify).
    `order`: "artist_first" ('Artista - Música') ou "title_first" ('Música - Artista').
    """
    tracks: list[dict[str, Any]] = []
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        # Detetar URL direto do YouTube / YouTube Music
        yt_match = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", line)
        if yt_match:
            tracks.append({"title": line, "artists": "", "album": "", "isrc": "", "videoId": yt_match.group(1), "uri": ""})
            continue

        # Detetar URL ou URI direto do Spotify
        sp_match = re.search(r"(?:open\.spotify\.com/(?:intl-[a-z-]+/)?track/|spotify:track:)([A-Za-z0-9]{22})", line)
        if sp_match:
            tracks.append(
                {
                    "title": line,
                    "artists": "",
                    "album": "",
                    "isrc": "",
                    "videoId": "",
                    "uri": f"spotify:track:{sp_match.group(1)}",
                }
            )
            continue

        # Remover numeração inicial comum ("1. ", "01 - ", "1) ") e durações finais ("(3:45)" / "[04:12]")
        cleaned = re.sub(r"^\s*\d{1,4}\s*[\.\)\-:]\s*", "", line)
        cleaned = re.sub(r"\s*[\(\[]\d{1,2}:\d{2}(?::\d{2})?[\)\]]\s*$", "", cleaned).strip()

        parts = re.split(r"\s+(?:—|–|-|\|)\s+", cleaned, maxsplit=1)
        if len(parts) == 2:
            if order == "artist_first":
                artist, title = parts[0].strip(), parts[1].strip()
            else:
                title, artist = parts[0].strip(), parts[1].strip()
        else:
            artist, title = "", cleaned

        if title:
            tracks.append({"title": title, "artists": artist, "album": "", "isrc": "", "videoId": "", "uri": ""})
    return tracks


def parse_tracks_from_m3u_bytes(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Extrai faixas de ficheiros .m3u / .m3u8."""
    text = _decode_bytes_flexible(raw_bytes)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    tracks: list[dict[str, Any]] = []
    pending_extinf: str | None = None

    for ln in lines:
        if ln.upper().startswith("#EXTM3U"):
            continue
        if ln.upper().startswith("#EXTINF:"):
            after_comma = ln.split(",", 1)[1].strip() if "," in ln else ""
            pending_extinf = after_comma
            continue
        if ln.startswith("#"):
            continue

        # Linha de ficheiro ou URL
        yt_m = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", ln)
        sp_m = re.search(r"(?:open\.spotify\.com/(?:intl-[a-z-]+/)?track/|spotify:track:)([A-Za-z0-9]{22})", ln)
        vid = yt_m.group(1) if yt_m else ""
        uri = f"spotify:track:{sp_m.group(1)}" if sp_m else ""

        label = pending_extinf or Path(ln).stem
        pending_extinf = None
        parsed = parse_tracks_from_text(label, order="artist_first")
        if parsed:
            item = parsed[0]
            if vid:
                item["videoId"] = vid
            if uri:
                item["uri"] = uri
            tracks.append(item)
        elif vid or uri:
            tracks.append({"title": ln, "artists": "", "album": "", "isrc": "", "videoId": vid, "uri": uri})

    if pending_extinf:
        tracks.extend(parse_tracks_from_text(pending_extinf, order="artist_first"))
    return tracks


def parse_tracks_from_json_bytes(raw_bytes: bytes) -> tuple[list[dict[str, Any]], list[str]]:
    """Lê ficheiros JSON (backups YTM/Spotify ou arrays simples de objetos)."""
    data = json.loads(_decode_bytes_flexible(raw_bytes))
    tracks: list[dict[str, Any]] = []
    pl_names: list[str] = []

    if isinstance(data, dict) and isinstance(data.get("playlists"), list):
        for pl in data["playlists"]:
            pname = pl.get("title") or "Sem título"
            pl_names.append(pname)
            for t in pl.get("tracks") or []:
                artists_str = t.get("artists_display") or format_artists(t)
                tracks.append(
                    {
                        "title": t.get("title") or "(Sem título)",
                        "artists": artists_str if artists_str != "Artista desconhecido" else "",
                        "album": t.get("album") or "",
                        "isrc": t.get("isrc") or "",
                        "videoId": t.get("videoId") or "",
                        "uri": t.get("uri") or "",
                        "duration_seconds": int(t.get("duration_seconds") or 0),
                        "playlist_group": pname,
                    }
                )
        return tracks, pl_names

    items = data if isinstance(data, list) else data.get("tracks", [])
    for t in items:
        if not isinstance(t, dict):
            continue
        artists_val = t.get("artists_display") or t.get("artist") or format_artists(t)
        tracks.append(
            {
                "title": t.get("title") or t.get("name") or "(Sem título)",
                "artists": artists_val if artists_val != "Artista desconhecido" else "",
                "album": t.get("album") if isinstance(t.get("album"), str) else "",
                "isrc": t.get("isrc") or "",
                "videoId": t.get("videoId") or "",
                "uri": t.get("uri") or "",
                "playlist_group": "",
            }
        )
    return tracks, []


def fetch_spotify_playlist_by_url_or_id(
    url_or_id: str,
    sp: spotipy.Spotify | None = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """
    Carrega uma playlist do Spotify por link ou ID:
      - Se `sp` estiver autenticado: usa a API oficial (lê 100% das faixas sem limite).
      - Se não estiver autenticado: lê a página pública embed do Spotify sem precisar de login!
    Devolve (titulo_playlist, lista_faixas, aviso_opcional).
    """
    clean = (url_or_id or "").strip()
    m = re.search(r"(?:playlist/|spotify:playlist:)([A-Za-z0-9]{22})", clean)
    pid = m.group(1) if m else clean
    if not re.fullmatch(r"[A-Za-z0-9]{22}", pid):
        raise ValueError("Link ou ID de playlist do Spotify inválido.")

    if sp is not None:
        d = get_spotify_playlist_detail(sp, pid)
        trs = [
            {
                "title": t["title"],
                "artists": t["artists_display"],
                "album": t["album"],
                "isrc": t["isrc"],
                "duration_seconds": t["duration_seconds"],
                "videoId": "",
                "uri": t["uri"] or "",
            }
            for t in d["tracks"]
        ]
        return d["title"], trs, ""

    # Fallback sem login via página pública embed do Spotify
    embed_url = f"https://open.spotify.com/embed/playlist/{pid}"
    resp = requests.get(
        embed_url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/134.0.0.0 Safari/537.36"},
        timeout=15,
    )
    resp.raise_for_status()
    next_match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', resp.text, re.S)
    if not next_match:
        raise RuntimeError("Não foi possível ler a playlist pública (pode ser privada — inicia sessão no Spotify).")

    next_data = json.loads(next_match.group(1))
    entity = (
        next_data.get("props", {})
        .get("pageProps", {})
        .get("state", {})
        .get("data", {})
        .get("entity", {})
    )
    pl_title = entity.get("name") or entity.get("title") or "Playlist Spotify"
    track_list = entity.get("trackList") or []
    tracks: list[dict[str, Any]] = []
    for item in track_list:
        dur_ms = int(item.get("duration") or 0)
        tracks.append(
            {
                "title": item.get("title") or "",
                "artists": (item.get("subtitle") or "").replace("\xa0", " "),
                "album": "",
                "isrc": "",
                "duration_seconds": dur_ms // 1000 if dur_ms else 0,
                "videoId": "",
                "uri": item.get("uri") or "",
            }
        )

    note = ""
    if len(tracks) >= 100:
        note = "Nota: sem login no Spotify, links públicos mostram até 100 músicas. Liga a tua conta Spotify para ler listas maiores."
    return pl_title, tracks, note


# ---------------------------------------------------------------------------
# 2. Motor Inteligente de Correspondência (Matching Score)
# ---------------------------------------------------------------------------

def _score_candidate(
    src_title: str,
    src_artists: str,
    src_dur_sec: int,
    cand_title: str,
    cand_artists: str,
    cand_dur_sec: int,
) -> float:
    t1 = normalize_fuzzy_token(src_title)
    t2 = normalize_fuzzy_token(cand_title)
    a1 = normalize_fuzzy_token(src_artists)
    a2 = normalize_fuzzy_token(cand_artists)

    if not t1 or not t2:
        return 0.0

    title_sim = SequenceMatcher(None, t1, t2).ratio()
    if t1 in t2 or t2 in t1:
        title_sim = max(title_sim, 0.88)

    if a1 and a2:
        artist_sim = SequenceMatcher(None, a1, a2).ratio()
        a1_tokens = set(a1.replace(",", " ").split())
        a2_tokens = set(a2.replace(",", " ").split())
        if a1_tokens and (a1_tokens & a2_tokens):
            artist_sim = max(artist_sim, 0.85)
        score = 0.62 * title_sim + 0.38 * artist_sim
    else:
        score = title_sim * 0.90

    # Penalizar versões karaoke/tribute/nightcore se o original não contiver essas palavras
    for kw in PENALTY_KEYWORDS:
        if kw in t2 and kw not in t1:
            score -= 0.30

    if src_dur_sec > 0 and cand_dur_sec > 0:
        diff = abs(src_dur_sec - cand_dur_sec)
        if diff <= 5:
            score += 0.05
        elif diff > 45:
            score -= 0.15

    return round(max(0.0, min(score, 1.0)) * 100, 1)


def match_tracks_to_ytm(
    yt: YTMusic,
    source_tracks: list[dict[str, Any]],
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """Procura cada faixa no catálogo do YouTube Music em paralelo."""
    total = max(len(source_tracks), 1)
    results: list[dict[str, Any] | None] = [None] * len(source_tracks)

    def _match_one(idx: int, src: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        src_title = str(src.get("title") or "").strip()
        src_artists = str(src.get("artists") or "").strip()
        src_dur = int(src.get("duration_seconds") or 0)
        src_label = f"{src_artists} — {src_title}" if src_artists else src_title

        if src.get("videoId"):
            vid = str(src["videoId"])
            return idx, {
                "Incluir": True,
                "Estado": "✅ ID Direto",
                "Confiança (%)": 100.0,
                "Original": src_label,
                "Correspondência no Destino": f"YouTube ID direto ({vid})",
                "target_id": vid,
                "Link": f"https://music.youtube.com/watch?v={vid}",
            }

        query = f"{src_artists} {src_title}".strip()
        candidates = []
        try:
            candidates = yt.search(query, filter="songs", limit=5) or []
            if not candidates:
                candidates = yt.search(query, filter="videos", limit=4) or []
        except Exception:
            candidates = []

        best_cand = None
        best_score = -1.0
        for c in candidates:
            vid = c.get("videoId")
            if not vid:
                continue
            c_title = c.get("title") or ""
            c_artists = format_artists(c)
            c_dur = int(c.get("duration_seconds") or 0)
            sc = _score_candidate(src_title, src_artists, src_dur, c_title, c_artists, c_dur)
            if sc > best_score:
                best_score = sc
                best_cand = (vid, c_title, c_artists, c.get("duration") or "")

        if best_cand and best_score >= 38.0:
            vid, c_title, c_artists, c_dur_str = best_cand
            status = "✅ Exata" if best_score >= 75.0 else "🟡 Aproximada"
            dur_tag = f" ({c_dur_str})" if c_dur_str else ""
            return idx, {
                "Incluir": True,
                "Estado": status,
                "Confiança (%)": best_score,
                "Original": src_label,
                "Correspondência no Destino": f"{c_artists} — {c_title}{dur_tag}",
                "target_id": vid,
                "Link": f"https://music.youtube.com/watch?v={vid}",
            }

        return idx, {
            "Incluir": False,
            "Estado": "❌ Não encontrada",
            "Confiança (%)": 0.0,
            "Original": src_label,
            "Correspondência no Destino": "—",
            "target_id": "",
            "Link": f"https://music.youtube.com/search?q={query.replace(' ', '+')}",
        }

    done_count = 0
    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = [pool.submit(_match_one, i, tr) for i, tr in enumerate(source_tracks)]
        for fut in as_completed(futs):
            idx, row = fut.result()
            results[idx] = row
            done_count += 1
            if progress_cb:
                progress_cb(done_count / total, f"[{done_count}/{len(source_tracks)}] A procurar no YouTube Music...")

    return [r for r in results if r is not None]


def match_tracks_to_spotify(
    sp: spotipy.Spotify,
    source_tracks: list[dict[str, Any]],
    progress_cb: ProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """Procura cada faixa no catálogo do Spotify (por URI direto, ISRC ou pesquisa Artista + Título)."""
    total = max(len(source_tracks), 1)
    results: list[dict[str, Any] | None] = [None] * len(source_tracks)

    def _match_one(idx: int, src: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        src_title = str(src.get("title") or "").strip()
        src_artists = str(src.get("artists") or "").strip()
        src_dur = int(src.get("duration_seconds") or 0)
        src_isrc = str(src.get("isrc") or "").strip()
        src_label = f"{src_artists} — {src_title}" if src_artists else src_title

        if src.get("uri") and str(src["uri"]).startswith("spotify:track:"):
            uri = str(src["uri"])
            tid = uri.split(":")[-1]
            return idx, {
                "Incluir": True,
                "Estado": "✅ URI Direto",
                "Confiança (%)": 100.0,
                "Original": src_label,
                "Correspondência no Destino": f"Spotify URI direto ({tid})",
                "target_id": uri,
                "Link": f"https://open.spotify.com/track/{tid}",
            }

        items: list[dict[str, Any]] = []
        try:
            if src_isrc:
                res_isrc = sp.search(q=f"isrc:{src_isrc}", type="track", limit=3)
                items = (res_isrc.get("tracks") or {}).get("items") or []
            if not items:
                first_artist = src_artists.split(",")[0].strip() if src_artists else ""
                q_struct = f"track:{src_title} artist:{first_artist}".strip() if first_artist else src_title
                res_q = sp.search(q=q_struct, type="track", limit=5)
                items = (res_q.get("tracks") or {}).get("items") or []
            if not items:
                q_plain = f"{src_artists} {src_title}".strip()
                res_p = sp.search(q=q_plain, type="track", limit=5)
                items = (res_p.get("tracks") or {}).get("items") or []
        except Exception:
            items = []

        best_cand = None
        best_score = -1.0
        for it in items:
            uri = it.get("uri")
            if not uri:
                continue
            c_title = it.get("name") or ""
            c_artists = ", ".join(a["name"] for a in (it.get("artists") or []) if a.get("name"))
            c_dur_ms = int(it.get("duration_ms") or 0)
            sc = _score_candidate(src_title, src_artists, src_dur, c_title, c_artists, c_dur_ms // 1000)
            if src_isrc and ((it.get("external_ids") or {}).get("isrc") == src_isrc):
                sc = 100.0
            if sc > best_score:
                best_score = sc
                best_cand = (uri, it["id"], c_title, c_artists, format_ms_duration(c_dur_ms))

        if best_cand and best_score >= 38.0:
            uri, tid, c_title, c_artists, dur_s = best_cand
            status = "✅ Exata" if best_score >= 75.0 else "🟡 Aproximada"
            return idx, {
                "Incluir": True,
                "Estado": status,
                "Confiança (%)": best_score,
                "Original": src_label,
                "Correspondência no Destino": f"{c_artists} — {c_title} ({dur_s})",
                "target_id": uri,
                "Link": f"https://open.spotify.com/track/{tid}",
            }

        q_fallback = f"{src_artists} {src_title}".strip().replace(" ", "%20")
        return idx, {
            "Incluir": False,
            "Estado": "❌ Não encontrada",
            "Confiança (%)": 0.0,
            "Original": src_label,
            "Correspondência no Destino": "—",
            "target_id": "",
            "Link": f"https://open.spotify.com/search/{q_fallback}",
        }

    done_count = 0
    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = [pool.submit(_match_one, i, tr) for i, tr in enumerate(source_tracks)]
        for fut in as_completed(futs):
            idx, row = fut.result()
            results[idx] = row
            done_count += 1
            if progress_cb:
                progress_cb(done_count / total, f"[{done_count}/{len(source_tracks)}] A procurar no Spotify...")

    return [r for r in results if r is not None]


# ---------------------------------------------------------------------------
# 3. Injeção no Destino (Criar Nova Playlist ou Injetar numa Existente)
# ---------------------------------------------------------------------------

def inject_tracks_into_ytm(
    yt: YTMusic,
    video_ids: list[str],
    target_playlist_id: str | None = None,
    new_title: str = "Playlist Importada",
    privacy: str = "PRIVATE",
    skip_existing: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> tuple[str, int]:
    clean_ids = [v for v in video_ids if v]
    if target_playlist_id:
        pid = target_playlist_id
        if skip_existing:
            existing = yt.get_playlist(pid, limit=None)
            seen = {t.get("videoId") for t in (existing.get("tracks") or []) if t.get("videoId")}
            clean_ids = [v for v in dict.fromkeys(clean_ids) if v not in seen]
    else:
        safe_title = sanitize_playlist_title(new_title)
        created = yt.create_playlist(title=safe_title, description="Criada com YTM & Spotify Playlist Studio", privacy_status=privacy)
        if not isinstance(created, str):
            raise RuntimeError(f"Erro ao criar playlist no YouTube Music: {created}")
        pid = created
        clean_ids = list(dict.fromkeys(clean_ids))

    batches = chunked(clean_ids, BATCH_SIZE)
    added = 0
    for b_i, batch in enumerate(batches, start=1):
        if progress_cb:
            progress_cb(b_i / max(len(batches), 1), f"A injetar lote {b_i}/{len(batches)} no YouTube Music...")
        resp = yt.add_playlist_items(pid, batch, duplicates=not skip_existing)
        if is_api_success(resp):
            added += len(batch)
    if progress_cb:
        progress_cb(1.0, "Injeção concluída no YouTube Music!")
    return pid, added


def inject_tracks_into_spotify(
    sp: SpotifyWebClient | spotipy.Spotify,
    uris: list[str],
    target_playlist_id: str | None = None,
    new_title: str = "Playlist Importada",
    public: bool = False,
    skip_existing: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> tuple[str, int]:
    clean_uris = [u for u in uris if u]
    if target_playlist_id:
        pid = target_playlist_id
        if skip_existing:
            d = get_spotify_playlist_detail(sp, pid)
            seen = {t.get("uri") for t in d["tracks"] if t.get("uri")}
            clean_uris = [u for u in dict.fromkeys(clean_uris) if u not in seen]
    else:
        pid = _sp_create_playlist(
            sp,
            new_title.strip() or "Playlist Importada",
            description="Criada com Music Playlist Studio",
            public=public,
        )
        clean_uris = list(dict.fromkeys(clean_uris))

    batches = chunked(clean_uris, SPOTIFY_BATCH_SIZE)
    added = 0
    for b_i, batch in enumerate(batches, start=1):
        if progress_cb:
            progress_cb(b_i / max(len(batches), 1), f"A injetar lote {b_i}/{len(batches)} no Spotify...")
        _sp_add_items(sp, pid, batch)
        added += len(batch)
    if progress_cb:
        progress_cb(1.0, "Injeção concluída no Spotify!")
    return pid, added


# ---------------------------------------------------------------------------
# 4. Exportação Universal (.CSV, .M3U8, .TXT, .JSON)
# ---------------------------------------------------------------------------

def export_playlist_formats(playlist_title: str, tracks: list[dict[str, Any]]) -> dict[str, bytes]:
    """Gera representações prontas a descarregar em CSV, M3U8, TXT e JSON para qualquer playlist."""
    norm_rows: list[dict[str, Any]] = []
    for idx, t in enumerate(tracks, start=1):
        artists_str = t.get("artists_display") or format_artists(t)
        album_val = (t.get("album") or {}).get("name") if isinstance(t.get("album"), dict) else (t.get("album") or "")
        vid = t.get("videoId") or ""
        uri = t.get("uri") or ""
        dur_sec = int(t.get("duration_seconds") or 0)
        url = (
            f"https://music.youtube.com/watch?v={vid}"
            if vid
            else (f"https://open.spotify.com/track/{uri.split(':')[-1]}" if uri else "")
        )
        norm_rows.append(
            {
                "track_number": idx,
                "title": t.get("title") or "",
                "artists": artists_str,
                "album": album_val,
                "duration": t.get("duration") or "",
                "duration_seconds": dur_sec,
                "isrc": t.get("isrc") or "",
                "videoId": vid,
                "uri": uri,
                "url": url,
            }
        )

    # CSV (UTF-8 com BOM para Excel)
    csv_buf = io.StringIO()
    writer = csv.DictWriter(
        csv_buf,
        fieldnames=["track_number", "title", "artists", "album", "duration", "isrc", "videoId", "uri", "url"],
    )
    writer.writeheader()
    for r in norm_rows:
        writer.writerow({k: r[k] for k in writer.fieldnames})
    csv_bytes = csv_buf.getvalue().encode("utf-8-sig")

    # TXT ("Artista - Título")
    txt_lines = [f"{r['artists']} - {r['title']}" if r["artists"] else r["title"] for r in norm_rows]
    txt_bytes = ("\n".join(txt_lines) + "\n").encode("utf-8")

    # M3U8
    m3u_lines = ["#EXTM3U", f"#PLAYLIST:{playlist_title}"]
    for r in norm_rows:
        sec = r["duration_seconds"] if r["duration_seconds"] > 0 else -1
        m3u_lines.append(f"#EXTINF:{sec},{r['artists']} - {r['title']}")
        m3u_lines.append(r["url"] or f"{r['artists']} - {r['title']}.mp3")
    m3u_bytes = ("\n".join(m3u_lines) + "\n").encode("utf-8")

    # JSON
    json_payload = {
        "title": playlist_title,
        "track_count": len(norm_rows),
        "tracks": norm_rows,
    }
    json_bytes = json.dumps(json_payload, ensure_ascii=False, indent=2).encode("utf-8")

    return {
        "csv": csv_bytes,
        "txt": txt_bytes,
        "m3u8": m3u_bytes,
        "json": json_bytes,
    }
