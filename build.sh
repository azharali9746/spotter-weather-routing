#!/usr/bin/env bash
set -o errexit

echo "==> Installing Python backend dependencies..."
pip install --upgrade pip
pip install -r backend/requirements.txt

echo "==> Installing frontend dependencies and building Vite app..."
if [ -f frontend/package-lock.json ]; then
  npm ci --prefix frontend
else
  npm install --prefix frontend
fi
npm --prefix frontend run build

echo "==> Collecting Django static files..."
python backend/manage.py collectstatic --noinput

echo "==> Build complete."
