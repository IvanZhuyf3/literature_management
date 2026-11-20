@echo off
setlocal
set "PYTHONIOENCODING=utf-8"
set "LIT_VENV=%USERPROFILE%\venvs\literature_management"

if not exist "%LIT_VENV%\Scripts\activate.bat" (
    echo Run setup.bat first to create the Literature Management environment. 1>&2
    exit /b 1
)

call "%LIT_VENV%\Scripts\activate.bat" || exit /b 1
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
python -m lit %*
exit /b %ERRORLEVEL%
