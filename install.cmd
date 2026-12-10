@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo  ==================================================
echo   Art Agent - gerar o executavel unico ArtAgent.exe
echo  ==================================================
echo.

set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3.13"

if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)

if not defined PY (
  echo Python nao encontrado. Instale o Python 3.13 e rode de novo.
  pause
  exit /b 1
)

echo Interpretador: %PY%

%PY% -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
  echo PyInstaller ausente; instalando...
  %PY% -m pip install --upgrade pyinstaller
  if errorlevel 1 (
    echo Falha ao instalar o PyInstaller.
    pause
    exit /b 1
  )
)

echo Gerando os recursos nativos embutidos no backend...
%PY% -c "from backend.gerar_nativas import gerar; print(gerar())"
if errorlevel 1 (
  echo Falha ao gerar os recursos nativos.
  pause
  exit /b 1
)

if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo Construindo ArtAgent.exe (pode levar alguns minutos)...
%PY% -m PyInstaller ^
  --noconfirm --clean --onefile --noconsole ^
  --name ArtAgent ^
  --icon "data\icon.ico" ^
  --paths "data\vendor" ^
  --collect-all winsdk ^
  --hidden-import pystray ^
  --hidden-import pystray._win32 ^
  --hidden-import webview.platforms.edgechromium ^
  --add-data "frontend;frontend" ^
  main.py
if errorlevel 1 (
  echo.
  echo A construcao falhou. Veja as mensagens acima.
  pause
  exit /b 1
)

echo.
echo  ==================================================
echo   Pronto: dist\ArtAgent.exe
echo   O executavel NAO leva data\ (APIs, skills, memorias
echo   ou .venv do seu computador). Na primeira execucao
echo   ele cria uma pasta data\ nova com as APIs nativas.
echo   Para gerar o instalador, abra install.iss no
echo   Inno Setup e compile.
echo  ==================================================
echo.
pause
endlocal
