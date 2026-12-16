@echo off
chcp 65001 >nul
rem 設定画面を TriggerCrosstalkFix.exe にする(Python 3.10 以上が入っている PC で実行)
setlocal
cd /d "%~dp0"
rem pywebview: 設定画面を専用ウィンドウ(Edge WebView2)で開くため
python -m pip install --upgrade pip pyinstaller openvr numpy pywebview || exit /b 1
python ui\build_app.py || exit /b 1
rem --noconsole: 画面は専用ウィンドウで出すので、コンソールは開かない(ログは設定フォルダの ui.log)
python -m PyInstaller --noconfirm --clean --onefile --noconsole --name TriggerCrosstalkFix ^
  --paths tools --add-data "ui\app.html;ui" ^
  --collect-all openvr ^
  tools\ui_server.py || exit /b 1
echo.
echo dist\TriggerCrosstalkFix.exe を作りました
