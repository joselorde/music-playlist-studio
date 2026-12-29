# Music Playlist Studio — YouTube Music & Spotify (Windows 11)

Aplicação para **Windows 11** que unifica a gestão completa de playlists do **YouTube Music**, do **Spotify**, a **transferência direta entre ambos** e a **injeção/exportação universal de ficheiros** (`.CSV`, `.M3U8`, `.TXT`, `.JSON`).

---

## Funcionalidades Principais

### 1. YouTube Music
- **Login Automático:** janela integrada de início de sessão Google (fecha-se sozinha após entrares) ou **importação do Firefox**.
- **Gestão Completa:** fusão automática de playlists com o mesmo nome, fusão manual, limpeza visual de duplicados (exatos e *fuzzy*), detetor de faixas indisponíveis/eliminadas, ordenação de faixas (Artista, Título, Álbum, Duração) e backups/restauro.

### 2. Spotify
- **Login via Web Player ou OAuth PKCE:** autenticação direta ou via OAuth PKCE oficial (sem precisar de *Client Secret*).
- **Gestão Completa:** fusão automática e manual, limpeza de duplicados preservando a 1.ª ocorrência por posição/`snapshot_id`, deteção de faixas indisponíveis/locais, ordenação, backups e restauro.

### 3. Transferir & Injetar / Exportar (`YTM ↔ Spotify` e Ficheiros)
- **Spotify ↔ YouTube Music (nos 2 sentidos):** procura paralelamente cada faixa no catálogo de destino (pontuando *Título + Artista + Duração* e penalizando versões *karaoke/tribute*), incluindo importação por link público do Spotify mesmo sem login Spotify.
- **Injetar Playlists:** carrega ficheiros `.CSV` (*Exportify*, *Soundiiz*, *TuneMyMusic* ou backups desta app), `.M3U`/`.M3U8`, `.JSON`, `.TXT` ou cola linhas `Artista - Música`.
- **Exportar Playlists:** descarrega qualquer playlist em `.CSV`, `.M3U8`, `.TXT` ou `.JSON`.

---

## Download (Releases)

Os instaladores Windows 11 (`Setup_YTM_Playlist_Studio.exe` e `Music_Playlist_Studio.exe`) **não fazem parte do código-fonte Git** e estão disponíveis em **[Releases](https://github.com/joselorde/music-playlist-studio/releases)** (com `SHA256SUMS.txt`).

> **Nota sobre Windows SmartScreen / Antivírus:** os executáveis empacotados com PyInstaller não têm certificado digital (*code signing*), pelo que o Windows SmartScreen ou o antivírus podem mostrar um aviso. Confirma o hash em `SHA256SUMS.txt` ou executa a partir do código-fonte.

---

## Como Executar a Partir do Código-Fonte

```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
streamlit run app_ytm.py
```

Ou no Windows, executa `Iniciar_App_YTM.bat` após criar o ambiente virtual `venv`.

---

## Privacidade e Segurança

- Todas as sessões, tokens e backups são guardados **apenas localmente** no computador do utilizador (`%LOCALAPPDATA%\YTMPlaylistStudio` em modo `.exe`, ou na raiz em modo script).
- O `.gitignore` exclui automaticamente `browser.json`, `oauth.json`, `spotify_config.json`, `spotify_token.json`, `spotify_web_session.json`, `.spotify_cache`, backups (`backup_ytm_*`, `backup_spotify_*`) e executáveis `*.exe`.
- Consulta a [Política de Segurança](SECURITY.md) antes de abrir *Issues*.

---

## Aviso Legal / APIs Não Oficiais

- Este é um projeto **independente**, não afiliado à Google/YouTube nem ao Spotify.
- Para o YouTube Music utiliza `ytmusicapi` (API não oficial). Para o Spotify inclui também acesso direto a endpoints internos do Web Player (*Pathfinder v2* / *SpClient Playlist v2*). Estes endpoints **não são APIs públicas oficiais** e podem alterar-se sem aviso prévio ou estar sujeitos aos Termos de Serviço das respetivas plataformas.

## Licença

Distribuído sob a licença **MIT** — ver ficheiro [LICENSE](LICENSE).
