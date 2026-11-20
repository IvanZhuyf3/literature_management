@echo off
setlocal
set "PYTHONIOENCODING=utf-8"
set "LIT_VENV=%USERPROFILE%\venvs\literature_management"

if not exist "%LIT_VENV%\Scripts\python.exe" (
    uv venv --python 3.12 "%LIT_VENV%" || exit /b 1
)

uv pip install --python "%LIT_VENV%\Scripts\python.exe" -r "%~dp0requirements.txt" || exit /b 1
echo Setup complete. Run run.bat --help to see the available commands.
