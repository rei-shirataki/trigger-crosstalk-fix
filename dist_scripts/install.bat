@echo off
chcp 65001 >nul
rem SteamVR にドライバーを登録する。SteamVR は終了してから実行すること
rem 遅延展開は使わない。有効だと、展開先のパスに ! があると消えて別のパスになる。
rem かわりに、変数を set した直後のブロック内では使わない(if は 1 行にして goto で分ける)。
rem ( ) のブロックに %変数% を書くと、パスに ) があるときブロックが途中で閉じるので、それも避ける
setlocal DisableDelayedExpansion
set "DRV=%~dp0driver\triggercrosstalkfix"
if exist "%DRV%\driver.vrdrivermanifest" goto :find_steam
echo driver\triggercrosstalkfix が見つかりません。zip を展開したフォルダで実行してください
exit /b 1

:find_steam
set "VRPATHREG="
set "STEAM="
for /f "tokens=2,*" %%A in ('reg query "HKCU\Software\Valve\Steam" /v SteamPath 2^>nul ^| find "SteamPath"') do set "STEAM=%%B"
if not defined STEAM goto :ask_path
set "STEAM=%STEAM:/=\%"
if exist "%STEAM%\steamapps\common\SteamVR\bin\win64\vrpathreg.exe" set "VRPATHREG=%STEAM%\steamapps\common\SteamVR\bin\win64\vrpathreg.exe"
if defined VRPATHREG goto :register

:ask_path
echo SteamVR の場所を自動で見つけられませんでした。
set /p "VRPATHREG=vrpathreg.exe のフルパスを入力してください: "
rem 「パスのコピー」で貼ると前後に " が付くので外す
if defined VRPATHREG set "VRPATHREG=%VRPATHREG:"=%"
if not defined VRPATHREG goto :not_found
if exist "%VRPATHREG%" goto :register

:not_found
echo vrpathreg.exe が見つかりません: "%VRPATHREG%"
exit /b 1

:register
"%VRPATHREG%" adddriver "%DRV%" || exit /b 1
rem 旧名のドライバーが残っていると補正が二重にかかる。パスが分からないので外すのは利用者に任せ、ここでは知らせるだけ
findstr /i "triggerdriftcomp" "%LOCALAPPDATA%\openvr\openvrpaths.vrpath" >nul 2>&1 || goto :done
echo.
echo [注意] 旧版 TriggerDriftComp のドライバーが登録されたままです。補正が二重にかかるので、
echo        旧版のフォルダの uninstall.bat を実行するか、TriggerCrosstalkFix.exe の登録ボタンで外してください。

:done
echo.
echo 登録しました。SteamVR を起動し直してください。
echo 次に TriggerCrosstalkFix.exe を開いて測定します。
