@echo off
chcp 65001 >nul
rem SteamVR にドライバーを登録する。SteamVR は終了してから実行すること
setlocal EnableDelayedExpansion
set "DRV=%~dp0driver\triggercrosstalkfix"
if not exist "%DRV%\driver.vrdrivermanifest" (
  echo driver\triggercrosstalkfix が見つかりません。zip を展開したフォルダで実行してください
  exit /b 1
)

set "VRPATHREG="
for /f "tokens=2,*" %%A in ('reg query "HKCU\Software\Valve\Steam" /v SteamPath 2^>nul ^| find "SteamPath"') do set "STEAM=%%B"
if defined STEAM (
  set "STEAM=!STEAM:/=\!"
  if exist "!STEAM!\steamapps\common\SteamVR\bin\win64\vrpathreg.exe" set "VRPATHREG=!STEAM!\steamapps\common\SteamVR\bin\win64\vrpathreg.exe"
)
if not defined VRPATHREG (
  echo SteamVR の場所を自動で見つけられませんでした。
  set /p "VRPATHREG=vrpathreg.exe のフルパスを入力してください: "
)
if not exist "!VRPATHREG!" (
  echo vrpathreg.exe が見つかりません: !VRPATHREG!
  exit /b 1
)
"!VRPATHREG!" adddriver "%DRV%" || exit /b 1
rem 旧名のドライバーが残っていると補正が二重にかかる。パスが分からないので外すのは利用者に任せ、ここでは知らせるだけ
findstr /i "triggerdriftcomp" "%LOCALAPPDATA%\openvr\openvrpaths.vrpath" >nul 2>&1 && (
  echo.
  echo [注意] 旧版 TriggerDriftComp のドライバーが登録されたままです。補正が二重にかかるので、
  echo        旧版のフォルダの uninstall.bat を実行するか、TriggerCrosstalkFix.exe の登録ボタンで外してください。
)
echo.
echo 登録しました。SteamVR を起動し直してください。
echo 次に TriggerCrosstalkFix.exe を開いて測定します。
