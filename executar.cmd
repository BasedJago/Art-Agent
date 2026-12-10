@echo off
setlocal
cd /d "%~dp0"

echo.
echo  ============================================
echo   Art Agent - executar a partir do codigo
echo  ============================================
echo.

set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3.13"

if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)

if not defined PY (
  echo Nao encontrei o Python. Instale o Python 3.13 e rode de novo.
  echo https://www.python.org/downloads/
  pause
  exit /b 1
)

echo Usando: %PY%
%PY% main.py
if errorlevel 1 (
  echo.
  echo O programa terminou com erro. Veja data\log.txt para detalhes.
  pause
)
endlocal
