#!/usr/bin/env bash
# Build only from committed runtime versions and dependency locks.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
NODE_RELEASE="$(cat .node-version)"
if ! command -v node >/dev/null 2>&1 || [[ "$(node --version)" != "v${NODE_RELEASE}" ]]; then
  NODE_INSTALL="$(mktemp -d /tmp/accounting-node.XXXXXX)"
  NODE_ARCHIVE="node-v${NODE_RELEASE}-linux-x64.tar.xz"
  curl --fail --silent --show-error --location "https://nodejs.org/dist/v${NODE_RELEASE}/${NODE_ARCHIVE}" -o "${NODE_INSTALL}/${NODE_ARCHIVE}"
  curl --fail --silent --show-error --location "https://nodejs.org/dist/v${NODE_RELEASE}/SHASUMS256.txt" -o "${NODE_INSTALL}/SHASUMS256.txt"
  (cd "$NODE_INSTALL" && awk -v archive="$NODE_ARCHIVE" '$2 == archive {print}' SHASUMS256.txt | sha256sum --check --strict -)
  tar -xJf "${NODE_INSTALL}/${NODE_ARCHIVE}" -C "$NODE_INSTALL"
  export PATH="${NODE_INSTALL}/node-v${NODE_RELEASE}-linux-x64/bin:${PATH}"
fi

cd Frontend
npm ci
npm run build
cd "$ROOT"

if ! command -v uv >/dev/null 2>&1 || [[ "$(uv --version)" != uv\ 0.12.5* ]]; then
  python -m pip install --user 'uv==0.12.5'
  export PATH="${HOME}/.local/bin:${PATH}"
fi
uv sync --locked --no-dev

# OCR models are fetched once at build time. Runtime OCR never downloads them.
if [[ -n "${ACCOUNTING_LOCAL_OCR_MODEL_DIR:-}" ]]; then
  uv run --no-sync python scripts/prepare_local_ocr.py --model-dir "$ACCOUNTING_LOCAL_OCR_MODEL_DIR"
else
  uv run --no-sync python scripts/prepare_local_ocr.py
fi
echo "[render-build] Frontend and locked Python dependencies ready"
