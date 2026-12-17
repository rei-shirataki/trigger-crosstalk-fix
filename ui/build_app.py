#!/usr/bin/env python3
"""Juice が作った design.html は一切変えず、実機に繋ぐための配線などを足して app.html を作る。

  - 擬似データ(模擬のずれ曲線、スライダー、ドラッグ、録画のシミュレーション)を
    ライブモードのときは ui_server.py の API に置き換える
  - 画面の部品の id、クラス、文言は変えない
  - 見た目はデザインのままだが、2つだけ変える(5d): リアルタイムモニターを周りと同じ明るい色にすることと、
    OS がダークモードのときの暗い配色。どちらも CSS を後ろに足して上書きするだけで、元の CSS は消さない
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
html = (HERE / "design.html").read_text(encoding="utf-8")


def sub(old, new):
    global html
    assert html.count(old) == 1, f"置換対象が1つではありません ({html.count(old)}): {old[:60]!r}"
    html = html.replace(old, new)


# 1. ライブモードのフラグ
sub("(() => {\n  // Independent drift calibration profiles",
    "(() => {\n  const LIVE = true; // ui_server.py に繋ぐ\n  // Independent drift calibration profiles")

# 2. 生の値と補正後の値: ライブのときはサーバーから届いた値を使う
sub("""    const rawX = Math.max(-1, Math.min(1, userStick.x + d.x));
    const rawY = Math.max(-1, Math.min(1, userStick.y + d.y));
    const corrX = compEnabled ? Math.max(-1, Math.min(1, rawX - d.x)) : rawX;
    const corrY = compEnabled ? Math.max(-1, Math.min(1, rawY - d.y)) : rawY;
""", """    let rawX = Math.max(-1, Math.min(1, userStick.x + d.x));
    let rawY = Math.max(-1, Math.min(1, userStick.y + d.y));
    let corrX = compEnabled ? Math.max(-1, Math.min(1, rawX - d.x)) : rawX;
    let corrY = compEnabled ? Math.max(-1, Math.min(1, rawY - d.y)) : rawY;
    if (LIVE) { rawX = liveRaw.x; rawY = liveRaw.y; corrX = liveCorr.x; corrY = liveCorr.y; }
""")

# 3. スティックのドラッグはライブでは使わない
sub("""  stickWell.addEventListener('pointerdown', (e) => {
    isDraggingStick = true;""", """  stickWell.addEventListener('pointerdown', (e) => {
    if (LIVE) return;
    isDraggingStick = true;""")

# 4. 補正のオン/オフ
sub("""    vizStatusLabel.textContent = compEnabled ? '補正有効' : '補正オフ';
    updateReadouts();
  });""", """    vizStatusLabel.textContent = compEnabled ? '補正有効' : '補正オフ';
    if (LIVE) api('/api/enabled', { enabled: compEnabled }).catch(() => showToast('サーバーに繋がりません'));
    updateReadouts();
  });""")

# 5. 録画 / 適用 / リセット
sub("""  btnRecord.addEventListener('click', () => {
    if (isRecording) {""", """  btnRecord.addEventListener('click', () => {
    if (LIVE) { liveRecordToggle(); return; }
    if (isRecording) {""")
sub("""  btnSaveApply.addEventListener('click', () => {
    profiles[currentHand].dirty = false;""", """  btnSaveApply.addEventListener('click', () => {
    if (LIVE) { liveApply(); return; }
    profiles[currentHand].dirty = false;""")
sub("""  btnReset.addEventListener('click', () => {
    profiles[currentHand].stepsDone = [false, false, false];""", """  btnReset.addEventListener('click', () => {
    if (LIVE) { liveReset(); return; }
    profiles[currentHand].stepsDone = [false, false, false];""")

# 5a. 手順4(任意): 倒したままトリガーを引く。デザインの手順ボタンと同じ部品を1つ足す
sub("""            <span class="step-text">トリガーを引いたままスティックで円を描く</span>
            <span class="step-state">選択中</span>
          </button>
""", """            <span class="step-text">トリガーを引いたままスティックで円を描く</span>
            <span class="step-state">選択中</span>
          </button>

          <button type="button" class="step-item" data-step="3">
            <span class="step-num">4</span>
            <span class="step-text">(任意)矢印の向きにスティックを端まで倒し、トリガーを1回引き切って離す。8方向、自動で次へ進む</span>
            <span class="step-state">未測定</span>
          </button>
""")
# 「n / 3 完了」は必須の手順1〜3だけを数える(手順4は任意)
sub("    const doneCount = p.stepsDone.filter(Boolean).length;",
    "    const doneCount = p.stepsDone.slice(0, 3).filter(Boolean).length;")

# 5b. ライブでは事実と合わなくなるモック時代の文言だけを直す(レイアウト・色は変えない)
sub('<span class="well-caption">スティック位置 (ドラッグでテスト)</span>',
    '<span class="well-caption">スティック位置 (コントローラーの実測値)</span>')
sub('<span>SteamVR 接続中</span>', '<span id="vrBadgeText">SteamVR 接続中</span>')
sub("""      applyStatusText.textContent = 'テーブル適用済み';""",
    """      applyStatusText.textContent = (LIVE && !liveApplied[currentHand]) ? 'テーブル未適用' : 'テーブル適用済み';
      if (LIVE && !liveApplied[currentHand]) applyDot.style.background = '#9ca3af';""")

# 5b2. 手順4だけを消すボタン。手順4は録り直すことが多いので、手順1〜3を残したまま消せるようにする。
# 部品はリセットと同じ .btn-secondary。手順4の記録があるときだけ出す
sub("""          <button type="button" class="btn-secondary" id="btnReset">""",
    """          <button type="button" class="btn-secondary" id="btnClearHold" hidden title="手順4の記録だけを消します(手順1〜3は残ります)">
            <span>手順4を消す</span>
          </button>
          <button type="button" class="btn-secondary" id="btnReset">""")
sub("</style>", """
  #btnClearHold[hidden] { display: none; }
  /* ボタンが3つになったので、狭い画面では保存ボタンを次の行に送る(文字を折り返さない) */
  .apply-actions { flex-wrap: wrap; }
  .apply-actions button { white-space: nowrap; }
  .rec-meta { flex: 1; min-width: 0; } /* 録画ボタンの横の長いメッセージは、ボタンでなくメッセージ側を折り返す */
</style>""")
sub("    stepProgressText.textContent = `${doneCount} / 3 完了`;",
    """    stepProgressText.textContent = `${doneCount} / 3 完了`;
    const btnClearHold = document.getElementById('btnClearHold');
    if (btnClearHold) btnClearHold.hidden = !(LIVE && p.stepsDone[3]);""")

# 5c. ドライバー登録のポップアップ。部品は既存のもの(.btn-primary / .btn-secondary / 色・角丸・影の変数)だけを使う
DRV_CSS = r'''
  /* ドライバー登録ポップアップ(既存のトークンのみ) */
  .drv-overlay { position: fixed; inset: 0; background: rgba(8, 8, 8, 0.45); display: flex; align-items: center; justify-content: center; z-index: 60; padding: 20px; }
  .drv-overlay[hidden] { display: none; }
  .drv-modal { background: var(--bg-surface); border: 1px solid var(--border-light); border-radius: var(--r-card); box-shadow: var(--shadow-win); padding: 22px 24px; max-width: 420px; width: 100%; display: flex; flex-direction: column; gap: 12px; }
  .drv-title { font-size: 15px; font-weight: 700; color: var(--ink-primary); }
  .drv-body { font-size: 13px; line-height: 1.7; color: var(--ink-secondary); }
  .drv-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 6px; }
  .drv-modal [hidden] { display: none; }
  .drv-modal .btn-primary:disabled { opacity: 0.5; cursor: default; }
  .steam-status { cursor: pointer; } /* 未登録なら登録、登録済みなら解除のポップアップを開く */
  .btn-record { flex-shrink: 0; white-space: nowrap; } /* 「録画を停止」「ここまでで保存」を2行に折らない */
'''
DRV_HTML = r'''<div class="drv-overlay" id="drvOverlay" hidden>
  <div class="drv-modal" role="dialog" aria-modal="true" aria-labelledby="drvTitle">
    <div class="drv-title" id="drvTitle">ドライバーを登録します</div>
    <p class="drv-body" id="drvBody"></p>
    <div class="drv-actions">
      <button type="button" class="btn-secondary" id="drvLater">あとで</button>
      <button type="button" class="btn-primary" id="drvRegister">登録する</button>
    </div>
  </div>
</div>

'''
sub("</style>", DRV_CSS + "</style>")
sub('<div class="toast" id="toast"', DRV_HTML + '<div class="toast" id="toast"')

# 5d. テーマ: リアルタイムモニターを周りと同じ明るい色にし、OS がダークモードのときは全体を暗くする。
# 元のデザインはモニターだけを暗い「計測器の窓」にしていたが、周りと揃えたいという要望で変える。
# --win-* は録画ボタンとトーストも使っているので、:root ではなく .viz-window の中だけで上書きする
# (CSS 変数は子要素にだけ効く)。canvas は CSS を見ないので、描く色を変数から読むように置き換える
THEME_CSS = r'''
  /* テーマ: canvas の色(ライトの値は元のデザインと同じ) */
  :root {
    color-scheme: light dark;
    --chart-zero: var(--border-dark);
    --chart-grid: #f0f0f2;
    --chart-label: var(--ink-muted);
    --chart-cursor: var(--ink-primary);
    --readout-ink: #0d9488;
  }
  /* リアルタイムモニター: カードと同じ明るい面にする */
  .viz-window {
    --win-face: var(--bg-surface);
    --win-toolbar: var(--bg-subtle);
    --win-well: var(--bg-subtle);
    --win-slider: var(--border-mid);
    --win-badge: var(--bg-control);
    --win-text: var(--ink-primary);
    --win-sub: var(--ink-secondary);
    --win-caption: var(--ink-muted);
    --win-badge-ink: var(--ink-secondary);
    --ind-mint: var(--readout-ink);
    --cv-line: #d4d4d8;
    --cv-inner: rgba(0, 0, 0, 0.06);
    --cv-label: var(--ink-muted);
    border: 1px solid var(--border-light);
    box-shadow: none;
  }
  .viz-toolbar { border-bottom: 1px solid var(--border-light); }
  .viz-dot { background: var(--border-dark); }
  /* 明るいティール(#2dd4bf)は薄いグレーの上だと読みにくいので、大きな数値だけ濃くする */
  .viz-window .readout-val.corrected { color: var(--readout-ink); }
  input[type="range"].dark-slider::-webkit-slider-thumb { box-shadow: 0 1px 3px rgba(0, 0, 0, 0.3); }

  /* ダークモード(OS の設定に従う) */
  @media (prefers-color-scheme: dark) {
    :root {
      --bg-page: #0e0e10;
      --bg-surface: #17171a;
      --bg-card: #1a1a1e;
      --bg-subtle: #1f1f23;
      --bg-control: #29292e;
      --ink-primary: #f1f1f3;
      --ink-secondary: #a4a4ab;
      --ink-muted: #7d7d85;
      --ink-footer: #6b6b72;
      --btn-primary-bg: #f1f1f3;
      --btn-primary-hover: #d8d8dc;
      --btn-primary-ink: #0b0b0c;
      --btn-secondary-bg: #26262b;
      --btn-secondary-ink: #ececee;
      --win-face: #303036;          /* 録画ボタンとトースト。暗い面の上でも見分けられる明るさ */
      --accent-violet: #a78bfa;
      --border-light: #29292e;
      --border-mid: #323238;
      --border-dark: #3d3d44;
      --shadow-panel: 0 24px 64px rgba(0, 0, 0, 0.4);
      --shadow-win: 0 20px 50px rgba(0, 0, 0, 0.55);
      --chart-grid: #232327;
      --readout-ink: #6ee7b7;
    }
    .viz-window {
      --cv-line: #45454c;
      --cv-inner: rgba(255, 255, 255, 0.06);
    }
    .btn-secondary:hover { background: var(--bg-control); }
    .btn-record:hover { background: #3a3a41; }
    .step-item.active .step-num { color: var(--bg-surface); }
    .step-item.done .step-state { color: #4ade80; }
    .drv-overlay { background: rgba(0, 0, 0, 0.6); }
  }
'''
sub("</style>", THEME_CSS + "</style>")


def sub_n(old, new, n):
    """old がちょうど n 回あるときだけ全部置き換える"""
    global html
    assert html.count(old) == n, f"置換対象が{n}つではありません ({html.count(old)}): {old[:60]!r}"
    html = html.replace(old, new)


# canvas: スティックの円(モニターの中の変数を canvas 要素から読む)
sub("""  function drawStick(rawX, rawY, corrX, corrY) {
    const { ctx, w, h } = sizeCanvas(stickCanvas);""", """  const cssVar = (el, name) => getComputedStyle(el).getPropertyValue(name).trim();

  function drawStick(rawX, rawY, corrX, corrY) {
    const { ctx, w, h } = sizeCanvas(stickCanvas);
    const cvLine = cssVar(stickCanvas, '--cv-line');""")
sub_n("    ctx.strokeStyle = '#3a3a3e';\n", "    ctx.strokeStyle = cvLine;\n", 2)
sub("    ctx.strokeStyle = 'rgba(255,255,255,0.06)';", "    ctx.strokeStyle = cssVar(stickCanvas, '--cv-inner');")
sub("""    ctx.arc(kx, ky, 5.5, 0, Math.PI * 2);
    ctx.fill();
  }""", """    ctx.arc(kx, ky, 5.5, 0, Math.PI * 2);
    ctx.fill();

    drawHoldGuide(ctx, cx, cy, radius);
  }

  // 手順4の案内。録画の状態 (window.tcfGuide) に、今の向きと測れた向きが入っている
  function drawHoldGuide(ctx, cx, cy, radius) {
    const g = window.tcfGuide;
    if (!g) return;
    const at = (deg, r) => [cx + Math.cos(deg * Math.PI / 180) * r, cy - Math.sin(deg * Math.PI / 180) * r];
    // 測れた向き: 縁に印
    ctx.fillStyle = '#2dd4bf';
    for (const d of g.done) {
      const [x, y] = at(d, radius);
      ctx.beginPath();
      ctx.arc(x, y, 5, 0, Math.PI * 2);
      ctx.fill();
    }
    if (g.target === null) return;
    // 今の向き: 中心から縁へ太い矢印と、縁の当てる場所
    const col = g.stage === 'pull' ? '#f43f5e' : '#3b82f6';
    const [ex, ey] = at(g.target, radius * 0.92);
    const [bx, by] = at(g.target, radius * 0.25);
    ctx.strokeStyle = col;
    ctx.fillStyle = col;
    ctx.lineWidth = 6;
    ctx.lineCap = 'round';
    ctx.globalAlpha = 0.85;
    ctx.beginPath();
    ctx.moveTo(bx, by);
    ctx.lineTo(ex, ey);
    ctx.stroke();
    const a = -g.target * Math.PI / 180;
    ctx.beginPath();
    ctx.moveTo(ex + Math.cos(a) * 10, ey + Math.sin(a) * 10);
    ctx.lineTo(ex + Math.cos(a + 2.4) * 16, ey + Math.sin(a + 2.4) * 16);
    ctx.lineTo(ex + Math.cos(a - 2.4) * 16, ey + Math.sin(a - 2.4) * 16);
    ctx.closePath();
    ctx.fill();
    ctx.lineWidth = 8;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, a - 0.3, a + 0.3);
    ctx.stroke();
    ctx.globalAlpha = 1;
    ctx.lineCap = 'butt';
    ctx.font = '700 13px Inter, sans-serif';
    ctx.textAlign = 'center';
    const [tx, ty] = at(g.target + 180, radius * 0.5);  // 矢印と反対側に書いて重ねない
    ctx.fillText(g.stage === 'pull' ? 'トリガーを引き切って離す' : `${g.index + 1}/${g.total} この向きの端へ`, tx, ty + 4);
    ctx.textAlign = 'start';
  }""")
sub("    ctx.fillStyle = '#7a7a80';", "    ctx.fillStyle = cssVar(stickCanvas, '--cv-label');")
# canvas: ずれのグラフ
sub("""  function drawGraph() {
    const { ctx, w, h } = sizeCanvas(driftGraph);""", """  function drawGraph() {
    const { ctx, w, h } = sizeCanvas(driftGraph);
    const chartLabel = cssVar(driftGraph, '--chart-label');""")
sub("      ctx.strokeStyle = v === 0 ? '#dddddd' : '#f0f0f2';",
    "      ctx.strokeStyle = cssVar(driftGraph, v === 0 ? '--chart-zero' : '--chart-grid');")
sub_n("      ctx.fillStyle = '#969696';\n", "      ctx.fillStyle = chartLabel;\n", 2)
sub("    ctx.strokeStyle = '#080808';", "    ctx.strokeStyle = cssVar(driftGraph, '--chart-cursor');")
# OS のテーマが切り替わったら描き直す(ライブ中は 40ms ごとに描き直すが、モックやグラフだけのときのため)
sub("  // Initial render\n  setHand('left');", """  if (window.matchMedia) {
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => updateReadouts());
  }

  // Initial render
  setHand('left');""")

# 6. ライブ接続の本体と初期化
LIVE_CODE = r"""  // ===== ライブ接続 (ui_server.py) =====
  const api = (path, body) => fetch(path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  }).then((r) => r.json());
  const clamp1 = (v) => Math.max(-1, Math.min(1, v));
  const interp = (arr, t) => {
    if (!arr || arr.length < 2) return 0;
    const p = Math.min(1, Math.max(0, t)) * (arr.length - 1);
    const i = Math.min(arr.length - 2, Math.floor(p));
    return arr[i] + (arr[i + 1] - arr[i]) * (p - i);
  };
  const STEP_PHASES = ['pull', 'circle0', 'circle1', 'hold'];
  const HAND_LABEL = { left: '左手', right: '右手' };
  let liveRaw = { x: 0, y: 0 };
  let liveCorr = { x: 0, y: 0 };
  const liveApplied = { left: false, right: false };
  let liveConnected = true;
  let liveBusy = false;
  let recPoll = null;

  function setCompUI() {
    compToggle.setAttribute('aria-checked', String(compEnabled));
    compStateText.textContent = compEnabled ? 'ON' : 'OFF';
    compStateText.classList.toggle('off', !compEnabled);
  }

  function setStatusLabel() {
    if (!liveConnected) {
      vizStatusDot.style.background = '#f59e0b';
      vizStatusLabel.textContent = '未接続';
      return;
    }
    vizStatusDot.style.background = compEnabled ? '#2dd4bf' : '#9ca3af';
    vizStatusLabel.textContent = compEnabled ? '補正有効' : '補正オフ';
  }

  async function refreshStatus() {
    const st = await api('/api/status');
    compEnabled = st.enabled;
    setCompUI();
    for (const h of ['left', 'right']) {
      const s = st.hands[h];
      const p = profiles[h];
      p.stepsDone = s.steps;
      p.offX = s.off_x;
      p.offY = s.off_y;
      liveApplied[h] = s.applied;
    }
    updateDriverUI(st);
    setStatusLabel();
    updateStepsUI();
    updateReadouts();
  }

  async function pollLive() {
    if (liveBusy) return;
    liveBusy = true;
    try {
      const s = await api('/api/live?hand=' + currentHand);
      const was = liveConnected;
      liveConnected = !!s.connected;
      if (liveConnected) {
        triggerDepth = s.trigger;
        triggerSlider.value = (s.trigger * 100).toFixed(1);
        const d = getDrift(s.trigger);
        // s.x, s.y は SteamVR に届いている値で、ドライバーが補正していれば補正後。
        // 補正前はドライバーから受け取った s.raw_x, s.raw_y を使う。逆算(補正後 + ずれ)は、
        // 適用済みテーブルと画面のテーブルが違うときや、張り付き中のデッドゾーンでは合わないので、古いドライバーのときだけ使う
        const driverCorrecting = compEnabled && liveApplied[currentHand] && !isRecording;
        if (s.raw_ok) {
          liveRaw = { x: s.raw_x, y: s.raw_y };
          if (driverCorrecting) liveCorr = { x: s.x, y: s.y };
          else liveCorr = compEnabled ? { x: clamp1(s.raw_x - d.x), y: clamp1(s.raw_y - d.y) } : { x: s.raw_x, y: s.raw_y };
        } else if (driverCorrecting) {
          liveCorr = { x: s.x, y: s.y };
          liveRaw = { x: clamp1(s.x + d.x), y: clamp1(s.y + d.y) };
        } else {
          liveRaw = { x: s.x, y: s.y };
          liveCorr = compEnabled ? { x: clamp1(s.x - d.x), y: clamp1(s.y - d.y) } : { x: s.x, y: s.y };
        }
      }
      if (was !== liveConnected) setStatusLabel();
      updateReadouts();
    } catch (e) {
      liveConnected = false;
      setStatusLabel();
    } finally {
      liveBusy = false;
    }
  }

  async function liveRecordToggle() {
    if (isRecording) { await api('/api/record/stop', {}); return; }
    const hand = currentHand;
    const step = activeStep;
    const r = await api('/api/record', { hand, phase: STEP_PHASES[step] });
    if (r.error) { showToast(r.error); return; }
    isRecording = true;
    btnRecord.classList.add('recording');
    recBtnLabel.textContent = '録画を停止';
    recPoll = setInterval(async () => {
      let s;
      try { s = await api('/api/record/status'); } catch (e) { return; }
      recProgressFill.style.width = Math.round(s.progress * 100) + '%';
      recMeta.textContent = s.message;
      // 手順4: 矢印で向きを案内する。3方向以上測れたら、停止でそこまでを保存できる
      window.tcfGuide = s.guide || null;
      if (s.guide) recBtnLabel.textContent = s.guide.done.length >= 3 ? 'ここまでで保存' : '録画を停止';
      if (s.recording) return;
      window.tcfGuide = null;
      clearInterval(recPoll);
      isRecording = false;
      btnRecord.classList.remove('recording');
      if (s.ok) {
        profiles[hand].dirty = true;
        await refreshStatus();
        if (step < 2) activeStep = step + 1;
        showToast(`ステップ ${step + 1} のデータを記録しました`);
      } else {
        recProgressFill.style.width = '0%';
        showToast(s.message);
      }
      updateStepsUI();
    }, 100);
  }

  async function liveApply() {
    const hand = currentHand;
    const r = await api('/api/apply', { hand });
    if (r.error) { showToast(r.error); return; }
    profiles[hand].dirty = false;
    await refreshStatus();
    if (r.warning) { showToast(r.warning); return; }
    const tilt = !r.tilt ? '' : !r.tilt.ok ? '。位置依存あり、補正は完全には効きません'
      : r.tilt.decided === false ? '。位置依存は判定できませんでした' : '';
    // 新しい補正(デッドゾーンと端の頭打ちを入れた補正。ドライバー版 4 以降)を書いたときは、そちらの結果を出す
    const dr = r.drift && r.drift.written && r.drift.driver_ready ? r.drift : null;
    const hold = dr ? (dr.dz > 0 ? `。コントローラーのデッドゾーン ${dr.dz.toFixed(2)} を考えて補正します` : '')
        + (dr.hold_median === null ? '' : `(手順4の位置での残り ${dr.hold_median.toFixed(3)}${dr.ring ? '、向きごとの違いも補正' : ''})`)
      : !r.hold ? '' : r.hold.written ? `。位置依存の補正も入れました(倒した位置のずれ ${r.hold.before.toFixed(3)} → ${r.hold.after.toFixed(3)})`
      : r.hold.ring_max !== null ? '。手順4では位置依存は見つかりませんでした' : `。手順4は使えませんでした: ${r.hold.note}`;
    showToast(`${profiles[hand].label}のテーブルを保存しました。ずれ ${r.before_max.toFixed(3)} → ${r.after_max.toFixed(3)}${tilt}${hold}`);
  }

  async function liveReset() {
    const hand = currentHand;
    await api('/api/reset', { hand });
    profiles[hand].dirty = true;
    activeStep = 0;
    recProgressFill.style.width = '0%';
    recMeta.textContent = '待機中';
    await refreshStatus();
    showToast(`${profiles[hand].label}の測定データをリセットしました`);
  }

  document.getElementById('btnClearHold').addEventListener('click', async () => {
    const hand = currentHand;
    if (isRecording) { showToast('録画中は消せません'); return; }
    const r = await api('/api/reset', { hand, phase: 'hold' });
    if (r.error) { showToast(r.error); return; }
    profiles[hand].dirty = true;
    await refreshStatus();
    showToast(`${profiles[hand].label}の手順4の記録を消しました(手順1〜3は残っています)`);
  });

  // ===== ドライバー登録ポップアップ =====
  const drvOverlay = document.getElementById('drvOverlay');
  const drvTitle = document.getElementById('drvTitle');
  const drvBody = document.getElementById('drvBody');
  const drvLater = document.getElementById('drvLater');
  const drvRegister = document.getElementById('drvRegister');
  const vrBadgeText = document.getElementById('vrBadgeText');
  const vrBadge = vrBadgeText.parentElement;
  let drvInfo = null;
  let drvDismissed = false;
  let drvMode = 'ask';

  function drvShow(mode, msg) {
    drvMode = mode;
    const d = drvInfo || {};
    drvOverlay.hidden = false;
    drvLater.hidden = false;
    drvRegister.hidden = false;
    drvRegister.disabled = false;
    drvLater.textContent = 'あとで';
    drvRegister.textContent = '登録する';
    if (mode === 'ask') {
      drvTitle.textContent = 'ドライバーを登録します';
      drvBody.textContent = 'スティックの補正に使うドライバーを SteamVR に登録します。登録は最初の1回だけです。'
        + (d.legacy && d.legacy.length ? ' 旧版(TriggerDriftComp)のドライバーが登録されているので、二重に補正しないよう、その登録は外します。' : '')
        + (d.steamvr_running ? ' 登録したあと、起動中の SteamVR を一度終了して起動し直してください。' : '');
      if (!d.paths_file) {
        drvBody.textContent = 'SteamVR をまだ一度も起動していないようです。先に SteamVR を起動してから、もう一度このウィンドウを開いてください。';
        drvRegister.disabled = true;
      }
    } else if (mode === 'missing') {
      drvTitle.textContent = 'ドライバーが見つかりません';
      drvBody.textContent = (d.dir_error || '') + '。配布フォルダのまま実行しているか確認してください(exe と同じ場所の driver フォルダを探します)。';
      drvRegister.hidden = true;
      drvLater.textContent = '閉じる';
    } else if (mode === 'busy') {
      drvRegister.disabled = true;
      drvLater.hidden = true;
      drvRegister.textContent = '登録中…';
    } else if (mode === 'done') {
      drvTitle.textContent = '登録しました';
      drvBody.textContent = 'SteamVR を起動し直すと、補正が使えるようになります。' + (msg ? ' ' + msg : '');
      drvRegister.hidden = true;
      drvLater.textContent = '閉じる';
    } else if (mode === 'error') {
      drvTitle.textContent = '登録できませんでした';
      drvBody.textContent = msg;
      drvRegister.textContent = 'もう一度';
    } else if (mode === 'manage') {
      drvTitle.textContent = 'ドライバーの登録を解除します';
      drvBody.textContent = 'SteamVR からこのツールのドライバーの登録を外します(アンインストール)。測定データと補正テーブルは消さないので、あとで登録し直せばそのまま使えます。'
        + (d.steamvr_running ? ' 起動中の SteamVR は、終了するまで補正を続けます。' : '');
      drvLater.textContent = 'キャンセル';
      drvRegister.textContent = '登録を解除';
    } else if (mode === 'unbusy') {
      drvRegister.disabled = true;
      drvLater.hidden = true;
      drvRegister.textContent = '解除中…';
    } else if (mode === 'undone') {
      drvTitle.textContent = '登録を解除しました';
      drvBody.textContent = 'SteamVR を起動し直すと、ドライバーは読み込まれなくなります。もう一度使うときは、上の「ドライバー未登録」を押して登録してください。'
        + (msg ? ' ' + msg : '');
      drvRegister.hidden = true;
      drvLater.textContent = '閉じる';
    } else if (mode === 'unerror') {
      drvTitle.textContent = '登録を解除できませんでした';
      drvBody.textContent = msg;
      drvRegister.textContent = 'もう一度';
    }
    // 解除の確認では、Enter だけで外れてしまわないようキャンセル側に置く
    (drvRegister.hidden || drvRegister.disabled || mode === 'manage' ? drvLater : drvRegister).focus();
  }

  function drvShowFor(d) { drvShow(d.dir_found ? 'ask' : 'missing'); }
  function drvClose() { drvOverlay.hidden = true; drvDismissed = true; }

  drvLater.addEventListener('click', drvClose);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !drvOverlay.hidden && drvMode !== 'busy' && drvMode !== 'unbusy') drvClose();
  });
  async function drvUnregister() {
    drvShow('unbusy');
    try {
      const r = await api('/api/driver/unregister', {});
      if (r.error) { drvShow('unerror', r.error); return; }
      // 解除すると未登録になり、updateDriverUI が登録のポップアップを自動で開き直してしまうので、閉じた扱いにしておく
      drvDismissed = true;
      drvInfo = Object.assign({}, drvInfo, { registered: false });
      drvShow('undone', r.steamvr_running ? 'いま起動中の SteamVR は、いったん終了してください。' : '');
      refreshStatus();
    } catch (e) {
      drvShow('unerror', 'サーバーに繋がりません');
    }
  }
  drvRegister.addEventListener('click', async () => {
    if (drvMode === 'manage' || drvMode === 'unerror') { drvUnregister(); return; }
    drvShow('busy');
    try {
      const r = await api('/api/driver/register', {});
      if (r.error) { drvShow('error', r.error); return; }
      drvInfo = Object.assign({}, drvInfo, { registered: true });
      drvShow('done', r.steamvr_running ? 'いま起動中の SteamVR は、いったん終了してください。' : '');
      refreshStatus();
    } catch (e) {
      drvShow('error', 'サーバーに繋がりません');
    }
  });
  vrBadge.addEventListener('click', () => {
    if (!drvInfo || !drvOverlay.hidden) return;
    if (!drvInfo.registered) { drvDismissed = false; drvShowFor(drvInfo); }
    else drvShow('manage');
  });

  function updateDriverUI(st) {
    drvInfo = st.driver;
    const reg = st.driver.registered;
    vrBadgeText.textContent = !reg ? 'ドライバー未登録' : (st.vr_ok ? 'SteamVR 接続中' : 'SteamVR 未接続');
    vrBadge.classList.toggle('needs-action', !reg);
    vrBadge.title = reg ? 'クリックでドライバーの登録を解除' : 'クリックでドライバーを登録';
    if (!reg && !drvDismissed && drvOverlay.hidden) drvShowFor(st.driver);
  }

  if (LIVE) {
    for (const h of ['left', 'right']) {
      const p = profiles[h];
      p.offX = [];
      p.offY = [];
      p.driftX = (t) => interp(p.offX, t);
      p.driftY = (t) => interp(p.offY, t);
      p.stepsDone = [false, false, false, false];
      p.dirty = false;
    }
    activeStep = 0;
    triggerDepth = 0;
    userStick = { x: 0, y: 0 };
    triggerSlider.style.pointerEvents = 'none'; // ライブでは動かせない(コントローラーに追従する)
    refreshStatus().catch(() => showToast('サーバーに繋がりません'));
    setInterval(pollLive, 40);
  }

  // Initial render
  setHand('left');"""
sub("  // Initial render\n  setHand('left');", LIVE_CODE)

(HERE / "app.html").write_text(html, encoding="utf-8")
# GitHub Actions の Windows ランナーは標準出力が cp1252 で、日本語を print すると落ちる。
# build_exe.bat で PYTHONUTF8 を立てる手もあるが、このスクリプトを直接動かしたときも落ちないようにここで揃える
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
print("app.html を作りました", len(html), "bytes")
