// vtable フックと補正ロジックのテスト。偽の IVRDriverInput を作り、実際にフックを差し込んで確認する。
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "../driver/src/hook.hpp"

// windows.h が near を空のマクロにしていて、下の near() が壊れる。名前を変えるより test_compensate.cpp と揃えたいので消す
#ifdef near
#undef near
#endif

static int fails = 0;
#define CHECK(cond, msg)                         \
  do {                                           \
    if (!(cond)) { std::printf("NG: %s\n", msg); ++fails; } \
    else std::printf("ok: %s\n", msg);           \
  } while (0)

static bool near(float a, float b, float eps = 1e-4f) { return std::fabs(a - b) <= eps; }

// 受け取った値を記録するだけの IVRDriverInput。並行テストでも使うので、更新の記録はスレッド安全にする
class FakeInput : public vr::IVRDriverInput {
 public:
  std::map<vr::VRInputComponentHandle_t, float> last;
  vr::VRInputComponentHandle_t next = 1;
  std::mutex mu;
  std::set<vr::VRInputComponentHandle_t> fail;  // これらのハンドルへの更新は失敗させる(値も受け取らない)
  std::atomic<uint64_t> calls{0};
  std::atomic<float> last_value{0.0f};

  vr::EVRInputError CreateBooleanComponent(vr::PropertyContainerHandle_t, const char*,
                                           vr::VRInputComponentHandle_t* h) override {
    *h = next++;
    return vr::VRInputError_None;
  }
  vr::EVRInputError UpdateBooleanComponent(vr::VRInputComponentHandle_t, bool, double) override {
    return vr::VRInputError_None;
  }
  vr::EVRInputError CreateScalarComponent(vr::PropertyContainerHandle_t, const char*,
                                          vr::VRInputComponentHandle_t* h, vr::EVRScalarType,
                                          vr::EVRScalarUnits) override {
    *h = next++;
    return vr::VRInputError_None;
  }
  vr::EVRInputError UpdateScalarComponent(vr::VRInputComponentHandle_t h, float v, double) override {
    {
      std::lock_guard<std::mutex> lk(mu);
      if (fail.count(h)) return vr::VRInputError_InvalidHandle;
      last[h] = v;
    }
    last_value.store(v);
    calls.fetch_add(1);
    return vr::VRInputError_None;
  }
  vr::EVRInputError CreateHapticComponent(vr::PropertyContainerHandle_t, const char*,
                                          vr::VRInputComponentHandle_t*) override {
    return vr::VRInputError_None;
  }
  vr::EVRInputError CreateSkeletonComponent(vr::PropertyContainerHandle_t, const char*, const char*, const char*,
                                            vr::EVRSkeletalTrackingLevel, const vr::VRBoneTransform_t*, uint32_t,
                                            vr::VRInputComponentHandle_t*) override {
    return vr::VRInputError_None;
  }
  vr::EVRInputError UpdateSkeletonComponent(vr::VRInputComponentHandle_t, vr::EVRSkeletalMotionRange,
                                            const vr::VRBoneTransform_t*, uint32_t) override {
    return vr::VRInputError_None;
  }
  vr::EVRInputError CreatePoseComponent(vr::PropertyContainerHandle_t, const char*,
                                        vr::VRInputComponentHandle_t*) override {
    return vr::VRInputError_None;
  }
  vr::EVRInputError UpdatePoseComponent(vr::VRInputComponentHandle_t, const vr::HmdMatrix34_t*, double) override {
    return vr::VRInputError_None;
  }
  vr::EVRInputError CreateEyeTrackingComponent(vr::PropertyContainerHandle_t, const char*,
                                               vr::VRInputComponentHandle_t*) override {
    return vr::VRInputError_None;
  }
  vr::EVRInputError UpdateEyeTrackingComponent(vr::VRInputComponentHandle_t, const vr::VREyeTrackingData_t*,
                                               double) override {
    return vr::VRInputError_None;
  }
};

struct Pad {
  vr::VRInputComponentHandle_t jx, jy, trig, grip;
};

static Pad make_pad(vr::IVRDriverInput* in, uint64_t container) {
  Pad p{};
  in->CreateScalarComponent(container, "/input/joystick/x", &p.jx, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(container, "/input/joystick/y", &p.jy, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(container, "/input/trigger/value", &p.trig, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedOneSided);
  in->CreateScalarComponent(container, "/input/grip/value", &p.grip, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedOneSided);
  return p;
}

// スロットの書き換えを、指定した回だけ失敗させる (#17)
static int test_writer_calls = 0;
static int test_writer_fail_on = 0;    // この回だけ失敗
static int test_writer_fail_from = 0;  // この回以降はずっと失敗(0 なら失敗しない)
static tcf_hook::Hook::SlotWrite test_writer(void** e, void* expected, void* desired) {
  ++test_writer_calls;
  if (test_writer_calls == test_writer_fail_on || (test_writer_fail_from && test_writer_calls >= test_writer_fail_from))
    return tcf_hook::Hook::SlotWrite::ProtectFailed;
  return tcf_hook::Hook::default_write_slot(e, expected, desired);
}

// 後から同じスロットを差し替える、別のツールのフック。前に入っていた関数(こちらのフック)を呼ぶ
using UpdateFn = vr::EVRInputError (*)(vr::IVRDriverInput*, vr::VRInputComponentHandle_t, float, double);
static UpdateFn other_prev = nullptr;
static int other_calls = 0;
static vr::EVRInputError other_update(vr::IVRDriverInput* self, vr::VRInputComponentHandle_t h, float v, double t) {
  ++other_calls;
  return other_prev(self, h, v, t);
}

int main() {
  auto& hook = tcf_hook::Hook::instance();
  FakeInput fake;
  vr::IVRDriverInput* in = &fake;

  tcf_hook::Env env;
  env.role_of = [](uint64_t c) { return c == 100 || c == 500 || c == 600 ? 1 : (c == 200 ? 2 : 0); };
  int published = 0;
  float pub[3] = {0, 0, 0};
  env.on_publish = [&](int, float x, float y, float tr) {
    ++published;
    pub[0] = x, pub[1] = y, pub[2] = tr;
  };
  int logs = 0;
  env.log = [&](const std::string& s) { ++logs; std::printf("   log: %s\n", s.c_str()); };

  // 左だけテーブルあり: トリガー0→1 で x が 0→0.2 ずれる
  tcf::Tables t;
  std::string err;
  tcf::parse_tables("hand left\nbins 2\noff_x 0 0.2\noff_y 0 -0.1\n", t, &err);

  CHECK(hook.install(in, env), "フックを差し込める");
  CHECK(!hook.install(in, env), "二重 install は拒否");
  hook.set_tables(t);

  Pad L = make_pad(in, 100);  // 左
  Pad R = make_pad(in, 200);  // 右(テーブル無し)
  Pad U = make_pad(in, 300);  // 役割不明
  CHECK(logs == 12, "Create が全部ログに出る (3台 x 4コンポーネント)");

  // 左: トリガー全開、スティックの生値 x=0.5 y=0.1 → 補正後 0.3 / 0.2
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  in->UpdateScalarComponent(L.jy, 0.1f, 0);
  CHECK(near(fake.last[L.jx], 0.3f), "左 x: 0.5 - 0.2 = 0.3");
  CHECK(near(fake.last[L.jy], 0.2f), "左 y: 0.1 - (-0.1) = 0.2");
  CHECK(near(fake.last[L.trig], 1.0f), "トリガーの値は変えない");

  // トリガー半分: 補間で x のずれ 0.1
  in->UpdateScalarComponent(L.trig, 0.5f, 0);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.4f), "トリガー半分で 0.5 - 0.1 = 0.4");

  // トリガーを離せば補正なし
  in->UpdateScalarComponent(L.trig, 0.0f, 0);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.5f), "トリガー0では素通し");

  // 関係ないコンポーネント、右手(テーブル無し)、役割不明は素通し
  in->UpdateScalarComponent(L.grip, 0.7f, 0);
  CHECK(near(fake.last[L.grip], 0.7f), "grip は素通し");
  in->UpdateScalarComponent(R.trig, 1.0f, 0);
  in->UpdateScalarComponent(R.jx, 0.5f, 0);
  CHECK(near(fake.last[R.jx], 0.5f), "右(テーブル無し)は素通し");
  in->UpdateScalarComponent(U.trig, 1.0f, 0);
  in->UpdateScalarComponent(U.jx, 0.5f, 0);
  CHECK(near(fake.last[U.jx], 0.5f), "役割不明は素通し");

  // 別のコントローラーのトリガーが混ざらない
  in->UpdateScalarComponent(L.trig, 0.0f, 0);
  in->UpdateScalarComponent(R.trig, 1.0f, 0);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.5f), "左のずれは左のトリガーだけで決まる");

  // オフにすると素通し
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  hook.set_enabled(false);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.5f), "補正オフで素通し");
  hook.set_enabled(true);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.3f), "補正オンに戻すと効く");

  // 張り付き中の握り込み: 張り付いた瞬間の位置を覚えて、そこから握り込みの向きに動いた分を引く。
  // 向き (0.6,0.8)、幅 0.02〜0.10 → 引ける最大 0.08 × kSqueezeSpan(1.5) = 0.12。トリガー 1.0 のテーブルは (0.2,-0.1)
  tcf::Tables ts;
  tcf::parse_tables("hand left\nbins 2\noff_x 0 0.2\noff_y 0 -0.1\nsat 0.6 0.8 0 0.02 0.10 0\n", ts, &err);
  hook.set_tables(ts);
  in->UpdateScalarComponent(L.trig, 0.0f, 0);  // いったん離して、前の張り付きの位置を捨てる
  in->UpdateScalarComponent(L.jx, 0.3f, 0);
  in->UpdateScalarComponent(L.jy, 0.4f, 0);
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  CHECK(near(fake.last[L.jx], 0.3f - 0.2f) && near(fake.last[L.jy], 0.4f + 0.1f),
        "倒したまま張り付いた瞬間は、握り込みの分を引かない(値が跳ばない)");
  in->UpdateScalarComponent(L.trig, 0.0f, 0);
  in->UpdateScalarComponent(L.jx, 0.0f, 0);
  in->UpdateScalarComponent(L.jy, 0.0f, 0);
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  // x を送った時点では y がまだ前の値だが、y が届いたときに x も送り直されるので1フレームで揃う
  in->UpdateScalarComponent(L.jx, 0.6f * 0.07f, 0);
  in->UpdateScalarComponent(L.jy, 0.8f * 0.07f, 0);
  CHECK(near(fake.last[L.jx], -0.2f) && near(fake.last[L.jy], 0.1f),
        "張り付き中、握り込みのずれは x も y も消える(トリガー 1.0 のテーブルの分だけ引く)");
  in->UpdateScalarComponent(L.jy, 0.8f * 0.07f + 0.5f, 0);
  // y を大きく倒すと、握り込みの向きへの動き (0.47) が上限 0.12 を超えるので、0.12 までしか引かない
  CHECK(near(fake.last[L.jy], 0.8f * 0.07f + 0.5f - 0.8f * 0.12f + 0.1f, 1e-3f), "大きく倒しても、引くのは上限まで");
  hook.set_enabled(false);
  in->UpdateScalarComponent(L.jx, 0.6f * 0.07f, 0);
  hook.set_enabled(true);
  in->UpdateScalarComponent(L.jy, 0.8f * 0.07f + 0.5f, 0);
  CHECK(near(fake.last[L.jy], 0.8f * 0.07f + 0.5f + 0.1f, 1e-3f),
        "補正オフの間に覚えた位置は捨て、オンに戻した瞬間の位置を覚え直す");
#ifdef _WIN32
  {
    // 設定画面が読む共有メモリに、補正前の値が出ている
    HANDLE hm = OpenFileMappingW(FILE_MAP_READ, FALSE, tcf_hook::kRawShmName);
    CHECK(hm != nullptr, "共有メモリを開ける");
    if (hm) {
      auto* sh = static_cast<const tcf_hook::RawShared*>(MapViewOfFile(hm, FILE_MAP_READ, 0, 0, sizeof(tcf_hook::RawShared)));
      CHECK(sh && sh->magic == tcf_hook::kRawMagic, "共有メモリの目印が合う");
      if (sh) {
        CHECK(near(sh->hand[0].raw_x, 0.6f * 0.07f) && near(sh->hand[0].raw_y, 0.8f * 0.07f + 0.5f) &&
                  near(sh->hand[0].trigger, 1.0f),
              "共有メモリには補正前の値とトリガーが出る");
        CHECK(sh->version == tcf_hook::kRawVersion && sh->hand[0].seq != 0 && sh->hand[0].seq % 2 == 0,
              "共有メモリは seqlock: 書き終わると seq は 0 でない偶数");
        UnmapViewOfFile(sh);
      }
      CloseHandle(hm);
    }
  }
#endif
  in->UpdateScalarComponent(L.trig, 0.9f, 0);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.5f - 0.18f), "張り付きが外れるとテーブルに戻る");
  hook.set_tables(t);

  // Oculus と同じく 1フレームで x → y → トリガー の順に届くとき、トリガーが一気に変わっても飛ばない
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  in->UpdateScalarComponent(L.jy, 0.1f, 0);
  in->UpdateScalarComponent(L.trig, 0.0f, 0);
  CHECK(near(fake.last[L.jx], 0.5f) && near(fake.last[L.jy], 0.1f), "速く引く前: トリガー0で素通し");
  const uint64_t resent_before = hook.stats().resent;
  // 次のフレームで引き切った: スティックの生の値にはもうずれ (+0.2, -0.1) が乗っているが、トリガーは最後に届く
  in->UpdateScalarComponent(L.jx, 0.7f, 0);
  in->UpdateScalarComponent(L.jy, 0.0f, 0);
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  CHECK(near(fake.last[L.jx], 0.5f) && near(fake.last[L.jy], 0.1f), "速く引いても、トリガーが届いた時点で正しい値に送り直す");
  CHECK(hook.stats().resent >= resent_before + 2, "送り直した回数が数えられている");
  // 速く離す: スティックのずれはもう無いが、トリガーは最後に届く
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  in->UpdateScalarComponent(L.jy, 0.1f, 0);
  in->UpdateScalarComponent(L.trig, 0.0f, 0);
  CHECK(near(fake.last[L.jx], 0.5f) && near(fake.last[L.jy], 0.1f), "速く離しても、トリガーが届いた時点で正しい値に送り直す");
  // 値が変わらないときは送り直さない
  const uint64_t resent_still = hook.stats().resent;
  in->UpdateScalarComponent(L.trig, 0.0f, 0);
  CHECK(hook.stats().resent == resent_still, "補正後の値が変わらなければ送り直さない");

  // NaN / Inf は覚えずに素通しする (#18)。覚えると後の正常な値の補正まで壊れる
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.3f), "NaN の前: トリガー全開で補正が効いている");
  const uint64_t nf_before = hook.stats().nonfinite;
  in->UpdateScalarComponent(L.trig, std::nanf(""), 0);
  CHECK(std::isnan(fake.last[L.trig]), "トリガーの NaN は、届いた値そのものを渡す");
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.3f), "トリガーの NaN は覚えないので、前のトリガー値で補正を続ける");
  in->UpdateScalarComponent(L.jx, INFINITY, 0);
  CHECK(std::isinf(fake.last[L.jx]), "スティックの Inf は、届いた値そのものを渡す");
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  CHECK(near(fake.last[L.jx], 0.3f), "スティックの Inf は覚えないので、送り直しは前の正常な値から作る");
  CHECK(hook.stats().nonfinite == nf_before + 2, "非有限値の回数が数えられている");
  in->UpdateScalarComponent(L.trig, 0.0f, 0);

  auto s = hook.stats();
  std::printf("   stats: creates=%llu updates=%llu corrected=%llu sticks=%llu\n", (unsigned long long)s.creates,
              (unsigned long long)s.updates, (unsigned long long)s.corrected, (unsigned long long)s.tracked_sticks);
  CHECK(s.creates == 12 && s.tracked_sticks == 6, "統計: 作成12・スティック軸6");
  CHECK(s.corrected >= 4, "補正した回数が数えられている");

  // 補正が効いていない疑いの判定
  CHECK(tcf_hook::Hook::diagnose(s).empty(), "スティックを捕まえて動いているときは警告しない");
  tcf_hook::Stats none{};
  CHECK(!tcf_hook::Hook::diagnose(none).empty(), "フックが一度も呼ばれなければ警告する");
  tcf_hook::Stats late{};
  late.creates = 0;
  late.updates = 500;  // フックより前に作られた部品の更新だけが届いている
  CHECK(!tcf_hook::Hook::diagnose(late).empty(), "更新は届くがスティックを1つも捕まえていなければ警告する");

  // ---- 生の値の公開とスティックの状態 (#20) ----
  hook.set_tables(t);
  vr::VRInputComponentHandle_t qx, qy, qt;
  in->CreateScalarComponent(500, "/input/joystick/x", &qx, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(500, "/input/joystick/y", &qy, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(500, "/input/trigger/value", &qt, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedOneSided);
  const int pub0 = published;
  in->UpdateScalarComponent(qx, 0.5f, 0);
  in->UpdateScalarComponent(qy, 0.1f, 0);
  CHECK(published == pub0, "トリガーを受け取るまでは生の値を公開しない(0 のトリガーで測定させない)");
  in->UpdateScalarComponent(qt, 0.25f, 0);
  CHECK(published == pub0 + 1 && near(pub[0], 0.5f) && near(pub[1], 0.1f) && near(pub[2], 0.25f),
        "x, y, トリガーがそろったら、その組を公開する");
  vr::VRInputComponentHandle_t wx, wt;
  in->CreateScalarComponent(501, "/input/joystick/x", &wx, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(501, "/input/trigger/value", &wt, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedOneSided);
  const int pub1 = published;
  in->UpdateScalarComponent(wx, 0.5f, 0);
  in->UpdateScalarComponent(wt, 0.5f, 0);
  CHECK(published == pub1, "y を受け取っていなければ公開しない");

  // 送るのに失敗した値は、同じトリガー値のままでも次に送り直す
  in->UpdateScalarComponent(qt, 0.0f, 0);
  in->UpdateScalarComponent(qx, 0.5f, 0);
  CHECK(near(fake.last[qx], 0.5f), "(トリガー 0 で素通し)");
  {
    std::lock_guard<std::mutex> lk(fake.mu);
    fake.fail.insert(qx);
  }
  const uint64_t failed0 = hook.stats().send_failed;
  in->UpdateScalarComponent(qt, 1.0f, 0);
  CHECK(near(fake.last[qx], 0.5f) && hook.stats().send_failed == failed0 + 1, "送り直しに失敗したことを数える");
  {
    std::lock_guard<std::mutex> lk(fake.mu);
    fake.fail.clear();
  }
  in->UpdateScalarComponent(qt, 1.0f, 0);
  CHECK(near(fake.last[qx], 0.3f), "失敗した送り直しは、トリガーが同じ値のままでも次に送り直す");
  const uint64_t resent_q = hook.stats().resent;
  in->UpdateScalarComponent(qt, 1.0f, 0);
  CHECK(hook.stats().resent == resent_q, "送れたあとは、同じ値を送り直さない");
  in->UpdateScalarComponent(qt, 0.0f, 0);

  // 1台に joystick と thumbstick の両方があっても、それぞれ自分の生の値で補正する
  vr::VRInputComponentHandle_t jx, jy, tx, ty, tt;
  in->CreateScalarComponent(600, "/input/joystick/x", &jx, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(600, "/input/joystick/y", &jy, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(600, "/input/thumbstick/x", &tx, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(600, "/input/thumbstick/y", &ty, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedTwoSided);
  in->CreateScalarComponent(600, "/input/trigger/value", &tt, vr::VRScalarType_Absolute, vr::VRScalarUnits_NormalizedOneSided);
  in->UpdateScalarComponent(jx, 0.5f, 0);
  in->UpdateScalarComponent(jy, 0.0f, 0);
  in->UpdateScalarComponent(tx, -0.4f, 0);
  in->UpdateScalarComponent(ty, 0.0f, 0);
  in->UpdateScalarComponent(tt, 1.0f, 0);
  CHECK(near(fake.last[jx], 0.3f) && near(fake.last[tx], -0.6f),
        "joystick と thumbstick は混ざらない(片方の生の値をもう片方へ送らない)");
  CHECK(near(fake.last[jy], 0.1f) && near(fake.last[ty], 0.1f), "y もそれぞれ補正する");
  CHECK(near(pub[0], 0.5f) && near(pub[2], 1.0f), "公開するのは先に作られた方のスティック");
  in->UpdateScalarComponent(tt, 0.0f, 0);

  // 名前が同じでも、型・単位が違う部品は補正しない
  vr::VRInputComponentHandle_t rx;
  in->CreateScalarComponent(500, "/input/joystick/x", &rx, vr::VRScalarType_Relative, vr::VRScalarUnits_NormalizedTwoSided);
  in->UpdateScalarComponent(qt, 1.0f, 0);
  in->UpdateScalarComponent(rx, 0.5f, 0);
  CHECK(near(fake.last[rx], 0.5f), "相対値(Relative)のスティックは補正しない");
  in->UpdateScalarComponent(qt, 0.0f, 0);

  tcf_hook::Stats notrig{};
  notrig.updates = 100;
  notrig.tracked_sticks = 2;
  CHECK(tcf_hook::Hook::diagnose(notrig).find("トリガー") != std::string::npos,
        "スティックだけ捕まえてトリガーを捕まえていなければ警告する");

  void** vt = *reinterpret_cast<void***>(in);
  CHECK(hook.uninstall(), "uninstall はきれいに外せたら true");
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.5f), "uninstall 後は素通し(vtable が元に戻る)");
  void* const orig_create = vt[2];
  void* const orig_update = vt[3];
  CHECK(hook.install(in, env), "uninstall 後に再 install できる");
  CHECK(hook.uninstall() && vt[2] == orig_create && vt[3] == orig_update && !hook.pinned(),
        "再 install のあとも元の関数に戻り、DLL は固定しない");

  // ---- 差し替えの部分失敗・復旧失敗・別フックとの共存 (#17) ----
  // 2つ目のスロット(UpdateScalarComponent)の書き換えだけ失敗させる
  test_writer_fail_on = 2;
  test_writer_calls = 0;
  hook.set_slot_writer_for_test(&test_writer);
  CHECK(!hook.install(in, env), "2つ目のスロットに書けなければ install は失敗");
  CHECK(vt[2] == orig_create && vt[3] == orig_update && !hook.pinned(), "1つ目のスロットは元に戻り、DLL は固定しない");
  CHECK(hook.uninstall(), "失敗した install のあとの uninstall は何もせず true");

  // 2つ目が失敗し、1つ目を戻すのも失敗する: 半端に差し替わったまま残る
  test_writer_fail_on = 2;
  test_writer_fail_from = 3;
  test_writer_calls = 0;
  CHECK(!hook.install(in, env), "戻すのにも失敗すると install は失敗");
  CHECK(vt[2] != orig_create && vt[3] == orig_update, "1つ目のスロットにはフックが残っている");
  CHECK(hook.pinned(), "戻せなかったので DLL を固定する(固定が必要な状態になる)");
  vr::VRInputComponentHandle_t hx = 0;
  CHECK(in->CreateScalarComponent(400, "/input/joystick/x", &hx, vr::VRScalarType_Absolute,
                                  vr::VRScalarUnits_NormalizedTwoSided) == vr::VRInputError_None && hx != 0,
        "残ったフックは元の関数へ渡すだけで動く");
  CHECK(!hook.install(in, env), "フックが残っている間は差し込み直さない(元の関数として自分を読んでしまうため)");
  test_writer_fail_on = test_writer_fail_from = 0;  // 書けるようになった
  CHECK(hook.uninstall() && vt[2] == orig_create, "あとで書けるようになれば uninstall で元に戻せる");
  hook.set_slot_writer_for_test(nullptr);

  // 別のフックが後から同じスロットを差し替えた(自分の関数を「元の関数」として呼ぶ)
  CHECK(hook.install(in, env), "差し込み直せる");
  hook.set_tables(t);
  Pad C = make_pad(in, 100);  // 左
  other_prev = reinterpret_cast<UpdateFn>(vt[3]);
  CHECK(tcf_hook::Hook::default_write_slot(&vt[3], vt[3], reinterpret_cast<void*>(&other_update)) ==
            tcf_hook::Hook::SlotWrite::Ok,
        "別のフックを差し込む");
  in->UpdateScalarComponent(C.trig, 1.0f, 0);
  in->UpdateScalarComponent(C.jx, 0.5f, 0);
  CHECK(near(fake.last[C.jx], 0.3f) && other_calls == 2, "別のフック経由でも補正が効く");
  CHECK(!hook.uninstall(), "別のフックが上にいると uninstall は false");
  CHECK(vt[3] == reinterpret_cast<void*>(&other_update) && vt[2] == orig_create,
        "別のフックのスロットは上書きしない(create は自分のものなので戻す)");
  in->UpdateScalarComponent(C.jx, 0.5f, 0);
  CHECK(near(fake.last[C.jx], 0.5f) && other_calls == 3, "外したあとは、別のフックから呼ばれても素通しで元の関数へ渡す");
  // 別のフックが自分を外した(元の値=自分の関数 に戻した)あとは、こちらも外せる
  tcf_hook::Hook::default_write_slot(&vt[3], vt[3], reinterpret_cast<void*>(other_prev));
  CHECK(hook.uninstall() && vt[3] == orig_update, "別のフックが外れれば、残っていたスロットも元に戻せる");

  // ---- 並行更新と、走っている呼び出しの排出 (#17) ----
  CHECK(hook.install(in, env), "並行テスト用に差し込む");
  hook.set_tables(t);
  FakeInput cf;  // 同じクラスなので、同じ(フックを差し込んだ)vtable を使う
  vr::IVRDriverInput* cin = &cf;
  Pad P[4];
  for (int i = 0; i < 4; ++i) P[i] = make_pad(cin, i % 2 == 0 ? 100 : 200);
  std::atomic<bool> stop{false};
  std::vector<std::thread> th;
  for (int i = 0; i < 4; ++i) {
    th.emplace_back([&, i] {
      float v = 0;
      while (!stop.load()) {
        cin->UpdateScalarComponent(P[i].trig, v, 0);
        cin->UpdateScalarComponent(P[i].jx, 0.5f, 0);
        cin->UpdateScalarComponent(P[i].jy, 0.1f, 0);
        v = v > 0.5f ? 0.0f : 1.0f;
      }
    });
  }
  std::thread tables_thread([&] {
    for (int k = 0; k < 200; ++k) {
      hook.set_tables(k % 2 ? t : tcf::Tables{});
      hook.set_enabled(k % 3 != 0);
      (void)hook.stats();
    }
  });
  tables_thread.join();
  hook.set_enabled(true);
  hook.set_tables(t);
  std::this_thread::sleep_for(std::chrono::milliseconds(50));
  const bool clean = hook.uninstall();
  CHECK(clean && hook.in_flight() == 0, "更新が続いている最中でも uninstall できて、走っていた呼び出しは終わっている");
  stop.store(true);
  for (auto& x : th) x.join();
  const uint64_t n = cf.calls.load();
  cin->UpdateScalarComponent(P[0].jx, 0.5f, 0);
  CHECK(cf.calls.load() == n + 1 && cf.last_value.load() == 0.5f, "外したあとは元の関数が直接呼ばれる");

  std::printf(fails ? "FAILED (%d)\n" : "ALL PASSED\n", fails);
  return fails ? 1 : 0;
}
