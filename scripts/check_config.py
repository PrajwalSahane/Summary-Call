"""Validate configuration and report key names only; never connect to services."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import dotenv_values

from settings import ROOT, Settings, get_settings


def main():
    config = get_settings()
    _ = config.cors_origins
    if config.production and len(config.APP_SECRET_KEY.strip()) < 32:
        raise RuntimeError('Production requires APP_SECRET_KEY with at least 32 random characters')
    from Database.supabasedb import _connection_params, _ssl_for_host
    params = _connection_params()
    _ssl_for_host(params['host'], config.DATABASE_URL)
    print('Application configuration and database address: valid (no connection attempted)')
    required = ('OPENROUTER_API_KEY', 'OPENROUTER_MODEL') if config.BANK_AI_PROVIDER == 'openrouter' else ('GOOGLE_API_KEY', 'GEMINI_MODEL')
    print(f'PDF extraction ({config.BANK_AI_PROVIDER}): configured' if all(getattr(config, key) for key in required) else
          f'PDF extraction: requires {" and ".join(required)}; structured imports remain available')
    if config.PDF_TEXT_EXTRACTION != 'library' and not config.MISTRAL_API_KEY:
        print('OCR fallback: requires MISTRAL_API_KEY for scanned/image-only PDFs')
    keys = set(dotenv_values(ROOT / '.env', interpolate=False))
    unused = sorted(keys - Settings.model_fields.keys() - {'PYTHON_DOTENV_DISABLED'})
    if unused:
        print('Root .env keys not consumed by this application: ' + ', '.join(unused))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError) as error:
        raise SystemExit(str(error)) from None
