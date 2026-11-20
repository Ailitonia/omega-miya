# Security Considerations

- **Secrets live in `.env`** and must never be committed.
    - `OMEGA_AES_KEY` (required to be non-empty: `src/utils/crypto` now rejects an empty value at startup, and changing
      it makes ciphertext written with the previous key undecryptable), `DB_PASSWORD`, `ONEBOT_ACCESS_TOKEN`,
      `TENCENT_CLOUD_SECRET_*`, `PIXIV_PHPSESSID`, `IMAGE_SEARCHER_SAUCENAO_API_KEY`, etc.
- Database credentials are read via `src/database/config.py` from environment variables.
- `src/service/omega_api/` provides HMAC-signed API routes; verify signatures on any exposed HTTP endpoints.
- Be cautious with adapter-specific patches under `src/service` (`onebot_v11_addition_event_patch`,
  `onebot_v11_self_sent_patch`) - they modify event/permission behavior.
- Artwork and image plugins fetch external content; validate paths, avoid SSRF, and do not expose local filesystem
  paths.
- Use parameterized SQLAlchemy queries; do not concatenate raw SQL.
