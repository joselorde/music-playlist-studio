#!/usr/bin/env python3
"""
restore_ytm.py — Restaura uma playlist no YouTube Music a partir de um ficheiro JSON de backup
gerado pelo clean_ytm.py.
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

from ytmusicapi import YTMusic

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_AUTH_FILE = PROJECT_ROOT / "browser.json"
BATCH_SIZE = 50
VALID_PRIVACY = {"PRIVATE", "PUBLIC", "UNLISTED"}


def normalize_name(name: str | None) -> str:
    if not name:
        return ""
    return unicodedata.normalize("NFC", name).strip().lower()


def sanitize_playlist_title(title: str) -> str:
    """Remove caracteres inválidos ('<' e '>') rejeitados pelo YouTube Music ao criar playlists."""
    sanitized = title.replace("<", "(").replace(">", ")").strip()
    return sanitized or "Playlist Restaurada"


def chunked(seq: list[str], size: int = BATCH_SIZE) -> list[list[str]]:
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def is_api_success(response: Any) -> bool:
    if isinstance(response, str):
        return "SUCCEEDED" in response.upper()
    if isinstance(response, dict):
        return "SUCCEEDED" in str(response.get("status", "")).upper()
    return False


def init_ytmusic(auth_path: Path) -> YTMusic:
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
        sys.exit(1)


def load_backup(backup_path: Path) -> list[dict[str, Any]]:
    if not backup_path.is_file():
        print(f"[ERRO] Ficheiro de backup não encontrado: {backup_path}", file=sys.stderr)
        sys.exit(1)

    try:
        with backup_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        print(f"[ERRO] Não foi possível ler o ficheiro JSON '{backup_path}': {exc}", file=sys.stderr)
        sys.exit(1)

    if isinstance(data, dict) and isinstance(data.get("playlists"), list):
        return data["playlists"]
    if isinstance(data, list):
        return data

    print("[ERRO] Formato de backup inválido: chave 'playlists' não encontrada.", file=sys.stderr)
    sys.exit(1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recria uma playlist no YouTube Music a partir de um ficheiro JSON de backup."
    )
    parser.add_argument(
        "backup_file",
        type=Path,
        help="Caminho para o ficheiro backup_ytm_<timestamp>.json.",
    )
    parser.add_argument(
        "playlist_name",
        type=str,
        nargs="?",
        default=None,
        help="Nome da playlist a restaurar (ignora maiúsculas/espaços extra).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="Lista todas as playlists disponíveis no ficheiro de backup e termina.",
    )
    parser.add_argument(
        "--playlist-id",
        type=str,
        default=None,
        help="Restaura apenas a playlist com este playlistId específico (útil quando há homónimas no backup).",
    )
    parser.add_argument(
        "--merge",
        action="store_true",
        help="Se existirem várias playlists com o mesmo nome no backup, recria-as fundidas numa única playlist.",
    )
    parser.add_argument(
        "--new-name",
        type=str,
        default=None,
        help="Título personalizado para a playlist recriada no YouTube Music.",
    )
    parser.add_argument(
        "--privacy",
        type=str.upper,
        choices=sorted(VALID_PRIVACY),
        default=None,
        help="Privacidade da playlist recriada (PRIVATE, PUBLIC ou UNLISTED).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Mostra o que seria restaurado sem criar playlists no YouTube Music.",
    )
    parser.add_argument(
        "--auth",
        type=Path,
        default=DEFAULT_AUTH_FILE,
        help="Caminho para o ficheiro browser.json (predefinido: ./browser.json).",
    )
    return parser.parse_args()


def recreate_single_playlist(
    yt: YTMusic | None,
    title: str,
    description: str,
    privacy: str,
    video_ids: list[str],
    dry_run: bool = False,
) -> None:
    safe_title = sanitize_playlist_title(title)
    privacy_status = privacy.upper() if privacy and privacy.upper() in VALID_PRIVACY else "PRIVATE"

    print(f"\nPlaylist a recriar: \"{safe_title}\"")
    print(f"  Privacidade : {privacy_status}")
    print(f"  Faixas      : {len(video_ids)} com videoId válido")

    if dry_run:
        print("  [DRY-RUN] Simulação concluída — playlist não foi criada.")
        return

    assert yt is not None
    new_playlist_id = yt.create_playlist(
        title=safe_title,
        description=description or "",
        privacy_status=privacy_status,
    )
    if not isinstance(new_playlist_id, str):
        print(f"  [ERRO] Falha ao criar playlist \"{safe_title}\": {new_playlist_id}", file=sys.stderr)
        sys.exit(1)

    print(f"  [OK] Playlist criada com novo ID: {new_playlist_id}")

    if not video_ids:
        print("  [INFO] A playlist não continha faixas para adicionar.")
        return

    batches = chunked(video_ids, BATCH_SIZE)
    added_total = 0
    for b_idx, batch in enumerate(batches, start=1):
        print(f"  A adicionar lote {b_idx}/{len(batches)} ({len(batch)} faixas)...")
        resp = yt.add_playlist_items(new_playlist_id, batch, duplicates=True)
        if is_api_success(resp):
            added_total += len(batch)
        else:
            print(f"  [AVISO] Resposta inesperada no lote {b_idx}/{len(batches)}: {resp}", file=sys.stderr)

    print(f"  [CONCLUÍDO] Restauradas {added_total}/{len(video_ids)} faixas em \"{safe_title}\" ({new_playlist_id}).")


def main() -> None:
    args = parse_args()
    playlists = load_backup(args.backup_file)

    if args.list or (not args.playlist_name and not args.playlist_id):
        print(f"Playlists encontradas em '{args.backup_file}' ({len(playlists)} total):\n")
        for idx, pl in enumerate(playlists, start=1):
            title = pl.get("title") or "Sem Título"
            pid = pl.get("playlistId") or "?"
            t_count = len(pl.get("tracks") or [])
            privacy = pl.get("privacy") or "PRIVATE"
            print(f"  {idx:3d}. \"{title}\" | {t_count:4d} faixas | {privacy:8s} | ID: {pid}")
        if not args.list:
            print("\nIndica o nome da playlist (ou --playlist-id) para restaurar.")
        return

    # Filtrar playlists correspondentes
    matches: list[dict[str, Any]] = []
    target_norm = normalize_name(args.playlist_name) if args.playlist_name else None

    for pl in playlists:
        if args.playlist_id and pl.get("playlistId") != args.playlist_id:
            continue
        if target_norm is not None and normalize_name(pl.get("title")) != target_norm:
            continue
        matches.append(pl)

    if not matches:
        criteria = f'nome "{args.playlist_name}"' if args.playlist_name else f'ID "{args.playlist_id}"'
        print(f"[ERRO] Nenhuma playlist encontrada no backup com {criteria}.", file=sys.stderr)
        print("Dica: usa --list para ver os nomes exatos disponíveis no ficheiro de backup.", file=sys.stderr)
        sys.exit(1)

    yt = None if args.dry_run else init_ytmusic(args.auth)

    if len(matches) > 1 and args.merge:
        print(f"Encontradas {len(matches)} playlists com o mesmo nome no backup — a restaurar fundidas (--merge)...")
        seen_vids: set[str] = set()
        merged_vids: list[str] = []
        for pl in matches:
            for tr in pl.get("tracks") or []:
                vid = tr.get("videoId")
                if vid and vid not in seen_vids:
                    seen_vids.add(vid)
                    merged_vids.append(vid)

        base = matches[0]
        target_title = args.new_name or base.get("title") or args.playlist_name or "Playlist Restaurada"
        target_privacy = args.privacy or base.get("privacy") or "PRIVATE"
        recreate_single_playlist(
            yt=yt,
            title=target_title,
            description=base.get("description") or "",
            privacy=target_privacy,
            video_ids=merged_vids,
            dry_run=args.dry_run,
        )
        return

    if len(matches) > 1:
        print(
            f"[INFO] Encontradas {len(matches)} playlists com esse nome no backup. "
            "Serão recriadas individualmente (usa --merge para juntar numa só ou --playlist-id para escolher uma)."
        )

    for idx, pl in enumerate(matches, start=1):
        tracks = pl.get("tracks") or []
        video_ids = [tr["videoId"] for tr in tracks if tr.get("videoId")]
        missing_vid = len(tracks) - len(video_ids)
        if missing_vid > 0:
            print(f"[AVISO] {missing_vid} faixa(s) sem videoId não podem ser adicionadas.")

        base_title = args.new_name or pl.get("title") or "Playlist Restaurada"
        if len(matches) > 1 and args.new_name:
            base_title = f"{args.new_name} ({idx})"

        target_privacy = args.privacy or pl.get("privacy") or "PRIVATE"
        recreate_single_playlist(
            yt=yt,
            title=base_title,
            description=pl.get("description") or "",
            privacy=target_privacy,
            video_ids=video_ids,
            dry_run=args.dry_run,
        )


if __name__ == "__main__":
    main()
