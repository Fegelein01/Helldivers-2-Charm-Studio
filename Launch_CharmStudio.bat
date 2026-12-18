@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
title HD2 Weapon Charm Studio (Portable)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "TEMP=%ROOT%\_temp"
set "TMP=%ROOT%\_temp"
if not exist "%TEMP%" mkdir "%TEMP%"

set "PY="
set "PY_ARGS="

rem 1. Bundled or bootstrapped portable Python inside WeaponCharmStudio\runtime
if exist "%ROOT%\runtime\python.exe" (
  set "PY=%ROOT%\runtime\python.exe"
  goto :found_py
)

rem 2. Blender embedded Python inside WeaponCharmStudio\tools\Blender
for /d %%B in ("%ROOT%\tools\Blender\4.*" "%ROOT%\tools\Blender\3.*") do (
  if exist "%%~fB\python\bin\python.exe" (
    set "PY=%%~fB\python\bin\python.exe"
    goto :found_py
  )
)

rem 3. Auto-installed HD2_Blender_Portable on any common drive
for %%D in (C D E F G H) do (
  if exist "%%D:\HD2_Blender_Portable" (
    for /d %%V in ("%%D:\HD2_Blender_Portable\4.*" "%%D:\HD2_Blender_Portable\3.*") do (
      if exist "%%~fV\python\bin\python.exe" (
        set "PY=%%~fV\python\bin\python.exe"
        goto :found_py
      )
    )
  )
)

rem 4. System Python launcher (py -3)
for /f "delims=" %%P in ('where py 2^>nul') do (
  "%%~fP" -3 -c "import sys; raise SystemExit(0 if sys.version_info[0]>=3 and sys.version_info[1]>=9 else 1)" >nul 2>&1
  if !errorlevel! equ 0 (
    set "PY=%%~fP"
    set "PY_ARGS=-3"
    goto :found_py
  )
)

rem 5. System python.exe on PATH (skip WindowsApps MS Store stub)
for /f "delims=" %%P in ('where python 2^>nul') do (
  echo %%~fP | findstr /i "WindowsApps" >nul
  if !errorlevel! neq 0 (
    "%%~fP" -c "import sys; raise SystemExit(0 if sys.version_info[0]>=3 and sys.version_info[1]>=9 else 1)" >nul 2>&1
    if !errorlevel! equ 0 (
      set "PY=%%~fP"
      goto :found_py
    )
  )
)

rem 6. Blender embedded Python in standard install, Steam, or sibling folders
for /d %%D in ("%ProgramFiles%\Blender Foundation\Blender*" "%LOCALAPPDATA%\Programs\Blender Foundation\Blender*" "%ProgramFiles(x86)%\Steam\steamapps\common\Blender" "D:\SteamLibrary\steamapps\common\Blender" "E:\SteamLibrary\steamapps\common\Blender" "D:\Program Files\Blender Foundation\Blender*" "E:\Program Files\Blender Foundation\Blender*" "%ROOT%\..\Workspace\tools\Blender" "%ROOT%\..\Blender") do (
  for /d %%V in ("%%~fD\4.*" "%%~fD\3.*") do (
    if exist "%%~fV\python\bin\python.exe" (
      set "PY=%%~fV\python\bin\python.exe"
      goto :found_py
    )
  )
)

rem 7. Sibling portable runtime fallback
if exist "%ROOT%\..\IAS2_Conversion_Playbook\worker\runtime\python.exe" (
  set "PY=%ROOT%\..\IAS2_Conversion_Playbook\worker\runtime\python.exe"
  goto :found_py
)

echo ========================================================================
echo  [FIRST-TIME SETUP / THIET LAP LAN DAU]
echo  No Python 3.9+ or Blender 4.x was found on this PC.
echo  Khong tim thay Python 3.9+ hoac Blender 4.x tren may.
echo.
echo  Weapon Charm Studio can download a tiny official Portable Python 3.12
echo  (~11 MB from python.org) into "%ROOT%\runtime" so the Web UI and
echo  Blender 4.5 + HD2SDK Auto-Installer can open right away.
echo  (Ban co dong y tai Python 3.12 Portable ~11 MB tu python.org de mo
echo   giao dien va tinh nang Tu dong cai Blender + HD2SDK khong?)
echo.
echo  Or install manually / Hoac cai thu cong:
echo    Blender 4.5 LTS: https://www.blender.org/download/lts/4-5/
echo    Python 3.12+   : https://www.python.org/downloads/
echo ========================================================================
set "ANS="
set /p "ANS=Agree to download Portable Python 3.12 (~11 MB)? [Y/N]: "
if /i not "!ANS!"=="Y" (
  echo Cancelled. Please install Blender 4.5 LTS or Python 3.10+ and re-run.
  pause
  exit /b 1
)

echo.
echo [Setup] Downloading official Python 3.12.10 embeddable (~11 MB)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $zip=Join-Path $env:TEMP 'py312_embed.zip'; $dst=Join-Path $env:ROOT 'runtime'; Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip' -OutFile $zip -UseBasicParsing; if(Test-Path $dst){Remove-Item $dst -Recurse -Force}; Expand-Archive -Path $zip -DestinationPath $dst -Force; Remove-Item $zip -Force; $pth=Get-ChildItem $dst -Filter 'python*._pth' | Select-Object -First 1; if($pth){ $c=(Get-Content $pth.FullName) -replace '^#\s*import site','import site'; Set-Content $pth.FullName $c -Encoding ASCII }"
if exist "%ROOT%\runtime\python.exe" (
  set "PY=%ROOT%\runtime\python.exe"
  echo [Setup] Portable Python 3.12 ready! Launching Studio Setup Wizard...
  goto :found_py
)

echo [ERROR] Could not download Portable Python. Check your internet connection or install Blender 4.5 LTS manually.
pause
exit /b 1

:found_py
echo [Studio] Using Python: "%PY%" %PY_ARGS%
"%PY%" %PY_ARGS% "%ROOT%\studio_server.py" %*
if %errorlevel% neq 0 (
  echo.
  echo [Studio] Server exited with code %errorlevel%.
  pause
)
