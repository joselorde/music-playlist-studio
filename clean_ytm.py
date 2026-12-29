#!/usr/bin/env python3
"""
clean_ytm.py — Funde playlists com o mesmo nome e remove músicas duplicadas no YouTube Music.

Por defeito corre em modo --dry-run (não faz alterações na conta).
Usa --apply para guardar um backup completo e aplicar as alterações.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from ytmusicapi import YTMusic

# Garante suporte UTF-8 no terminal do Windows (evita UnicodeEncodeError com emojis/acentos)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_AUTH_FILE = PROJECT_ROOT / "browser.json"
BATCH_SIZE = 50
KEEP_MERGED_PREFIX = "[APAGAR] "

# Playlists automáticas ou de sistema do YouTube Music que devem ser ignoradas
SYSTEM_PLAYLIST_IDS = {
    "LM",    # Liked Music (Músicas de que gostei)
    "SE",    # Saved Episodes (Episódios para mais tarde)
    "RDPN",  # New Episodes (Novos episódios)
    "SS",    # Sound Search
}
SYSTEM_PLAYLIST_PREFIXES = (
    "RDCLAK",
    "RDAMPL",
    "RDTMAK",
    "VLRD",
)


def normalize_playlist_name(name: str | None) -> str:
    """Normaliza o nome da playlist (NFC, minúsculas e sem espaços no início/fim)."""
    if not name:
        return ""
    return unicodedata.normalize("NFC", name).strip().lower()


def normalize_fuzzy_token(text: str | None) -> str:
    """Normaliza título ou artista para comparação --fuzzy."""
    if not text:
        return ""
    # Decompõe acentos (NFKD), remove marcas diacríticas, passa a minúsculas e colapsa espaços
    decomposed = unicodedata.normalize("NFKD", text)
    stripped_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"\s+", " ", stripped_accents.strip().lower())
    return cleaned


def extract_artists_names(track: dict[str, Any]) -> list[str]:
    """Extrai a lista de nomes dos artistas de uma faixa."""
    artists = track.get("artists")
    if not artists or not isinstance(artists, list):
        return []
    names: list[str] = []
    for artist in artists:
        if isinstance(artist, dict) and artist.get("name"):
            names.append(str(artist["name"]).strip())
        elif isinstance(artist, str) and artist.strip():
            names.append(artist.strip())
    return names


def format_artists(track: dict[str, Any]) -> str:
    """Formata os artistas de uma faixa numa string legível."""
    names = extract_artists_names(track)
    return ", ".join(names) if names else "Artista desconhecido"


def get_fuzzy_key(track: dict[str, Any]) -> tuple[str, str] | None:
    """Gera chave (título_normalizado, artista_normalizado) para comparação --fuzzy."""
    title_norm = normalize_fuzzy_token(track.get("title"))
    if not title_norm:
        return None
    artist_names = [normalize_fuzzy_token(a) for a in extract_artists_names(track) if normalize_fuzzy_token(a)]
    artists_norm = "|".join(sorted(artist_names))
    return (title_norm, artists_norm)


def is_system_playlist(playlist: dict[str, Any]) -> bool:
    """Verifica se uma playlist pertence às playlists de sistema/automáticas do YTM."""
    pid = str(playlist.get("playlistId") or "").strip()
    if not pid:
        return True
    if pid.startswith("VL"):
        pid_clean = pid[2:]
    else:
        pid_clean = pid

    if pid in SYSTEM_PLAYLIST_IDS or pid_clean in SYSTEM_PLAYLIST_IDS:
        return True
    if pid.startswith(SYSTEM_PLAYLIST_PREFIXES) or pid_clean.startswith(SYSTEM_PLAYLIST_PREFIXES):
        return True
    return False


def is_api_success(response: Any) -> bool:
    """Valida se uma resposta de escrita do ytmusicapi indica sucesso."""
    if isinstance(response, str):
        return "SUCCEEDED" in response.upper()
    if isinstance(response, dict):
        status = str(response.get("status", "")).upper()
        return "SUCCEEDED" in status
    return False


def chunked(seq: list[Any], size: int = BATCH_SIZE) -> list[list[Any]]:
    """Divide uma lista em lotes de tamanho máximo `size`."""
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def init_ytmusic(auth_path: Path) -> YTMusic:
    """Inicializa cliente autenticado YTMusic a partir de browser.json."""
    if not auth_path.is_file():
        print(f"[ERRO] Ficheiro de credenciais não encontrado: {auth_path}", file=sys.stderr)
        print(
            "\nPara autenticar a tua conta do YouTube Music, corre primeiro na raiz do projeto:\n"
            "  ytmusicapi browser\n"
            "  (ou no Windows venv: .\\venv\\Scripts\\ytmusicapi.exe browser)\n",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        return YTMusic(str(auth_path))
    except Exception as exc:
        print(f"[ERRO] Falha ao inicializar YTMusic com '{auth_path}': {exc}", file=sys.stderr)
        print("Verifica se o ficheiro browser.json é válido ou volta a correr: ytmusicapi browser", file=sys.stderr)
        sys.exit(1)


def fetch_library_playlists(yt: YTMusic) -> list[dict[str, Any]]:
    """Obtém todas as playlists da biblioteca, filtrando as de sistema."""
    print("A carregar lista de playlists da biblioteca...")
    raw_playlists = yt.get_library_playlists(limit=None) or []

    usable_playlists: list[dict[str, Any]] = []
    ignored_system = 0
    for pl in raw_playlists:
        if is_system_playlist(pl):
            ignored_system += 1
            continue
        if not pl.get("title"):
            continue
        usable_playlists.append(pl)

    print(
        f"Encontradas {len(usable_playlists)} playlists na biblioteca "
        f"({ignored_system} playlists de sistema ignoradas)."
    )
    return usable_playlists


def serialize_track_for_backup(track: dict[str, Any]) -> dict[str, Any]:
    """Extrai os campos essenciais de uma faixa para guardar no backup."""
    album = track.get("album")
    album_name = album.get("name") if isinstance(album, dict) else (str(album) if album else None)
    return {
        "title": track.get("title"),
        "artists": track.get("artists") or [],
        "artists_display": format_artists(track),
        "videoId": track.get("videoId"),
        "setVideoId": track.get("setVideoId"),
        "album": album_name,
        "duration": track.get("duration"),
        "isAvailable": track.get("isAvailable", True),
    }


def create_full_backup(
    yt: YTMusic,
    library_playlists: list[dict[str, Any]],
    output_dir: Path = PROJECT_ROOT,
) -> tuple[Path, Path, dict[str, dict[str, Any]]]:
    """
    Lê todas as playlists e respetivas faixas da biblioteca e guarda:
      - backup_ytm_<timestamp>.json (completo, compatível com restore_ytm.py)
      - backup_ytm_<timestamp>.csv  (cópia legível em tabela)

    Devolve (json_path, csv_path, cache_playlists_detalhadas_por_id).
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"backup_ytm_{timestamp}.json"
    csv_path = output_dir / f"backup_ytm_{timestamp}.csv"

    print(f"\nA criar backup completo de {len(library_playlists)} playlists...")
    loaded_details: dict[str, dict[str, Any]] = {}
    backup_playlists: list[dict[str, Any]] = []
    total_tracks = 0

    for idx, pl_summary in enumerate(library_playlists, start=1):
        pid = pl_summary["playlistId"]
        title = pl_summary.get("title") or "Sem Título"
        print(f"  [{idx}/{len(library_playlists)}] A ler '{title}' ({pid})...")
        detail = yt.get_playlist(pid, limit=None)
        loaded_details[pid] = detail

        tracks = detail.get("tracks") or []
        serialized_tracks = [serialize_track_for_backup(t) for t in tracks]
        total_tracks += len(serialized_tracks)

        backup_playlists.append(
            {
                "playlistId": pid,
                "title": detail.get("title") or title,
                "description": detail.get("description") or "",
                "privacy": detail.get("privacy") or "PRIVATE",
                "owned": detail.get("owned", pl_summary.get("owned", True)),
                "track_count": len(serialized_tracks),
                "tracks": serialized_tracks,
            }
        )

    backup_payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "total_playlists": len(backup_playlists),
        "total_tracks": total_tracks,
        "playlists": backup_playlists,
    }

    with json_path.open("w", encoding="utf-8") as f_json:
        json.dump(backup_payload, f_json, ensure_ascii=False, indent=2)

    # Cópia legível em CSV (UTF-8 com BOM para abrir diretamente no Excel/Windows com acentos corretos)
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

    print(f"[OK] Backup JSON guardado em: {json_path}")
    print(f"[OK] Cópia legível CSV guardada em: {csv_path}")
    print(f"     Total salvaguardado: {len(backup_playlists)} playlists, {total_tracks} faixas.\n")
    return json_path, csv_path, loaded_details


def find_duplicates_in_tracks(
    tracks: list[dict[str, Any]],
    fuzzy: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """
    Identifica faixas repetidas mantendo a primeira ocorrência.
    Devolve:
      - lista de dicionários {"videoId": ..., "setVideoId": ..., "_title": ..., "_artists": ...} prontos a remover
      - contagem de duplicados que não têm setVideoId/videoId (ex.: playlists não editáveis)
    """
    seen_video_ids: set[str] = set()
    seen_fuzzy_keys: set[tuple[str, str]] = set()
    duplicates_to_remove: list[dict[str, Any]] = []
    unremovable_duplicates = 0

    for track in tracks:
        vid = track.get("videoId")
        fkey = get_fuzzy_key(track) if fuzzy else None

        is_dup = False
        if vid and vid in seen_video_ids:
            is_dup = True
        elif fuzzy and fkey and fkey in seen_fuzzy_keys:
            is_dup = True

        if is_dup:
            set_vid = track.get("setVideoId")
            if vid and set_vid:
                duplicates_to_remove.append(
                    {
                        "videoId": vid,
                        "setVideoId": set_vid,
                        "_title": track.get("title") or "Sem título",
                        "_artists": format_artists(track),
                    }
                )
            else:
                unremovable_duplicates += 1
        else:
            if vid:
                seen_video_ids.add(vid)
            if fuzzy and fkey:
                seen_fuzzy_keys.add(fkey)

    return duplicates_to_remove, unremovable_duplicates


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Funde playlists com o mesmo nome e remove músicas duplicadas no YouTube Music."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Simula todas as operações e imprime relatório detalhado sem alterar nada (modo predefinido).",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Guarda backup completo e aplica a fusão e limpeza de duplicados no YouTube Music.",
    )
    mode_group.add_argument(
        "--backup-only",
        action="store_true",
        help="Faz apenas backup completo (JSON + CSV) de todas as playlists e faixas e termina.",
    )

    parser.add_argument(
        "--fuzzy",
        action="store_true",
        help="Compara faixas também por título + artista normalizados (além de videoId).",
    )
    parser.add_argument(
        "--playlist",
        type=str,
        default=None,
        help='Processa apenas as playlists cujo nome corresponda a "Nome" (ignora maiúsculas/espaços extra).',
    )
    parser.add_argument(
        "--keep-merged",
        action="store_true",
        help=f'Não apaga as playlists secundárias após fusão; apenas as renomeia com o prefixo "{KEEP_MERGED_PREFIX}".',
    )
    parser.add_argument(
        "--auth",
        type=Path,
        default=DEFAULT_AUTH_FILE,
        help="Caminho para o ficheiro browser.json (predefinido: ./browser.json).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    yt = init_ytmusic(args.auth)

    library_playlists = fetch_library_playlists(yt)

    # 1. Modo --backup-only: faz backup completo e termina imediatamente
    if args.backup_only:
        create_full_backup(yt, library_playlists)
        print("Modo --backup-only concluído. Nenhuma alteração foi efetuada.")
        return

    apply_changes = bool(args.apply)
    mode_label = "APPLY (alterações reais ativas)" if apply_changes else "DRY-RUN (simulação, sem alterações)"
    print("=" * 72)
    print(f"Modo de execução : {mode_label}")
    print(f"Comparação fuzzy : {'Ativa (videoId + título/artista)' if args.fuzzy else 'Inativa (apenas videoId)'}")
    if args.playlist:
        print(f"Filtro playlist  : \"{args.playlist}\"")
    if args.keep_merged:
        print(f"Pós-fusão        : Manter secundárias com prefixo \"{KEEP_MERGED_PREFIX}\"")
    print("=" * 72)

    # Ignorar playlists já marcadas anteriormente com [APAGAR] (exceto se o utilizador pedir explicitamente esse nome)
    target_norm = normalize_playlist_name(args.playlist) if args.playlist else None
    candidate_playlists: list[dict[str, Any]] = []
    skipped_marked = 0
    skipped_unowned = 0

    for pl in library_playlists:
        title = str(pl.get("title") or "")
        norm_name = normalize_playlist_name(title)

        if target_norm is not None and norm_name != target_norm:
            continue

        if title.upper().startswith(KEEP_MERGED_PREFIX) and target_norm != norm_name:
            skipped_marked += 1
            continue

        if pl.get("owned") is False:
            skipped_unowned += 1
            continue

        candidate_playlists.append(pl)

    if skipped_marked:
        print(f"[INFO] Ignoradas {skipped_marked} playlists já marcadas com '{KEEP_MERGED_PREFIX}'.")
    if skipped_unowned:
        print(f"[INFO] Ignoradas {skipped_unowned} playlists de terceiros (não editáveis).")

    if not candidate_playlists:
        if args.playlist:
            print(f"\nNenhuma playlist editável encontrada com o nome \"{args.playlist}\".")
        else:
            print("\nNenhuma playlist editável encontrada para processar.")
        return

    # Em modo --apply, cria obrigatoriamente backup completo ANTES de qualquer alteração
    cached_details: dict[str, dict[str, Any]] = {}
    if apply_changes:
        _, _, cached_details = create_full_backup(yt, library_playlists)

    def get_playlist_cached_or_fetch(playlist_id: str, force_refresh: bool = False) -> dict[str, Any]:
        if not force_refresh and playlist_id in cached_details:
            return cached_details[playlist_id]
        detail = yt.get_playlist(playlist_id, limit=None)
        cached_details[playlist_id] = detail
        return detail

    # 2. Agrupar playlists pelo nome normalizado
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pl in candidate_playlists:
        norm = normalize_playlist_name(pl.get("title"))
        groups[norm].append(pl)

    merge_groups = {k: v for k, v in groups.items() if len(v) >= 2}
    single_groups = {k: v[0] for k, v in groups.items() if len(v) == 1}

    # Contadores para o relatório final
    stats = {
        "groups_merged": 0,
        "tracks_moved": 0,
        "secondary_deleted": 0,
        "secondary_renamed": 0,
        "playlists_deduped": 0,
        "duplicates_removed": 0,
        "errors": 0,
    }

    # Playlists que deverão passar pela limpeza de duplicados (passo 4)
    playlists_for_dedup: list[tuple[str, str]] = []  # (playlistId, title)

    # 3. Lógica de fusão para grupos com 2 ou mais playlists com o mesmo nome
    if merge_groups:
        print(f"\n--- FASE 1: FUSÃO DE PLAYLISTS COM O MESMO NOME ({len(merge_groups)} grupo(s)) ---")
    else:
        print("\n--- FASE 1: FUSÃO DE PLAYLISTS ---")
        print("Não existem playlists com nomes repetidos para fundir.")

    for norm_name, pl_list in sorted(merge_groups.items()):
        # Carregar todas as faixas de todas as playlists do grupo
        detailed_group: list[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []
        for pl_summary in pl_list:
            pid = pl_summary["playlistId"]
            detail = get_playlist_cached_or_fetch(pid, force_refresh=False)
            tracks = detail.get("tracks") or []
            detailed_group.append((pl_summary, detail, tracks))

        # Ignorar eventuais playlists não editáveis confirmadas no detalhe
        editable_group = [item for item in detailed_group if item[1].get("owned", True) is not False]
        if len(editable_group) < 2:
            for _, detail, _ in editable_group:
                playlists_for_dedup.append((detail["id"], detail.get("title") or norm_name))
            continue

        # Escolher como playlist principal a que tiver mais faixas
        editable_group.sort(key=lambda item: len(item[2]), reverse=True)
        main_summary, main_detail, main_tracks = editable_group[0]
        secondaries = editable_group[1:]

        main_id = main_summary["playlistId"]
        main_title = main_detail.get("title") or main_summary.get("title") or norm_name

        # Registar faixas já presentes na playlist principal
        seen_video_ids: set[str] = set()
        seen_fuzzy_keys: set[tuple[str, str]] = set()
        for tr in main_tracks:
            vid = tr.get("videoId")
            if vid:
                seen_video_ids.add(vid)
            if args.fuzzy:
                fk = get_fuzzy_key(tr)
                if fk:
                    seen_fuzzy_keys.add(fk)

        missing_tracks: list[dict[str, Any]] = []
        skipped_missing_vid = 0

        for sec_summary, sec_detail, sec_tracks in secondaries:
            for tr in sec_tracks:
                vid = tr.get("videoId")
                fk = get_fuzzy_key(tr) if args.fuzzy else None

                already_exists = False
                if vid and vid in seen_video_ids:
                    already_exists = True
                elif args.fuzzy and fk and fk in seen_fuzzy_keys:
                    already_exists = True

                if already_exists:
                    continue

                if not vid:
                    skipped_missing_vid += 1
                    continue

                missing_tracks.append(tr)
                seen_video_ids.add(vid)
                if args.fuzzy and fk:
                    seen_fuzzy_keys.add(fk)

        print(f"\nGrupo: \"{main_title}\" ({len(editable_group)} playlists)")
        print(f"  -> Playlist PRINCIPAL : \"{main_title}\" (ID: {main_id}) — {len(main_tracks)} faixas")
        for sec_summary, sec_detail, sec_tracks in secondaries:
            sec_id = sec_summary["playlistId"]
            sec_title = sec_detail.get("title") or sec_summary.get("title") or main_title
            action_desc = f'renomear para "{KEEP_MERGED_PREFIX}{sec_title}"' if args.keep_merged else "ELIMINAR"
            print(f"  -> Playlist SECUNDÁRIA: \"{sec_title}\" (ID: {sec_id}) — {len(sec_tracks)} faixas [{action_desc}]")

        print(f"  -> Faixas únicas a mover para a principal: {len(missing_tracks)}")
        if skipped_missing_vid:
            print(
                f"  [AVISO] {skipped_missing_vid} faixa(s) nas secundárias não têm videoId disponível "
                "e não podem ser copiadas via API."
            )

        for preview_tr in missing_tracks[:10]:
            print(f"       + {preview_tr.get('title')} — {format_artists(preview_tr)} ({preview_tr.get('videoId')})")
        if len(missing_tracks) > 10:
            print(f"       ... e mais {len(missing_tracks) - 10} faixa(s).")

        if apply_changes:
            all_batches_ok = True
            missing_video_ids = [tr["videoId"] for tr in missing_tracks]

            # 3.a) Adicionar faixas em falta em lotes de 50 com duplicates=False
            if missing_video_ids:
                batches = chunked(missing_video_ids, BATCH_SIZE)
                for b_idx, batch in enumerate(batches, start=1):
                    print(
                        f"  [APPLY] A adicionar lote {b_idx}/{len(batches)} "
                        f"({len(batch)} faixas) à playlist principal {main_id}..."
                    )
                    try:
                        resp = yt.add_playlist_items(main_id, batch, duplicates=False)
                        if not is_api_success(resp):
                            all_batches_ok = False
                            stats["errors"] += 1
                            print(
                                f"  [ERRO] Falha ao adicionar lote {b_idx}/{len(batches)} em {main_id}: {resp}",
                                file=sys.stderr,
                            )
                            break
                        stats["tracks_moved"] += len(batch)
                    except Exception as exc:
                        all_batches_ok = False
                        stats["errors"] += 1
                        print(
                            f"  [ERRO] Exceção ao adicionar lote {b_idx}/{len(batches)} em {main_id}: {exc}",
                            file=sys.stderr,
                        )
                        break

            # 3.b) Só depois de confirmar sucesso nas adições, apagar (ou renomear) secundárias
            if all_batches_ok and skipped_missing_vid == 0:
                stats["groups_merged"] += 1
                for sec_summary, sec_detail, _ in secondaries:
                    sec_id = sec_summary["playlistId"]
                    sec_title = sec_detail.get("title") or sec_summary.get("title") or main_title
                    try:
                        if args.keep_merged:
                            new_title = (
                                sec_title
                                if sec_title.upper().startswith(KEEP_MERGED_PREFIX)
                                else f"{KEEP_MERGED_PREFIX}{sec_title}"
                            )
                            resp = yt.edit_playlist(sec_id, title=new_title)
                            if is_api_success(resp):
                                stats["secondary_renamed"] += 1
                                print(f"  [APPLY] Playlist secundária renomeada para \"{new_title}\" ({sec_id}).")
                            else:
                                stats["errors"] += 1
                                print(f"  [ERRO] Não foi possível renomear playlist {sec_id}: {resp}", file=sys.stderr)
                        else:
                            resp = yt.delete_playlist(sec_id)
                            if is_api_success(resp) or resp:
                                stats["secondary_deleted"] += 1
                                print(f"  [APPLY] Playlist secundária eliminada: \"{sec_title}\" ({sec_id}).")
                            else:
                                stats["errors"] += 1
                                print(f"  [ERRO] Resposta inesperada ao apagar {sec_id}: {resp}", file=sys.stderr)
                    except Exception as exc:
                        stats["errors"] += 1
                        print(f"  [ERRO] Exceção ao processar playlist secundária {sec_id}: {exc}", file=sys.stderr)
            else:
                if skipped_missing_vid > 0 and all_batches_ok:
                    print(
                        "  [SEGURANÇA] As playlists secundárias deste grupo NÃO foram apagadas porque "
                        f"continham {skipped_missing_vid} faixa(s) sem videoId."
                    )
                else:
                    print(
                        "  [SEGURANÇA] As playlists secundárias deste grupo NÃO foram apagadas devido a erro "
                        "ao adicionar faixas à playlist principal."
                    )
        else:
            # Contabilizar simulação para o relatório final dry-run
            stats["groups_merged"] += 1
            stats["tracks_moved"] += len(missing_tracks)
            if args.keep_merged:
                stats["secondary_renamed"] += len(secondaries)
            else:
                stats["secondary_deleted"] += len(secondaries)

        playlists_for_dedup.append((main_id, main_title))

    # Adicionar também todas as playlists únicas (sem colisão de nome) para limpeza de duplicados
    for norm_name, pl_summary in sorted(single_groups.items()):
        playlists_for_dedup.append((pl_summary["playlistId"], pl_summary.get("title") or norm_name))

    # 4. Limpeza de músicas duplicadas em todas as playlists (incluindo a principal após fusão)
    print(f"\n--- FASE 2: LIMPEZA DE MÚSICAS DUPLICADAS ({len(playlists_for_dedup)} playlist(s)) ---")
    any_duplicates_found = False

    for pid, fallback_title in playlists_for_dedup:
        # Em modo --apply, volta sempre a ler as faixas da playlist para obter os setVideoId atualizados
        detail = get_playlist_cached_or_fetch(pid, force_refresh=apply_changes)
        if detail.get("owned", True) is False:
            continue

        pl_title = detail.get("title") or fallback_title
        tracks = detail.get("tracks") or []

        duplicates_to_remove, unremovable_count = find_duplicates_in_tracks(tracks, fuzzy=args.fuzzy)
        if not duplicates_to_remove and not unremovable_count:
            continue

        any_duplicates_found = True
        print(f"\nPlaylist: \"{pl_title}\" (ID: {pid}) — {len(tracks)} faixas")
        print(f"  -> Duplicados a remover: {len(duplicates_to_remove)}")
        if unremovable_count:
            print(f"  [AVISO] {unremovable_count} duplicado(s) ignorado(s) por falta de videoId/setVideoId.")

        for dup in duplicates_to_remove[:10]:
            print(f"       - {dup['_title']} — {dup['_artists']} (videoId: {dup['videoId']})")
        if len(duplicates_to_remove) > 10:
            print(f"       ... e mais {len(duplicates_to_remove) - 10} duplicado(s).")

        if not duplicates_to_remove:
            continue

        if apply_changes:
            # Garantir que cada item enviado contém obrigatoriamente videoId e setVideoId
            clean_items = [
                {"videoId": item["videoId"], "setVideoId": item["setVideoId"]}
                for item in duplicates_to_remove
                if item.get("videoId") and item.get("setVideoId")
            ]
            batches = chunked(clean_items, BATCH_SIZE)
            removed_in_playlist = 0

            for b_idx, batch in enumerate(batches, start=1):
                print(
                    f"  [APPLY] A remover lote {b_idx}/{len(batches)} "
                    f"({len(batch)} duplicados) da playlist \"{pl_title}\"..."
                )
                try:
                    resp = yt.remove_playlist_items(pid, batch)
                    if is_api_success(resp):
                        removed_in_playlist += len(batch)
                        stats["duplicates_removed"] += len(batch)
                    else:
                        stats["errors"] += 1
                        print(
                            f"  [ERRO] Falha ao remover lote {b_idx}/{len(batches)} em {pid}: {resp}",
                            file=sys.stderr,
                        )
                except Exception as exc:
                    stats["errors"] += 1
                    print(
                        f"  [ERRO] Exceção ao remover duplicados em {pid} (lote {b_idx}): {exc}",
                        file=sys.stderr,
                    )

            if removed_in_playlist > 0:
                stats["playlists_deduped"] += 1
        else:
            stats["playlists_deduped"] += 1
            stats["duplicates_removed"] += len(duplicates_to_remove)

    if not any_duplicates_found:
        print("Nenhuma música duplicada encontrada nas playlists analisadas.")

    # 5. Resumo final
    print("\n" + "=" * 72)
    if apply_changes:
        print("RELATÓRIO FINAL (ALTERAÇÕES APLICADAS)")
    else:
        print("RELATÓRIO FINAL (SIMULAÇÃO --dry-run — NADA FOI ALTERADO)")
    print("=" * 72)
    print(f"Grupos de playlists fundidos          : {stats['groups_merged']}")
    print(f"Faixas únicas movidas para principais : {stats['tracks_moved']}")
    if args.keep_merged:
        print(f"Playlists secundárias renomeadas      : {stats['secondary_renamed']}")
    else:
        print(f"Playlists secundárias eliminadas      : {stats['secondary_deleted']}")
    print(f"Playlists com duplicados limpos       : {stats['playlists_deduped']}")
    print(f"Músicas duplicadas removidas          : {stats['duplicates_removed']}")
    if apply_changes:
        print(f"Erros registados                      : {stats['errors']}")
    else:
        print("\nPara aplicar estas alterações (com backup automático prévio), corre com --apply.")
    print("=" * 72)


if __name__ == "__main__":
    main()
