@echo off
setlocal DisableDelayedExpansion
if "%~1"=="sdk-doctor" goto sdk_doctor
if "%~1"=="build" goto build
exit /b 64

:sdk_doctor
call "%QNX_ENV_SCRIPT%" >nul 2>&1
@set "RL_INIT_RC=%errorlevel%"
@echo off
echo [rl] init %RL_INIT_RC%
if not "%RL_INIT_RC%"=="0" exit /b 3

call :begin layout
call :check_layout
if errorlevel 1 goto bad_layout
echo QNX_HOST and QNX_TARGET match the selected SDK; Neutrino header and x86_64 library directory exist.
call :end 0

call :begin where-qcc
"%SystemRoot%\System32\where.exe" qcc
call :end %errorlevel%
call :begin where-uppercase-qcc
"%SystemRoot%\System32\where.exe" QCC
call :end %errorlevel%
call :begin where-cxx
"%SystemRoot%\System32\where.exe" q++
call :end %errorlevel%
call :begin where-mkqnximage
"%SystemRoot%\System32\where.exe" mkqnximage
call :end %errorlevel%
call :begin where-make
"%SystemRoot%\System32\where.exe" make
call :end %errorlevel%

call :begin variants
"%RL_HOST_ROOT%\usr\bin\qcc.exe" -V
call :end %errorlevel%
call :begin version
"%RL_HOST_ROOT%\usr\bin\qcc.exe" --version
call :end %errorlevel%
call :begin image-help
call "%QNX_SDP_PATH%\host\common\bin\mkqnximage.bat" --help=brief
@set "RL_IMAGE_RC=%errorlevel%"
@echo off
call :end %RL_IMAGE_RC%
exit /b 0

:bad_layout
echo Initialized SDK paths or x86_64 target files do not match the expected layout.
call :end 3
exit /b 3

:begin
echo [rl] begin %~1
>&2 echo [rl] begin %~1
exit /b 0

:end
echo [rl] end %~1
>&2 echo [rl] end %~1
exit /b 0

:check_layout
if not defined QNX_HOST exit /b 3
if not defined QNX_TARGET exit /b 3
for %%I in ("%QNX_HOST%\.") do set "RL_HOST_ROOT=%%~fI"
for %%I in ("%QNX_TARGET%\.") do set "RL_TARGET_ROOT=%%~fI"
if /i not "%RL_HOST_ROOT%"=="%QNX_SDP_PATH%\host\win64\x86_64" (
    echo QNX_HOST does not resolve to the expected SDK host subtree.
    exit /b 3
)
if /i not "%RL_TARGET_ROOT%"=="%QNX_SDP_PATH%\target\qnx" (
    echo QNX_TARGET does not resolve to the expected SDK target subtree.
    exit /b 3
)
if not exist "%RL_TARGET_ROOT%\usr\include\sys\neutrino.h" (
    echo Missing target Neutrino header.
    exit /b 3
)
if not exist "%RL_TARGET_ROOT%\x86_64\lib\" (
    echo Missing target x86_64 library directory.
    exit /b 3
)
exit /b 0

:build
call "%QNX_ENV_SCRIPT%" >nul 2>&1
@set "RL_INIT_RC=%errorlevel%"
@echo off
echo [rl] init %RL_INIT_RC%
if not "%RL_INIT_RC%"=="0" exit /b 3
call :check_layout
if errorlevel 1 exit /b 3
"%RL_HOST_ROOT%\usr\bin\make.exe" -f target/Makefile "BUILD_DIR=%RL_BUILD_DIR%" "CXX_DRIVER=%RL_CXX_DRIVER%" "CXX_MODE=%RL_CXX_MODE%"
exit /b %errorlevel%
