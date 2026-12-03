@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || exit /b 1

set "ANDROID_HOME=%CD%\.tools\android-sdk"
set "ANDROID_SDK_ROOT=%ANDROID_HOME%"
set "ADB=.tools\android-sdk\platform-tools\adb.exe"
set "EMULATOR=%ANDROID_HOME%\emulator\emulator.exe"
set "AVD_NAME=RoadVision_Pixel_7"
set "PACKAGE=ai.roadvision.app"
set "APK=android\app\build\outputs\apk\debug\app-debug.apk"
set "QSETTINGS=HKCU\Software\Android Open Source Project\Emulator\set"

if not exist "%EMULATOR%" (
    echo Android Emulator не найден в SDK проекта.
    goto :failed
)
if not exist "%ADB%" (
    echo ADB не найден в SDK проекта.
    goto :failed
)

rem Emulator preferences are per Windows user; the hardware change is per AVD.
reg add "%QSETTINGS%" /v clipboardSharing /t REG_SZ /d true /f >nul || goto :failed
reg add "%QSETTINGS%" /v forwardShortcutsToDevice /t REG_SZ /d true /f >nul || goto :failed
set "COLD_BOOT="
powershell.exe -NoProfile -NonInteractive -Command ^
    "$ErrorActionPreference = 'Stop'; $dir = $env:ANDROID_AVD_HOME; if (!$dir) { $parent = $env:ANDROID_USER_HOME; if (!$parent) { $parent = Join-Path $env:USERPROFILE '.android' }; $dir = Join-Path $parent 'avd' }; $pointer = Join-Path $dir ($env:AVD_NAME + '.ini'); $avdPath = [regex]::Match([IO.File]::ReadAllText($pointer), '(?m)^path=([^\r\n]+)').Groups[1].Value; if (!$avdPath) { throw 'AVD path is missing' }; $file = Join-Path $avdPath 'config.ini'; $old = [IO.File]::ReadAllText($file); $pattern = '(?m)^[ \t]*hw\.keyboard[ \t]*=[^\r\n]*'; if ($old -match $pattern) { $updated = [regex]::Replace($old, $pattern, 'hw.keyboard=yes') } else { $updated = $old.TrimEnd() + [Environment]::NewLine + 'hw.keyboard=yes' + [Environment]::NewLine }; if ($old -cne $updated) { [IO.File]::WriteAllText($file, $updated, [Text.UTF8Encoding]::new($false)); exit 2 }"
if errorlevel 3 goto :failed
if errorlevel 2 (
    set "COLD_BOOT=-no-snapshot-load"
) else if errorlevel 1 (
    goto :failed
)

call :find_device
if not defined SERIAL (
    echo Запускаем виртуальный Pixel 7...
    start "" "%EMULATOR%" -avd "%AVD_NAME%" -accel on -gpu auto -no-boot-anim %COLD_BOOT%
    if errorlevel 1 goto :failed
)

set /a LEFT=90 >nul
:wait_for_boot
call :find_device
if defined SERIAL (
    %ADB% -s %SERIAL% shell getprop sys.boot_completed 2>nul | findstr /x /c:"1" >nul
    if not errorlevel 1 goto :open_app
)
if %LEFT% leq 0 (
    echo Эмулятор не успел загрузиться. Проверьте его окно и запустите батник ещё раз.
    goto :failed
)
set /a LEFT-=1 >nul
timeout /t 2 /nobreak >nul 2>&1 || powershell.exe -NoProfile -NonInteractive -Command "Start-Sleep -Seconds 2"
goto :wait_for_boot

:open_app
%ADB% -s %SERIAL% shell pm path %PACKAGE% 2>nul | findstr /b /c:"package:" >nul
if errorlevel 1 (
    if not exist "%APK%" (
        echo Сначала соберите APK по инструкции в docs\ANDROID.md.
        goto :failed
    )
    %ADB% -s %SERIAL% install -r "%APK%" || goto :failed
)
%ADB% -s %SERIAL% shell am start -W -n "%PACKAGE%/.MainActivity" || goto :failed
popd
exit /b 0

:find_device
set "SERIAL="
for /f "tokens=1,2" %%A in ('%ADB% devices') do (
    if "%%B"=="device" call :match_avd "%%A"
    if "%%B"=="offline" call :match_avd "%%A"
)
exit /b 0

:match_avd
set "CANDIDATE=%~1"
if /i not "%CANDIDATE:~0,9%"=="emulator-" exit /b 0
%ADB% -s %CANDIDATE% emu avd name 2>nul | findstr /l /x /c:"%AVD_NAME%" >nul
if not errorlevel 1 set "SERIAL=%CANDIDATE%"
exit /b 0

:failed
echo.
echo Не удалось открыть RoadVision AI. Подробности указаны выше.
pause
popd
exit /b 1
