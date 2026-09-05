#!/usr/bin/env bash
# One-shot setup: install, generate both batches, score the held-out batch.
set -euo pipefail
cd "$(dirname "$0")"

echo "==> backend dependencies"
cd backend
pip install -r requirements.txt

echo "==> generating batches"
python -m data_gen.generate --seed 42   --orders 600 --out data/dev     --date 2026-08-21
python -m data_gen.generate --seed 1337 --orders 640 --out data/holdout --date 2026-08-22

echo "==> security tests"
python -m tests.test_security

echo "==> scoring the held-out batch"
python -m evaluation.evaluate --batch data/holdout --out ../docs/EVALUATION.md

echo "==> frontend dependencies"
cd ../frontend
npm install

cat <<'MSG'

Done. Two terminals from here:

  cd backend  && uvicorn main:app --reload --port 8000
  cd frontend && npm run dev

Then open http://localhost:3000 and press "Use the sample night".
MSG
