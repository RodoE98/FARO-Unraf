@echo off
REM Doble clic: modo MAQUETA (chatbot simulado con lorem ipsum, sin Ollama ni GPU) para trabajar la interfaz.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_ui.ps1" %*
pause
