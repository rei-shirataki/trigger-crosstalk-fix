@echo off
chcp 65001 >nul
rem 設定画面を TriggerCrosstalkFix.exe にする(Python 3.10 以上が入っている PC で実行)
setlocal
cd /d "%~dp0"
rem 依存は requirements-build.txt でバージョンとハッシュを固定している(pywebview は設定画面を Edge WebView2 で開くため)
rem ハッシュが一致しないものは入れない。pip 自体は上げない(上げると結果が実行のたびに変わる)
python -m pip install --require-hashes -r requirements-build.txt || exit /b 1
python ui\build_app.py || exit /b 1
rem --noconsole: 画面は専用ウィンドウで出すので、コンソールは開かない(ログは設定フォルダの ui.log)
python -m PyInstaller --noconfirm --clean --onefile --noconsole --name TriggerCrosstalkFix ^
  --paths tools --add-data "ui\app.html;ui" ^
  --collect-all openvr ^
  tools\ui_server.py || exit /b 1
echo.
echo dist\TriggerCrosstalkFix.exe を作りました
