#!/usr/bin/env bash
# Modo MAQUETA (Linux/macOS): chatbot simulado con lorem ipsum, sin Ollama ni GPU. Ctrl+C cierra todo.
cd "$(dirname "$0")"
export MOCK_LLM=1 RENDER_LATEX=1 PYTHONUNBUFFERED=1
printf 'VITE_API_URL=http://localhost:8000\n' > frontend/.env.local
(cd backend && python3 -m pip install -q -r requirements.txt && python3 -m uvicorn main:app --host 0.0.0.0 --port 8000) &
BACK=$!
trap 'kill $BACK 2>/dev/null' EXIT INT TERM
cd frontend && npm install && npm run dev
