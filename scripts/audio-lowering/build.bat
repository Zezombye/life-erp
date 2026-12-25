@echo off
rem Compiles apo.cpp into build\audio-lowering-apo.dll. Only compiles: nothing is registered, installed or run.
setlocal

set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" (
    echo error: vswhere.exe not found, install Visual Studio with the "Desktop development with C++" workload
    exit /b 1
)

set "VSDIR="
for /f "usebackq delims=" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSDIR=%%i"
if not defined VSDIR (
    echo error: no Visual Studio installation with the x64 C++ tools was found
    exit /b 1
)

rem vcvars64.bat itself looks for vswhere.exe on the PATH
set "PATH=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer;%PATH%"
call "%VSDIR%\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 (
    echo error: vcvars64.bat failed
    exit /b 1
)

cd /d "%~dp0"
if errorlevel 1 exit /b 1
if not exist build mkdir build
if errorlevel 1 exit /b 1

rem C runtime: the Visual C++ part is linked statically (/MT), so the DLL does not need the Visual C++ redistributable, and the universal
rem part comes from the ucrtbase.dll that ships with Windows (ucrt.lib instead of libucrt.lib), which is what the SDK's APO base library expects.
rem /MANIFEST:NO: an embedded manifest keeps an APO from loading in the protected audio engine.
cl /nologo /std:c++17 /EHsc /W4 /WX /O2 /MT /utf-8 /DUNICODE /D_UNICODE /LD /Fo"build\\" /Fe"build\audio-lowering-apo.dll" apo.cpp ^
    /link /WX /DEF:apo.def /MANIFEST:NO /IMPLIB:"build\audio-lowering-apo.lib" /NODEFAULTLIB:libucrt.lib /DEFAULTLIB:ucrt.lib ^
    AudioBaseProcessingObjectV140.lib ole32.lib advapi32.lib
if errorlevel 1 exit /b 1

echo built build\audio-lowering-apo.dll
