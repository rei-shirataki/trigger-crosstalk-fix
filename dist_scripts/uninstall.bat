@echo off
chcp 65001 >nul
rem SteamVR からドライバーの登録を外す。SteamVR は終了してから実行すること
setlocal EnableDelayedExpansion
set "DRV=%~dp0driver\triggercrosstalkfix"
for /f "tokens=2,*" %%A in ('reg query "HKCU\Software\Valve\Steam" /v SteamPath 2^>nul ^| find "SteamPath"') do set "STEAM=%%B"
if defined STEAM set "STEAM=!STEAM:/=\!"
set "VRPATHREG=!STEAM!\steamapps\common\SteamVR\bin\win64\vrpathreg.exe"
if not exist "!VRPATHREG!" set /p "VRPATHREG=vrpathreg.exe のフルパスを入力してください: "
"!VRPATHREG!" removedriver "%DRV%" || exit /b 1
echo 登録を外しました。設定と記録は %%LOCALAPPDATA%%\TriggerCrosstalkFix に残っています
