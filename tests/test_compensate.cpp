// 補正コアのユニットテスト。使い方: test_compensate [fit.pyが作ったtable.txt]
#include <cmath>
#include <cstdio>
#include <fstream>
#include <sstream>

#include "../core/compensate.hpp"

static int fails = 0;
#define CHECK(cond, msg)                         \
  do {                                           \
    if (!(cond)) { std::printf("NG: %s\n", msg); ++fails; } \
    else std::printf("ok: %s\n", msg);           \
  } while (0)

static bool near(float a, float b, float eps = 1e-4f) { return std::fabs(a - b) <= eps; }

// test_compensate --replay table.txt left|right : 標準入力の「trigger x y」を1行ずつ、ドライバーと同じく状態を持って補正し、
// 「x y」を出す(test_fit.py が Python 版 fit.DriftState と一致するかを確かめる)
static int replay(const char* path, const std::string& hand) {
  std::ifstream f(path);
  std::stringstream ss;
  ss << f.rdbuf();
  tcf::Tables t;
  std::string err;
  if (!tcf::parse_tables(ss.str(), t, &err)) {
    std::fprintf(stderr, "parse error: %s\n", err.c_str());
    return 2;
  }
  const tcf::HandTable& h = hand == "right" ? t.right : t.left;
  tcf::SatState st;
  float tr, x, y, ox, oy;
  while (std::scanf("%f %f %f", &tr, &x, &y) == 3) {
    tcf::correct_xy(h, tr, x, y, &ox, &oy, &st);
    std::printf("%.6f %.6f\n", ox, oy);
  }
  return 0;
}

int main(int argc, char** argv) {
  if (argc == 4 && std::string(argv[1]) == "--replay") return replay(argv[2], argv[3]);
  // 手書きテーブル: bins=3 → t=0,0.5,1 でずれ 0, 0.1, 0.3
  const char* txt =
      "# test\n"
      "hand left\nbins 3\noff_x 0 0.1 0.3\noff_y 0 0 -0.2\n";
  tcf::Tables t;
  std::string err;
  CHECK(tcf::parse_tables(txt, t, &err), "parse ok");
  CHECK(t.left.valid() && !t.right.valid(), "left だけ有効");
  CHECK(near(tcf::lookup(t.left.off_x, 0.0f), 0.0f), "t=0 でずれ0");
  CHECK(near(tcf::lookup(t.left.off_x, 0.25f), 0.05f), "t=0.25 は線形補間");
  CHECK(near(tcf::lookup(t.left.off_x, 1.0f), 0.3f), "t=1 で最大");
  CHECK(near(tcf::lookup(t.left.off_x, 2.0f), 0.3f), "t が範囲外なら端に丸める");
  CHECK(near(tcf::correct_axis(t.left.off_x, 1.0f, 0.3f), 0.0f), "ずれ分を引く");
  CHECK(near(tcf::correct_axis(t.left.off_y, 1.0f, 0.0f), 0.2f), "負のずれは足される");
  CHECK(near(tcf::correct_axis(t.left.off_x, 1.0f, -0.9f), -1.0f), "[-1,1] に丸める");
  CHECK(near(tcf::correct_axis(t.right.off_x, 1.0f, 0.5f), 0.5f), "無効テーブルは素通し");

  // 張り付き時のデッドゾーン: 向き (0.6,0.8)、中心の射影 c=0、範囲 0.02〜0.10、横ずれ 0.01
  tcf::Tables st;
  CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0.3\noff_y 0 0.3\nsat 0.6 0.8 0 0.02 0.10 0.01\n", st, &err),
        "sat 行を parse できる");
  CHECK(st.left.sat.valid && near(st.left.sat.hi, 0.10f), "sat の値を読める");
  float ox, oy;
  const float nx = -0.8f * 0.01f, ny = 0.6f * 0.01f;  // 横ずれ 0.01 の分
  tcf::correct_xy(st.left, 1.0f, 0.6f * 0.06f + nx, 0.8f * 0.06f + ny, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.0f), "張り付き中、握り込みの範囲内のずれは全部消える");
  tcf::correct_xy(st.left, 1.0f, 0.6f * 0.03f + nx, 0.8f * 0.03f + ny, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.0f), "軽く握り込んだだけのずれも消える(引きすぎない)");
  // mid を書いていないので (lo+hi)/2 = 0.06。範囲の外で kSatBlend(0.25) 離れると mid を引く
  tcf::correct_xy(st.left, 1.0f, 0.6f * 0.5f + nx, 0.8f * 0.5f + ny, &ox, &oy);
  CHECK(near(ox, 0.6f * 0.44f) && near(oy, 0.8f * 0.44f), "ずれと同じ向きに大きく倒すと、上限ではなく中央値を引く");
  tcf::correct_xy(st.left, 1.0f, 0.6f * 0.15f + nx, 0.8f * 0.15f + ny, &ox, &oy);
  CHECK(near(ox, 0.6f * (0.15f - 0.092f)) && near(oy, 0.8f * (0.15f - 0.092f)), "範囲を少し超えたところは上限から中央値へ連続に寄せる");
  tcf::correct_xy(st.left, 1.0f, -0.6f * 0.5f + nx, -0.8f * 0.5f + ny, &ox, &oy);
  CHECK(near(ox, -0.6f * 0.56f) && near(oy, -0.8f * 0.56f), "ずれと逆向きに大きく倒しても、下限ではなく中央値を引く");
  tcf::correct_xy(st.left, 1.0f, -0.8f * 0.5f + 0.6f * 0.05f + nx, 0.6f * 0.5f + 0.8f * 0.05f + ny, &ox, &oy);
  CHECK(near(ox, -0.8f * 0.5f) && near(oy, 0.6f * 0.5f), "線と直交する向きの操作はそのまま通る");
  tcf::correct_xy(st.left, 0.99f, 0.5f, 0.5f, &ox, &oy);
  CHECK(near(ox, 0.5f - 0.297f) && near(oy, 0.5f - 0.297f), "トリガー 0.99 ではテーブルを使う");
  tcf::correct_xy(t.left, 1.0f, 0.3f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.2f), "sat が無ければ張り付き中もテーブル");

  // 張り付いた瞬間の位置を覚える方式(ドライバー)。同じ st テーブル: 向き (0.6,0.8)、幅 0.08 → 引ける最大 0.12
  {
    tcf::SatState ss;
    const float bx = 0.5f, by = -0.2f;  // 途中まで倒した位置(生の値)
    tcf::correct_xy(st.left, 0.99f, bx, by, &ox, &oy, &ss);
    CHECK(!ss.active && near(ox, bx - 0.297f) && near(oy, by - 0.297f), "SatState: 張り付く前はテーブルだけ");
    tcf::correct_xy(st.left, 1.0f, bx, by, &ox, &oy, &ss);
    CHECK(ss.active && near(ox, bx - 0.3f) && near(oy, by - 0.3f),
          "SatState: 倒したまま張り付いた瞬間は、握り込みの分をまだ引かない(値が跳ばない)");
    tcf::correct_xy(st.left, 1.0f, bx + 0.6f * 0.1f, by + 0.8f * 0.1f, &ox, &oy, &ss);
    CHECK(near(ox, bx - 0.3f) && near(oy, by - 0.3f), "SatState: 握り込みで動いた分は消える");
    tcf::correct_xy(st.left, 1.0f, bx + 0.6f * 0.2f, by + 0.8f * 0.2f, &ox, &oy, &ss);
    CHECK(near(ox, bx - 0.3f + 0.6f * 0.08f) && near(oy, by - 0.3f + 0.8f * 0.08f),
          "SatState: 引くのは幅 × kSqueezeSpan まで。超えた分はそのまま通る");
    tcf::correct_xy(st.left, 1.0f, bx - 0.6f * 0.1f, by - 0.8f * 0.1f, &ox, &oy, &ss);
    CHECK(near(ox, bx - 0.3f - 0.6f * 0.1f) && near(oy, by - 0.3f - 0.8f * 0.1f),
          "SatState: 握り込みと逆向きの動きは引かない(実際に動いた以上は引かない)");
    tcf::correct_xy(st.left, 1.0f, bx - 0.8f * 0.1f, by + 0.6f * 0.1f, &ox, &oy, &ss);
    CHECK(near(ox, bx - 0.3f - 0.8f * 0.1f) && near(oy, by - 0.3f + 0.6f * 0.1f), "SatState: 握り込みと直交する操作はそのまま通る");
    tcf::correct_xy(st.left, 0.99f, bx + 0.6f * 0.1f, by + 0.8f * 0.1f, &ox, &oy, &ss);
    CHECK(ss.active && near(ox, bx - 0.297f) && near(oy, by - 0.297f),
          "SatState: kSatExit 以上へのちらつきでは覚えた位置を保つ(覚え直して握り込みの分が残らない)");
    tcf::correct_xy(st.left, 0.5f, bx, by, &ox, &oy, &ss);
    CHECK(!ss.active, "SatState: トリガーを戻すと覚えた位置を捨てる");
    tcf::correct_xy(st.left, std::nanf(""), bx, by, &ox, &oy, &ss);
    CHECK(!ss.active && near(ox, bx) && near(oy, by), "SatState: NaN は素通しで、状態も変えない");
    tcf::correct_xy(st.left, 1.0f, 0.0f, 0.0f, &ox, &oy, &ss);
    tcf::correct_xy(st.left, 1.0f, 0.6f * 0.06f, 0.8f * 0.06f, &ox, &oy, &ss);
    CHECK(near(ox, -0.3f) && near(oy, -0.3f), "SatState: 中心で握り込んだときも、これまでと同じく握り込みの分は全部消える");
    tcf::correct_xy(t.left, 1.0f, 0.3f, 0.0f, &ox, &oy, &ss);
    CHECK(!ss.active && near(ox, 0.0f) && near(oy, 0.2f), "SatState: sat が無ければテーブルだけ");
  }
  // 端に押し当てて握り込むと、外向きの分は頭打ちで消え、縁に沿ってずれる。その向きで引く
  {
    tcf::Tables et;
    CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat -0.6 -0.8 0 0 0.2 0\n", et, &err),
          "端の確認用のテーブル");
    tcf::SatState ss;
    tcf::correct_xy(et.left, 1.0f, -1.0f, 0.0f, &ox, &oy, &ss);
    // 真のずれ (-0.6,-0.8)·0.25 は、左端では x が頭打ちして (0,-0.2) に見える
    const float rx = -0.98f, ry = -0.2f;
    tcf::correct_xy(et.left, 1.0f, rx, ry, &ox, &oy, &ss);
    CHECK(near(ox, -1.0f, 0.01f) && near(oy, 0.0f, 0.01f), "SatState: 端では縁に沿う向きで引き、本当の位置 (-1,0) に戻る");
    float sx2, sy2;
    tcf::correct_xy(et.left, 1.0f, rx, ry, &sx2, &sy2);
    CHECK(std::hypot(sx2 + 1.0f, sy2) > 0.05f, "(状態を持たない方式では、端の位置に戻らなかった)");
  }

  // 外周の引き伸ばし: ずれを引かない sat (lo=hi=mid=0) に、どの向きにも 0.8 までしか届かない reach を付ける
  tcf::Tables rt;
  CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat 1 0 0 0 0 0 0\nreach 0.8 0.8 0.8 0.8\n", rt, &err),
        "reach 行を parse できる");
  tcf::correct_xy(rt.left, 1.0f, 0.0f, 0.8f, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 1.0f), "届く範囲いっぱいまで倒すと 1.0 になる");
  tcf::correct_xy(rt.left, 1.0f, 0.0f, 0.4f, &ox, &oy);
  CHECK(near(oy, 0.4f), "倒し具合 0.5 までは変えない(細かい操作の感度を保つ)");
  tcf::correct_xy(rt.left, 1.0f, 0.0f, 0.65f, &ox, &oy);
  CHECK(near(oy, 0.75f), "0.5 から届く範囲までを 0.5〜1.0 に引き伸ばす");
  tcf::correct_xy(rt.left, 0.5f, 0.0f, 0.8f, &ox, &oy);
  CHECK(near(oy, 0.8f), "張り付いていなければ引き伸ばさない");

  // 位置依存の追加のずれ (ring): 半径 0.5、4方向 (0°,90°,180°,270°)、bins=2 (t=0,1)。
  // 0° に倒すとトリガー全開で +0.1、180° では -0.1 だけ x が余計にずれる。90°/270° は追加なし
  const char* ring_txt =
      "hand left\nbins 2\noff_x 0 0.2\noff_y 0 0\n"
      "ring 0.5 4\nring_x 0 0.1 0 0 0 -0.1 0 0\nring_y 0 0 0 0 0 0 0 0\n";
  tcf::Tables gt;
  CHECK(tcf::parse_tables(ring_txt, gt, &err) && gt.left.ring.valid(2), "ring 行を parse できる");
  // 追加のずれはテーブルで引いたあとの位置 p (= 生 - テーブル) で引くので、入力は「テーブル分 + p」で書く
  tcf::correct_xy(gt.left, 1.0f, 0.2f + 0.5f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.5f - 0.1f) && near(oy, 0.0f), "p が R ならその向きの追加のずれを引く");
  tcf::correct_xy(gt.left, 1.0f, 0.2f - 0.5f, 0.0f, &ox, &oy);
  CHECK(near(ox, -0.5f + 0.1f), "反対向きは反対の追加のずれを引く");
  tcf::correct_xy(gt.left, 1.0f, 0.2f + 0.25f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.25f - 0.05f), "R の半分なら追加のずれも半分(中心から線形)");
  tcf::correct_xy(gt.left, 1.0f, 0.2f + 0.7f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.7f - 0.14f), "R より外も中心からの距離に比例");
  tcf::correct_xy(gt.left, 1.0f, 0.2f + 1.0f, 0.0f, &ox, &oy);
  CHECK(near(ox, 1.0f - 0.2f), "半径 1 を超えた分は伸ばさない(生の値が頭打ちしているので)");
  tcf::correct_xy(gt.left, 1.0f, 0.2f + 0.35355f, 0.35355f, &ox, &oy);
  CHECK(near(ox, 0.35355f - 0.05f) && near(oy, 0.35355f), "45° は 0° と 90° の間で補間");
  tcf::correct_xy(gt.left, 0.5f, 0.1f + 0.5f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.5f - 0.05f), "トリガーの深さでも補間");
  tcf::correct_xy(gt.left, 1.0f, 0.2f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.0f), "倒していなければ追加なし(テーブルだけ)");
  tcf::correct_xy(gt.left, 0.0f, 0.5f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.5f), "トリガー 0 では追加なし");

  // 張り付き中は、デッドゾーンで戻した位置に対してトリガー 1.0 の追加分を引く
  tcf::Tables gs;
  CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat 0 1 0 0 0.2 0 0.1\n"
                          "ring 0.5 4\nring_x 0 0.1 0 0 0 -0.1 0 0\nring_y 0 0 0 0 0 0 0 0\n", gs, &err),
        "sat と ring を一緒に parse できる");
  tcf::correct_xy(gs.left, 1.0f, 0.0f, 0.15f, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.0f), "中心で握り込んだだけのずれを、倒したと取り違えない");
  tcf::correct_xy(gs.left, 1.0f, 0.5f, 0.15f, &ox, &oy);
  CHECK(near(ox, 0.4f) && near(oy, 0.0f), "握り込みを戻したあとの位置 (0.5,0) で ring を引く");

  tcf::Tables bad;
  CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nfuture_key 1 2 3\n", bad, &err) && bad.left.valid(),
        "未知のキーは読み飛ばす(新しい fit.py の出力を古いドライバーが捨てないように)");
  CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nring 0.5 4\nring_x 0 0\nring_y 0 0\n", bad, &err),
        "ring の要素数が 方向数×bins と違うと失敗");
  CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nring 0.5 4\n", bad, &err), "ring_x/ring_y が無いと失敗");
  CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nring 0 4\n", bad, &err), "ring の半径 0 は失敗");
  CHECK(!tcf::parse_tables("hand left\nbins 3\noff_x 0 1\n", bad, &err), "要素数が合わないと失敗");
  CHECK(!tcf::parse_tables("hand up\n", bad, &err), "不正な hand は失敗");
  CHECK(!tcf::parse_tables("hand left\nsat 1 0 0 0.1\n", bad, &err), "sat の値が足りないと失敗");
  CHECK(!tcf::parse_tables("hand left\nsat 1 0 0 0.2 0.1 0\n", bad, &err), "sat の lo > hi は失敗");

  // 不完全・不正なテーブル (#18)。失敗したときは out を変えない(ドライバーは前のテーブルを使い続ける)
  tcf::Tables keep;
  tcf::parse_tables("hand left\nbins 2\noff_x 0 0.2\noff_y 0 0\n", keep, &err);
  auto rejects = [&](const char* txt, const char* msg) {
    tcf::Tables before = keep;
    const bool ok = tcf::parse_tables(txt, keep, &err);
    CHECK(!ok && keep.left.off_x == before.left.off_x, msg);
    if (!ok) std::printf("      (%s)\n", err.c_str());
  };
  rejects("hand left\nbins 2\noff_x 0 0.1\n", "off_y が無い手は失敗(off_x だけでは不完全)");
  rejects("hand left\nbins 2\noff_y 0 0.1\n", "off_x が無い手は失敗");
  rejects("hand left\n", "bins も off も無い手は失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nhand right\nbins 2\noff_x 0 0\n", "後ろの手だけ不完全でも失敗");
  rejects("hand left\nbins 2\noff_x 0 0.1 abc\noff_y 0 0\n", "必要な数のあとに数でない語があると失敗");
  rejects("hand left\nbins 2\noff_x 0 0.1abc\noff_y 0 0\n", "語の途中に数でない文字があると失敗");
  rejects("hand left\nbins 2\noff_x 0 nan\noff_y 0 0\n", "NaN は失敗");
  rejects("hand left\nbins 2\noff_x 0 inf\noff_y 0 0\n", "Inf は失敗");
  rejects("hand left\nbins 2\noff_x 0 1e60\noff_y 0 0\n", "float に収まらない値は失敗");
  rejects("hand left\nbins 2\noff_x 0 5\noff_y 0 0\n", "ずれ量が ±2 を超えると失敗");
  rejects("hand left\nbins 2x\noff_x 0 0\noff_y 0 0\n", "bins に余計な文字があると失敗");
  rejects("hand left\nbins 2\nbins 3\noff_x 0 0\noff_y 0 0\n", "bins が2回あり値が違うと失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nhand left\nbins 2\noff_x 0 0\noff_y 0 0\n", "同じ手が2回あると失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat 1 0 0 0.02 0.1 0 0.05 9\n", "sat の要素が多すぎると失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat 1 0 0 0.02 nan 0\n", "sat に NaN があると失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat 2 0 0 0.02 0.1 0\n", "sat の向きが単位ベクトルでないと失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nreach 0.9 0.9 nan 0.9\n", "reach に NaN があると失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nring nan 4\nring_x 0 0 0 0 0 0 0 0\nring_y 0 0 0 0 0 0 0 0\n",
          "ring の半径が NaN だと失敗");
  rejects("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nring 0.5 4\nring_x 0 0 0 0 0 0 0 inf\nring_y 0 0 0 0 0 0 0 0\n",
          "ring_x に Inf があると失敗");
  CHECK(tcf::parse_tables("", bad, &err) && !bad.left.valid() && !bad.right.valid(), "空のファイルは両手なし(素通し)として読める");
  CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 +0.1\noff_y -0 1e-1\n", bad, &err) && near(bad.left.off_y[1], 0.1f),
        "符号付き・指数表記の数は読める");

  // 非有限の入力は補正せず素通し (#18)。NaN が添字の計算に入ると未定義動作
  const float qnan = std::nanf(""), pinf = INFINITY;
  CHECK(near(tcf::lookup(t.left.off_x, qnan), 0.0f), "lookup: トリガー NaN は 0 とみなす");
  CHECK(near(tcf::lookup(t.left.off_x, pinf), 0.3f) && near(tcf::lookup(t.left.off_x, -pinf), 0.0f), "lookup: ±Inf は端に丸める");
  CHECK(std::isnan(tcf::correct_axis(t.left.off_x, 1.0f, qnan)), "correct_axis: 生の値が NaN ならそのまま返す");
  CHECK(near(tcf::correct_axis(t.left.off_x, qnan, 0.5f), 0.5f), "correct_axis: トリガーが NaN なら補正しない");
  for (const tcf::HandTable* h : {&t.left, &st.left, &gt.left, &gs.left, &rt.left}) {
    for (float tr : {qnan, pinf, -pinf}) {
      tcf::correct_xy(*h, tr, 0.3f, 0.4f, &ox, &oy);
      if (!(ox == 0.3f && oy == 0.4f)) { std::printf("NG: トリガー %f で素通しでない\n", tr); ++fails; }
    }
    tcf::correct_xy(*h, 1.0f, qnan, 0.4f, &ox, &oy);
    if (!(std::isnan(ox) && oy == 0.4f)) { std::printf("NG: x が NaN で素通しでない\n"); ++fails; }
    tcf::correct_xy(*h, 0.5f, 0.3f, pinf, &ox, &oy);
    if (!(ox == 0.3f && std::isinf(oy))) { std::printf("NG: y が Inf で素通しでない\n"); ++fails; }
  }
  std::printf("ok: correct_xy: トリガー・x・y のどれかが NaN / Inf なら、どのテーブルでも素通し\n");
  float ex, ey;
  tcf::ring_offset(gt.left.ring, 2, 1.0f, qnan, 0.5f, &ex, &ey);
  CHECK(ex == 0.0f && ey == 0.0f, "ring_offset: 位置が NaN なら追加のずれは 0");
  float sx = qnan, sy = 0.9f;
  tcf::stretch_rim(rt.left.sat.reach, &sx, &sy);
  CHECK(std::isnan(sx) && sy == 0.9f, "stretch_rim: NaN の位置は変えない");

  // ---- dz / drift_* 行の補正(デッドゾーンと頭打ちを逆に解く) ----
  {
    tcf::Tables dt;
    CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0.5\noff_y 0 0.5\ndz 0.1\ndrift_x 0 0.2\ndrift_y 0 0\n", dt, &err) &&
              dt.left.has_drift() && near(dt.left.dz, 0.1f),
          "dz / drift_* 行を parse できる");
    const tcf::HandTable& h = dt.left;
    float ox, oy;
    tcf::correct_xy(h, 0.3f, 0.0f, 0.0f, &ox, &oy);
    CHECK(ox == 0.0f && oy == 0.0f, "drift: ずれがデッドゾーンの中で生の値が 0 なら 0(off_x は使わない)");
    tcf::correct_xy(h, 1.0f, 0.2f, 0.0f, &ox, &oy);
    CHECK(ox == 0.0f && oy == 0.0f, "drift: 中心で引いて現れたずれは消え、デッドゾーンをかけ直して 0");
    tcf::correct_xy(h, 1.0f, 0.0f, 0.0f, &ox, &oy);
    CHECK(near(ox, -0.1f) && near(oy, 0.0f), "drift: ずれがデッドゾーンより大きいのに 0 なら、逆向きに倒している(一番中心に近い位置)");
    tcf::correct_xy(h, 0.5f, 0.1f, 0.5f, &ox, &oy);
    CHECK(near(ox, 0.0f) && near(oy, 0.5f), "drift: 途中まで倒した位置では、ずれをそのまま引く");
    tcf::correct_xy(h, 0.5f, 0.11f, 0.0f, &ox, &oy);
    CHECK(ox == 0.0f && oy == 0.0f, "drift: 引いた結果がデッドゾーンの中なら 0");
    tcf::correct_xy(h, 1.0f, 1.0f, 0.0f, &ox, &oy);
    CHECK(near(ox, 1.0f) && near(oy, 0.0f), "drift: 外向きのずれが頭打ちで消えた端では、引かずに端のまま");
    tcf::correct_xy(h, 1.0f, 0.9f, 0.0f, &ox, &oy);
    CHECK(near(ox, 0.7f), "drift: kDriftRimStart より内側は伸ばさない");
    tcf::correct_xy(h, 1.0f, 0.95f, 0.0f, &ox, &oy);
    CHECK(near(ox, 0.85f), "drift: kDriftRimStart から端までは連続に伸ばす");
    const float tx = 0.2f / std::hypot(0.2f, 1.0f), ty = 1.0f / std::hypot(0.2f, 1.0f);
    tcf::correct_xy(h, 1.0f, tx, ty, &ox, &oy);
    CHECK(near(ox, 0.0f, 1e-3f) && near(oy, 1.0f, 1e-3f), "drift: 縁に沿うずれは引いて、端の本当の位置 (0,1) に戻る");
    tcf::correct_xy(h, 1.0f, -1.0f, 0.0f, &ox, &oy);
    CHECK(near(ox, -1.0f) && near(oy, 0.0f), "drift: 内向きのずれで端に届かなかった分も、端までは戻す(半径1で頭打ち)");
    tcf::Tables nz;
    CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndrift_x 0 0.2\ndrift_y 0 0\n", nz, &err) &&
              nz.left.has_drift() && nz.left.dz == 0.0f,
          "dz 行が無ければデッドゾーン 0");
    tcf::correct_xy(nz.left, 1.0f, 0.0f, 0.0f, &ox, &oy);
    CHECK(near(ox, -0.2f) && near(oy, 0.0f), "drift: デッドゾーンが無ければ、0 も普通の値として引く");

    // 握り込み: 向き (0,1)、幅 0.2 → 引ける最大 0.3。ずれ (0.05,0) はデッドゾーンの中に隠れている
    tcf::Tables sq;
    CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat 0 1 0 0 0.2 0 0.1\ndz 0.1\n"
                            "drift_x 0 0.05\ndrift_y 0 0\n", sq, &err),
          "sat と drift の両方を parse できる");
    tcf::SatState ss;
    tcf::correct_xy(sq.left, 1.0f, 0.0f, 0.0f, &ox, &oy, &ss);
    CHECK(ss.active && near(ss.ax, 0.05f) && near(ss.ay, 0.0f) && ox == 0.0f && oy == 0.0f,
          "drift: 張り付いた瞬間に生の値が 0 でも、デッドゾーンの前の位置(ずれの分)を覚える");
    tcf::correct_xy(sq.left, 1.0f, 0.05f, 0.15f, &ox, &oy, &ss);
    CHECK(ox == 0.0f && oy == 0.0f && near(ss.s, 0.15f), "drift: デッドゾーンから出てきた握り込みの分を引く");
    tcf::correct_xy(sq.left, 1.0f, 0.0f, 0.0f, &ox, &oy, &ss);
    CHECK(ox == 0.0f && oy == 0.0f && near(ss.s, 0.15f), "drift: 生の値が 0 に戻っても、引く量は前のまま(跳ばない)");
    tcf::correct_xy(sq.left, 1.0f, 0.55f, 0.15f, &ox, &oy, &ss);
    CHECK(near(ox, 0.5f) && near(oy, 0.0f), "drift: 握り込みと直交する操作はそのまま通る");
    tcf::correct_xy(sq.left, 0.5f, 0.0f, 0.0f, &ox, &oy, &ss);
    CHECK(!ss.active, "drift: トリガーを戻すと覚えた位置を捨てる");

    // drift_ring: ring と同じ形。半径 0.5、4方向、0° でトリガー全開に +0.1
    tcf::Tables dg;
    CHECK(tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndrift_x 0 0.1\ndrift_y 0 0\n"
                            "drift_ring 0.5 4\ndrift_ring_x 0 0.1 0 0 0 -0.1 0 0\ndrift_ring_y 0 0 0 0 0 0 0 0\n", dg, &err) &&
              dg.left.dring.valid(2),
          "drift_ring 行を parse できる");
    tcf::correct_xy(dg.left, 1.0f, 0.6f, 0.0f, &ox, &oy);
    CHECK(near(ox, 0.4f) && near(oy, 0.0f), "drift_ring: 一度解いた位置が R ならその向きの追加のずれも引く");
    tcf::correct_xy(dg.left, 1.0f, 0.1f, 0.5f, &ox, &oy);
    CHECK(near(ox, 0.0f) && near(oy, 0.5f), "drift_ring: 追加の無い向きでは drift だけ");

    // 壊れた drift 行は全体を失敗にする
    CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndz 0.5\ndrift_x 0 0\ndrift_y 0 0\n", bad, &err),
          "dz が上限 0.3 を超えると失敗");
    CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndz -0.1\ndrift_x 0 0\ndrift_y 0 0\n", bad, &err),
          "dz が負なら失敗");
    CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndrift_x 0 0\n", bad, &err), "drift_y が無いと失敗");
    CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndrift_x 0 0 0\ndrift_y 0 0 0\n", bad, &err),
          "drift の要素数が bins と違うと失敗");
    CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndz 0.1\n", bad, &err), "dz だけで drift が無いと失敗");
    CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndrift_x 0 0\ndrift_y 0 0\ndrift_ring 0.5 4\n", bad, &err),
          "drift_ring_x / drift_ring_y が無いと失敗");
    CHECK(!tcf::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\ndrift_x 0 nan\ndrift_y 0 0\n", bad, &err),
          "drift の NaN は失敗");
    for (float tr : {qnan, pinf}) {
      tcf::correct_xy(h, tr, 0.3f, 0.4f, &ox, &oy, &ss);
      if (!(ox == 0.3f && oy == 0.4f)) { std::printf("NG: drift: トリガー %f で素通しでない\n", tr); ++fails; }
    }
    tcf::correct_xy(h, 0.5f, qnan, 0.4f, &ox, &oy);
    CHECK(std::isnan(ox) && oy == 0.4f, "drift: 生の値が NaN なら素通し");
  }

  if (argc > 1) {  // fit.py の出力を読んで、合成データの真値で検証する
    std::ifstream f(argv[1]);
    std::stringstream ss;
    ss << f.rdbuf();
    tcf::Tables ft;
    CHECK(tcf::parse_tables(ss.str(), ft, &err), "fit.py の出力を parse できる");
    CHECK(ft.left.valid(), "left テーブルが有効");
    // ここから下の off / sat / ring の検証は、dz / drift_* を使わない古いドライバーと同じ補正で行う(新しい行を外す)
    tcf::HandTable lg = ft.left;
    lg.drift_x.clear();
    lg.drift_y.clear();
    lg.dring = tcf::Ring();
    lg.dz = 0;
    // gen_synth.py の真値: off_x = 0.10 t^2, off_y = -0.06 t
    float worst = 0;
    for (int i = 0; i <= 20; ++i) {
      const float tr = i / 20.0f;
      const float ex = 0.10f * tr * tr, ey = -0.06f * tr;
      worst = std::fmax(worst, std::fabs(tcf::lookup(lg.off_x, tr) - ex));
      worst = std::fmax(worst, std::fabs(tcf::lookup(lg.off_y, tr) - ey));
    }
    std::printf("fit 誤差 (真値との最大差) = %.4f\n", worst);
    CHECK(worst < 0.01f, "fit のずれ量が真値に 0.01 以内で一致");
    // gen_synth.py の握り込み: 張り付き中に (0.6,0.8) 向きへ 0〜0.05 ずれる。補正後は静止時の中心 (0.004,-0.003) に戻るはず
    CHECK(lg.sat.valid, "握り込みのデッドゾーンができている");
    float sw = 0;
    for (int i = 0; i <= 10; ++i) {
      const float s = 0.05f * i / 10.0f;
      float cx, cy;
      tcf::correct_xy(lg, 1.0f, 0.004f + 0.10f + 0.6f * s, -0.003f - 0.06f + 0.8f * s, &cx, &cy);
      sw = std::fmax(sw, std::hypot(cx - 0.004f, cy + 0.003f));
    }
    std::printf("握り込み補正後の残り (最大) = %.4f\n", sw);
    CHECK(sw < 0.01f, "握り込みの強さによらず 0.01 以内に戻る");
    {  // ドライバーと同じく、張り付いた瞬間から握り込みを強めていく
      tcf::SatState ss;
      float sw2 = 0;
      for (int i = 0; i <= 10; ++i) {
        const float s = 0.05f * i / 10.0f;
        float cx, cy;
        tcf::correct_xy(lg, 1.0f, 0.004f + 0.10f + 0.6f * s, -0.003f - 0.06f + 0.8f * s, &cx, &cy, &ss);
        sw2 = std::fmax(sw2, std::hypot(cx - 0.004f, cy + 0.003f));
      }
      std::printf("握り込み補正後の残り (張り付いた瞬間を覚える方式・最大) = %.4f\n", sw2);
      CHECK(sw2 < 0.01f, "張り付いた瞬間を覚える方式でも、握り込みの強さによらず 0.01 以内に戻る");
    }
    // gen_synth.py の位置依存: ずれは OFF(t)·(1 + x)。倒した位置で補正後に元の位置へ戻るか
    CHECK(lg.ring.valid(lg.off_x.size()), "位置依存の追加のずれ (ring) ができている");
    float pw = 0, pw_table = 0;
    for (int k = 0; k < 16; ++k) {
      for (float r : {0.3f, 0.5f, 0.8f}) {
        for (float tr : {0.3f, 0.6f, 0.95f}) {
          const float px = r * std::cos(k * 0.3927f), py = r * std::sin(k * 0.3927f);
          const float m = 1 + px;
          const float rx = 0.004f + px + 0.10f * tr * tr * m, ry = -0.003f + py - 0.06f * tr * m;
          float cx, cy;
          tcf::correct_xy(lg, tr, rx, ry, &cx, &cy);
          pw = std::fmax(pw, std::hypot(cx - 0.004f - px, cy + 0.003f - py));
          pw_table = std::fmax(pw_table, std::hypot(rx - tcf::lookup(lg.off_x, tr) - 0.004f - px,
                                                    ry - tcf::lookup(lg.off_y, tr) + 0.003f - py));
        }
      }
    }
    std::printf("倒した位置での残り (最大): テーブルだけ %.4f → ring も使うと %.4f\n", pw_table, pw);
    CHECK(pw < 0.015f && pw < pw_table * 0.3f, "倒した位置でも 0.015 以内に戻り、テーブルだけより大きく減る");
    // 張り付き中に端まで倒したとき(位置依存のずれも端で一番大きい)、どの向きでも端まで届くか。
    // reach を ring 抜きで作ると、ずれが内側に向く側で届かなくなる
    float rim = 2;
    for (int k = 0; k < 72; ++k) {
      for (float s : {0.0f, 0.025f, 0.05f}) {
        const float ux = std::cos(k * 0.08727f), uy = std::sin(k * 0.08727f);
        float rx = 0.004f + ux + 0.10f * (1 + ux) + 0.6f * s, ry = -0.003f + uy - 0.06f * (1 + ux) + 0.8f * s;
        const float rr = std::hypot(rx, ry);
        if (rr > 1) rx /= rr, ry /= rr;  // SteamVR と同じく半径1で頭打ち
        float cx, cy;
        tcf::correct_xy(lg, 1.0f, rx, ry, &cx, &cy);
        rim = std::fmin(rim, std::hypot(cx, cy));
      }
    }
    std::printf("張り付き中に端まで倒したときに届く範囲 (最小) = %.4f\n", rim);
    // reach を ring 抜きで作ると 0.89 くらいまで落ちる。0.97 との差は reach の方向の刻み(36)と、ring を引く位置の近似の分
    CHECK(rim >= 0.97f, "張り付き中も、ring の分を含めてどの向きでも端まで届く");
  
    // ---- dz / drift_* 行の補正(ドライバー版 4)。gen_synth.py と同じ真値 ----
    const float bx = 0.004f, by = -0.003f;  // 左手の静止時の中心
    CHECK(ft.left.has_drift() && ft.left.dz == 0.0f, "左手: drift_* があり、デッドゾーンは無いと判定");
    float dw = 0;
    for (int i = 0; i <= 20; ++i) {
      const float tr = i / 20.0f;
      dw = std::fmax(dw, std::fabs(tcf::lookup(ft.left.drift_x, tr) - 0.10f * tr * tr));
      dw = std::fmax(dw, std::fabs(tcf::lookup(ft.left.drift_y, tr) + 0.06f * tr));
    }
    std::printf("左手 drift の真値との最大差 = %.4f\n", dw);
    CHECK(dw < 0.01f, "左手: 本当のずれの曲線が真値に 0.01 以内で一致");
    {
      tcf::SatState ss;
      float sw2 = 0, cx, cy;
      tcf::correct_xy(ft.left, 0.5f, bx + 0.025f, by - 0.03f, &cx, &cy, &ss);
      for (int i = 0; i <= 10; ++i) {
        const float s = 0.05f * i / 10.0f;
        tcf::correct_xy(ft.left, 1.0f, bx + 0.10f + 0.6f * s, by - 0.06f + 0.8f * s, &cx, &cy, &ss);
        sw2 = std::fmax(sw2, std::hypot(cx - bx, cy - by));
      }
      std::printf("左手 drift: 握り込み補正後の残り (最大) = %.4f\n", sw2);
      CHECK(sw2 < 0.01f, "左手 drift: 握り込みの強さによらず 0.01 以内に戻る");
    }
    CHECK(ft.left.dring.valid(ft.left.drift_x.size()), "左手: 位置依存 (drift_ring) ができている(交差検証で残った)");
    float pw2 = 0;
    for (int k = 0; k < 16; ++k) {
      for (float r : {0.3f, 0.5f, 0.8f}) {
        for (float tr : {0.3f, 0.6f, 0.95f}) {
          const float px = r * std::cos(k * 0.3927f), py = r * std::sin(k * 0.3927f);
          const float m = 1 + px;
          const float rx = bx + px + 0.10f * tr * tr * m, ry = by + py - 0.06f * tr * m;
          // 生の値が kDriftRimStart より外は、端で頭打ちした分を足していく帯(そこは連続さを優先して正確には戻さない)
          if (std::hypot(rx, ry) > tcf::kDriftRimStart) continue;
          float cx, cy;
          tcf::correct_xy(ft.left, tr, rx, ry, &cx, &cy);
          pw2 = std::fmax(pw2, std::hypot(cx - bx - px, cy - by - py));
        }
      }
    }
    std::printf("左手 drift: 倒した位置での残り (最大) = %.4f\n", pw2);
    CHECK(pw2 < 0.015f, "左手 drift: 倒した位置でも 0.015 以内に戻る(生の値が端の帯に入らない範囲)");

    // 右手: デッドゾーン 0.1(拡大なし)+ 半径1の頭打ち。ずれ (-0.12t, -0.08t^2) は位置によらない
    const tcf::HandTable& rh = ft.right;
    auto dzc = [](float x, float y, float* ox, float* oy) {  // コントローラーが送る値
      const float r = std::hypot(x, y);
      if (r < 0.1f) x = y = 0;
      else if (r > 1) x /= r, y /= r;
      *ox = x, *oy = y;
    };
    CHECK(rh.has_drift() && near(rh.dz, 0.1f, 0.005f), "右手: デッドゾーン 0.1 を見つけた");
    float rw = 0;
    for (int i = 0; i <= 20; ++i) {
      const float tr = i / 20.0f;
      rw = std::fmax(rw, std::fabs(tcf::lookup(rh.drift_x, tr) + 0.12f * tr));
      rw = std::fmax(rw, std::fabs(tcf::lookup(rh.drift_y, tr) + 0.08f * tr * tr));
    }
    std::printf("右手 drift の真値との最大差 (中心ではデッドゾーンに隠れる区間も含む) = %.4f\n", rw);
    CHECK(rw < 0.015f, "右手: デッドゾーンに隠れた区間も含めて、ずれの曲線が真値に 0.015 以内で一致");
    float c0w = 0, mw = 0, rimw = 0, rimr = 2;
    for (int i = 0; i <= 40; ++i) {
      const float tr = i / 40.0f;
      const float dx = -0.12f * tr, dy = -0.08f * tr * tr;
      float rx, ry, cx, cy;
      dzc(dx, dy, &rx, &ry);
      tcf::correct_xy(rh, tr, rx, ry, &cx, &cy);
      c0w = std::fmax(c0w, std::hypot(cx, cy));
      for (int k = 0; k < 16; ++k) {
        const float ux = std::cos(k * 0.3927f), uy = std::sin(k * 0.3927f);
        dzc(0.5f * ux + dx, 0.5f * uy + dy, &rx, &ry);
        tcf::correct_xy(rh, tr, rx, ry, &cx, &cy);
        mw = std::fmax(mw, std::hypot(cx - 0.5f * ux, cy - 0.5f * uy));
        dzc(ux + dx, uy + dy, &rx, &ry);
        tcf::correct_xy(rh, tr, rx, ry, &cx, &cy);
        rimw = std::fmax(rimw, std::hypot(cx - ux, cy - uy));
        rimr = std::fmin(rimr, std::hypot(cx, cy));
      }
    }
    std::printf("右手: 中心で引いたときの補正後 (最大) = %.4f / 半分倒した位置の残り = %.4f / 端の残り = %.4f 端の半径 (最小) = %.4f\n",
                c0w, mw, rimw, rimr);
    CHECK(c0w == 0.0f, "右手: 中心で引くと、デッドゾーンの前後どちらでも補正後は 0(逆向きに動かない)");
    CHECK(mw < 0.015f, "右手: 半分倒した位置で引くと、デッドゾーンに隠れていたずれも引いて 0.015 以内に戻る");
    CHECK(rimw < 0.02f && rimr > 0.995f, "右手: 端に当てて引くと、頭打ちで消えた分を引きすぎず、端の本当の位置に戻る");
    {
      tcf::SatState ss;
      float sw3 = 0, cx, cy, rx, ry;
      for (int i = 0; i <= 20; ++i) {  // 引いていって張り付き、握り込みを強めて戻す
        const float tr = std::fmin(1.0f, i / 10.0f);
        const float s = i > 10 ? 0.08f * std::sin(3.14159f * (i - 10) / 10.0f) : 0.0f;
        dzc(-0.12f * tr - 0.8f * s, -0.08f * tr * tr - 0.6f * s, &rx, &ry);
        tcf::correct_xy(rh, tr, rx, ry, &cx, &cy, &ss);
        sw3 = std::fmax(sw3, std::hypot(cx, cy));
      }
      std::printf("右手: 中心で引き切って握り込んだときの補正後 (最大) = %.4f\n", sw3);
      CHECK(sw3 < 0.01f, "右手: 中心で引き切って握り込んでも 0 のまま");
    }
}
  std::printf(fails ? "FAILED (%d)\n" : "ALL PASSED\n", fails);
  return fails ? 1 : 0;
}
