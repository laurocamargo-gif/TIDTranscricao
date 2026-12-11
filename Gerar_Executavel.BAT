@echo off
title TID - Gerar executavel
cd /d "%~dp0"

rem Gera dist\TID_Transcricao\TID_Transcricao.exe (precisa de Python + pyinstaller nesta maquina)
rem As pastas dist\TID_Transcricao\ffmpeg e dist\TID_Transcricao\modelo sao preservadas.

tasklist /FI "IMAGENAME eq TID_Transcricao.exe" | find /I "TID_Transcricao.exe" >nul
if not errorlevel 1 (
  echo O programa TID_Transcricao esta aberto. Feche-o e rode este script de novo.
  goto fim
)

py -m PyInstaller --noconfirm --clean --windowed --onedir --name TID_Transcricao ^
  --distpath build\saida ^
  --collect-all faster_whisper --collect-all ctranslate2 --collect-data tokenizers ^
  --collect-all customtkinter ^
  --collect-submodules anthropic --collect-data anthropic --collect-all reportlab ^
  --add-data "assets;assets" --icon "assets\icone_tid.ico" ^
  --exclude-module torch --exclude-module llvmlite --exclude-module numba ^
  --exclude-module scipy --exclude-module pandas --exclude-module matplotlib --exclude-module IPython ^
  transcricao.py
if errorlevel 1 goto fim

if exist "dist\TID_Transcricao\_internal" rmdir /s /q "dist\TID_Transcricao\_internal"
if not exist "dist\TID_Transcricao" mkdir "dist\TID_Transcricao"
robocopy "build\saida\TID_Transcricao" "dist\TID_Transcricao" /E /MOVE /R:3 /W:2 /NFL /NDL /NJH /NJS
if errorlevel 8 (
  echo Falha ao copiar para dist. O programa pode estar aberto; feche-o e tente de novo.
  goto fim
)
rmdir /s /q build

echo.
echo Pronto: dist\TID_Transcricao\TID_Transcricao.exe
echo Lembre de manter as pastas "ffmpeg" e "modelo\small" ao lado do .exe.

:fim
pause
