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

int main(int argc, char** argv) {
  // 手書きテーブル: bins=3 → t=0,0.5,1 でずれ 0, 0.1, 0.3
  const char* txt =
      "# test\n"
      "hand left\nbins 3\noff_x 0 0.1 0.3\noff_y 0 0 -0.2\n";
  tdc::Tables t;
  std::string err;
  CHECK(tdc::parse_tables(txt, t, &err), "parse ok");
  CHECK(t.left.valid() && !t.right.valid(), "left だけ有効");
  CHECK(near(tdc::lookup(t.left.off_x, 0.0f), 0.0f), "t=0 でずれ0");
  CHECK(near(tdc::lookup(t.left.off_x, 0.25f), 0.05f), "t=0.25 は線形補間");
  CHECK(near(tdc::lookup(t.left.off_x, 1.0f), 0.3f), "t=1 で最大");
  CHECK(near(tdc::lookup(t.left.off_x, 2.0f), 0.3f), "t が範囲外なら端に丸める");
  CHECK(near(tdc::correct_axis(t.left.off_x, 1.0f, 0.3f), 0.0f), "ずれ分を引く");
  CHECK(near(tdc::correct_axis(t.left.off_y, 1.0f, 0.0f), 0.2f), "負のずれは足される");
  CHECK(near(tdc::correct_axis(t.left.off_x, 1.0f, -0.9f), -1.0f), "[-1,1] に丸める");
  CHECK(near(tdc::correct_axis(t.right.off_x, 1.0f, 0.5f), 0.5f), "無効テーブルは素通し");

  // 張り付き時のデッドゾーン: 向き (0.6,0.8)、中心の射影 c=0、範囲 0.02〜0.10、横ずれ 0.01
  tdc::Tables st;
  CHECK(tdc::parse_tables("hand left\nbins 2\noff_x 0 0.3\noff_y 0 0.3\nsat 0.6 0.8 0 0.02 0.10 0.01\n", st, &err),
        "sat 行を parse できる");
  CHECK(st.left.sat.valid && near(st.left.sat.hi, 0.10f), "sat の値を読める");
  float ox, oy;
  const float nx = -0.8f * 0.01f, ny = 0.6f * 0.01f;  // 横ずれ 0.01 の分
  tdc::correct_xy(st.left, 1.0f, 0.6f * 0.06f + nx, 0.8f * 0.06f + ny, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.0f), "張り付き中、握り込みの範囲内のずれは全部消える");
  tdc::correct_xy(st.left, 1.0f, 0.6f * 0.03f + nx, 0.8f * 0.03f + ny, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.0f), "軽く握り込んだだけのずれも消える(引きすぎない)");
  // mid を書いていないので (lo+hi)/2 = 0.06。範囲の外で kSatBlend(0.25) 離れると mid を引く
  tdc::correct_xy(st.left, 1.0f, 0.6f * 0.5f + nx, 0.8f * 0.5f + ny, &ox, &oy);
  CHECK(near(ox, 0.6f * 0.44f) && near(oy, 0.8f * 0.44f), "ずれと同じ向きに大きく倒すと、上限ではなく中央値を引く");
  tdc::correct_xy(st.left, 1.0f, 0.6f * 0.15f + nx, 0.8f * 0.15f + ny, &ox, &oy);
  CHECK(near(ox, 0.6f * (0.15f - 0.092f)) && near(oy, 0.8f * (0.15f - 0.092f)), "範囲を少し超えたところは上限から中央値へ連続に寄せる");
  tdc::correct_xy(st.left, 1.0f, -0.6f * 0.5f + nx, -0.8f * 0.5f + ny, &ox, &oy);
  CHECK(near(ox, -0.6f * 0.56f) && near(oy, -0.8f * 0.56f), "ずれと逆向きに大きく倒しても、下限ではなく中央値を引く");
  tdc::correct_xy(st.left, 1.0f, -0.8f * 0.5f + 0.6f * 0.05f + nx, 0.6f * 0.5f + 0.8f * 0.05f + ny, &ox, &oy);
  CHECK(near(ox, -0.8f * 0.5f) && near(oy, 0.6f * 0.5f), "線と直交する向きの操作はそのまま通る");
  tdc::correct_xy(st.left, 0.99f, 0.5f, 0.5f, &ox, &oy);
  CHECK(near(ox, 0.5f - 0.297f) && near(oy, 0.5f - 0.297f), "トリガー 0.99 ではテーブルを使う");
  tdc::correct_xy(t.left, 1.0f, 0.3f, 0.0f, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 0.2f), "sat が無ければ張り付き中もテーブル");

  // 外周の引き伸ばし: ずれを引かない sat (lo=hi=mid=0) に、どの向きにも 0.8 までしか届かない reach を付ける
  tdc::Tables rt;
  CHECK(tdc::parse_tables("hand left\nbins 2\noff_x 0 0\noff_y 0 0\nsat 1 0 0 0 0 0 0\nreach 0.8 0.8 0.8 0.8\n", rt, &err),
        "reach 行を parse できる");
  tdc::correct_xy(rt.left, 1.0f, 0.0f, 0.8f, &ox, &oy);
  CHECK(near(ox, 0.0f) && near(oy, 1.0f), "届く範囲いっぱいまで倒すと 1.0 になる");
  tdc::correct_xy(rt.left, 1.0f, 0.0f, 0.4f, &ox, &oy);
  CHECK(near(oy, 0.4f), "倒し具合 0.5 までは変えない(細かい操作の感度を保つ)");
  tdc::correct_xy(rt.left, 1.0f, 0.0f, 0.65f, &ox, &oy);
  CHECK(near(oy, 0.75f), "0.5 から届く範囲までを 0.5〜1.0 に引き伸ばす");
  tdc::correct_xy(rt.left, 0.5f, 0.0f, 0.8f, &ox, &oy);
  CHECK(near(oy, 0.8f), "張り付いていなければ引き伸ばさない");

  tdc::Tables bad;
  CHECK(!tdc::parse_tables("hand left\nbins 3\noff_x 0 1\n", bad, &err), "要素数が合わないと失敗");
  CHECK(!tdc::parse_tables("hand up\n", bad, &err), "不正な hand は失敗");
  CHECK(!tdc::parse_tables("hand left\nsat 1 0 0 0.1\n", bad, &err), "sat の値が足りないと失敗");
  CHECK(!tdc::parse_tables("hand left\nsat 1 0 0 0.2 0.1 0\n", bad, &err), "sat の lo > hi は失敗");

  if (argc > 1) {  // fit.py の出力を読んで、合成データの真値で検証する
    std::ifstream f(argv[1]);
    std::stringstream ss;
    ss << f.rdbuf();
    tdc::Tables ft;
    CHECK(tdc::parse_tables(ss.str(), ft, &err), "fit.py の出力を parse できる");
    CHECK(ft.left.valid(), "left テーブルが有効");
    // gen_synth.py の真値: off_x = 0.10 t^2, off_y = -0.06 t
    float worst = 0;
    for (int i = 0; i <= 20; ++i) {
      const float tr = i / 20.0f;
      const float ex = 0.10f * tr * tr, ey = -0.06f * tr;
      worst = std::fmax(worst, std::fabs(tdc::lookup(ft.left.off_x, tr) - ex));
      worst = std::fmax(worst, std::fabs(tdc::lookup(ft.left.off_y, tr) - ey));
    }
    std::printf("fit 誤差 (真値との最大差) = %.4f\n", worst);
    CHECK(worst < 0.01f, "fit のずれ量が真値に 0.01 以内で一致");
    // gen_synth.py の握り込み: 張り付き中に (0.6,0.8) 向きへ 0〜0.05 ずれる。補正後は静止時の中心 (0.004,-0.003) に戻るはず
    CHECK(ft.left.sat.valid, "握り込みのデッドゾーンができている");
    float sw = 0;
    for (int i = 0; i <= 10; ++i) {
      const float s = 0.05f * i / 10.0f;
      float cx, cy;
      tdc::correct_xy(ft.left, 1.0f, 0.004f + 0.10f + 0.6f * s, -0.003f - 0.06f + 0.8f * s, &cx, &cy);
      sw = std::fmax(sw, std::hypot(cx - 0.004f, cy + 0.003f));
    }
    std::printf("握り込み補正後の残り (最大) = %.4f\n", sw);
    CHECK(sw < 0.01f, "握り込みの強さによらず 0.01 以内に戻る");
  }
  std::printf(fails ? "FAILED (%d)\n" : "ALL PASSED\n", fails);
  return fails ? 1 : 0;
}
