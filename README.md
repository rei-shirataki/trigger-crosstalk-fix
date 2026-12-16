# TriggerCrosstalkFix

[![WARN-LLM GENERATED](https://img.shields.io/badge/WARN-LLM%20GENERATED-FF6347)](https://github.com/40ants/ai-badges)

Quest 3 コントローラーのスティックを TMR に交換したとき、トリガーを引くたびにマグネットの影響でスティックが動いてしまう問題を、
**トリガーの深さに応じて SteamVR に入る入力値を引き算する**ことで補正するツールです(PC VR 専用)。

実機(Quest 3 + Quest Touch Plus コントローラーと Windows の SteamVR)で動作を確認済みです。ただし完全には補正できず、**ないよりはマシ**くらいの効き目です
(理由は下の「補正できないもの」を参照)。

> [!WARNING]
> **最大の注意点: Touch Plus コントローラーの場合、TMR スティックに交換できるのは前期型だけです**
>
> 検証は Quest Touch Plus コントローラーで行いました。Touch Plus コントローラーには前期型と後期型があり、
> TMR スティックに交換できるのは前期型だけです。後期型には交換できないので、このツールも使えません。
>
> この制限は Touch Plus コントローラーだけのもので、Quest Pro コントローラーなどは TMR スティックに交換しても問題ないようです
> (このツールでの動作は未確認です)。
>
> 前期型と後期型は、分解したときのアンテナ線の有無で見分けます。
>
> | アンテナ | 型 | TMR スティック |
> |---|---|---|
> | アンテナ線がある | 前期型 | 対応 |
> | アンテナ線がなく、基板に内蔵のアンテナ | 後期型 | 非対応 |

```
補正後のスティック値 = 生のスティック値 − ずれ量(トリガーの深さ)
```

## 構成

| 場所 | 役割 | 動くとき |
|---|---|---|
| `driver/` | SteamVR ドライバー(C++)。`IVRDriverInput` をフックして補正する | **プレイ中ずっと**(vrserver の中。メモリは数MB) |
| `tools/ui_server.py` + `ui/app.html` | 設定画面(測定・グラフ・保存と適用)。画面は Juice-1 のデザイン | 測定し直すときだけ |
| `tools/fit.py` | 記録からトリガー深さごとのずれ量テーブルを作る | 同上 |
| `tools/measure.py` | 画面を使わないコマンドライン版の測定 | 同上 |
| `tools/tcf_common.py` | 上の3つが共有する処理(設定フォルダ、補正のオン/オフ、ドライバーの生の値の読み取り) | 同上 |
| `core/compensate.hpp` | テーブルの読み込みと補間(依存なし) | ドライバーに組み込み |

設定フォルダ `%LOCALAPPDATA%\TriggerCrosstalkFix\` に `samples.csv` `table.txt` `enabled.txt` を置きます。
(`*.lock` は、設定画面・`measure.py`・`fit.py` が同時に書いて互いの結果を消さないためのロック用の空ファイルです。)
ドライバーは `table.txt` と `enabled.txt` を約1秒ごとに読み直すので、**適用に SteamVR の再起動は要りません**。

## 使い方(Windows)

### 最短: GitHub Actions でビルドした exe 版

設定画面は `TriggerCrosstalkFix.exe`(Python なしで動く単一ファイル)にできます。ドライバーは SteamVR が読み込む DLL なので exe にはならず、
exe と一緒に配布フォルダへまとめます。このフォルダごと GitHub にプッシュして、次のどちらかで `.github/workflows/build.yml` を動かします。

- Actions タブの `build` を `Run workflow` で実行する
- `v1.0.0` のようなタグをプッシュする

できあがる `TriggerCrosstalkFix` フォルダ(Artifacts からダウンロード)の中身:

```
TriggerCrosstalkFix.exe      設定画面(ダブルクリックで専用ウィンドウが開く)
install.bat / uninstall.bat   ドライバーの登録 / 登録解除(手動で使いたいとき用)
driver\triggercrosstalkfix\   ドライバー本体
```

1. `TriggerCrosstalkFix.exe` を開きます。ドライバーが未登録なら、画面に「ドライバーを登録します」のポップアップが出るので「登録する」を押します(登録は最初の1回だけ)。
   - 登録済みかどうかは SteamVR の設定ファイル `openvrpaths.vrpath` を見て判断します。SteamVR を一度も起動していないと、このファイルが無いので、先に SteamVR を起動してください。
   - 「あとで」で閉じても、画面上部の「ドライバー未登録」を押せば再表示できます。
   - 登録は SteamVR 付属の `vrpathreg.exe` で行い、使えないときは `openvrpaths.vrpath` を直接書き換えます(書き換え前に `.bak` を残します)。
2. SteamVR を(起動中なら一度終了して)起動し直します
3. 下の「2. 測定して適用する」の手順で測定します

登録を解除(アンインストール)したいときは、登録済みの状態で画面上部の「SteamVR 接続中 / 未接続」を押し、「登録を解除」を押します。
新旧(`triggercrosstalkfix` / `triggerdriftcomp`)どちらのフォルダ名の登録も外します。測定データと補正テーブル(設定フォルダ)は消さないので、登録し直せばそのまま使えます。
起動中の SteamVR は終了するまでドライバーを読み込んだままです。

ポップアップを使わず手動で登録したいときは、SteamVR を終了して `install.bat` を実行してください(解除は `uninstall.bat`)。

Actions を使わず手元で作るなら、Python 3.12〜3.15 の PC で `build_exe.bat` を実行すると `dist\TriggerCrosstalkFix.exe` ができます(ドライバーは下の手順 1)。
依存は `requirements-build.txt` でバージョンとハッシュを固定しているので、そこに無い版の Python や、改ざんされたパッケージでは止まります。
exe は約30MBです(numpy を含むため)。設定画面は専用ウィンドウ(Windows 標準の Edge WebView2)で開き、ウィンドウを閉じると終了します。
Windows がダークモードなら、画面も暗い配色になります。コンソールは開きません。起動時のメッセージやエラーは設定フォルダの `ui.log` に書かれます。
WebView2 が使えない PC ではブラウザで開き、終了用の小さなダイアログが出ます(OK で終了)。

### 1. ドライバーを自分でビルドして入れる

```
git clone --depth 1 --branch v2.18.4 https://github.com/ValveSoftware/openvr.git
rem CI はタグではなくコミット 89a78f2224fae83a99334ee87609be92daed17f1 で固定している(同じもの)
cmake -S driver -B build -A x64 -DOPENVR_HEADERS=C:\path\to\openvr\headers
cmake --build build --config Release
```

`build\package\triggercrosstalkfix\` ができます(`driver.vrdrivermanifest` と `bin\win64\driver_triggercrosstalkfix.dll`)。
マニフェストだけを書き換えたときも、ビルドし直せば新しいものに置き換わります。
このフォルダを SteamVR に登録します。

```
"C:\Program Files (x86)\Steam\steamapps\common\SteamVR\bin\win64\vrpathreg.exe" adddriver C:\...\build\package\triggercrosstalkfix
```

SteamVR を再起動します。**DriftFix など、入力に介入する他のツールとは同時に使わないでください。**

### 2. 測定して適用する

```
pip install openvr numpy pywebview
python tools\ui_server.py
```

(exe 版なら `TriggerCrosstalkFix.exe` を開くだけです。)設定画面のウィンドウが開きます。ブラウザで開きたいときは `--browser` を付けます(`http://127.0.0.1:8765/`。使用中なら空いているポート)。左右を選び、手順1〜3を順に録画して、「テーブルを保存して適用」を押します。

1. スティックを離したまま、トリガーを最後までゆっくり何度か引く。引き切ったら、強弱をつけて握り込む(このデータでテーブルを作ります)
   - トリガーの値は引き切ると 1.0 で止まりますが、そこから握り込むとコントローラーがたわんで、ずれがさらに増えます。
     この分はトリガーの値では区別できないので、握り込みで動いた範囲を記録し、トリガーが 1.0 の間だけ
     その線に沿った細長いデッドゾーンで消します(テーブルの `sat` 行)。範囲を超えて倒した分は、そのまま操作として通ります
2. トリガーを離して、スティックを端まで倒して円を描く
3. トリガーを引いたまま、スティックを端まで倒して円を描く(2と3は、ずれが倒し具合に依存していないかの確認用)
4. (任意)スティックを途中まで(半分くらい)倒して止めたまま、トリガーをゆっくり引いて戻す。少し止めてから向きを変えて、8方向くらい繰り返す
   - 倒した位置でずれ量が変わる(位置依存)ときに、その分も引くためのデータです。3方向以上、片側に寄らない向きで記録してください
   - トリガーを離していたときの位置を「本当の位置」とするので、往復の前後でスティックが 0.03 以上動いた往復は使いません。
     輪ゴムなどでスティックを倒した位置に止められると、人差し指につられて親指が動く分の誤差がなくなります
   - 位置依存が 0.01 未満なら、テーブルは手順1〜3だけのときと同じになります。位置依存の分(テーブルの `ring` 行)を書いたときは、
     **ドライバーも同じ版に更新してください**。古いドライバーは `ring` 行のあるテーブルを読めません(起動中は前のテーブルのまま、
     SteamVR を再起動すると補正なし)。そのため設定画面は、動いているドライバーが古ければ `ring` 行を書かずに保存して警告します

録画では、ドライバーが受け取った補正前の値を記録します(SteamVR から読める値は補正後なので使いません)。
そのため録画中も補正はかかったままです。古いドライバーなどで補正前の値が届かないときだけ、録画中に補正をオフにして、終われば戻します。
録画中に画面を閉じるなどしてオフのまま残っても、次に設定画面(または `measure.py`)を起動したときにオンへ戻します。
`measure.py` も同じ扱いで、同じ手・同じ手順の古い記録は置き換えます。

### 3. うまくいっているか確認する

SteamVR のログ `C:\Program Files (x86)\Steam\logs\vrserver.txt` で `[TriggerCrosstalkFix]` を探します。

- `component /input/joystick/x ... <- 補正に使う` が出ていれば、フックは入力を捕まえています
- 約30秒ごとに `稼働状況: create=... update=... 補正した回数=... 送り直した回数=...` が出ます
  - 「送り直した回数」は、スティックより後にトリガーが届いたため、新しいトリガー値で補正し直したスティックの値を送り直した回数です。
    トリガーを動かすたびに増えるのが正常です(0 のままなら、届く順番がもともと揃っています)
- 1分たっても補正が効いていないと見られるときは `警告` が出ます(下の「実機での確認」を参照)
  - `update=0`: フックが一度も呼ばれていない
  - `スティック軸=0`: 入力は届いているが、スティックの部品を捕まえていない(フックより前に部品が作られた可能性)
  - `トリガー=0`: スティックは捕まえているが、トリガーを捕まえていない(トリガーの深さが分からないので補正できない。設定画面にも補正前の値を出さないので、録画中だけ補正をオフにして測ります)
- `table.txt` を消すと、約1秒後に補正をやめて素通しになります
- `table.txt を読めません: line N: ...` が出たときは、ファイルが壊れています(数でない語、NaN、片方の手の `off_y` 抜け など)。
  ドライバーは前に読めたテーブルで補正を続けるので、設定画面で保存し直してください
- 「非有限値」は、コントローラーのドライバーから NaN / Inf が届いた回数です。その値は補正せずにそのまま渡します
- 「送れなかった回数」は、補正後の値を SteamVR に渡して失敗した回数です。次に入力が届いたときに送り直します

### 旧版(TriggerDriftComp)から移行する

このツールは以前 `TriggerDriftComp` という名前でした。旧版を使っていた場合は、次のように引き継がれます。

- **測定結果**: 新しい設定フォルダ `%LOCALAPPDATA%\TriggerCrosstalkFix\` が無ければ、設定画面かドライバーの起動時に、旧フォルダ `%LOCALAPPDATA%\TriggerDriftComp\` の中身をコピーします。測定し直す必要はありません。旧フォルダは消さずに残すので、不要になったら手で消してください。コピーに失敗したときは新しいフォルダを作らずに旧フォルダをそのまま使い、次の起動でもう一度コピーを試します
- **ドライバーの登録**: 旧ドライバー `triggerdriftcomp` が登録されたままだと、新旧の両方が補正して二重にかかります。設定画面は旧版の登録を見つけると「ドライバー未登録」と表示するので、ポップアップの「登録する」を押してください。新版を登録し、旧版の登録を外します。`install.bat` で手動登録したときは旧版を外さないので、先に旧版のフォルダの `uninstall.bat` を実行してください

## テスト(Linux と Windows(MSVC)で実施済み)

GitHub Actions は PR と main へのプッシュのたびに、Linux(g++)と Windows(MSVC)の両方で下のテストを走らせます。

```
pip install --require-hashes -r requirements-test.txt                                          # テストに使う numpy(版とハッシュを固定)
g++ -std=c++17 -isystem <openvr/headers> -o test_hook tests/test_hook.cpp && ./test_hook      # フック本体
g++ -std=c++17 -o test_compensate tests/test_compensate.cpp && ./test_compensate table.txt    # 補正コア
g++ -std=c++17 -o test_config tests/test_config.cpp && ./test_config                         # 設定ファイルの読み直しと旧フォルダの引き継ぎ
python3 tests/gen_synth.py synth.csv && python3 tools/fit.py --csv synth.csv --out table.txt   # フィット
python3 tests/test_common.py                                                                   # 補正の一時停止と復帰、共有メモリの読み取り、複数プロセスの同時保存
python3 tests/test_ui_server.py                                                                # 録画の同時開始・中断と保存の競合、API の入力検証
python3 tests/test_consistency.py                                                              # Python と C++ に二重に書いた定数・共有メモリの並びが揃っているか
python3 tests/test_fit.py                                                                       # 位置依存の確認(端の頭打ちだけでは警告しないか)と、手順4から位置依存の補正を作れるか
TCF_TEST_COMPENSATE=./test_compensate python3 tests/e2e_mock.py                                # 擬似コントローラーで 録画→適用→補正 を通す
python3 tools/ui_server.py --mock                                                              # 実機なしで画面を試す(--browser でブラウザ、--no-browser で画面なし)
```

MSVC では `cl /std:c++17 /utf-8 /EHsc /DNOMINMAX /I<openvr/headers> tests\test_hook.cpp` のようにビルドします。
`e2e_mock.py` は全体で 300 秒(`TCF_E2E_TIMEOUT` で変更可)を過ぎるか、サーバーが落ちると、その場で失敗して終わります。

## 実機での確認

実機の Quest 3 と Quest Touch Plus コントローラー(前期型)、Windows の SteamVR で、フックが入力に届いて補正がかかることを確認済みです。
Touch Plus の後期型は TMR スティックに交換できないので対象外です(冒頭の「最大の注意点」を参照)。
ずれは減りますが消えきらないので、効き目は「ないよりはマシ」程度と考えてください(下の「補正できないもの」を参照)。

環境によってうまく動かないときは、次を確認してください。

1. **フックが入力に届いているか。** 届いていなければ、vrserver のログに `警告` が出ます(上の「3. うまくいっているか確認する」)。
2. **`measure.py` / `ui_server.py` が読む軸の割り当て。** 既定は スティック=軸0、トリガー=軸1 です。違うときは `python tools\measure.py --probe` で確認し、`--stick-axis` / `--trigger-axis` で直します。

## 補正できないもの

- **トリガーを押し込む強さによるずれ**は完全には補正できません。押し込む強さでマグネットの位置(=スティックのずれ)は変わりますが、
  トリガーの深さの値は変わらないため、補正の手がかりがありません。補正はトリガーの深さだけを見て引くので、
  測定したときと違う強さで押し込むと、その差の分だけずれが残ります(引き切った後の握り込みは手順1の `sat` 行のデッドゾーンで
  ある程度消しますが、これも記録した範囲の中だけです)。
- **静止時の中心のずれ**(トリガーを引かなくても出るずれ)は補正しません。必要なら別のツール(DriftFix の中央補正など)を併用できますが、上の注意の通り同時には使えません。
- **倒し具合によってずれ量が変わる場合**は、手順4を記録すれば補正できます。ただし測るのは1つの半径だけなので、ずれは中心からの距離に比例すると仮定します。
  握り込み(トリガーが 1.0 に張り付いたあと)のずれが倒した位置で変わる分は扱いません。
  手順2・3の記録があれば、適用時に位置依存が残っていないかを確認します。端で値が 1.0 に頭打ちした部分は、ずれで押し出された分が
  失われているので比べられません。両側で比べられる向きが半分に満たないときは「判定できません」と表示します。
- **端で 1.0 に張り付いた分**は、ずれで押し出されて値が失われているため戻せません。

## ライセンス

[MIT License](LICENSE) です。
