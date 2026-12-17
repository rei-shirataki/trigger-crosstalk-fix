#!/usr/bin/env python3
"""Python と C++ に二重に書かれている値が揃っているかのテスト。

- fit.py の SAT / SAT_BLEND / RIM_START / SAT_EXIT / SQUEEZE_* / DRIFT_ZERO / DRIFT_RIM_START / DZ_MAX と
  compensate.hpp の kSatTrigger / kSatBlend / kRimStart / kSatExit / kSqueeze* / kDriftZero / kDriftRimStart / kMaxDeadzone
  (ずれると、適用時に見せる補正後の値とドライバーが実際にかける補正が食い違う)
- tcf_common.py の RAW_* と hook.hpp の RawShared の名前・識別子・並び
  (ずれると、設定画面が補正前の値を読めないか、別の値として読む)
"""
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import fit  # noqa: E402
import tcf_common as tc  # noqa: E402

fails = 0


def check(cond, msg):
    global fails
    print(("ok: " if cond else "NG: ") + msg)
    if not cond:
        fails += 1


def cpp_number(src, name):
    m = re.search(rf"\b{name}\s*=\s*(0x[0-9A-Fa-f]+|[0-9.]+(?:e-?[0-9]+)?)f?\s*;", src)
    if not m:
        return None
    v = m.group(1)
    return int(v, 16) if v.startswith("0x") else float(v)


comp = (ROOT / "core" / "compensate.hpp").read_text(encoding="utf-8")
for py_name, cpp_name in (("SAT", "kSatTrigger"), ("SAT_BLEND", "kSatBlend"), ("RIM_START", "kRimStart"),
                          ("SAT_EXIT", "kSatExit"), ("SQUEEZE_SPAN", "kSqueezeSpan"),
                          ("SQUEEZE_RIM_EDGE", "kSqueezeRimEdge"), ("SQUEEZE_RIM_FULL", "kSqueezeRimFull"),
                          ("DRIFT_ZERO", "kDriftZero"), ("DRIFT_RIM_START", "kDriftRimStart"), ("DZ_MAX", "kMaxDeadzone")):
    cv = cpp_number(comp, cpp_name)
    check(cv is not None and abs(getattr(fit, py_name) - cv) < 1e-9,
          f"fit.{py_name}={getattr(fit, py_name)} と compensate.hpp の {cpp_name}={cv} が同じ")

hook = (ROOT / "driver" / "src" / "hook.hpp").read_text(encoding="utf-8")
check(f'L"{tc.RAW_SHM_NAME}"' in hook, f"共有メモリの名前 {tc.RAW_SHM_NAME} が同じ")
check(cpp_number(hook, "kRawMagic") == tc.RAW_MAGIC, "magic が同じ")
check(cpp_number(hook, "kRawVersion") is not None and cpp_number(hook, "kRawVersion") >= tc.RAW_SEQLOCK_VERSION,
      "ドライバーの版が seqlock を使う版以上")
check(tc.RAW_RING_VERSION < tc.RAW_DRIFT_VERSION, "ring を読める版 < dz / drift_* を使う版")
check(cpp_number(hook, "kRawVersion") == tc.RAW_DRIFT_VERSION,
      "ドライバーの版が dz / drift_* 行を使う版と同じ(compensate.hpp に correct_drift を足した版)")

# struct Hand { ... } の中の型を宣言順に並べ、struct の書式に直して比べる
body = re.search(r"struct Hand \{(.*?)\} hand\[2\];", hook, re.S)
codes = ""
if body:
    for line in body.group(1).splitlines():
        line = line.split("//")[0].strip()
        m = re.match(r"(float|uint32_t|uint64_t)\s+(.+);", line)
        if m:
            codes += {"float": "f", "uint32_t": "I", "uint64_t": "Q"}[m.group(1)] * len(m.group(2).split(","))
check(codes == tc.RAW_HAND_FMT.lstrip("<"), f"手ごとの並び {codes!r} が RAW_HAND_FMT {tc.RAW_HAND_FMT!r} と同じ")
check("#pragma pack(push, 1)" in hook and tc.RAW_HAND_FMT.startswith("<"),
      "どちらも詰め物なし(pack 1 と '<')")
check(struct.calcsize(tc.RAW_FMT) == 8 + 2 * struct.calcsize(tc.RAW_HAND_FMT), "全体の大きさ = 見出し + 2手分")

print("ALL PASSED" if not fails else f"FAILED ({fails})")
sys.exit(1 if fails else 0)
