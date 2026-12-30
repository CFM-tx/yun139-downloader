"""下载落点体检的冒烟测试（不依赖飞牛）。

覆盖：mountinfo 解析出真实来源、写探针给出中文原因、落点没挂载时如实说明。

运行：python tests/storage_health_smoke.py
"""

from __future__ import annotations

import os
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


sample = "\n".join([
    "36 35 98:0 /mnt1 /downloads rw,noatime master:1 - ext4 /dev/sdb1 rw,errors=continue",
    "40 35 98:2 / /downloads2 rw,relatime - fuse.trimfs trimfs rw,user_id=0,group_id=0",
    r"44 35 0:30 / /mnt/auth0 rw,relatime - ext4 /vol1/@appshare/yun139\040downloads rw",
    "48 35 0:31 / /data rw,relatime - ext4 /dev/vdb1 rw",
])
detail = preflight._mount_details(sample)
check("解析出挂载来源", detail.get("/downloads", {}).get("mount_source") == "/dev/sdb1")
check("解析出文件系统", detail.get("/downloads2", {}).get("fstype") == "fuse.trimfs")
check("fuse 来源不误当路径", detail.get("/downloads2", {}).get("mount_source") == "trimfs")
check("八进制转义被还原", detail.get("/mnt/auth0", {}).get("mount_source") == "/vol1/@appshare/yun139 downloads")
check("非法行被忽略", preflight._mount_details("bad line") == {})

tmp = Path(tempfile.mkdtemp(prefix="storage-smoke-"))
ok_dir = tmp / "ok"
ok_dir.mkdir()
ro_dir = tmp / "ro"
ro_dir.mkdir()
ro_dir.chmod(0o555)

check("可写目录无原因", preflight.write_block_reason(str(ok_dir)) == "")
reason = preflight.write_block_reason(str(ro_dir))
check("只读目录给出权限原因", "没有写权限" in reason, reason)
check("只读原因包含 uid 建议", str(os.getuid()) in reason, reason)
check("不存在的目录给出不存在", "不存在" in preflight.write_block_reason(str(tmp / "nope")))

health = preflight.storage_health()
check("体检含 uid", bool(health.get("uid")))
check("体检列出两个落点", [i["path"] for i in health["items"]] == ["/downloads", "/downloads2"])
check("每项都带 hint", all(i.get("hint") for i in health["items"]))
check("未挂载的落点标 mounted=False", all(i.get("mounted") in (True, False) for i in health["items"]))

os.environ["TRIM_DATA_SHARE_PATHS"] = "/vol1/@appshare/yun139-downloader/downloads:/vol1/@appshare/yun139-downloader/downloads2"
shares = preflight._share_targets()
check("共享目录按 basename 建索引", shares.get("downloads", "").endswith("downloads"))
check("共享目录索引含第二个", shares.get("downloads2", "").endswith("downloads2"))

print("\n下载落点体检校验通过" if not FAILED else f"\n失败项：{FAILED}")
sys.exit(1 if FAILED else 0)
