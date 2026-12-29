#!/usr/bin/env python3
"""
app_ytm.py — Music Playlist Studio (YouTube Music & Spotify):
  - Gestão completa no YouTube Music (Login automático, Biblioteca, Fusão, Duplicados, Indisponíveis/Ordenar, Backups)
  - Gestão completa no Spotify (Login OAuth PKCE, Biblioteca, Fusão, Duplicados, Indisponíveis/Ordenar, Backups)
  - Transferência bidirecional YouTube Music ↔ Spotify (incluindo links públicos do Spotify sem login)
  - Injeção de playlists por ficheiro (.CSV, .M3U/.M3U8, .JSON, .TXT) ou lista colada ("Artista - Música")
  - Exportação universal em .CSV, .M3U8, .TXT e .JSON
"""

from __future__ import annotations

import json
import os
import re
import webbrowser
from collections import Counter
from typing import Any

import pandas as pd
import streamlit as st

from clean_ytm import (
    KEEP_MERGED_PREFIX,
    format_artists,
    normalize_playlist_name,
)
from spotify_service import (
    SPOTIFY_REDIRECT_URI,
    build_spotify_merge_plan,
    check_spotify_connection,
    execute_spotify_merge_plan,
    get_spotify_client,
    get_spotify_playlist_detail,
    import_spotify_from_firefox,
    launch_spotify_auto_login_window,
    list_spotify_backups,
    list_spotify_playlists,
    load_spotify_config,
    logout_spotify_session,
    remove_spotify_occurrences,
    reorder_spotify_playlist,
    restore_spotify_playlists,
    run_spotify_full_backup,
    save_spotify_client_id,
    scan_spotify_duplicates,
    scan_spotify_homonymous_plans,
    scan_spotify_unavailable,
    start_spotify_interactive_login,
)
from transfer_service import (
    export_playlist_formats,
    fetch_spotify_playlist_by_url_or_id,
    inject_tracks_into_spotify,
    inject_tracks_into_ytm,
    match_tracks_to_spotify,
    match_tracks_to_ytm,
    parse_tracks_from_csv_bytes,
    parse_tracks_from_json_bytes,
    parse_tracks_from_m3u_bytes,
    parse_tracks_from_text,
)
from ytm_service import (
    DATA_DIR,
    DEFAULT_AUTH_FILE,
    build_merge_plan_for_group,
    check_connection,
    detect_firefox_profiles,
    execute_merge_plan,
    get_yt_client,
    import_auth_from_firefox,
    launch_interactive_login_window,
    list_local_backups,
    list_user_playlists,
    logout_session,
    remove_specific_items_from_playlist,
    reorder_playlist_tracks,
    restore_playlist_from_backup_data,
    run_full_backup,
    save_browser_auth_from_text,
    scan_duplicates_across_playlists,
    scan_homonymous_merge_plans,
    scan_unavailable_tracks,
    sort_key_for_track,
)

st.set_page_config(
    page_title="Music Playlist Studio — YouTube Music & Spotify",
    page_icon="🎵",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    "<style>[data-testid='stAppDeployButton'] {display: none !important;}</style>",
    unsafe_allow_html=True,
)

YTM_LOGO_SVG = """<svg width="32" height="32" viewBox="0 0 48 48" style="vertical-align:middle;margin-right:10px" xmlns="http://www.w3.org/2000/svg">
  <circle cx="24" cy="24" r="22" fill="#FF0033"/>
  <circle cx="24" cy="24" r="14.5" fill="none" stroke="#FFFFFF" stroke-width="2.2"/>
  <polygon points="20,17 20,31 32,24" fill="#FFFFFF"/>
</svg>"""

SPOTIFY_LOGO_SVG = """<svg width="32" height="32" viewBox="0 0 48 48" style="vertical-align:middle;margin-right:10px" xmlns="http://www.w3.org/2000/svg">
  <circle cx="24" cy="24" r="22" fill="#1DB954"/>
  <path d="M34.2 21.3c-6.1-3.6-16.2-3.9-22-2.2-0.9 0.3-1.9-0.2-2.2-1.1-0.3-0.9 0.2-1.9 1.1-2.2 6.7-2 17.8-1.6 24.8 2.5 0.8 0.5 1.1 1.6 0.6 2.4-0.5 0.8-1.5 1.1-2.3 0.6z" fill="#0F0F0F"/>
  <path d="M33.1 27.1c-0.4 0.7-1.3 0.9-2 0.5-5.1-3.1-12.9-4-18.9-2.2-0.8 0.2-1.6-0.2-1.8-1-0.2-0.8 0.2-1.6 1-1.8 6.9-2.1 15.5-1.1 21.3 2.5 0.6 0.4 0.8 1.3 0.4 2z" fill="#0F0F0F"/>
  <path d="M31.2 32.6c-0.3 0.6-1.1 0.8-1.6 0.4-4.5-2.7-10.1-3.3-16.7-1.8-0.6 0.2-1.3-0.2-1.4-0.9-0.2-0.6 0.2-1.3 0.9-1.4 7.3-1.7 13.5-1 18.4 2 0.6 0.4 0.8 1.1 0.4 1.7z" fill="#0F0F0F"/>
</svg>"""

DUAL_BAR_HTML = """
<div style="height:5px;width:100%;border-radius:999px;margin:4px 0 16px 0;
background:linear-gradient(90deg,#FF0033 0%,#FF0033 45%,#1DB954 55%,#1DB954 100%);
box-shadow:0 0 14px rgba(255,0,51,0.35), 0 0 14px rgba(29,185,84,0.35);"></div>
"""


def inject_section_theme(mode: str) -> None:
    """Aplica cores dinâmicas: Vermelho no YouTube Music, Verde no Spotify e Gradiente Vermelho+Verde na Transferência."""
    if mode == "spotify":
        st.markdown(
            """
            <style>
            button[kind="primary"], [data-testid="stBaseButton-primary"] {
                background-color: #1DB954 !important;
                border-color: #1DB954 !important;
                color: #0B0B0B !important;
                font-weight: 700 !important;
            }
            button[kind="primary"]:hover, [data-testid="stBaseButton-primary"]:hover {
                background-color: #1ed760 !important;
                border-color: #1ed760 !important;
                color: #000000 !important;
            }
            [data-baseweb="tab-highlight"] {
                background-color: #1DB954 !important;
            }
            [data-baseweb="tab"][aria-selected="true"] p {
                color: #1DB954 !important;
                font-weight: 600 !important;
            }
            [data-testid="stProgressBar"] > div > div > div > div {
                background: linear-gradient(90deg, #1DB954, #1ed760) !important;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )
    elif mode == "transfer":
        st.markdown(
            """
            <style>
            button[kind="primary"], [data-testid="stBaseButton-primary"] {
                background: linear-gradient(90deg, #FF0033 0%, #1DB954 100%) !important;
                border: none !important;
                color: #FFFFFF !important;
                font-weight: 700 !important;
            }
            [data-baseweb="tab-highlight"] {
                background: linear-gradient(90deg, #FF0033 0%, #1DB954 100%) !important;
            }
            [data-testid="stProgressBar"] > div > div > div > div {
                background: linear-gradient(90deg, #FF0033 0%, #1DB954 100%) !important;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            """
            <style>
            [data-testid="stProgressBar"] > div > div > div > div {
                background: linear-gradient(90deg, #FF0033, #FF4D6D) !important;
            }
            </style>
            """,
            unsafe_allow_html=True,
        )


# ---------------------------------------------------------------------------
# Helpers de Cache em Memória da Sessão
# ---------------------------------------------------------------------------

def refresh_ytm_library(force: bool = False) -> list[dict[str, Any]]:
    if force or "library_playlists" not in st.session_state:
        yt = get_yt_client(DEFAULT_AUTH_FILE)
        st.session_state["library_playlists"] = list_user_playlists(yt, include_unowned=True)
    return st.session_state["library_playlists"]


def refresh_spotify_library(force: bool = False) -> list[dict[str, Any]]:
    if force or "sp_library_playlists" not in st.session_state:
        sp = get_spotify_client()
        st.session_state["sp_library_playlists"] = list_spotify_playlists(sp)
    return st.session_state["sp_library_playlists"]


def invalidate_ytm_caches() -> None:
    for k in ("library_playlists", "auto_merge_plans", "manual_merge_plan", "dup_findings", "unavail_rows"):
        st.session_state.pop(k, None)


def invalidate_spotify_caches() -> None:
    for k in ("sp_library_playlists", "sp_auto_merge_plans", "sp_manual_merge_plan", "sp_dup_findings", "sp_unavail_rows"):
        st.session_state.pop(k, None)


def slugify_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w\s-]", "", name or "playlist").strip()
    return re.sub(r"[\s]+", "_", cleaned) or "playlist"


def render_export_buttons_row(playlist_title: str, tracks: list[dict[str, Any]], key_prefix: str) -> None:
    """Mostra 4 botões de download instantâneo (.CSV, .M3U8, .TXT, .JSON)."""
    bundles = export_playlist_formats(playlist_title, tracks)
    slug = slugify_filename(playlist_title)
    c1, c2, c3, c4 = st.columns(4)
    c1.download_button(
        "⬇️ Exportar .CSV (Excel)",
        data=bundles["csv"],
        file_name=f"{slug}.csv",
        mime="text/csv",
        key=f"{key_prefix}_csv",
        width="stretch",
    )
    c2.download_button(
        "⬇️ Exportar .M3U8",
        data=bundles["m3u8"],
        file_name=f"{slug}.m3u8",
        mime="audio/x-mpegurl",
        key=f"{key_prefix}_m3u",
        width="stretch",
    )
    c3.download_button(
        "⬇️ Exportar .TXT",
        data=bundles["txt"],
        file_name=f"{slug}.txt",
        mime="text/plain",
        key=f"{key_prefix}_txt",
        width="stretch",
    )
    c4.download_button(
        "⬇️ Exportar .JSON",
        data=bundles["json"],
        file_name=f"{slug}.json",
        mime="application/json",
        key=f"{key_prefix}_json",
        width="stretch",
    )


# ===========================================================================
# SECÇÃO A: YOUTUBE MUSIC (Separadores existentes + Exportação rápida)
# ===========================================================================

def render_ytm_auth_tab(is_connected: bool, status_msg: str) -> None:
    if is_connected:
        st.subheader("🔑 Conta Ligada ao YouTube Music")
        st.success(f"✅ **{status_msg}** — A tua sessão está pronta a usar.")
        col_test, col_logout = st.columns(2)
        if col_test.button("🧪 Verificar Ligação Agora", width="stretch", key="ytm_test_btn"):
            ok, msg, count = check_connection(DEFAULT_AUTH_FILE)
            if ok:
                st.success(f"{msg} (amostra lida: {count} playlists)")
            else:
                st.error(msg)
        if col_logout.button("🚪 Terminar Sessão / Trocar de Conta YTM", width="stretch", key="ytm_logout_btn"):
            logout_session(DEFAULT_AUTH_FILE)
            invalidate_ytm_caches()
            st.rerun()
        st.divider()

    st.subheader("🔐 Iniciar Sessão no YouTube Music")
    st.markdown(
        "Escolhe uma das opções automáticas abaixo — **sem precisares de copiar código nem usar o terminal**."
    )

    has_firefox = len(detect_firefox_profiles()) > 0
    col_login, col_ff = st.columns(2)

    with col_login:
        with st.container(border=True):
            st.markdown("### 🌐 Chrome / Edge / Login Direto")
            st.markdown(
                "Abre a janela Chromium integrada do YouTube Music (guarda a tua sessão para sempre — "
                "**assim que entrares, a janela fecha-se sozinha** e carrega as playlists!)."
            )
            if st.button("🔐 Iniciar Sessão no YouTube Music", type="primary", width="stretch"):
                with st.spinner("Janela de login aberta — inicia sessão na janela que apareceu..."):
                    ok, msg = launch_interactive_login_window(DEFAULT_AUTH_FILE)
                if ok:
                    invalidate_ytm_caches()
                    st.success(f"🎉 {msg}")
                    st.rerun()
                else:
                    st.warning(msg)

    with col_ff:
        with st.container(border=True):
            st.markdown("### 🦊 Importar do Firefox (1 Clique)")
            if has_firefox:
                st.markdown(
                    "Detetámos o **Firefox** neste computador! Se já tiveres o YouTube Music com login feito no Firefox, "
                    "clica abaixo e entras **instantaneamente sem escrever password**."
                )
            else:
                st.markdown(
                    "Se usares o navegador Firefox com sessão iniciada no YouTube Music, podes importar a sessão num único clique."
                )
            if st.button(
                "⚡ Ligar Automaticamente pelo Firefox",
                type="secondary",
                width="stretch",
                disabled=not has_firefox,
            ):
                with st.spinner("A ler sessão ativa do Firefox..."):
                    ok, msg = import_auth_from_firefox(DEFAULT_AUTH_FILE)
                if ok:
                    invalidate_ytm_caches()
                    st.success(f"🎉 {msg}")
                    st.rerun()
                else:
                    st.error(msg)

    with st.expander("⚙️ Opções avançadas (importar browser.json ou colar headers manualmente)", expanded=False):
        uploaded = st.file_uploader("Importar um ficheiro `browser.json` existente:", type=["json"], key="ytm_upl")
        if uploaded is not None:
            try:
                save_browser_auth_from_text(uploaded.getvalue().decode("utf-8"), DEFAULT_AUTH_FILE)
                invalidate_ytm_caches()
                st.rerun()
            except Exception as exc:
                st.error(f"Ficheiro JSON inválido: {exc}")

        raw_headers = st.text_area("Ou colar Request Headers / Copy as cURL manualmente:", height=100)
        if st.button("💾 Guardar Headers Manuais"):
            try:
                save_browser_auth_from_text(raw_headers, DEFAULT_AUTH_FILE)
                invalidate_ytm_caches()
                st.rerun()
            except Exception as exc:
                st.error(f"Erro: {exc}")


def render_ytm_section(ytm_ok: bool, ytm_msg: str) -> None:
    inject_section_theme("ytm")
    st.markdown(
        f"<h1 style='margin-bottom:2px;display:flex;align-items:center'>{YTM_LOGO_SVG}<span>YouTube Music</span></h1>"
        + DUAL_BAR_HTML,
        unsafe_allow_html=True,
    )
    if not ytm_ok:
        t_auth, t_bkp = st.tabs(["🔑 1. Ligar Conta YouTube Music", "💾 Explorar Backups YTM"])
        with t_auth:
            render_ytm_auth_tab(ytm_ok, ytm_msg)
        with t_bkp:
            render_ytm_backups_tab(None, False)
        return

    playlists = refresh_ytm_library()
    tabs = st.tabs(
        [
            "📚 Biblioteca",
            "🔀 Fundir Playlists",
            "🧹 Limpar Duplicados",
            "🛠️ Indisponíveis & Ordenar",
            "💾 Backups & Restauro",
            "🔑 Conta YTM",
        ]
    )

    # 1. Biblioteca YTM
    with tabs[0]:
        editable = [p for p in playlists if p.get("owned", True) is not False]
        third_party = [p for p in playlists if p.get("owned", True) is False]
        norm_counts = Counter(
            normalize_playlist_name(p.get("title"))
            for p in editable
            if not str(p.get("title") or "").upper().startswith(KEEP_MERGED_PREFIX)
        )
        repeated_names = {n for n, c in norm_counts.items() if c >= 2}

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Playlists Editáveis", len(editable))
        m2.metric("Grupos com Mesmo Nome", len(repeated_names))
        m3.metric("Playlists de Terceiros", len(third_party))
        m4.metric("Backups YTM", len(list_local_backups()))

        q = st.text_input("🔎 Filtrar playlists:", placeholder="Ex.: Rock, Treino...", key="ytm_filter")
        rows = []
        for p in playlists:
            t = p.get("title") or "Sem título"
            if q and q.lower() not in t.lower():
                continue
            pid = p["playlistId"]
            owned = p.get("owned", True) is not False
            rows.append(
                {
                    "Título": t,
                    "Faixas": p.get("count") or "—",
                    "Editável": "Sim" if owned else "Não",
                    "Homónima?": "⚠️ Sim" if (owned and normalize_playlist_name(t) in repeated_names) else "Não",
                    "ID": pid,
                    "Abrir": f"https://music.youtube.com/playlist?list={pid}",
                }
            )
        st.dataframe(
            pd.DataFrame(rows),
            width="stretch",
            hide_index=True,
            column_config={"Abrir": st.column_config.LinkColumn("Abrir", display_text="🔗 Abrir no YTM")},
        )

        st.divider()
        st.markdown("#### 🎧 Inspecionar e Exportar Faixas")
        opts = {f"{p.get('title')} ({p.get('count') or '?'} faixas) [{p['playlistId']}]": p["playlistId"] for p in playlists}
        if opts:
            csel, cbtn = st.columns([3, 1])
            chosen = csel.selectbox("Escolhe uma playlist:", list(opts.keys()), key="ytm_insp_sel")
            if cbtn.button("📂 Carregar Faixas", width="stretch", key="ytm_insp_btn"):
                yt = get_yt_client(DEFAULT_AUTH_FILE)
                with st.spinner("A ler faixas..."):
                    st.session_state["inspected_playlist"] = yt.get_playlist(opts[chosen], limit=None)

            det = st.session_state.get("inspected_playlist")
            if det and str(opts[chosen]).endswith(str(det.get("id") or "")):
                trs = det.get("tracks") or []
                render_export_buttons_row(det.get("title") or "playlist_ytm", trs, "ytm_insp_exp")
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "#": i,
                                "Título": tr.get("title") or "—",
                                "Artistas": format_artists(tr),
                                "Álbum": (tr.get("album") or {}).get("name") if isinstance(tr.get("album"), dict) else (tr.get("album") or "—"),
                                "Duração": tr.get("duration") or "—",
                                "Disponível": "✅" if tr.get("isAvailable", True) else "❌",
                                "videoId": tr.get("videoId") or "—",
                            }
                            for i, tr in enumerate(trs, start=1)
                        ]
                    ),
                    width="stretch",
                    hide_index=True,
                )

    # 2. Fusão YTM
    with tabs[1]:
        editable = [p for p in playlists if p.get("owned", True) is not False]
        mode = st.radio(
            "Modo de fusão:",
            ["🤖 Automática — Mesmo nome", "🖐️ Manual — Escolher playlists"],
            horizontal=True,
            key="ytm_m_mode",
        )
        st.divider()
        if mode.startswith("🤖"):
            c1, c2, c3, c4 = st.columns(4)
            fuzzy = c1.checkbox("Comparação Fuzzy", value=True, key="ytm_af")
            keep_m = c2.checkbox(f'Renomear "{KEEP_MERGED_PREFIX}..."', value=False, key="ytm_ak")
            bkp_b = c3.checkbox("Backup antes de aplicar", value=True, key="ytm_ab")
            dedup_a = c4.checkbox("Limpar duplicados após", value=True, key="ytm_ad")

            if st.button("🔍 Analisar Homónimas (Simulação)", type="primary", key="ytm_scan_m"):
                yt = get_yt_client(DEFAULT_AUTH_FILE)
                prog = st.progress(0.0)
                st.session_state["auto_merge_plans"] = scan_homonymous_merge_plans(
                    yt, editable, fuzzy=fuzzy, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                )

            plans = st.session_state.get("auto_merge_plans")
            if plans is not None:
                if not plans:
                    st.info("🎉 Não há playlists editáveis com o mesmo nome no YouTube Music.")
                else:
                    sel_idx: list[int] = []
                    for idx, pln in enumerate(plans):
                        hdr = f"📁 \"{pln['main']['title']}\" — Principal: {pln['main']['track_count']} | +{len(pln['missing_tracks'])} faixas únicas"
                        with st.expander(hdr, expanded=True):
                            if st.checkbox("Incluir grupo", value=True, key=f"ytm_inc_{idx}"):
                                sel_idx.append(idx)
                            if pln["missing_tracks"]:
                                st.dataframe(pd.DataFrame(pln["missing_tracks"]), width="stretch", hide_index=True)
                    if st.button(f"✅ Aplicar Fusão ({len(sel_idx)} grupo(s))", type="primary", disabled=not sel_idx, key="ytm_exec_m"):
                        yt = get_yt_client(DEFAULT_AUTH_FILE)
                        prog = st.progress(0.0)
                        if bkp_b:
                            run_full_backup(yt, playlists, progress_cb=lambda p, m: prog.progress(p * 0.5, text=m))
                        added_t = 0
                        for s_i, p_i in enumerate(sel_idx, start=1):
                            prog.progress(0.5 + 0.5 * (s_i / len(sel_idx)), text="A fundir...")
                            r = execute_merge_plan(
                                yt, plans[p_i], secondary_action="rename" if keep_m else "delete", deduplicate_after=dedup_a, fuzzy=fuzzy
                            )
                            added_t += r["tracks_added"]
                        invalidate_ytm_caches()
                        st.success(f"Fusão concluída! Faixas adicionadas: **{added_t}**.")
        else:
            lbl_map = {f"{p.get('title')} ({p.get('count') or '?'} faixas) [{p['playlistId']}]": p for p in editable}
            chosen_l = st.multiselect("Escolhe 2 ou mais playlists:", list(lbl_map.keys()), key="ytm_man_sel")
            if len(chosen_l) >= 2:
                dest_m = st.radio("Destino:", ["Usar uma selecionada como principal", "Criar NOVA playlist"], horizontal=True, key="ytm_man_d")
                pref_id = None
                new_t = None
                if dest_m.startswith("Usar"):
                    pref_id = lbl_map[st.selectbox("Playlist principal:", chosen_l, key="ytm_man_p")]["playlistId"]
                else:
                    new_t = st.text_input("Nome da nova playlist:", value="Playlist Fundida", key="ytm_man_nt")
                mf = st.checkbox("Comparação Fuzzy", value=True, key="ytm_mf")
                sec_act = st.selectbox("Secundárias:", ["Manter intactas", f'Renomear com "{KEEP_MERGED_PREFIX}"', "Apagar"], key="ytm_ms")
                if st.button("🔍 Pré-visualizar Fusão Manual", key="ytm_mp_btn"):
                    yt = get_yt_client(DEFAULT_AUTH_FILE)
                    st.session_state["manual_merge_plan"] = build_merge_plan_for_group(
                        yt, [lbl_map[k]["playlistId"] for k in chosen_l], fuzzy=mf, preferred_main_id=pref_id
                    )
                mp = st.session_state.get("manual_merge_plan")
                if mp:
                    st.info(f"Base: **{mp['main']['title']}** + **{len(mp['missing_tracks'])}** faixas únicas.")
                    if st.button("✅ Executar Fusão Manual", type="primary", key="ytm_me_btn"):
                        yt = get_yt_client(DEFAULT_AUTH_FILE)
                        act_code = "keep" if sec_act.startswith("Manter") else ("rename" if sec_act.startswith("Renomear") else "delete")
                        r = execute_merge_plan(yt, mp, secondary_action=act_code, deduplicate_after=True, fuzzy=mf, create_new_title=new_t)
                        invalidate_ytm_caches()
                        st.success(f"Concluído em '{r['target_title']}' (+{r['tracks_added']} faixas)!")

    # 3. Duplicados YTM
    with tabs[2]:
        editable = [p for p in playlists if p.get("owned", True) is not False]
        c_sc, c_fz = st.columns([2, 1])
        sc = c_sc.radio("Âmbito:", ["Todas as playlists editáveis", "Escolher playlists"], horizontal=True, key="ytm_dsc")
        dfz = c_fz.checkbox("Comparação Fuzzy (título + artista)", value=False, key="ytm_dfz")
        targets = editable
        if sc.startswith("Escolher"):
            lmap = {f"{p.get('title')} [{p['playlistId']}]": p for p in editable}
            targets = [lmap[k] for k in st.multiselect("Playlists:", list(lmap.keys()), key="ytm_dsel")]

        if st.button("🔍 Procurar Duplicados", type="primary", disabled=not targets, key="ytm_dbtn"):
            yt = get_yt_client(DEFAULT_AUTH_FILE)
            prog = st.progress(0.0)
            st.session_state["dup_findings"] = scan_duplicates_across_playlists(
                yt, targets, fuzzy=dfz, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
            )
        fnds = st.session_state.get("dup_findings")
        if fnds is not None:
            if not fnds:
                st.success("🎉 Nenhuma música duplicada encontrada!")
            else:
                flat = [
                    {
                        "Remover": True,
                        "Playlist": f["title"],
                        "Título": d["_title"],
                        "Artistas": d["_artists"],
                        "videoId": d["videoId"],
                        "setVideoId": d["setVideoId"],
                        "playlistId": f["playlistId"],
                    }
                    for f in fnds
                    for d in f["duplicates"]
                ]
                ed = st.data_editor(
                    pd.DataFrame(flat),
                    width="stretch",
                    hide_index=True,
                    disabled=["Playlist", "Título", "Artistas", "videoId"],
                    column_config={"setVideoId": None, "playlistId": None},
                    key="ytm_ded",
                )
                sel = ed[ed["Remover"] == True]  # noqa: E712
                if st.button(f"🗑️ Remover {len(sel)} Duplicado(s)", type="primary", disabled=sel.empty, key="ytm_drm"):
                    yt = get_yt_client(DEFAULT_AUTH_FILE)
                    by_p: dict[str, list[dict[str, str]]] = {}
                    for _, r in sel.iterrows():
                        by_p.setdefault(str(r["playlistId"]), []).append({"videoId": str(r["videoId"]), "setVideoId": str(r["setVideoId"])})
                    rem_t = sum(remove_specific_items_from_playlist(yt, pid, it)[0] for pid, it in by_p.items())
                    invalidate_ytm_caches()
                    st.success(f"Removidos **{rem_t}** duplicados!")

    # 4. Indisponíveis & Ordenar YTM
    with tabs[3]:
        editable = [p for p in playlists if p.get("owned", True) is not False]
        tc = st.radio("Ferramenta:", ["👻 Músicas Indisponíveis", "🔤 Ordenar Faixas"], horizontal=True, key="ytm_tc")
        st.divider()
        if tc.startswith("👻"):
            if st.button("🔍 Procurar Indisponíveis", type="primary", key="ytm_ubtn"):
                yt = get_yt_client(DEFAULT_AUTH_FILE)
                prog = st.progress(0.0)
                st.session_state["unavail_rows"] = scan_unavailable_tracks(
                    yt, playlists, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                )
            urows = st.session_state.get("unavail_rows")
            if urows is not None:
                if not urows:
                    st.success("🎉 Todas as músicas estão disponíveis!")
                else:
                    dfu = pd.DataFrame(urows)
                    dfu.insert(0, "Remover", dfu["can_remove"])
                    edu = st.data_editor(
                        dfu,
                        width="stretch",
                        hide_index=True,
                        column_config={
                            "search_url": st.column_config.LinkColumn("Substituta", display_text="🔎 Procurar"),
                            "playlist_id": None,
                            "owned": None,
                            "setVideoId": None,
                            "can_remove": None,
                        },
                        key="ytm_ued",
                    )
                    rsel = edu[(edu["Remover"] == True) & (edu["can_remove"] == True)]  # noqa: E712
                    if st.button(f"🗑️ Remover {len(rsel)} Indisponível(eis)", type="primary", disabled=rsel.empty, key="ytm_urm"):
                        yt = get_yt_client(DEFAULT_AUTH_FILE)
                        byp: dict[str, list[dict[str, str]]] = {}
                        for _, r in rsel.iterrows():
                            byp.setdefault(str(r["playlist_id"]), []).append({"videoId": str(r["videoId"]), "setVideoId": str(r["setVideoId"])})
                        cnt = sum(remove_specific_items_from_playlist(yt, pid, it)[0] for pid, it in byp.items())
                        invalidate_ytm_caches()
                        st.success(f"Removidas **{cnt}** faixas indisponíveis!")
        else:
            if editable:
                pmap = {f"{p.get('title')} [{p['playlistId']}]": p for p in editable}
                c1, c2, c3 = st.columns([2, 2, 1])
                pl_pick = pmap[c1.selectbox("Playlist:", list(pmap.keys()), key="ytm_spl")]
                cmap = {"Artista → Título": "artist_title", "Título": "title", "Álbum": "album", "Duração": "duration"}
                crit = cmap[c2.selectbox("Critério:", list(cmap.keys()), key="ytm_scr")]
                desc = c3.selectbox("Ordem:", ["A → Z", "Z → A"], key="ytm_sdr").startswith("Z")
                if st.button("🔍 Pré-visualizar Ordem", key="ytm_sprev"):
                    yt = get_yt_client(DEFAULT_AUTH_FILE)
                    st.session_state["sort_detail"] = yt.get_playlist(pl_pick["playlistId"], limit=None)
                sd = st.session_state.get("sort_detail")
                if sd and sd.get("id") == pl_pick["playlistId"]:
                    orig = sd.get("tracks") or []
                    srt = sorted(orig, key=lambda x: sort_key_for_track(x, crit), reverse=desc)
                    st.dataframe(
                        pd.DataFrame(
                            [{"#": i + 1, "Nova Ordem": f"{format_artists(srt[i])} — {srt[i].get('title')}"} for i in range(len(srt))]
                        ),
                        width="stretch",
                        hide_index=True,
                    )
                    am = st.radio("Modo:", ["Ordenar na própria playlist", "Criar nova cópia ordenada"], horizontal=True, key="ytm_sam")
                    cname = st.text_input("Nome da cópia:", value=f"{sd.get('title')} (Ordenada)", key="ytm_scn") if am.startswith("Criar") else None
                    if st.button("✅ Aplicar Ordenação", type="primary", key="ytm_sapp"):
                        yt = get_yt_client(DEFAULT_AUTH_FILE)
                        prog = st.progress(0.0)
                        reorder_playlist_tracks(
                            yt, pl_pick["playlistId"], srt, mode="copy" if am.startswith("Criar") else "in_place",
                            copy_title=cname, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                        )
                        invalidate_ytm_caches()
                        st.success("🎉 Ordenação concluída!")

    with tabs[4]:
        render_ytm_backups_tab(playlists, True)
    with tabs[5]:
        render_ytm_auth_tab(ytm_ok, ytm_msg)


def render_ytm_backups_tab(playlists: list[dict[str, Any]] | None, is_connected: bool) -> None:
    st.subheader("💾 Backups & Restauro — YouTube Music")
    if is_connected and st.button("📦 Criar Backup Completo YTM (.json + .csv)", type="primary", key="ytm_bkp_now"):
        yt = get_yt_client(DEFAULT_AUTH_FILE)
        prog = st.progress(0.0)
        jp, cp, pay = run_full_backup(yt, playlists, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m))
        st.success(f"Backup guardado: `{jp.name}` ({pay['total_playlists']} playlists, {pay['total_tracks']} faixas)")

    bkps = list_local_backups()
    for i, b in enumerate(bkps):
        with st.container(border=True):
            ci, cj, cc = st.columns([3, 1, 1])
            ci.markdown(f"**`{b['filename']}`** — `{b['created_at']}` | **{b['total_playlists']}** playlists | **{b['total_tracks']}** faixas")
            cj.download_button("⬇️ JSON", data=b["json_path"].read_bytes(), file_name=b["filename"], key=f"ybj_{i}", width="stretch")
            if b["csv_path"]:
                cc.download_button("⬇️ CSV", data=b["csv_path"].read_bytes(), file_name=b["csv_path"].name, key=f"ybc_{i}", width="stretch")

    if bkps and is_connected:
        st.divider()
        bmap = {b["filename"]: b["json_path"] for b in bkps}
        picked_b = st.selectbox("Restaurar a partir do backup:", list(bmap.keys()), key="ytm_rb_sel")
        b_pls = json.loads(bmap[picked_b].read_text(encoding="utf-8")).get("playlists", [])
        pl_lbls = [f"{i+1}. {p.get('title')} ({len(p.get('tracks') or [])} faixas)" for i, p in enumerate(b_pls)]
        sel_l = st.multiselect("Playlists a restaurar:", pl_lbls, default=pl_lbls[:1], key="ytm_rpl")
        entries = [b_pls[pl_lbls.index(x)] for x in sel_l]
        if entries:
            ct = st.text_input("Título no YTM:", value=entries[0].get("title") or "Restaurada", key="ytm_rct")
            if st.button("♻️ Restaurar no YouTube Music", type="primary", key="ytm_rgo"):
                yt = get_yt_client(DEFAULT_AUTH_FILE)
                prog = st.progress(0.0)
                restore_playlist_from_backup_data(
                    yt, entries, merge_into_one=(len(entries) > 1), custom_title=ct,
                    progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                )
                invalidate_ytm_caches()
                st.success("🎉 Playlist restaurada com sucesso!")


# ===========================================================================
# SECÇÃO B: SPOTIFY (Gestão Completa)
# ===========================================================================

def render_spotify_auth_tab(sp_ok: bool, sp_msg: str) -> None:
    if sp_ok:
        st.subheader("🟢 Conta Ligada ao Spotify")
        st.success(f"✅ **{sp_msg}** — A tua sessão está pronta a usar.")
        col_t, col_l = st.columns(2)
        if col_t.button("🧪 Verificar Ligação Spotify", width="stretch", key="sp_test_btn"):
            ok, msg, _ = check_spotify_connection()
            if ok:
                st.success(msg)
            else:
                st.error(msg)
        if col_l.button("🚪 Terminar Sessão / Trocar de Conta Spotify", width="stretch", key="sp_logout"):
            logout_spotify_session()
            invalidate_spotify_caches()
            st.rerun()
        st.divider()

    st.subheader("🔐 Iniciar Sessão no Spotify")
    st.markdown(
        "Tal como no YouTube Music, escolhe uma das opções automáticas abaixo — **sem Client ID nem configurações técnicas**."
    )

    has_firefox = len(detect_firefox_profiles()) > 0
    col_login, col_ff = st.columns(2)

    with col_login:
        with st.container(border=True):
            st.markdown("### 🌐 Chrome / Edge / Login Direto")
            st.markdown(
                "Abre a janela Chromium integrada do Spotify. Se já tiveres feito login antes, **entra automaticamente em 2 segundos**; "
                "caso contrário fazes login e **a janela fecha-se sozinha**!"
            )
            if st.button("🟢 Iniciar Sessão no Spotify", type="primary", width="stretch", key="sp_auto_win"):
                with st.spinner("Janela de login do Spotify aberta — inicia sessão na janela que apareceu..."):
                    ok, msg = launch_spotify_auto_login_window()
                if ok:
                    invalidate_spotify_caches()
                    st.success(f"🎉 {msg}")
                    st.rerun()
                else:
                    st.warning(msg)

    with col_ff:
        with st.container(border=True):
            st.markdown("### 🦊 Importar do Firefox (1 Clique)")
            if has_firefox:
                st.markdown(
                    "Detetámos o **Firefox** neste computador! Se já tiveres o Spotify Web (`open.spotify.com`) com login feito no Firefox, "
                    "clica abaixo e entras **instantaneamente sem escrever password**."
                )
            else:
                st.markdown(
                    "Se usares o Firefox com sessão iniciada em `open.spotify.com`, podes importar a sessão num único clique."
                )
            if st.button(
                "⚡ Ligar Automaticamente pelo Firefox",
                type="secondary",
                width="stretch",
                disabled=not has_firefox,
                key="sp_auto_ff",
            ):
                with st.spinner("A importar sessão do Spotify a partir do Firefox..."):
                    ok, msg = import_spotify_from_firefox()
                if ok:
                    invalidate_spotify_caches()
                    st.success(f"🎉 {msg}")
                    st.rerun()
                else:
                    st.error(msg)

    st.write("")
    with st.expander("⚙️ Opções avançadas (usar Client ID próprio OAuth PKCE)", expanded=False):
        cfg = load_spotify_config()
        saved_cid = cfg.get("client_id", "")
        st.caption(f"Redirect URI para Spotify Developer Dashboard: `{SPOTIFY_REDIRECT_URI}`")
        if st.button("🌐 Abrir Spotify Developer Dashboard", key="sp_dev_dash"):
            webbrowser.open("https://developer.spotify.com/dashboard")
        cid_input = st.text_input("Client ID opcional:", value=saved_cid, key="sp_cid_adv")
        if st.button("💾 Autenticar via OAuth PKCE", disabled=not bool(cid_input.strip()), key="sp_pkce_btn"):
            try:
                save_spotify_client_id(cid_input)
                ok, msg = start_spotify_interactive_login()
                if ok:
                    invalidate_spotify_caches()
                    st.rerun()
                else:
                    st.error(msg)
            except Exception as exc:
                st.error(str(exc))


def render_spotify_section(sp_ok: bool, sp_msg: str) -> None:
    inject_section_theme("spotify")
    st.markdown(
        f"<h1 style='margin-bottom:2px;display:flex;align-items:center'>{SPOTIFY_LOGO_SVG}<span>Spotify</span></h1>"
        + DUAL_BAR_HTML,
        unsafe_allow_html=True,
    )
    if not sp_ok:
        t_auth, t_bkp = st.tabs(["🔑 1. Ligar Conta Spotify", "💾 Explorar Backups Spotify"])
        with t_auth:
            render_spotify_auth_tab(sp_ok, sp_msg)
        with t_bkp:
            render_spotify_backups_tab(None, False)
        return

    sp_playlists = refresh_spotify_library()
    tabs = st.tabs(
        [
            "📚 Biblioteca",
            "🔀 Fundir Playlists",
            "🧹 Limpar Duplicados",
            "🛠️ Indisponíveis & Ordenar",
            "💾 Backups & Restauro",
            "🔑 Conta Spotify",
        ]
    )

    # 1. Biblioteca Spotify
    with tabs[0]:
        editable = [p for p in sp_playlists if p.get("owned")]
        norm_counts = Counter(
            normalize_playlist_name(p.get("title"))
            for p in editable
            if not str(p.get("title") or "").upper().startswith(KEEP_MERGED_PREFIX)
        )
        rep = {n for n, c in norm_counts.items() if c >= 2}
        m1, m2, m3 = st.columns(3)
        m1.metric("Playlists Editáveis", len(editable))
        m2.metric("Grupos com Mesmo Nome", len(rep))
        m3.metric("Backups Spotify", len(list_spotify_backups()))

        q = st.text_input("🔎 Filtrar playlists Spotify:", key="sp_flt")
        rows = [
            {
                "Título": p["title"],
                "Faixas": p["count"],
                "Editável": "Sim" if p["owned"] else "Seguidor",
                "Homónima?": "⚠️ Sim" if (p["owned"] and normalize_playlist_name(p["title"]) in rep) else "Não",
                "ID": p["playlistId"],
                "Abrir": p["url"],
            }
            for p in sp_playlists
            if not q or q.lower() in p["title"].lower()
        ]
        st.dataframe(
            pd.DataFrame(rows),
            width="stretch",
            hide_index=True,
            column_config={"Abrir": st.column_config.LinkColumn("Abrir", display_text="🔗 Abrir no Spotify")},
        )

        st.divider()
        st.markdown("#### 🎧 Inspecionar e Exportar Faixas do Spotify")
        opts = {f"{p['title']} ({p['count']} faixas) [{p['playlistId']}]": p["playlistId"] for p in sp_playlists}
        if opts:
            cs, cb = st.columns([3, 1])
            ch = cs.selectbox("Playlist Spotify:", list(opts.keys()), key="sp_insp_s")
            if cb.button("📂 Carregar Faixas", width="stretch", key="sp_insp_b"):
                sp = get_spotify_client()
                with st.spinner("A carregar faixas do Spotify..."):
                    st.session_state["sp_inspected"] = get_spotify_playlist_detail(sp, opts[ch])
            det = st.session_state.get("sp_inspected")
            if det and det["id"] == opts[ch]:
                render_export_buttons_row(det["title"], det["tracks"], "sp_insp_exp")
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "#": i + 1,
                                "Título": t["title"],
                                "Artistas": t["artists_display"],
                                "Álbum": t["album"],
                                "Duração": t["duration"],
                                "ISRC": t["isrc"] or "—",
                                "Disponível": "✅" if t["isAvailable"] else "❌",
                            }
                            for i, t in enumerate(det["tracks"])
                        ]
                    ),
                    width="stretch",
                    hide_index=True,
                )

    # 2. Fusão Spotify
    with tabs[1]:
        editable = [p for p in sp_playlists if p.get("owned")]
        smode = st.radio("Modo:", ["🤖 Automática — Mesmo nome", "🖐️ Manual — Escolher playlists"], horizontal=True, key="sp_mm")
        st.divider()
        if smode.startswith("🤖"):
            c1, c2, c3, c4 = st.columns(4)
            fz = c1.checkbox("Comparação Fuzzy", value=True, key="sp_af")
            km = c2.checkbox(f'Renomear "{KEEP_MERGED_PREFIX}..."', value=False, key="sp_ak")
            bk = c3.checkbox("Backup antes", value=True, key="sp_ab")
            dd = c4.checkbox("Limpar duplicados após", value=True, key="sp_ad")

            if st.button("🔍 Analisar Homónimas no Spotify", type="primary", key="sp_scan_m"):
                sp = get_spotify_client()
                prog = st.progress(0.0)
                st.session_state["sp_auto_merge_plans"] = scan_spotify_homonymous_plans(
                    sp, editable, fuzzy=fz, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                )
            plans = st.session_state.get("sp_auto_merge_plans")
            if plans is not None:
                if not plans:
                    st.info("🎉 Não há playlists com nomes repetidos no Spotify.")
                else:
                    s_idx: list[int] = []
                    for i, pln in enumerate(plans):
                        with st.expander(f"📁 \"{pln['main']['title']}\" (+{len(pln['missing_tracks'])} únicas)", expanded=True):
                            if st.checkbox("Incluir grupo", value=True, key=f"sp_inc_{i}"):
                                s_idx.append(i)
                            if pln["missing_tracks"]:
                                st.dataframe(pd.DataFrame(pln["missing_tracks"]), width="stretch", hide_index=True)
                    if st.button(f"✅ Aplicar Fusão no Spotify ({len(s_idx)})", type="primary", disabled=not s_idx, key="sp_go_m"):
                        sp = get_spotify_client()
                        prog = st.progress(0.0)
                        if bk:
                            run_spotify_full_backup(sp, sp_playlists, progress_cb=lambda p, m: prog.progress(p * 0.5, text=m))
                        added = 0
                        for step_i, p_i in enumerate(s_idx, start=1):
                            prog.progress(0.5 + 0.5 * (step_i / len(s_idx)), text="A fundir no Spotify...")
                            r = execute_spotify_merge_plan(
                                sp, plans[p_i], secondary_action="rename" if km else "delete", deduplicate_after=dd, fuzzy=fz
                            )
                            added += r["tracks_added"]
                        invalidate_spotify_caches()
                        st.success(f"Fusão concluída no Spotify! Faixas movidas: **{added}**.")
        else:
            lmap = {f"{p['title']} ({p['count']} faixas) [{p['playlistId']}]": p for p in editable}
            ch_l = st.multiselect("Escolhe 2+ playlists Spotify:", list(lmap.keys()), key="sp_man_s")
            if len(ch_l) >= 2:
                dm = st.radio("Destino:", ["Usar uma selecionada", "Criar NOVA playlist"], horizontal=True, key="sp_man_d")
                pid_pref = lmap[st.selectbox("Principal:", ch_l, key="sp_man_p")]["playlistId"] if dm.startswith("Usar") else None
                nt = st.text_input("Nome da nova playlist:", value="Spotify Fundida", key="sp_man_nt") if not dm.startswith("Usar") else None
                mfz = st.checkbox("Comparação Fuzzy", value=True, key="sp_mfz")
                sact = st.selectbox("Secundárias:", ["Manter intactas", f'Renomear com "{KEEP_MERGED_PREFIX}"', "Deixar de seguir / Apagar"], key="sp_msa")
                if st.button("🔍 Pré-visualizar Fusão Manual", key="sp_mp"):
                    sp = get_spotify_client()
                    st.session_state["sp_manual_merge_plan"] = build_spotify_merge_plan(
                        sp, [lmap[k]["playlistId"] for k in ch_l], fuzzy=mfz, preferred_main_id=pid_pref
                    )
                mp = st.session_state.get("sp_manual_merge_plan")
                if mp and st.button("✅ Executar Fusão no Spotify", type="primary", key="sp_me"):
                    sp = get_spotify_client()
                    ac = "keep" if sact.startswith("Manter") else ("rename" if sact.startswith("Renomear") else "delete")
                    r = execute_spotify_merge_plan(sp, mp, secondary_action=ac, deduplicate_after=True, fuzzy=mfz, create_new_title=nt)
                    invalidate_spotify_caches()
                    st.success(f"Concluído em '{r['target_title']}' (+{r['tracks_added']} faixas)!")

    # 3. Duplicados Spotify
    with tabs[2]:
        editable = [p for p in sp_playlists if p.get("owned")]
        cs, cf = st.columns([2, 1])
        sc = cs.radio("Âmbito:", ["Todas as editáveis", "Escolher playlists"], horizontal=True, key="sp_dsc")
        fz = cf.checkbox("Comparação Fuzzy", value=False, key="sp_dfz")
        targets = editable
        if sc.startswith("Escolher"):
            lm = {f"{p['title']} [{p['playlistId']}]": p for p in editable}
            targets = [lm[k] for k in st.multiselect("Playlists:", list(lm.keys()), key="sp_dsel")]
        if st.button("🔍 Procurar Duplicados no Spotify", type="primary", disabled=not targets, key="sp_dbtn"):
            sp = get_spotify_client()
            prog = st.progress(0.0)
            st.session_state["sp_dup_findings"] = scan_spotify_duplicates(
                sp, targets, fuzzy=fz, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
            )
        fnds = st.session_state.get("sp_dup_findings")
        if fnds is not None:
            if not fnds:
                st.success("🎉 Sem músicas duplicadas no Spotify!")
            else:
                flat = [
                    {
                        "Remover": True,
                        "Playlist": f["title"],
                        "Posição": d["position"] + 1,
                        "Título": d["title"],
                        "Artistas": d["artists"],
                        "uri": d["uri"],
                        "uid": d.get("uid", ""),
                        "raw_pos": d["position"],
                        "playlistId": f["playlistId"],
                        "snapshot_id": f["snapshot_id"],
                    }
                    for f in fnds
                    for d in f["duplicates"]
                ]
                ed = st.data_editor(
                    pd.DataFrame(flat),
                    width="stretch",
                    hide_index=True,
                    disabled=["Playlist", "Posição", "Título", "Artistas"],
                    column_config={"uri": None, "uid": None, "raw_pos": None, "playlistId": None, "snapshot_id": None},
                    key="sp_ded",
                )
                sel = ed[ed["Remover"] == True]  # noqa: E712
                if st.button(f"🗑️ Remover {len(sel)} Duplicado(s) do Spotify", type="primary", disabled=sel.empty, key="sp_drm"):
                    sp = get_spotify_client()
                    by_p: dict[str, tuple[str | None, list[dict[str, Any]]]] = {}
                    for _, r in sel.iterrows():
                        pid = str(r["playlistId"])
                        snap = str(r["snapshot_id"]) if r["snapshot_id"] else None
                        by_p.setdefault(pid, (snap, []))[1].append(
                            {"uri": str(r["uri"]), "uid": str(r["uid"]), "position": int(r["raw_pos"])}
                        )
                    rem_t = sum(remove_spotify_occurrences(sp, pid, occs, snapshot_id=snap)[0] for pid, (snap, occs) in by_p.items())
                    invalidate_spotify_caches()
                    st.success(f"Removidos **{rem_t}** duplicados no Spotify (mantendo a 1.ª ocorrência)!")

    # 4. Indisponíveis & Ordenar Spotify
    with tabs[3]:
        editable = [p for p in sp_playlists if p.get("owned")]
        tc = st.radio("Ferramenta Spotify:", ["👻 Indisponíveis / Ficheiros Locais", "🔤 Ordenar Faixas"], horizontal=True, key="sp_tc")
        st.divider()
        if tc.startswith("👻"):
            if st.button("🔍 Procurar Indisponíveis no Spotify", type="primary", key="sp_ubtn"):
                sp = get_spotify_client()
                prog = st.progress(0.0)
                st.session_state["sp_unavail_rows"] = scan_spotify_unavailable(
                    sp, sp_playlists, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                )
            urows = st.session_state.get("sp_unavail_rows")
            if urows is not None:
                if not urows:
                    st.success("🎉 Todas as faixas estão disponíveis no Spotify!")
                else:
                    removable_total = sum(1 for r in urows if r.get("can_remove"))
                    st.warning(
                        f"Encontradas **{len(urows)} faixa(s) indisponível(eis)** "
                        f"({removable_total} em playlists editáveis por ti — as playlists criadas pelo próprio Spotify são só de leitura)."
                    )
                    display_u = []
                    for r in urows:
                        display_u.append(
                            {
                                "Remover": bool(r.get("can_remove")),
                                "Playlist": r["playlist_title"],
                                "#": int(r["position"]) + 1,
                                "Título": r["title"],
                                "Artistas": r["artists"],
                                "Editável": "Sim" if r.get("can_remove") else "Não (Spotify)",
                                "Motivo": r["reason"],
                                "Procurar": r["search_url"],
                                "playlist_id": r["playlist_id"],
                                "snapshot_id": r.get("snapshot_id") or "",
                                "uri": r.get("uri") or "",
                                "uid": r.get("uid") or "",
                                "raw_pos": int(r["position"]),
                                "can_remove": bool(r.get("can_remove")),
                            }
                        )
                    df_sp_u = pd.DataFrame(display_u)
                    edited_sp_u = st.data_editor(
                        df_sp_u,
                        width="stretch",
                        hide_index=True,
                        disabled=["Playlist", "#", "Título", "Artistas", "Editável", "Motivo", "Procurar"],
                        column_config={
                            "Remover": st.column_config.CheckboxColumn("Apagar?"),
                            "Procurar": st.column_config.LinkColumn("Substituta", display_text="🔎 Spotify"),
                            "playlist_id": None,
                            "snapshot_id": None,
                            "uri": None,
                            "uid": None,
                            "raw_pos": None,
                            "can_remove": None,
                        },
                        key="sp_unavail_editor",
                    )

                    sp_u_bkp = st.checkbox("Guardar backup completo do Spotify antes de apagar", value=True, key="sp_u_bkp")
                    csv_sp_u = (
                        df_sp_u[["Playlist", "#", "Título", "Artistas", "Editável", "Motivo", "uri"]]
                        .to_csv(index=False)
                        .encode("utf-8-sig")
                    )
                    c_dl, c_rm = st.columns(2)
                    c_dl.download_button(
                        "📥 Exportar Lista de Indisponíveis (.csv)",
                        data=csv_sp_u,
                        file_name="faixas_indisponiveis_spotify.csv",
                        mime="text/csv",
                        width="stretch",
                        key="sp_u_dl",
                    )

                    sel_sp_u = edited_sp_u[(edited_sp_u["Remover"] == True) & (edited_sp_u["can_remove"] == True)]  # noqa: E712
                    if c_rm.button(
                        f"🗑️ Apagar {len(sel_sp_u)} Faixa(s) Indisponível(eis) Selecionada(s)",
                        type="primary",
                        width="stretch",
                        disabled=sel_sp_u.empty,
                        key="sp_u_rm_btn",
                    ):
                        sp = get_spotify_client()
                        prog = st.progress(0.0, text="A preparar remoção de faixas indisponíveis...")
                        if sp_u_bkp:
                            run_spotify_full_backup(
                                sp, sp_playlists, progress_cb=lambda p, m: prog.progress(p * 0.5, text=f"[Backup] {m}")
                            )
                        by_pl: dict[str, tuple[str | None, list[dict[str, Any]]]] = {}
                        for _, r in sel_sp_u.iterrows():
                            pid = str(r["playlist_id"])
                            snap = str(r["snapshot_id"]) if r["snapshot_id"] else None
                            by_pl.setdefault(pid, (snap, []))[1].append(
                                {"uri": str(r["uri"]), "uid": str(r["uid"]), "position": int(r["raw_pos"])}
                            )
                        removed_u = 0
                        errs_u: list[str] = []
                        tot_p = max(len(by_pl), 1)
                        for p_i, (pid, (snap, occs)) in enumerate(by_pl.items(), start=1):
                            prog.progress(0.5 + 0.5 * (p_i / tot_p), text=f"A limpar playlist {p_i}/{tot_p}...")
                            cnt, es = remove_spotify_occurrences(sp, pid, occs, snapshot_id=snap)
                            removed_u += cnt
                            errs_u.extend(es)
                        prog.progress(1.0, text="Concluído!")
                        invalidate_spotify_caches()
                        st.success(f"✅ Foram apagadas **{removed_u}** faixas indisponíveis das tuas playlists do Spotify!")
                        for err in errs_u:
                            st.error(err)
        else:
            if editable:
                pmap = {f"{p['title']} [{p['playlistId']}]": p for p in editable}
                c1, c2, c3 = st.columns([2, 2, 1])
                pl_p = pmap[c1.selectbox("Playlist Spotify:", list(pmap.keys()), key="sp_spl")]
                cmap = {"Artista → Título": "artist_title", "Título": "title", "Álbum": "album", "Duração": "duration"}
                crit = cmap[c2.selectbox("Critério:", list(cmap.keys()), key="sp_scr")]
                desc = c3.selectbox("Ordem:", ["A → Z", "Z → A"], key="sp_sdr").startswith("Z")
                if st.button("🔍 Pré-visualizar Ordem", key="sp_sprev"):
                    sp = get_spotify_client()
                    st.session_state["sp_sort_det"] = get_spotify_playlist_detail(sp, pl_p["playlistId"])
                sd = st.session_state.get("sp_sort_det")
                if sd and sd["id"] == pl_p["playlistId"]:
                    srt = sorted(sd["tracks"], key=lambda x: sort_key_for_track(x, crit), reverse=desc)
                    st.dataframe(
                        pd.DataFrame([{"#": i + 1, "Nova Ordem": f"{srt[i]['artists_display']} — {srt[i]['title']}"} for i in range(len(srt))]),
                        width="stretch",
                        hide_index=True,
                    )
                    am = st.radio("Modo:", ["Ordenar na própria playlist", "Criar nova cópia ordenada"], horizontal=True, key="sp_sam")
                    cn = st.text_input("Nome da cópia:", value=f"{sd['title']} (Ordenada)", key="sp_scn") if am.startswith("Criar") else None
                    if st.button("✅ Aplicar Ordenação no Spotify", type="primary", key="sp_sapp"):
                        sp = get_spotify_client()
                        prog = st.progress(0.0)
                        reorder_spotify_playlist(
                            sp, pl_p["playlistId"], srt, mode="copy" if am.startswith("Criar") else "in_place",
                            copy_title=cn, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                        )
                        invalidate_spotify_caches()
                        st.success("🎉 Playlist ordenada no Spotify!")

    with tabs[4]:
        render_spotify_backups_tab(sp_playlists, True)
    with tabs[5]:
        render_spotify_auth_tab(sp_ok, sp_msg)


def render_spotify_backups_tab(sp_playlists: list[dict[str, Any]] | None, sp_ok: bool) -> None:
    st.subheader("💾 Backups & Restauro — Spotify")
    if sp_ok and st.button("📦 Criar Backup Completo Spotify (.json + .csv)", type="primary", key="sp_bkp_now"):
        sp = get_spotify_client()
        prog = st.progress(0.0)
        jp, _, pay = run_spotify_full_backup(sp, sp_playlists, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m))
        st.success(f"Backup Spotify guardado: `{jp.name}` ({pay['total_playlists']} playlists, {pay['total_tracks']} faixas)")

    bkps = list_spotify_backups()
    for i, b in enumerate(bkps):
        with st.container(border=True):
            ci, cj, cc = st.columns([3, 1, 1])
            ci.markdown(f"**`{b['filename']}`** — `{b['created_at']}` | **{b['total_playlists']}** playlists | **{b['total_tracks']}** faixas")
            cj.download_button("⬇️ JSON", data=b["json_path"].read_bytes(), file_name=b["filename"], key=f"sbj_{i}", width="stretch")
            if b["csv_path"]:
                cc.download_button("⬇️ CSV", data=b["csv_path"].read_bytes(), file_name=b["csv_path"].name, key=f"sbc_{i}", width="stretch")

    if bkps and sp_ok:
        st.divider()
        bmap = {b["filename"]: b["json_path"] for b in bkps}
        pb = st.selectbox("Backup Spotify:", list(bmap.keys()), key="sp_rbs")
        b_pls = json.loads(bmap[pb].read_text(encoding="utf-8")).get("playlists", [])
        lbls = [f"{i+1}. {p.get('title')} ({len(p.get('tracks') or [])} faixas)" for i, p in enumerate(b_pls)]
        sel = st.multiselect("Playlists a restaurar:", lbls, default=lbls[:1], key="sp_rpl")
        entries = [b_pls[lbls.index(x)] for x in sel]
        if entries:
            ct = st.text_input("Título no Spotify:", value=entries[0].get("title") or "Restaurada", key="sp_rct")
            if st.button("♻️ Restaurar no Spotify", type="primary", key="sp_rgo"):
                sp = get_spotify_client()
                prog = st.progress(0.0)
                restore_spotify_playlists(
                    sp, entries, merge_into_one=(len(entries) > 1), custom_title=ct,
                    progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                )
                invalidate_spotify_caches()
                st.success("🎉 Playlist restaurada no Spotify!")


# ===========================================================================
# SECÇÃO C: TRANSFERIR (YTM ↔ SPOTIFY) & INJETAR / EXPORTAR (CSV, TXT, M3U, JSON)
# ===========================================================================

def _render_destination_injector(
    matched_rows: list[dict[str, Any]],
    target_platform: str,  # "ytm" | "spotify"
    default_playlist_name: str,
    ytm_ok: bool,
    sp_ok: bool,
    state_key_prefix: str,
) -> None:
    exact_c = sum(1 for r in matched_rows if "✅" in r["Estado"])
    approx_c = sum(1 for r in matched_rows if "🟡" in r["Estado"])
    miss_c = sum(1 for r in matched_rows if "❌" in r["Estado"])

    m1, m2, m3 = st.columns(3)
    m1.metric("✅ Correspondência Exata", exact_c)
    m2.metric("🟡 Correspondência Aproximada", approx_c)
    m3.metric("❌ Não Encontradas", miss_c)

    edited = st.data_editor(
        pd.DataFrame(matched_rows),
        width="stretch",
        hide_index=True,
        disabled=["Estado", "Confiança (%)", "Original", "Correspondência no Destino", "Link"],
        column_config={
            "Incluir": st.column_config.CheckboxColumn("Incluir?"),
            "Link": st.column_config.LinkColumn("Ouvir / Ver", display_text="🔗 Ver"),
            "target_id": None,
        },
        key=f"{state_key_prefix}_editor",
    )

    chosen_ids = [
        str(r["target_id"])
        for _, r in edited.iterrows()
        if r["Incluir"] and str(r["target_id"]).strip()
    ]

    st.markdown("#### 🎯 Onde queres guardar/injetar estas músicas?")
    dest_mode = st.radio(
        "Destino:",
        ["➕ Criar uma NOVA playlist", "📥 Injetar numa playlist já existente"],
        horizontal=True,
        key=f"{state_key_prefix}_dmode",
    )

    target_pid: str | None = None
    new_title = default_playlist_name
    skip_dup = st.checkbox("Ignorar músicas que já existam na playlist de destino", value=True, key=f"{state_key_prefix}_skip")

    if dest_mode.startswith("➕"):
        new_title = st.text_input("Nome da nova playlist:", value=default_playlist_name, key=f"{state_key_prefix}_nt")
    else:
        if target_platform == "ytm" and ytm_ok:
            editable_y = [p for p in refresh_ytm_library() if p.get("owned", True) is not False]
            ymap = {f"{p.get('title')} [{p['playlistId']}]": p["playlistId"] for p in editable_y}
            if ymap:
                target_pid = ymap[st.selectbox("Escolhe a playlist existente no YouTube Music:", list(ymap.keys()), key=f"{state_key_prefix}_ysel")]
        elif target_platform == "spotify" and sp_ok:
            editable_s = [p for p in refresh_spotify_library() if p.get("owned")]
            smap = {f"{p['title']} [{p['playlistId']}]": p["playlistId"] for p in editable_s}
            if smap:
                target_pid = smap[st.selectbox("Escolhe a playlist existente no Spotify:", list(smap.keys()), key=f"{state_key_prefix}_ssel")]

    can_run = bool(chosen_ids) and ((target_platform == "ytm" and ytm_ok) or (target_platform == "spotify" and sp_ok))
    dest_label = "YouTube Music" if target_platform == "ytm" else "Spotify"

    if st.button(
        f"🚀 Injetar {len(chosen_ids)} Música(s) no {dest_label}",
        type="primary",
        disabled=not can_run,
        key=f"{state_key_prefix}_go",
    ):
        prog = st.progress(0.0, text="A iniciar injeção...")
        if target_platform == "ytm":
            yt = get_yt_client(DEFAULT_AUTH_FILE)
            pid, added = inject_tracks_into_ytm(
                yt,
                chosen_ids,
                target_playlist_id=target_pid,
                new_title=new_title,
                skip_existing=skip_dup,
                progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m),
            )
            invalidate_ytm_caches()
            url = f"https://music.youtube.com/playlist?list={pid}"
            st.success(f"🎉 **{added}** música(s) injetadas no YouTube Music! [🔗 Abrir Playlist]({url})")
        else:
            sp = get_spotify_client()
            pid, added = inject_tracks_into_spotify(
                sp,
                chosen_ids,
                target_playlist_id=target_pid,
                new_title=new_title,
                skip_existing=skip_dup,
                progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m),
            )
            invalidate_spotify_caches()
            url = f"https://open.spotify.com/playlist/{pid}"
            st.success(f"🎉 **{added}** música(s) injetadas no Spotify! [🔗 Abrir Playlist]({url})")


def render_transfer_and_inject_section(ytm_ok: bool, sp_ok: bool) -> None:
    inject_section_theme("transfer")
    st.markdown(
        f"<h1 style='margin-bottom:2px;display:flex;align-items:center'>"
        f"{YTM_LOGO_SVG}{SPOTIFY_LOGO_SVG}<span>Transferir &amp; Injetar Ficheiros</span></h1>"
        + DUAL_BAR_HTML,
        unsafe_allow_html=True,
    )

    t_cross, t_inject, t_export = st.tabs(
        [
            "🔁 Transferir entre Spotify ↔ YouTube Music",
            "📥 Injetar Playlist (CSV / Texto / M3U / JSON)",
            "📤 Exportar Qualquer Playlist (.CSV / .M3U8 / .TXT / .JSON)",
        ]
    )

    # --- TAB 1: TRANSFERÊNCIA DIRETA SPOTIFY <-> YTM ---
    with t_cross:
        direction = st.radio(
            "Sentido da transferência:",
            [
                "🟢 Spotify  ➜  🔴 YouTube Music (por conta ligada OU por link público!)",
                "🔴 YouTube Music  ➜  🟢 Spotify",
            ],
            horizontal=True,
        )
        st.divider()

        if direction.startswith("🟢"):
            if not ytm_ok:
                st.warning("Liga primeiro a tua conta **YouTube Music** (no menu lateral) para poderes enviar músicas para lá.")
            src_type = st.radio(
                "Origem no Spotify:",
                [
                    "🔗 Colar link público de uma playlist do Spotify (funciona mesmo sem login Spotify!)",
                    "📚 Escolher da minha biblioteca Spotify ligada",
                ],
                horizontal=True,
            )

            sp_url_input = ""
            picked_sp_id = None
            if src_type.startswith("🔗"):
                sp_url_input = st.text_input(
                    "Link ou ID da playlist pública do Spotify:",
                    placeholder="https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
                )
            else:
                if not sp_ok:
                    st.info("Liga primeiro a tua conta Spotify na secção 🟢 Spotify (ou usa a opção de link público ao lado).")
                else:
                    sp_pls = refresh_spotify_library()
                    smap = {f"{p['title']} ({p['count']} faixas) [{p['playlistId']}]": p["playlistId"] for p in sp_pls}
                    if smap:
                        picked_sp_id = smap[st.selectbox("Escolhe a playlist do Spotify:", list(smap.keys()))]

            if st.button("🔍 Ler Playlist e Procurar Equivalentes no YouTube Music", type="primary", disabled=not ytm_ok):
                try:
                    sp_client = get_spotify_client() if sp_ok else None
                    ref = sp_url_input if src_type.startswith("🔗") else (picked_sp_id or "")
                    with st.spinner("A ler faixas do Spotify..."):
                        pl_title, src_tracks, note = fetch_spotify_playlist_by_url_or_id(ref, sp=sp_client)
                    if note:
                        st.info(note)
                    yt = get_yt_client(DEFAULT_AUTH_FILE)
                    prog = st.progress(0.0, text="A procurar equivalentes no YouTube Music...")
                    matched = match_tracks_to_ytm(
                        yt, src_tracks, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                    )
                    st.session_state["xfer_sp_to_ytm"] = (pl_title, matched)
                except Exception as exc:
                    st.error(f"Erro ao ler/converter playlist: {exc}")

            saved_xfer = st.session_state.get("xfer_sp_to_ytm")
            if saved_xfer:
                pl_title, matched = saved_xfer
                _render_destination_injector(matched, "ytm", pl_title, ytm_ok, sp_ok, "xf_s2y")

        else:
            if not (ytm_ok and sp_ok):
                st.warning("Para transferir de **YouTube Music ➜ Spotify**, liga ambas as contas no menu lateral.")
            else:
                ytm_pls = refresh_ytm_library()
                ymap = {f"{p.get('title')} ({p.get('count') or '?'} faixas) [{p['playlistId']}]": p for p in ytm_pls}
                if ymap:
                    picked_y = ymap[st.selectbox("Escolhe a playlist do YouTube Music:", list(ymap.keys()))]
                    if st.button("🔍 Ler Playlist e Procurar Equivalentes no Spotify", type="primary"):
                        yt = get_yt_client(DEFAULT_AUTH_FILE)
                        sp = get_spotify_client()
                        with st.spinner("A ler faixas do YouTube Music..."):
                            det = yt.get_playlist(picked_y["playlistId"], limit=None)
                        src_tracks = [
                            {
                                "title": t.get("title") or "",
                                "artists": format_artists(t),
                                "duration_seconds": int(t.get("duration_seconds") or 0),
                            }
                            for t in (det.get("tracks") or [])
                        ]
                        prog = st.progress(0.0, text="A procurar equivalentes no Spotify...")
                        matched = match_tracks_to_spotify(
                            sp, src_tracks, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                        )
                        st.session_state["xfer_ytm_to_sp"] = (det.get("title") or "Importada YTM", matched)

                saved_y2s = st.session_state.get("xfer_ytm_to_sp")
                if saved_y2s:
                    pl_title, matched = saved_y2s
                    _render_destination_injector(matched, "spotify", pl_title, ytm_ok, sp_ok, "xf_y2s")

    # --- TAB 2: INJETAR PLAYLIST POR FICHEIRO (.CSV, .M3U, .JSON, .TXT) OU TEXTO COLADO ---
    with t_inject:
        st.markdown(
            "Injeta qualquer lista de músicas diretamente no **YouTube Music** ou no **Spotify** a partir de um ficheiro "
            "(`.csv`, `.m3u`, `.m3u8`, `.json`, `.txt`) ou simplesmente colando linhas `Artista - Música`!"
        )
        c_src, c_dst = st.columns(2)
        in_method = c_src.radio(
            "Fonte das músicas:",
            ["📄 Carregar Ficheiro (.CSV, .M3U/.M3U8, .JSON, .TXT)", "✍️ Colar Lista de Texto / Links"],
        )
        target_plat_lbl = c_dst.radio(
            "Plataforma onde injetar:",
            ["🔴 YouTube Music", "🟢 Spotify"],
        )
        target_plat = "ytm" if target_plat_lbl.startswith("🔴") else "spotify"

        parsed_tracks: list[dict[str, Any]] = []
        suggested_name = "Playlist Injetada"

        if in_method.startswith("📄"):
            up = st.file_uploader(
                "Escolhe um ficheiro (.csv, .txt, .m3u, .m3u8, .json):",
                type=["csv", "txt", "m3u", "m3u8", "json"],
            )
            if up is not None:
                raw_b = up.getvalue()
                fname_lower = up.name.lower()
                suggested_name = up.name.rsplit(".", 1)[0]
                try:
                    if fname_lower.endswith(".csv"):
                        all_trs, pl_groups = parse_tracks_from_csv_bytes(raw_b)
                        if len(pl_groups) > 1:
                            chosen_grp = st.selectbox(
                                "Este CSV contém várias playlists — qual queres injetar?",
                                ["(Todas as músicas do ficheiro)"] + pl_groups,
                            )
                            if chosen_grp != "(Todas as músicas do ficheiro)":
                                all_trs = [t for t in all_trs if t.get("playlist_group") == chosen_grp]
                                suggested_name = chosen_grp
                        parsed_tracks = all_trs
                    elif fname_lower.endswith((".m3u", ".m3u8")):
                        parsed_tracks = parse_tracks_from_m3u_bytes(raw_b)
                    elif fname_lower.endswith(".json"):
                        all_trs, pl_groups = parse_tracks_from_json_bytes(raw_b)
                        if len(pl_groups) > 1:
                            chosen_grp = st.selectbox("Escolhe a playlist dentro do JSON:", pl_groups)
                            all_trs = [t for t in all_trs if t.get("playlist_group") == chosen_grp]
                            suggested_name = chosen_grp
                        parsed_tracks = all_trs
                    else:
                        parsed_tracks = parse_tracks_from_text(raw_b.decode("utf-8", errors="replace"))
                except Exception as exc:
                    st.error(f"Erro ao ler ficheiro: {exc}")
        else:
            order_fmt = st.radio(
                "Formato das linhas:",
                ["Artista - Nome da Música (ex.: Queen - Bohemian Rhapsody)", "Nome da Música - Artista"],
                horizontal=True,
            )
            pasted = st.text_area(
                "Cola aqui as tuas músicas (uma por linha — também aceita links YouTube ou Spotify):",
                height=180,
                placeholder="Queen - Bohemian Rhapsody\nLinkin Park - Numb\nDaft Punk - One More Time",
            )
            if pasted.strip():
                parsed_tracks = parse_tracks_from_text(
                    pasted,
                    order="artist_first" if order_fmt.startswith("Artista") else "title_first",
                )

        if parsed_tracks:
            st.caption(f"📋 Detetadas **{len(parsed_tracks)}** música(s) prontas a pesquisar.")
            plat_ready = (target_plat == "ytm" and ytm_ok) or (target_plat == "spotify" and sp_ok)
            if not plat_ready:
                st.warning(f"Liga primeiro a tua conta **{target_plat_lbl}** para pesquisar e injetar.")
            elif st.button(f"🔍 Procurar {len(parsed_tracks)} Música(s) em {target_plat_lbl}", type="primary"):
                prog = st.progress(0.0, text="A pesquisar músicas...")
                if target_plat == "ytm":
                    yt = get_yt_client(DEFAULT_AUTH_FILE)
                    matched = match_tracks_to_ytm(
                        yt, parsed_tracks, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                    )
                else:
                    sp = get_spotify_client()
                    matched = match_tracks_to_spotify(
                        sp, parsed_tracks, progress_cb=lambda p, m: prog.progress(min(max(p, 0.0), 1.0), text=m)
                    )
                st.session_state["injected_matches"] = (target_plat, suggested_name, matched)

        saved_inj = st.session_state.get("injected_matches")
        if saved_inj and saved_inj[0] == target_plat:
            _, s_name, matched = saved_inj
            _render_destination_injector(matched, target_plat, s_name, ytm_ok, sp_ok, "inj_dest")

    # --- TAB 3: EXPORTADOR UNIVERSAL ---
    with t_export:
        st.markdown("Exporta qualquer playlist para **`.CSV`** (Excel/Exportify), **`.M3U8`**, **`.TXT`** ou **`.JSON`**:")
        exp_plat = st.radio("De que plataforma queres exportar?", ["🔴 YouTube Music", "🟢 Spotify"], horizontal=True)
        if exp_plat.startswith("🔴"):
            if not ytm_ok:
                st.info("Liga primeiro a tua conta YouTube Music.")
            else:
                pls = refresh_ytm_library()
                ymap = {f"{p.get('title')} [{p['playlistId']}]": p["playlistId"] for p in pls}
                if ymap:
                    pick = st.selectbox("Escolhe a playlist YTM:", list(ymap.keys()), key="exp_y_sel")
                    if st.button("📥 Preparar Ficheiros de Exportação", type="primary", key="exp_y_btn"):
                        yt = get_yt_client(DEFAULT_AUTH_FILE)
                        st.session_state["exp_ready_ytm"] = yt.get_playlist(ymap[pick], limit=None)
                    d = st.session_state.get("exp_ready_ytm")
                    if d:
                        st.success(f"Pronto! **{d.get('title')}** ({len(d.get('tracks') or [])} faixas):")
                        render_export_buttons_row(d.get("title") or "playlist", d.get("tracks") or [], "exp_tab_y")
        else:
            if not sp_ok:
                st.info("Liga primeiro a tua conta Spotify.")
            else:
                pls = refresh_spotify_library()
                smap = {f"{p['title']} [{p['playlistId']}]": p["playlistId"] for p in pls}
                if smap:
                    pick = st.selectbox("Escolhe a playlist Spotify:", list(smap.keys()), key="exp_s_sel")
                    if st.button("📥 Preparar Ficheiros de Exportação", type="primary", key="exp_s_btn"):
                        sp = get_spotify_client()
                        st.session_state["exp_ready_sp"] = get_spotify_playlist_detail(sp, smap[pick])
                    d = st.session_state.get("exp_ready_sp")
                    if d:
                        st.success(f"Pronto! **{d['title']}** ({len(d['tracks'])} faixas):")
                        render_export_buttons_row(d["title"], d["tracks"], "exp_tab_s")


# ===========================================================================
# BARRA LATERAL E NAVEGAÇÃO PRINCIPAL
# ===========================================================================

def main() -> None:
    ytm_ok, ytm_msg, _ = check_connection(DEFAULT_AUTH_FILE)
    sp_ok, sp_msg, _ = check_spotify_connection()

    with st.sidebar:
        st.markdown(
            f"<div style='display:flex;align-items:center;gap:6px;margin-bottom:4px'>"
            f"{YTM_LOGO_SVG}{SPOTIFY_LOGO_SVG}"
            f"<span style='font-size:18px;font-weight:700'>Playlist Studio</span></div>"
            + DUAL_BAR_HTML,
            unsafe_allow_html=True,
        )
        st.caption("YouTube Music • Spotify • Conversor Universal")

        nav = st.radio(
            "Área de Trabalho:",
            [
                "🔴 YouTube Music",
                "🟢 Spotify",
                "🔄 Transferir & Injetar (CSV/M3U)",
            ],
        )

        st.divider()
        st.markdown(f"**🔴 YouTube Music:** {'✅ Ligado' if ytm_ok else '⚪ Não ligado'}")
        st.markdown(f"**🟢 Spotify:** {'✅ Ligado' if sp_ok else '⚪ Não ligado'}")

        if st.button("🔄 Atualizar Bibliotecas", width="stretch"):
            invalidate_ytm_caches()
            invalidate_spotify_caches()
            st.rerun()

        if hasattr(os, "startfile"):
            if st.button("📂 Abrir Pasta de Dados / Backups", width="stretch"):
                os.startfile(str(DATA_DIR))
        st.caption(f"`{DATA_DIR}`")

    if nav.startswith("🔴"):
        render_ytm_section(ytm_ok, ytm_msg)
    elif nav.startswith("🟢"):
        render_spotify_section(sp_ok, sp_msg)
    else:
        render_transfer_and_inject_section(ytm_ok, sp_ok)


if __name__ == "__main__":
    main()
