// vtable フックと補正ロジックのテスト。偽の IVRDriverInput を作り、実際にフックを差し込んで確認する。
#include <cmath>
#include <cstdio>
#include <map>
#include <string>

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

// 受け取った値を記録するだけの IVRDriverInput
class FakeInput : public vr::IVRDriverInput {
 public:
  std::map<vr::VRInputComponentHandle_t, float> last;
  vr::VRInputComponentHandle_t next = 1;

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
    last[h] = v;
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

int main() {
  auto& hook = tcf_hook::Hook::instance();
  FakeInput fake;
  vr::IVRDriverInput* in = &fake;

  tcf_hook::Env env;
  env.role_of = [](uint64_t c) { return c == 100 ? 1 : (c == 200 ? 2 : 0); };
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

  // 張り付き時のデッドゾーン: x と y を合わせて見る。向き (0.6,0.8)、範囲 0.02〜0.10
  tcf::Tables ts;
  tcf::parse_tables("hand left\nbins 2\noff_x 0 0.2\noff_y 0 -0.1\nsat 0.6 0.8 0 0.02 0.10 0\n", ts, &err);
  hook.set_tables(ts);
  in->UpdateScalarComponent(L.trig, 1.0f, 0);
  // x を送った時点では y がまだ前の値だが、y が届いたときに x も送り直されるので1フレームで揃う
  in->UpdateScalarComponent(L.jx, 0.6f * 0.07f, 0);
  in->UpdateScalarComponent(L.jy, 0.8f * 0.07f, 0);
  CHECK(near(fake.last[L.jx], 0.0f) && near(fake.last[L.jy], 0.0f), "張り付き中、握り込みのずれは x も y も消える");
  in->UpdateScalarComponent(L.jy, 0.8f * 0.07f + 0.5f, 0);
  // y を大きく倒すと線上の位置が範囲を十分超えるので、握り込みの中央値 (0.02+0.10)/2 = 0.06 を引く
  CHECK(near(fake.last[L.jy], 0.8f * 0.07f + 0.5f - 0.8f * 0.06f, 1e-3f), "大きく倒すと握り込みの中央値を引く");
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

  hook.uninstall();
  in->UpdateScalarComponent(L.jx, 0.5f, 0);
  CHECK(near(fake.last[L.jx], 0.5f), "uninstall 後は素通し(vtable が元に戻る)");
  CHECK(hook.install(in, env), "uninstall 後に再 install できる");
  hook.uninstall();

  std::printf(fails ? "FAILED (%d)\n" : "ALL PASSED\n", fails);
  return fails ? 1 : 0;
}
