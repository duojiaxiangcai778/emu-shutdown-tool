# -*- coding: utf-8 -*-
"""restore_snapshot 容错回归测试：
场景1 MuMu-only 机器（雷电配置目录无效）恢复 MuMu-only 快照 —— 修复的原始 bug；
场景2 快照里的引擎版本目录名与本机不一致（12.0 → 15.0），按实例号回退匹配；
场景3 快照含雷电配置但本机无雷电目录 → 跳过雷电、MuMu 照常恢复；
场景4 空快照返回 count=0 并给出原因；场景5 快照目录不存在。
"""
import sys, json, shutil, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from ld_instance_manager import restore_snapshot

base = Path(tempfile.mkdtemp(prefix="snaptest_"))
ok = True


def check(name, cond, detail=""):
    global ok
    print(("PASS " if cond else "FAIL ") + name + ("  | " + str(detail) if detail else ""))
    ok = ok and cond


def make_snap(name, ld_count=0, mumu_instances=None):
    snap = base / "快照" / name
    (snap / "mumu_configs").mkdir(parents=True, exist_ok=True)
    for i in range(ld_count):
        (snap / f"leidian{i}.config").write_text("{}", encoding="utf-8")
    for inst in (mumu_instances or []):
        (snap / "mumu_configs" / (inst + ".json")).write_text('{"memory":"6"}', encoding="utf-8")
    meta = {"timestamp": name, "ldplayer_count": ld_count, "mumu_count": len(mumu_instances or [])}
    (snap / "snapshot_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return snap


def make_machine(mumu_ver="15.0", n=4):
    vms = base / ("MuMuPlayer-" + mumu_ver) / "vms"
    for i in range(n):
        d = vms / ("MuMuPlayer-" + mumu_ver + "-" + str(i)) / "configs"
        d.mkdir(parents=True)
        (d / "vm_config.json").write_text('{"memory":"8"}', encoding="utf-8")
    return vms


vms = make_machine()

snap = make_snap("s1", ld_count=0, mumu_instances=["MuMuPlayer-15.0-" + str(i) for i in range(4)])
count, msg = restore_snapshot(str(snap), None, None, mumu_vms_dir=str(vms))
check("场景1 MuMu-only 机器恢复 4 个", count == 4, msg)
check("场景1 vm_config 已被快照覆盖",
      (vms / "MuMuPlayer-15.0-0" / "configs" / "vm_config.json").read_text(encoding="utf-8") == '{"memory":"6"}')

snap2 = make_snap("s2", ld_count=0, mumu_instances=["MuMuPlayer-12.0-" + str(i) for i in range(4)])
count2, msg2 = restore_snapshot(str(snap2), None, None, mumu_vms_dir=str(vms))
check("场景2 跨引擎版本按实例号恢复 4 个", count2 == 4, msg2)
check("场景2 内容落到本机 15.0 目录",
      (vms / "MuMuPlayer-15.0-3" / "configs" / "vm_config.json").read_text(encoding="utf-8") == '{"memory":"6"}')

snap3 = make_snap("s3", ld_count=1, mumu_instances=["MuMuPlayer-15.0-0"])
count3, msg3 = restore_snapshot(str(snap3), str(base / "不存在的雷电目录"), None, mumu_vms_dir=str(vms))
check("场景3 雷电跳过 + MuMu 恢复 1 个", count3 == 1 and "跳过雷电" in msg3, msg3)

snap4 = base / "快照" / "s4"
snap4.mkdir(parents=True)
count4, msg4 = restore_snapshot(str(snap4), None, None, mumu_vms_dir=str(vms))
check("场景4 空快照 count=0 且有原因", count4 == 0 and msg4, msg4)

count5, msg5 = restore_snapshot(str(base / "不存在"), None, None, None)
check("场景5 快照目录不存在", count5 == 0 and "快照目录不存在" in msg5, msg5)

shutil.rmtree(base, ignore_errors=True)
print("ALL PASS" if ok else "HAS FAILURES")
sys.exit(0 if ok else 1)
