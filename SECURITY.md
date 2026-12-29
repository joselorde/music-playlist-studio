# Política de Segurança

## Reportar uma vulnerabilidade

Se encontrares um problema de segurança, abre um **Issue** privado/discreto ou contacta o mantenedor através do perfil [joselorde](https://github.com/joselorde) antes de divulgar detalhes publicamente.

## Ao abrir Issues ou pedir ajuda

**Nunca** partilhes nem anexes:
- `browser.json` ou `oauth.json`
- `spotify_config.json`, `spotify_token.json` ou `spotify_web_session.json`
- `.spotify_cache`, `.env` ou ficheiros `backup_ytm_*` / `backup_spotify_*`
- Cookies, cabeçalhos `Authorization` ou tokens pessoais

## Integridade dos binários

Os executáveis publicados em **GitHub Releases** não têm assinatura digital (*code signing*). Confirma sempre o hash SHA-256 no ficheiro `SHA256SUMS.txt` incluído na Release antes de executar.
