# ============================================================
# run_ui.ps1  -  MODO MAQUETA para trabajar la interfaz
# No necesita Ollama, ni GPU, ni modelo, ni internet (salvo para instalar dependencias la primera vez).
# El chatbot responde con lorem ipsum de distintos largos (en streaming), el resto de la UI funciona normal.
# En el chat, escribir "corta", "media", "larga", "formato" (titulos, lista, LaTeX, codigo) o "error" fuerza ese tipo de respuesta.
# ============================================================
$ScriptDir    = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendPath  = Join-Path $ScriptDir "backend"
$FrontendPath = Join-Path $ScriptDir "frontend"
$ErrorActionPreference = "Stop"

function Write-Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }

Write-Host "============================================" -ForegroundColor Green
Write-Host "   FARO - modo MAQUETA (chatbot simulado)"    -ForegroundColor Green
Write-Host "============================================" -ForegroundColor Green

$env:MOCK_LLM        = "1"
$env:RENDER_LATEX    = "1"
$env:PYTHONUNBUFFERED = "1"

Write-Step "Configurando el frontend para usar el backend local..."
$envFile = Join-Path $FrontendPath ".env.local"
[System.IO.File]::WriteAllText($envFile, "VITE_API_URL=http://localhost:8000`r`n", (New-Object System.Text.UTF8Encoding($false)))

Write-Step "Instalando dependencias del backend..."
Push-Location $BackendPath
python -m pip install -r requirements.txt
Pop-Location

Write-Step "Iniciando backend (maqueta)..."
Start-Process powershell -ArgumentList "-NoExit", "-Command", "`$env:MOCK_LLM='1'; `$env:RENDER_LATEX='1'; cd '$BackendPath'; python -m uvicorn main:app --host 0.0.0.0 --port 8000"

Write-Step "Instalando dependencias del frontend..."
Push-Location $FrontendPath
npm install
Pop-Location

Write-Step "Iniciando frontend..."
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$FrontendPath'; npm run dev"

Write-Host ""
Write-Host "Listo. Abrí http://localhost:8080 en unos segundos." -ForegroundColor Cyan
Write-Host "Para cerrar todo, cerrá las dos ventanas nuevas." -ForegroundColor Yellow
Read-Host "Enter para cerrar esta ventana"
