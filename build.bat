@echo off
setlocal
cd /d "%~dp0"

set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" (
  echo vswhere.exe not found. Install Visual Studio with the Desktop development with C++ workload.
  exit /b 1
)

set "VS="
for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
if not defined VS (
  echo No Visual Studio installation with the MSVC x64 toolset was found.
  exit /b 1
)

call "%VS%\VC\Auxiliary\Build\vcvars64.bat"
if errorlevel 1 exit /b 1

rc /nologo /fo jarvis_launcher.res jarvis_launcher.rc
if errorlevel 1 exit /b 1

cl /nologo /EHsc /std:c++17 /O2 /utf-8 /W3 /DUNICODE /D_UNICODE jarvis_launcher.cpp jarvis_launcher.res /Fe:jarvis-bridge.exe /link /SUBSYSTEM:WINDOWS Winhttp.lib Ws2_32.lib
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" exit /b %RC%

echo Built jarvis-bridge.exe
exit /b 0
