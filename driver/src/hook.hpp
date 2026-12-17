// IVRDriverInput の CreateScalarComponent / UpdateScalarComponent を vtable 差し替えでフックし、
// スティック(joystick/x, y)の値を、同じコントローラーのトリガー深さで補正する。
//
// SteamVR の中(vrserver)では、各ドライバーが同じ IVRDriverInput 実装を呼ぶので、
// この vtable を差し替えると、他のドライバー(Oculus など)が出す入力にも届く。
// 届かない場合に備えて、フックが呼ばれた回数を stats() で見られるようにしてある。
//
// 外すとき(uninstall)は、スロットにまだ自分の関数が入っているときだけ元に戻す(比較交換で書く)。
// 後から別のフックが同じスロットを差し替えていると、そのフックは自分の関数を「元の関数」として呼ぶので、
// 戻すと鎖が切れる。そのときと、書き換えに失敗したとき、走っている呼び出しが終わらないときは、
// DLL をアンロードされないよう固定する。vtable に DLL 内のアドレスが残ったままアンロードされると vrserver が落ちる。
// 外したあとのフックは何もせず元の関数へ渡すだけになる。
#pragma once

#include <openvr_driver.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>

#include "../../core/compensate.hpp"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <sys/mman.h>
#include <unistd.h>
#endif

namespace tcf_hook {

// 外部への依存はここに集める(テストで差し替えられる)
struct Env {
  std::function<int(uint64_t)> role_of;           // container -> 1=左 2=右 0=不明
  std::function<void(const std::string&)> log;
  // 共有メモリに生の値の組を出すたびに呼ぶ(テスト用。共有メモリは Windows にしか無いので)
  std::function<void(int hand, float raw_x, float raw_y, float trigger)> on_publish;
};

enum class Kind { Other, JoyX, JoyY, Trigger };

// 設定画面に、ドライバーが受け取った生の値を渡す共有メモリ。
// 画面は SteamVR から値を読むが、それはフックを通った補正後の値なので、補正前の値はここからしか分からない
// (補正後の値からの逆算は、デッドゾーンや外周の引き伸ばしがあると成り立たない)。
// 配置は tools/tcf_common.py の RAW_FMT と揃える
constexpr const wchar_t* kRawShmName = L"TriggerCrosstalkFix_Raw";
// 旧名 TriggerDriftComp の頭文字のままにしている。値を変えても得るものがなく、UI 側との突き合わせを増やすだけなので
constexpr uint32_t kRawMagic = 0x52434454;  // "TDCR"
// 2 から seq を seqlock として使う。1 のときの画面(古い exe)は seq を見ないので、そのまま読める
constexpr uint32_t kRawVersion = 4;  // 3: table.txt の ring 行を読める。4: dz / drift_* 行を使う(配置は 2 と同じ)
#pragma pack(push, 1)
struct RawShared {
  uint32_t magic;
  uint32_t version;
  struct Hand {
    float raw_x, raw_y, trigger;
    // 書き始めに奇数、書き終わりに偶数にする。画面は前後で同じ偶数のときだけ値を使う
    // (x, y, トリガーの組が書き途中で混ざると、測定に別の瞬間の値の組が入る)
    uint32_t seq;
    uint64_t tick;  // GetTickCount64 の値
  } hand[2];
};
#pragma pack(pop)

struct Stats {
  uint64_t creates = 0;       // フックされた CreateScalarComponent の回数
  uint64_t updates = 0;       // フックされた UpdateScalarComponent の回数
  uint64_t corrected = 0;     // 実際に値を変えた回数
  uint64_t resent = 0;        // トリガーなどが後から届いたため、スティックの値を送り直した回数
  uint64_t tracked_sticks = 0;
  uint64_t nonfinite = 0;     // NaN / Inf が届いたので、覚えずに素通しした回数
  uint64_t tracked_triggers = 0;
  uint64_t send_failed = 0;   // 補正後の値を元の関数へ渡して失敗した回数(次に届いたときに送り直す)
};

class Hook {
 public:
  static Hook& instance() {
    static Hook h;
    return h;
  }

  // vtable の1つのスロットを書き換えた結果
  enum class SlotWrite {
    Ok,
    OkStillWritable,  // 書けたが、ページの保護属性を元に戻せなかった(動作には影響しない)
    ProtectFailed,    // 書き込みを許可できなかった。スロットは変えていない
    NotExpected,      // スロットに思っていた値が入っていなかった(別のフックが差し替えた)。変えていない
  };
  // entry が expected のときだけ desired に書き換える
  using SlotWriter = SlotWrite (*)(void** entry, void* expected, void* desired);

  // 差し込みに成功したら true。失敗したら vtable は元のまま(戻せなかったときは DLL を固定し、ログに書く)
  bool install(vr::IVRDriverInput* input, Env env) {
    std::string warn;
    bool ok = false;
    {
      std::lock_guard<std::mutex> lk(mu_);
      if (installed_ || !input) return false;
      if (owned_[0] || owned_[1]) {
        // 前回外せなかったフックがスロットに残っている。その状態で元の関数を読み直すと自分を呼び続ける
        warn = "前回外せなかったフックが残っているので、差し込み直しません";
      } else {
        env_ = std::move(env);
        vtbl_ = *reinterpret_cast<void***>(input);
        orig_create_ = reinterpret_cast<CreateFn>(vtbl_[kSlotCreateScalar]);
        orig_update_ = reinterpret_cast<UpdateFn>(vtbl_[kSlotUpdateScalar]);
        open_shared();
        active_.store(true);
        if (!replace(0, reinterpret_cast<void*>(orig_create_), hook_fn(0), warn)) {
          active_.store(false);
        } else if (!replace(1, reinterpret_cast<void*>(orig_update_), hook_fn(1), warn)) {
          active_.store(false);
          // 1つ目だけ差し替わった半端な状態を戻す。戻せなければ、フックは素通しのまま残し、DLL を固定する
          if (!replace(0, hook_fn(0), reinterpret_cast<void*>(orig_create_), warn)) pin_module(warn);
        } else {
          installed_ = true;
          ok = true;
        }
      }
    }
    if (!warn.empty() && env_.log) env_.log(warn);
    return ok;
  }

  // フックを外す。きれいに外せて、走っている呼び出しも終わったら true(DLL をアンロードしてよい)。
  // false のときは DLL を固定してあるので、アンロードされても vtable に残ったアドレスは有効なまま
  bool uninstall(std::chrono::milliseconds drain = std::chrono::milliseconds(1000)) {
    std::string warn;
    bool clean = true;
    {
      std::lock_guard<std::mutex> lk(mu_);
      if (!installed_ && !owned_[0] && !owned_[1]) return true;
      active_.store(false);  // これ以降に入った呼び出しは補正せず、元の関数へ渡すだけ
      if (owned_[1] && !replace(1, hook_fn(1), reinterpret_cast<void*>(orig_update_), warn)) clean = false;
      if (owned_[0] && !replace(0, hook_fn(0), reinterpret_cast<void*>(orig_create_), warn)) clean = false;
      installed_ = false;
      comps_.clear();
      devs_.clear();
    }
    // 走っている呼び出しを待つ(ロックの外で。呼び出しの中で同じロックを取るため)
    const auto until = std::chrono::steady_clock::now() + drain;
    while (in_flight_.load() > 0 && std::chrono::steady_clock::now() < until)
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
    if (in_flight_.load() > 0) {
      warn += "フックの中の呼び出しが終わりません。";
      clean = false;
    }
    if (!clean) {
      std::lock_guard<std::mutex> lk(mu_);
      pin_module(warn);
    }
    if (!warn.empty() && env_.log) env_.log(warn);
    return clean;
  }

  // テスト用: スロットの書き換え方を差し替える(失敗の再現)。nullptr で既定に戻す
  void set_slot_writer_for_test(SlotWriter w) { writer_ = w ? w : &default_write_slot; }
  // DLL を固定したか(Windows 以外では固定せず、固定が要る状態になったかだけを覚える)
  bool pinned() const { return pinned_.load(); }
  // フックの中で走っている呼び出しの数
  int in_flight() const { return in_flight_.load(); }

  // 既定のスロットの書き換え。ページの書き込みを許可し、比較交換で書き、保護属性を戻す
  static SlotWrite default_write_slot(void** entry, void* expected, void* desired) {
#ifdef _WIN32
    DWORD old = 0;
    if (!VirtualProtect(entry, sizeof(void*), PAGE_READWRITE, &old)) return SlotWrite::ProtectFailed;
    const bool swapped = InterlockedCompareExchangePointer(entry, desired, expected) == expected;
    DWORD tmp = 0;
    const bool reprotected = VirtualProtect(entry, sizeof(void*), old, &tmp) != 0;
#else
    const long page = sysconf(_SC_PAGESIZE);
    void* base = reinterpret_cast<void*>(reinterpret_cast<uintptr_t>(entry) & ~static_cast<uintptr_t>(page - 1));
    if (mprotect(base, static_cast<size_t>(page), PROT_READ | PROT_WRITE) != 0) return SlotWrite::ProtectFailed;
    void* exp = expected;
    const bool swapped = __atomic_compare_exchange_n(entry, &exp, desired, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    const bool reprotected = mprotect(base, static_cast<size_t>(page), PROT_READ) == 0;
#endif
    if (!swapped) return SlotWrite::NotExpected;
    return reprotected ? SlotWrite::Ok : SlotWrite::OkStillWritable;
  }

  void set_tables(const tcf::Tables& t) {
    std::lock_guard<std::mutex> lk(mu_);
    tables_ = t;
  }
  void set_enabled(bool e) { enabled_.store(e); }
  bool installed() const { return installed_; }

  Stats stats() {
    std::lock_guard<std::mutex> lk(mu_);
    Stats s;
    s.creates = n_create_;
    s.updates = n_update_;
    s.corrected = n_corrected_;
    s.resent = n_resent_;
    s.nonfinite = n_nonfinite_;
    s.send_failed = n_send_failed_;
    for (auto& kv : comps_) {
      if (kv.second.kind == Kind::JoyX || kv.second.kind == Kind::JoyY) ++s.tracked_sticks;
      if (kv.second.kind == Kind::Trigger) ++s.tracked_triggers;
    }
    return s;
  }

  // 稼働状況から、補正が効いていない疑いの理由を返す。問題なければ空
  static std::string diagnose(const Stats& s) {
    if (s.updates == 0)
      return "フックが一度も呼ばれていません。vtable の差し替えが他のドライバーに届いていない可能性があります";
    // update は登録していないハンドルでも数えるので、0 でないだけでは捕まえている証拠にならない
    if (s.tracked_sticks == 0)
      return "入力は届いていますが、スティックの部品を1つも捕まえていません。"
             "他のドライバーがフックを差し込む前に部品を作った可能性があります";
    // トリガーが無いと、ずれ量はいつもトリガー 0 の値になり、補正されない。設定画面にも生の値を出さない
    if (s.tracked_triggers == 0)
      return "スティックは捕まえていますが、トリガー(/input/trigger/value)を1つも捕まえていません。"
             "トリガーの深さが分からないので補正できません";
    return "";
  }

 private:
  // IVRDriverInput の vtable 内の位置 (宣言順: CreateBoolean, UpdateBoolean, CreateScalar, UpdateScalar)
  static constexpr int kSlotCreateScalar = 2;
  static constexpr int kSlotUpdateScalar = 3;

  using CreateFn = vr::EVRInputError (*)(vr::IVRDriverInput*, vr::PropertyContainerHandle_t, const char*,
                                         vr::VRInputComponentHandle_t*, vr::EVRScalarType, vr::EVRScalarUnits);
  using UpdateFn = vr::EVRInputError (*)(vr::IVRDriverInput*, vr::VRInputComponentHandle_t, float, double);

  // 1台のコントローラーに joystick と thumbstick の両方があっても混ぜないよう、論理スティックごとに状態を持つ
  static constexpr int kMaxSticks = 3;
  static constexpr int kMaxResend = kMaxSticks * 2;

  struct Comp {
    uint64_t container;
    Kind kind;
    int stick = -1;  // JoyX / JoyY のとき、Dev::sticks の何番目か
  };
  // スティックの1軸
  struct Axis {
    vr::VRInputComponentHandle_t h = vr::k_ulInvalidInputComponentHandle;
    float raw = 0.0f;
    bool got = false;         // 生の値を一度でも受け取ったか
    float sent = 0.0f;        // 最後に SteamVR が受け取った(元の関数が成功した)補正後の値
    bool sent_ok = false;     // sent が有効か。送るのに失敗したり、素通しの値を渡したりしたら false にして送り直させる
    uint64_t issued = 0;      // 送ろうとした回数。送った結果を書き戻すとき、もっと新しい値を送ろうとしていないか照合する
  };
  struct Stick {
    std::string name;  // "/input/joystick" など(/x, /y を除いた部分)
    Axis ax[2];        // x, y
    tcf::SatState sat;  // 張り付いた瞬間の位置(握り込みの分を、そこからの動きで引く)
  };
  // 補正は x, y, トリガーの3つの最新の生の値から決まるが、SteamVR には1つずつ届く。
  // 届いた値だけで補正すると、同じフレームで後から届く値が古いまま使われる(Oculus は x, y, トリガーの順で送るので、
  // スティックはいつも1フレーム前のトリガーで補正され、速く引くと飛ぶ)。
  // そこで、どれか1つが届くたびに計算し直し、値が変わったスティックの軸は元の関数で送り直す。
  // 届く順番を決め打ちしないのは、ドライバーごとに順番が違っても同じように効かせるため
  struct Dev {
    float trigger = 0.0f;
    bool got_trigger = false;
    Stick sticks[kMaxSticks];
    int n_sticks = 0;
    int hand = 0;  // 0=不明 1=左 2=右
  };

  struct Send {
    vr::VRInputComponentHandle_t handle;
    float value;
    int stick, axis;
    uint64_t seq;
  };
  struct Result {
    float value;
    uint64_t container = 0;
    bool has_primary = false;  // 届いた値がスティックの軸で、補正後の値を送るとき
    Send primary{};
    int n = 0;
    Send resend[kMaxResend];
  };

  static bool ends_with(const std::string& s, const char* suf) {
    const size_t n = std::strlen(suf);
    return s.size() >= n && s.compare(s.size() - n, n, suf) == 0;
  }

  // 名前・型・単位で補正に使う部品を選ぶ。名前だけで選ぶと、同じ名前の別の使い方(相対値など)まで補正してしまう
  static Kind classify(const std::string& name, vr::EVRScalarType type, vr::EVRScalarUnits units) {
    if (type != vr::VRScalarType_Absolute) return Kind::Other;
    if (units == vr::VRScalarUnits_NormalizedTwoSided) {
      if (ends_with(name, "/joystick/x") || ends_with(name, "/thumbstick/x")) return Kind::JoyX;
      if (ends_with(name, "/joystick/y") || ends_with(name, "/thumbstick/y")) return Kind::JoyY;
    }
    if (units == vr::VRScalarUnits_NormalizedOneSided && ends_with(name, "/trigger/value")) return Kind::Trigger;
    return Kind::Other;
  }

  void open_shared() {
#ifdef _WIN32
    if (shared_) return;
    HANDLE h = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, sizeof(RawShared), kRawShmName);
    if (!h) return;  // 画面に生の値を出せないだけで、補正には関係しない
    void* v = MapViewOfFile(h, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(RawShared));
    if (!v) {
      CloseHandle(h);
      return;
    }
    shm_handle_ = h;
    shared_ = static_cast<RawShared*>(v);
    shared_->version = kRawVersion;
    shared_->magic = kRawMagic;
#endif
  }

  // 最初のスティック(先に作られた方)の x, y とトリガーを、3つとも受け取ってからだけ出す。
  // 受け取っていない値を 0 のまま出すと、トリガーを捕まえられていないのに画面は「生の値が届いている」と扱い、
  // トリガー 0 のまま測定してしまう(補正を止めて SteamVR の値で測る、という逃げ道も使えなくなる)
  void publish_raw(int hand, const Dev& d) {
    if ((hand != 1 && hand != 2) || d.n_sticks == 0) return;
    const Stick& st = d.sticks[0];
    if (!d.got_trigger || !st.ax[0].got || !st.ax[1].got) return;
    if (env_.on_publish) env_.on_publish(hand, st.ax[0].raw, st.ax[1].raw, d.trigger);
#ifdef _WIN32
    if (!shared_) return;
    // 別プロセスが読むので、コンパイラに書く順番を入れ替えさせない
    volatile RawShared::Hand& o = shared_->hand[hand - 1];
    const uint32_t s = o.seq & ~1u;
    o.seq = s + 1;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    o.raw_x = st.ax[0].raw;
    o.raw_y = st.ax[1].raw;
    o.trigger = d.trigger;
    o.tick = GetTickCount64();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    o.seq = s + 2;
#endif
  }

  static constexpr int kSlots[2] = {kSlotCreateScalar, kSlotUpdateScalar};
  static constexpr const char* kSlotNames[2] = {"CreateScalarComponent", "UpdateScalarComponent"};

  static void* hook_fn(int i) {
    return i == 0 ? reinterpret_cast<void*>(&Hook::hk_create) : reinterpret_cast<void*>(&Hook::hk_update);
  }

  // スロット i を expected から desired へ書き換え、自分の関数が入っているか(owned_)を更新する。mu_ を持って呼ぶ
  bool replace(int i, void* expected, void* desired, std::string& warn) {
    const SlotWrite w = writer_(&vtbl_[kSlots[i]], expected, desired);
    const std::string name = kSlotNames[i];
    switch (w) {
      case SlotWrite::ProtectFailed:
        warn += name + " のスロットに書き込めませんでした。";
        return false;
      case SlotWrite::NotExpected:
        warn += name + " のスロットが別のフックに差し替えられているので、書き換えませんでした。";
        return false;
      case SlotWrite::OkStillWritable:
        warn += name + " のスロットのページの保護属性を戻せませんでした(動作には影響しません)。";
        break;
      case SlotWrite::Ok:
        break;
    }
    owned_[i] = desired == hook_fn(i);
    return true;
  }

  // DLL をプロセスが終わるまでアンロードされないようにする。mu_ を持って呼ぶ
  void pin_module(std::string& warn) {
    if (pinned_.load()) return;
    pinned_.store(true);
#ifdef _WIN32
    HMODULE m = nullptr;
    if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_PIN,
                           reinterpret_cast<LPCWSTR>(hook_fn(1)), &m)) {
      warn += "DLL がアンロードされないよう固定しました。";
    } else {
      warn += "DLL を固定できませんでした。SteamVR を終了するまで、このドライバーを外さないでください。";
    }
#else
    warn += "(DLL の固定が必要な状態です)";
#endif
  }

  // フックの中で走っている呼び出しを数える。uninstall はこれが 0 になるのを待つ
  struct InFlight {
    Hook& h;
    explicit InFlight(Hook& hook) : h(hook) { h.in_flight_.fetch_add(1); }
    ~InFlight() { h.in_flight_.fetch_sub(1); }
    InFlight(const InFlight&) = delete;
    InFlight& operator=(const InFlight&) = delete;
  };

  static vr::EVRInputError hk_create(vr::IVRDriverInput* self, vr::PropertyContainerHandle_t container,
                                     const char* name, vr::VRInputComponentHandle_t* handle,
                                     vr::EVRScalarType type, vr::EVRScalarUnits units) {
    Hook& h = instance();
    InFlight g(h);
    const vr::EVRInputError r = h.orig_create_(self, container, name, handle, type, units);
    if (r == vr::VRInputError_None && handle && name && h.active_.load()) h.on_create(container, name, *handle, type, units);
    return r;
  }

  static vr::EVRInputError hk_update(vr::IVRDriverInput* self, vr::VRInputComponentHandle_t handle, float value,
                                     double time_offset) {
    Hook& h = instance();
    InFlight g(h);
    if (!h.active_.load()) return h.orig_update_(self, handle, value, time_offset);  // 外したあと・差し込み失敗後
    const Result r = h.transform(handle, value);
    const vr::EVRInputError e = h.orig_update_(self, handle, r.value, time_offset);
    if (r.has_primary) h.commit(r.container, r.primary, e == vr::VRInputError_None);
    // 元の関数を直接呼ぶので、フックには戻ってこない。成功した分だけ「送った」ことにする
    for (int i = 0; i < r.n; ++i) {
      const vr::EVRInputError e2 = h.orig_update_(self, r.resend[i].handle, r.resend[i].value, time_offset);
      h.commit(r.container, r.resend[i], e2 == vr::VRInputError_None);
    }
    return e;
  }

  void on_create(uint64_t container, const char* name, vr::VRInputComponentHandle_t handle, vr::EVRScalarType type,
                 vr::EVRScalarUnits units) {
    const std::string n(name);
    Kind k = classify(n, type, units);
    std::string msg;
    {
      std::lock_guard<std::mutex> lk(mu_);
      ++n_create_;
      int stick = -1;
      if (k == Kind::JoyX || k == Kind::JoyY) {
        Dev& d = devs_[container];
        const std::string sn = n.substr(0, n.size() - 2);  // "/x" / "/y" を除く
        for (int i = 0; i < d.n_sticks; ++i)
          if (d.sticks[i].name == sn) stick = i;
        if (stick < 0 && d.n_sticks < kMaxSticks) {
          stick = d.n_sticks++;
          d.sticks[stick].name = sn;
        }
        if (stick < 0) {
          k = Kind::Other;  // 1台にスティックがこれより多いことはない。数えきれない分は触らない
        } else {
          // 同じ部品が作り直されたら(再接続など)、新しいハンドルに送る
          Axis& a = d.sticks[stick].ax[k == Kind::JoyX ? 0 : 1];
          a.h = handle;
          a.sent_ok = false;
        }
      }
      comps_[handle] = Comp{container, k, stick};
      if (n_create_ <= 64) {
        msg = "component " + n + " container=" + std::to_string(container) +
              (k == Kind::Other ? "" : "  <- 補正に使う");
      }
    }
    if (!msg.empty() && env_.log) env_.log(msg);
  }

  // 元の関数に渡した結果を書き戻す。成功したら sent を更新し、失敗したら次に送り直させる
  void commit(uint64_t container, const Send& s, bool ok) {
    std::lock_guard<std::mutex> lk(mu_);
    auto it = devs_.find(container);
    if (it == devs_.end() || s.stick < 0 || s.stick >= it->second.n_sticks) return;  // uninstall で消えた など
    Axis& a = it->second.sticks[s.stick].ax[s.axis];
    if (a.issued != s.seq) return;  // その後にもっと新しい値を送ろうとしている
    if (ok) {
      a.sent = s.value;
      a.sent_ok = true;
    } else {
      a.sent_ok = false;
      ++n_send_failed_;
    }
  }

  Result transform(vr::VRInputComponentHandle_t handle, float value) {
    Result r;
    r.value = value;
    Comp comp;
    int hand = 0;
    {
      std::lock_guard<std::mutex> lk(mu_);
      ++n_update_;
      auto it = comps_.find(handle);
      if (it == comps_.end() || it->second.kind == Kind::Other) return r;
      comp = it->second;
      Dev& d = devs_[comp.container];
      // NaN / Inf は覚えない。覚えると、その後に届く正常な値の補正まで NaN になる(補間の添字にも入る)。
      // 届いた値そのものは元のドライバーが出したものなので、そのまま渡す
      if (!std::isfinite(value)) {
        ++n_nonfinite_;
        // SteamVR にはこの値が渡るので、次に補正後の値ができたときに送り直されるようにしておく
        if (comp.stick >= 0) d.sticks[comp.stick].ax[comp.kind == Kind::JoyX ? 0 : 1].sent_ok = false;
        return r;
      }
      if (comp.kind == Kind::Trigger) {
        d.trigger = value;
        d.got_trigger = true;
      } else {
        Axis& a = d.sticks[comp.stick].ax[comp.kind == Kind::JoyX ? 0 : 1];
        a.raw = value;
        a.got = true;
      }
      hand = d.hand;
    }
    if (hand == 0 && env_.role_of) {
      hand = env_.role_of(comp.container);  // ロックの外で問い合わせる
    }
    std::lock_guard<std::mutex> lk(mu_);
    Dev& d = devs_[comp.container];
    if (hand == 1 || hand == 2) d.hand = hand;
    publish_raw(hand, d);
    const tcf::HandTable* t = hand == 1 ? &tables_.left : (hand == 2 ? &tables_.right : nullptr);
    const bool correct = enabled_.load() && t && t->valid();
    r.container = comp.container;
    for (int si = 0; si < d.n_sticks; ++si) {
      Stick& st = d.sticks[si];
      if (!st.ax[0].got && !st.ax[1].got) continue;
      float c[2] = {st.ax[0].raw, st.ax[1].raw};
      if (correct) {
        tcf::correct_xy(*t, d.trigger, st.ax[0].raw, st.ax[1].raw, &c[0], &c[1], &st.sat);
      } else {
        st.sat.active = false;  // 補正をオフにしている間に覚えた位置は使わない(オンに戻したとき古い位置で引かない)
      }
      for (int k = 0; k < 2; ++k) {
        Axis& a = st.ax[k];
        if (!a.got || a.h == vr::k_ulInvalidInputComponentHandle) continue;
        const bool incoming = si == comp.stick && (k == 0) == (comp.kind == Kind::JoyX);
        if (incoming) {
          r.value = c[k];
          if (c[k] != value) ++n_corrected_;
          r.has_primary = true;
          r.primary = Send{handle, c[k], si, k, ++a.issued};
        } else if ((!a.sent_ok || c[k] != a.sent) && r.n < kMaxResend) {
          // 今届いた軸以外で、SteamVR にある値と変わったもの(前に送るのに失敗したものも)を送り直す
          r.resend[r.n++] = Send{a.h, c[k], si, k, ++a.issued};
        }
      }
    }
    n_resent_ += static_cast<uint64_t>(r.n);
    return r;
  }

  std::mutex mu_;
  Env env_;
  void** vtbl_ = nullptr;
  CreateFn orig_create_ = nullptr;
  UpdateFn orig_update_ = nullptr;
  bool installed_ = false;
  bool owned_[2] = {false, false};      // スロットに自分の関数が入っているか(create, update)
  std::atomic<bool> active_{false};     // false ならフックは元の関数へ渡すだけ
  std::atomic<int> in_flight_{0};
  std::atomic<bool> pinned_{false};
  SlotWriter writer_ = &default_write_slot;
  RawShared* shared_ = nullptr;
  void* shm_handle_ = nullptr;  // 共有メモリはプロセスが終わるまで開いたままにする
  std::atomic<bool> enabled_{true};
  tcf::Tables tables_;
  std::unordered_map<vr::VRInputComponentHandle_t, Comp> comps_;
  std::unordered_map<uint64_t, Dev> devs_;
  uint64_t n_create_ = 0, n_update_ = 0, n_corrected_ = 0, n_resent_ = 0, n_nonfinite_ = 0, n_send_failed_ = 0;
};

}  // namespace tcf_hook
