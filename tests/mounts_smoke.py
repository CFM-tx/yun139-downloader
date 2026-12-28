"""下载目录候选的冒烟测试（不依赖网络、不依赖飞牛）。

覆盖：容器真实挂载点会列出；应用设置里授权的目录（TRIM_DATA_ACCESSIBLE_PATHS）
已挂进容器的算候选、没挂进来的标 missing；重复路径不重复列出。

运行：python tests/mounts_smoke.py
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import preflight  # noqa: E402

FAILED = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"[OK] {name}")
    else:
        print(f"[FAIL] {name} {extra}")
        FAILED.append(name)


def paths(items):
    return [i["path"] for i in items]


tmp = Path(tempfile.mkdtemp(prefix="mounts-smoke-"))
# 让授权映射表落在临时目录里，别碰真实 /data
os.environ["DATA_DIR"] = str(tmp)
ok_dir = tmp / "ok"
ok_dir.mkdir()
ro_dir = tmp / "ro"
ro_dir.mkdir()
ro_dir.chmod(0o555)
missing = tmp / "not-mounted"

saved = os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS")

# 1) 没有授权目录：只列真实挂载点（挂在 / 下的临时目录不会出现在 mountinfo 里，
#    所以这里只校验「每个结果都带 source」）
os.environ.pop("TRIM_DATA_ACCESSIBLE_PATHS", None)
base = preflight.list_mounts()
check("无授权变量时不报错", isinstance(base, list))
check("每项都有 source 字段", all("source" in i for i in base))

# 2) 授权目录：存在且可写 / 存在但只读 / 不存在，三种都要如实反映
os.environ["TRIM_DATA_ACCESSIBLE_PATHS"] = f"{ok_dir}:{ro_dir}:{missing}:{ok_dir}"
items = preflight.list_mounts()
by_path = {i["path"]: i for i in items}
check("授权目录出现在列表里", str(ok_dir) in by_path)
check("授权目录标成 custom（没有映射表时）", by_path.get(str(ok_dir), {}).get("kind") == "custom")
check("授权目录可写", by_path.get(str(ok_dir), {}).get("writable") is True)
check("只读目录标成不可写", by_path.get(str(ro_dir), {}).get("writable") is False)
check("未挂载的授权目录标 missing", by_path.get(str(missing), {}).get("state") == "missing")
check("未挂载的授权目录 kind=missing", by_path.get(str(missing), {}).get("kind") == "missing")
check("未挂载的授权目录不可写", by_path.get(str(missing), {}).get("writable") is False)
check("重复路径只列一次", paths(items).count(str(ok_dir)) == 1)

# 3) 非绝对路径、空串要被忽略
os.environ["TRIM_DATA_ACCESSIBLE_PATHS"] = ":relative/path::"
check("非法路径被忽略", all(i["path"].startswith("/") for i in preflight.list_mounts()))

# 4) 映射表存在时：容器路径标 authorized，并把宿主路径放进 source
# 用本机真实存在的挂载点（/home/user）冒充 /mnt/auth0：list_mounts 只认 mountinfo 里的挂载
probe_mount = "/home/user"
if not any(i["path"] == probe_mount for i in preflight.list_mounts()):
    print("[SKIP] 本机没有 /home/user 挂载点，跳过映射表校验")
else:
    (tmp / "authorized_mounts.json").write_text(
        '{"mounts":[{"host":"/vol3/1000/Downloads/yun139","container":"/home/user"}]}', "utf-8")
    os.environ["TRIM_DATA_ACCESSIBLE_PATHS"] = ""
    items = preflight.list_mounts()
    by_path = {i["path"]: i for i in items}
    auth = by_path.get("/home/user", {})
    check("映射表里的容器路径被识别", auth.get("kind") == "authorized", auth)
    check("source 回填宿主路径", auth.get("source") == "/vol3/1000/Downloads/yun139", auth)
    # 宿主路径在容器里本来就不存在；已挂载时不能再列成「已授权，未挂载进容器」
    os.environ["TRIM_DATA_ACCESSIBLE_PATHS"] = "/vol3/1000/Downloads/yun139"
    items = preflight.list_mounts()
    check("已挂载的宿主路径不再重复列出",
          "/vol3/1000/Downloads/yun139" not in paths(items), paths(items))
    check("已挂载的宿主路径不产生 missing 项",
          not [i for i in items if i.get("state") == "missing" and i["path"] == "/vol3/1000/Downloads/yun139"])
    os.environ["TRIM_DATA_ACCESSIBLE_PATHS"] = ""

# 5) 下载目录回退：当前值不在挂载里就回退
mounts = [{"path": "/downloads", "writable": True, "kind": "default"},
          {"path": "/mnt/auth0", "writable": True, "kind": "authorized"}]
sub = tmp / "sub"; sub.mkdir(exist_ok=True)
root, dropped = preflight.pick_download_root(str(sub), mounts)
check("真实存在的子目录保持原值", root == str(sub) and dropped is None, (root, dropped))
root, dropped = preflight.pick_download_root("/mnt/auth9/gone", mounts)
check("失效路径回退到 /downloads", root == "/downloads" and dropped == "/mnt/auth9/gone", (root, dropped))
ro_mounts = [{"path": "/mnt/auth0", "writable": False, "kind": "authorized"},
             {"path": "/data", "writable": True, "kind": "custom"}]
root, dropped = preflight.pick_download_root("/mnt/auth0", ro_mounts)
check("只读挂载不当作有效值", root == "/data" and dropped == "/mnt/auth0", (root, dropped))

if saved is None:
    os.environ.pop("TRIM_DATA_ACCESSIBLE_PATHS", None)
else:
    os.environ["TRIM_DATA_ACCESSIBLE_PATHS"] = saved
ro_dir.chmod(stat.S_IRWXU)

print()
if FAILED:
    print(f"失败 {len(FAILED)} 项：", ", ".join(FAILED))
    sys.exit(1)
print("下载目录候选校验全部通过")
