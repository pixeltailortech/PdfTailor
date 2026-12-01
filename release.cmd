@echo off
setlocal
cd /d "%~dp0"

rem  NOTE: keep this file pure ASCII. cmd.exe mis-parses batch files that contain
rem  multi-byte characters. Chinese text belongs in README.md / HANDOFF.md.

rem  dotnet/MSBuild localize their own console output to the OS UI language
rem  (zh-TW here). That text is UTF-8 when redirected to a file, but cmd's
rem  "type" reads it back using the active codepage, which is not UTF-8 by
rem  default -> garbled output. Force English diagnostics (ASCII-safe, and
rem  easier to search/paste) and switch the console codepage to UTF-8 as a
rem  backstop for anything else that slips through.
set "DOTNET_CLI_UI_LANGUAGE=en"
set "VSLANG=1033"
chcp 65001 >nul

set "APP=app\PdfTailor\PdfTailor.csproj"
set "SHEET=app\SheetTailor\SheetTailor.csproj"
set "OUTDIR=publish"
set "LOG=%~dp0release-log.txt"
set "STEP=%TEMP%\pt-release-step.txt"
set "INTERACTIVE="
set "CMD=%~1"

if not "%CMD%"=="" goto :resolve

set "INTERACTIVE=1"
echo.
echo   PdfTailor + SheetTailor
echo   ------------------------------------------------
echo     1  app       compile both WPF shells (Release)
echo     2  engine    build the Python engine into publish\engine
echo     3  publish   engine + PdfTailor.exe and SheetTailor.exe into publish\
echo     4  test      run the engine tests
echo     5  run       start PdfTailor from source (engine from source too)
echo     6  clean     remove bin / obj / build folders and publish\
echo     7  sheet     start SheetTailor from source (engine from source too)
echo.
set /p "CMD=Choose 1-7 (or type the name): "
echo.

:resolve
if "%CMD%"=="1" set "CMD=app"
if "%CMD%"=="2" set "CMD=engine"
if "%CMD%"=="3" set "CMD=publish"
if "%CMD%"=="4" set "CMD=test"
if "%CMD%"=="5" set "CMD=run"
if "%CMD%"=="6" set "CMD=clean"
if "%CMD%"=="7" set "CMD=sheet"

echo PdfTailor release log > "%LOG%"
echo command=%CMD%  %DATE% %TIME% >> "%LOG%"

if /i "%CMD%"=="app"     goto :run_app
if /i "%CMD%"=="engine"  goto :run_engine
if /i "%CMD%"=="publish" goto :run_publish
if /i "%CMD%"=="test"    goto :run_test
if /i "%CMD%"=="run"     goto :run_run
if /i "%CMD%"=="clean"   goto :run_clean
if /i "%CMD%"=="sheet"   goto :run_sheet
echo [ERROR] unknown command: %CMD%
echo Usage: release.cmd [app ^| engine ^| publish ^| test ^| run ^| clean ^| sheet]
goto :fail

:run_app
call :need_dotnet || goto :fail
call :step_app || goto :fail
goto :done

:run_engine
call :step_engine || goto :fail
goto :done

:run_publish
call :need_dotnet || goto :fail
call :step_engine || goto :fail
call :step_publish || goto :fail
goto :done

:run_test
call :step_test || goto :fail
goto :done

:run_run
call :need_dotnet || goto :fail
echo Starting PdfTailor from source (the engine is started from engine\ with Python)...
dotnet run --project "%APP%" -c Debug
goto :done

:run_sheet
call :need_dotnet || goto :fail
echo Starting SheetTailor from source (the engine is started from engine\ with Python)...
dotnet run --project "%SHEET%" -c Debug
goto :done

:run_clean
echo The following will be deleted:
echo   app\PdfTailor\bin  app\PdfTailor\obj  app\Tailor.Shared\bin  app\Tailor.Shared\obj
echo   app\SheetTailor\bin  app\SheetTailor\obj
echo   engine\build  engine\dist  %OUTDIR%
set /p "CONFIRM=Delete them? (y/N): "
if /i not "%CONFIRM%"=="y" echo Cancelled.& goto :fail
if exist "app\PdfTailor\bin" rd /s /q "app\PdfTailor\bin"
if exist "app\PdfTailor\obj" rd /s /q "app\PdfTailor\obj"
if exist "app\Tailor.Shared\bin" rd /s /q "app\Tailor.Shared\bin"
if exist "app\Tailor.Shared\obj" rd /s /q "app\Tailor.Shared\obj"
if exist "app\SheetTailor\bin" rd /s /q "app\SheetTailor\bin"
if exist "app\SheetTailor\obj" rd /s /q "app\SheetTailor\obj"
if exist "engine\build" rd /s /q "engine\build"
if exist "engine\dist" rd /s /q "engine\dist"
if exist "%OUTDIR%" rd /s /q "%OUTDIR%"
echo Cleaned.
goto :done


:need_dotnet
where dotnet > nul 2>&1
if errorlevel 1 (
  echo [ERROR] dotnet not found on PATH. Install .NET SDK 9.
  exit /b 1
)
exit /b 0

:step_app
echo.
echo ================ BUILD APP (Release) ================
echo. >> "%LOG%"
echo ===== BUILD APP ===== >> "%LOG%"
call :build_one "%APP%" || exit /b 1
call :build_one "%SHEET%" || exit /b 1
exit /b 0

:build_one
dotnet build "%~1" -c Release --nologo > "%STEP%" 2>&1
set "RC=%ERRORLEVEL%"
type "%STEP%"
type "%STEP%" >> "%LOG%"
exit /b %RC%

:step_engine
echo.
echo ================ BUILD ENGINE ================
echo   (first run creates engine\.venv-build and downloads packages)
echo. >> "%LOG%"
echo ===== BUILD ENGINE ===== >> "%LOG%"
call engine\build-engine.cmd
set "RC=%ERRORLEVEL%"
if exist "engine\build-engine-log.txt" type "engine\build-engine-log.txt" >> "%LOG%"
exit /b %RC%

:step_publish
echo.
echo ================ PUBLISH APP ================
echo. >> "%LOG%"
echo ===== PUBLISH APP ===== >> "%LOG%"
call :publish_one "%APP%" PdfTailor.exe || exit /b 1
call :publish_one "%SHEET%" SheetTailor.exe || exit /b 1
if not exist "%OUTDIR%\engine\pdftailor-engine.exe" (
  echo [ERROR] "%OUTDIR%\engine\pdftailor-engine.exe" is missing - run: release.cmd engine
  exit /b 1
)
copy /y "README.md" "%OUTDIR%\README.md" >nul
if errorlevel 1 echo WARNING: README.md could not be copied to %OUTDIR%.
call :step_notices
exit /b 0

:publish_one
dotnet publish "%~1" -c Release -r win-x64 --self-contained true -o "%OUTDIR%" --nologo > "%STEP%" 2>&1
set "RC=%ERRORLEVEL%"
type "%STEP%"
type "%STEP%" >> "%LOG%"
if not "%RC%"=="0" exit /b %RC%
if not exist "%OUTDIR%\%~2" (
  echo [ERROR] publish reported success but "%OUTDIR%\%~2" is missing.
  exit /b 1
)
exit /b 0

:step_notices
rem  Third-party licence notices next to the exe (publish\THIRD_PARTY_NOTICES.md
rem  and publish\licenses\), generated from what the build really contains.
set "NPY=%~dp0engine\.venv-build\Scripts\python.exe"
if not exist "%NPY%" (
  echo WARNING: engine\.venv-build missing - third-party notices not written. Run: release.cmd engine
  exit /b 0
)
"%NPY%" "%~dp0tools\notices.py" "%OUTDIR%" > "%STEP%" 2>&1
set "RC=%ERRORLEVEL%"
type "%STEP%"
type "%STEP%" >> "%LOG%"
if not "%RC%"=="0" echo WARNING: third-party notices could not be written, see release-log.txt.
"%NPY%" "%~dp0tools\notices.py" "%~dp0." --md-only >> "%LOG%" 2>&1
exit /b 0

:step_test
echo.
echo ================ ENGINE TESTS ================
if not exist "engine\.venv-build\Scripts\python.exe" (
  echo Build venv missing - building the engine once first...
  call engine\build-engine.cmd || exit /b 1
)
"engine\.venv-build\Scripts\python.exe" -m pytest engine\tests -q -W ignore::DeprecationWarning > "%STEP%" 2>&1
set "RC=%ERRORLEVEL%"
type "%STEP%"
type "%STEP%" >> "%LOG%"
exit /b %RC%


:done
echo.
echo ------------------------------------------------
echo   OK: %CMD%
if /i "%CMD%"=="publish" echo   EXE: %~dp0%OUTDIR%\PdfTailor.exe
if /i "%CMD%"=="publish" echo   EXE: %~dp0%OUTDIR%\SheetTailor.exe
echo   log: %LOG%
echo ------------------------------------------------
if defined INTERACTIVE pause
exit /b 0

:fail
echo.
echo ------------------------------------------------
echo   FAILED: %CMD%
echo   full output: %LOG%
echo ------------------------------------------------
if defined INTERACTIVE pause
exit /b 1
