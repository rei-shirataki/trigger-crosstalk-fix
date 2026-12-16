#!/usr/bin/env python3
"""tools/tcf_common.py のテスト: 録画中の補正の一時停止と復帰、共有メモリの seqlock 読み取り。"""
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import tcf_common as tc  # noqa: E402

fails = 0


def check(cond, msg):
    global fails
    print(("ok: " if cond else "NG: ") + msg)
    if not cond:
        fails += 1


def basic_tests():
    cfg = Path(tempfile.mkdtemp(prefix="tcf_common_"))
    try:
        # 補正の一時停止と復帰
        check(tc.get_enabled(cfg), "enabled.txt が無ければオン")
        check(tc.pause_enabled(cfg) and not tc.get_enabled(cfg) and tc.restore_marker_path(cfg).exists(),
              "オンのときに止めると、オフになり目印が残る")
        check(tc.resume_enabled(cfg) and tc.get_enabled(cfg) and not tc.restore_marker_path(cfg).exists(),
              "目印があれば戻すとオンになり、目印は消える")
        check(not tc.resume_enabled(cfg), "目印が無ければ戻す処理は何もしない")

        tc.set_enabled(False, cfg)
        check(not tc.pause_enabled(cfg) and not tc.restore_marker_path(cfg).exists(),
              "もともとオフなら止めたことにしない(録画後に勝手にオンにしない)")
        tc.set_enabled(True, cfg)

        tc.pause_enabled(cfg)
        tc.cancel_resume(cfg)  # 録画中に利用者がオフを選んだ
        tc.set_enabled(False, cfg)
        check(not tc.resume_enabled(cfg) and not tc.get_enabled(cfg), "録画中に利用者が切り替えたら、録画の終わりに上書きしない")

        # 共有メモリの読み取り(Windows のみ)。ドライバーの代わりに同じ名前の領域へ書く
        if os.name == "nt":
            import mmap
            tc.RAW_SHM_NAME = "TriggerCrosstalkFix_Raw_test_%d" % os.getpid()
            shm = tc.RawShm()
            writer = mmap.mmap(-1, struct.calcsize(tc.RAW_FMT), tagname=tc.RAW_SHM_NAME)
            now = shm.tick()
            hsize = struct.calcsize(tc.RAW_HAND_FMT)
            off = struct.calcsize(tc.RAW_HEAD_FMT)

            def put(version, seq, tick, hand=0, vals=(0.1, -0.2, 0.9)):
                struct.pack_into(tc.RAW_HEAD_FMT, writer, 0, tc.RAW_MAGIC, version)
                struct.pack_into(tc.RAW_HAND_FMT, writer, off + hsize * hand, *vals, seq, tick)

            check(shm.get("left") is None, "目印が無ければ読まない")
            put(2, 4, now)
            v = shm.get("left")
            check(v is not None and abs(v[0] - 0.1) < 1e-6 and abs(v[1] + 0.2) < 1e-6 and abs(v[2] - 0.9) < 1e-6,
                  "書き終わり(偶数の seq)なら x, y, トリガーを読める")
            put(2, 5, now)
            check(shm.get("left") is None, "書き込み中(奇数の seq)の値は使わない")
            put(1, 5, now)
            check(shm.get("left") is not None, "古いドライバー(version 1)は seq を見ずに読む")
            put(2, 6, now - 10_000)
            check(shm.get("left") is None, "古い値(500ms より前)は使わない")
            put(2, 8, now, hand=1, vals=(0.3, 0.4, 0.0))
            v = shm.get("right")
            check(v is not None and abs(v[0] - 0.3) < 1e-6, "右手は2つ目の領域から読む")
            writer.close()
        else:
            print("skip: 共有メモリのテストは Windows のみ")
    finally:
        shutil.rmtree(cfg, ignore_errors=True)

    # 改名前の設定フォルダからの引き継ぎ
    base = Path(tempfile.mkdtemp(prefix="tcf_migrate_"))
    try:
        old, new = base / tc.LEGACY_DIR_NAME, base / tc.APP_DIR_NAME
        check(tc.migrate_legacy_dir(old, new) == tc.NOT_NEEDED and not new.exists(), "旧フォルダが無ければ何もしない")
        (old / "sub").mkdir(parents=True)
        (old / "table.txt").write_text("hand left\n", encoding="utf-8")
        (old / "sub" / "x.txt").write_text("x", encoding="utf-8")
        check(tc.migrate_legacy_dir(old, new) == tc.MIGRATED
              and (new / "table.txt").read_text(encoding="utf-8") == "hand left\n"
              and (new / "sub" / "x.txt").exists(), "新フォルダが無ければ旧フォルダの中身をコピーする")
        check((old / "table.txt").exists(), "旧フォルダは消さずに残す")
        check(not any(p.name.startswith(new.name + ".migrating") for p in base.iterdir()), "一時フォルダを残さない")
        (new / "table.txt").write_text("hand right\n", encoding="utf-8")
        check(tc.migrate_legacy_dir(old, new) == tc.NOT_NEEDED
              and (new / "table.txt").read_text(encoding="utf-8") == "hand right\n", "新フォルダがあれば上書きしない")

        # コピーに失敗したら新フォルダを作らず、旧フォルダを使い、次の起動でもう一度試す (#21)
        shutil.rmtree(new)
        real_copytree = tc.shutil.copytree

        def broken_copytree(*a, **k):
            raise OSError("disk full")
        tc.shutil.copytree = broken_copytree
        try:
            check(tc.migrate_legacy_dir(old, new) == tc.MIGRATION_FAILED and not new.exists()
                  and not any(p.name.startswith(new.name + ".migrating") for p in base.iterdir()),
                  "コピーに失敗したら新フォルダも一時フォルダも残さない")
            saved_env = {k: os.environ.get(k) for k in ("TCF_DIR", "LOCALAPPDATA")}
            os.environ.pop("TCF_DIR", None)
            os.environ["LOCALAPPDATA"] = str(base)
            try:
                check(tc.config_dir() == old and not new.exists(),
                      "引き継ぎに失敗したら、新フォルダを作らずに旧フォルダを使う")
            finally:
                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        finally:
            tc.shutil.copytree = real_copytree
        check(tc.migrate_legacy_dir(old, new) == tc.MIGRATED and (new / "table.txt").exists(),
              "失敗したあとでも、次に試せば引き継げる")

        saved = {k: os.environ.get(k) for k in ("TCF_DIR", "LOCALAPPDATA")}
        shutil.rmtree(new)
        os.environ.pop("TCF_DIR", None)
        os.environ["LOCALAPPDATA"] = str(base)
        try:
            check(tc.config_dir() == new and (new / "table.txt").exists(), "config_dir() を呼ぶと旧フォルダから引き継ぐ")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    finally:
        shutil.rmtree(base, ignore_errors=True)


# 記録の読み込みから置き換えまでを、別のプロセスと取り合わない (#19)
def _try_lock(path, q):
    try:
        with tc.file_lock(path, timeout=0.5):
            q.put("locked")
    except TimeoutError:
        q.put("timeout")


def _saver(path, hand, n):
    for i in range(n):
        tc.save_phase_rows(path, hand, f"p{i}", [(hand, f"p{i}", "0", "0", "0", "0")])


def lock_tests():
    import multiprocessing as mp

    d = Path(tempfile.mkdtemp(prefix="tcf_lock_"))
    try:
        csv_path = d / "samples.csv"
        N = 40
        procs = [mp.Process(target=_saver, args=(str(csv_path), h, N)) for h in ("left", "right", "x3", "x4")]
        for pr in procs:
            pr.start()
        for pr in procs:
            pr.join(timeout=120)
        rows = tc.read_sample_rows(csv_path)
        got = {(r[0], r[1]) for r in rows}
        want = {(h, f"p{i}") for h in ("left", "right", "x3", "x4") for i in range(N)}
        check(all(pr.exitcode == 0 for pr in procs), "4プロセスが同時に保存しても、どれも失敗しない")
        check(got == want and len(rows) == len(want),
              f"4プロセスが同時に保存しても、どの手・手順の記録も消えない ({len(got)}/{len(want)})")
        check(not list(d.glob("*.tmp")), "一時ファイルを残さない")

        # 書いている途中で失敗したら、元のファイルは変わらず、一時ファイルも残らない
        before = csv_path.read_bytes()
        try:
            with tc.atomic_writer(csv_path) as f:
                f.write("broken")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        check(csv_path.read_bytes() == before and not list(d.glob("*.tmp")),
              "書き途中で失敗しても、元のファイルは変わらず一時ファイルも残らない")

        # ロックを持っている間は、別のプロセスは待つ。期限を過ぎたら TimeoutError
        with tc.file_lock(csv_path):
            ctx = mp.get_context("spawn")
            q = ctx.Queue()
            pr = ctx.Process(target=_try_lock, args=(str(csv_path), q))
            pr.start()
            pr.join(timeout=60)
            check(q.get(timeout=5) == "timeout", "ロック中は別のプロセスが取れず、期限で TimeoutError になる")
    finally:
        shutil.rmtree(d, ignore_errors=True)


# Windows では子プロセスがこのファイルを読み直すので、テストは直接実行したときだけ動かす
if __name__ == "__main__":
    basic_tests()
    lock_tests()
    print("ALL PASSED" if not fails else f"FAILED ({fails})")
    sys.exit(1 if fails else 0)
