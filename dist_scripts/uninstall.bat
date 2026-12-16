@echo off
chcp 65001 >nul
rem SteamVR からドライバーの登録を外す。SteamVR は終了してから実行すること
rem 遅延展開を使わない理由は install.bat と同じ(パスに ! があると壊れる)
setlocal DisableDelayedExpansion
set "DRV=%~dp0driver\triggercrosstalkfix"
set "VRPATHREG="
set "STEAM="
for /f "tokens=2,*" %%A in ('reg query "HKCU\Software\Valve\Steam" /v SteamPath 2^>nul ^| find "SteamPath"') do set "STEAM=%%B"
if not defined STEAM goto :ask_path
set "STEAM=%STEAM:/=\%"
if exist "%STEAM%\steamapps\common\SteamVR\bin\win64\vrpathreg.exe" set "VRPATHREG=%STEAM%\steamapps\common\SteamVR\bin\win64\vrpathreg.exe"
if defined VRPATHREG goto :remove

:ask_path
echo SteamVR の場所を自動で見つけられませんでした。
set /p "VRPATHREG=vrpathreg.exe のフルパスを入力してください: "
if defined VRPATHREG set "VRPATHREG=%VRPATHREG:"=%"
if not defined VRPATHREG goto :not_found
if exist "%VRPATHREG%" goto :remove

:not_found
echo vrpathreg.exe が見つかりません: "%VRPATHREG%"
exit /b 1

:remove
"%VRPATHREG%" removedriver "%DRV%" || exit /b 1
echo 登録を外しました。設定と記録は %%LOCALAPPDATA%%\TriggerCrosstalkFix に残っています
