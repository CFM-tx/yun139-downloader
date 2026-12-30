"""忘记面板密码时的命令行重置工具。

用法（容器内或本机跑源码都行）：

    python -m app.reset_password              # 生成一个随机初始密码
    python -m app.reset_password 我的新密码    # 直接指定（会按同一套密码策略校验）

重置后：账号仍为 admin（或 PANEL_USERNAME），所有已登录会话立即失效，
新密码写进 <数据目录>/panel_password.txt，用它登录后请马上在面板里改掉。
"""

from __future__ import annotations

import sys

from . import auth as authmod
from . import config as cfgmod


def main(argv: list[str]) -> int:
    wanted = argv[1] if len(argv) > 1 else ""
    try:
        password = authmod.reset_account(wanted)
    except ValueError as e:
        print(f"[重置失败] {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"[重置失败] {e}", file=sys.stderr)
        return 3
    print(f"账号：{authmod.username()}")
    print(f"新密码：{password}")
    print(f"已写入：{authmod.password_file()}")
    print(f"账号文件：{cfgmod.DATA_DIR / 'panel_account.json'}")
    print("所有旧的登录会话已失效；登录后请在「设置 → 登录与密码」里改成自己的密码。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
