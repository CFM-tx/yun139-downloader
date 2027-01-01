#!/usr/bin/env python3
"""容器入口：按需降权，处理监听端口、反代真实 IP 与飞牛统一网关 Socket。

真实部署有两个诉求：
1. 群晖/飞牛/Unraid 习惯用 PUID/PGID 指定落盘属主，而不是让 compose 写 user:；
2. 面板挂在 nginx / frp 反代后面，uvicorn 要信任 X-Forwarded-For 才能记录真实来源。

降权策略（按优先级）：
1. 显式 PUID/PGID —— 老部署和自定义 compose 继续有效；
2. 未设置时按 DATA_DIR 的属主自动继承 —— 飞牛这类平台会用自己的包用户
   （如 docker-yun139-downloader 960:955）创建数据目录并设 700，
   写死 1000/1001 会直接 PermissionError；继承属主永远不会撞上这个坑；
3. 数据目录属主是 root 时保持 root，并打印提醒。

这里仍然不做任何目录 chown——批量改属主风险太大，权限不对时由启动自检给出具体命令。
"""

from __future__ import annotations

import os
import socket
import socketserver
import sys
import threading
from pathlib import Path


def _ensure_passwd(uid: int, gid: int) -> None:
    """写一条 /etc/passwd 记录，让容器内 id / ps 显示成 normal user（失败忽略）。"""
    name = "app"
    try:
        import grp
        import pwd

        try:
            pwd.getpwuid(uid)
            return
        except KeyError:
            pass
        try:
            grp.getgrgid(gid)
        except KeyError:
            with open("/etc/group", "a", encoding="utf-8") as fh:
                fh.write(f"{name}:x:{gid}:\n")
        with open("/etc/passwd", "a", encoding="utf-8") as fh:
            fh.write(f"{name}:x:{uid}:{gid}:app:/data:/sbin/nologin\n")
    except OSError:
        pass


def _owner_of_data_dir() -> tuple[int, int] | None:
    """取数据目录的属主。平台按包用户建目录，属主就是应当运行的身份。"""
    data_dir = (os.environ.get("DATA_DIR") or "/data").strip() or "/data"
    try:
        st = os.stat(data_dir)
    except OSError as e:
        print(f"[入口] 无法读取数据目录 {data_dir} 的属主：{e}", file=sys.stderr, flush=True)
        return None
    return int(st.st_uid), int(st.st_gid)


def drop_privileges() -> None:
    puid = (os.environ.get("PUID") or "").strip()
    pgid = (os.environ.get("PGID") or "").strip()
    if os.geteuid() != 0:
        # 已经是非 root（compose 里写了 user:），PUID/PGID 无意义，直接启动
        if puid:
            print("[入口] 当前已是非 root 启动，忽略 PUID/PGID", file=sys.stderr, flush=True)
        return
    if puid:
        try:
            uid = int(puid)
            gid = int(pgid or puid)
        except ValueError:
            print(f"[入口] PUID/PGID 必须是数字，收到 PUID={puid!r} PGID={pgid!r}",
                  file=sys.stderr, flush=True)
            raise SystemExit(2)
        source = "PUID/PGID"
    else:
        owner = _owner_of_data_dir()
        if owner is None:
            print("[入口] 提示：未设置 PUID/PGID 且读不到数据目录属主，保持 root 运行。"
                  "下载文件将属于 root，建议在 compose 里设置 PUID/PGID。",
                  file=sys.stderr, flush=True)
            return
        uid, gid = owner
        source = "数据目录属主"
        if uid == 0:
            print("[入口] 提示：数据目录属主是 root，保持 root 运行。"
                  "若希望下载文件归属普通用户，请在 compose 里设置 PUID/PGID。",
                  file=sys.stderr, flush=True)
            return
    _ensure_passwd(uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    if os.getuid() != uid or os.getgid() != gid:  # pragma: no cover
        print("[入口] 降权失败，仍以 root 运行", file=sys.stderr, flush=True)
        raise SystemExit(2)
    print(f"[入口] 已按{source}降权到 uid={uid} gid={gid}", flush=True)


def _pipe(src, dst) -> None:
    """单向搬运字节，读到 EOF 时把对端写端关掉，让 HTTP keep-alive 正常收尾。"""
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _GatewayHandler(socketserver.BaseRequestHandler):
    """统一网关把请求送进 Unix Socket，这里原样转给容器内的 uvicorn 端口。"""

    def handle(self) -> None:
        try:
            upstream = socket.create_connection(("127.0.0.1", self.server.tcp_port),
                                                timeout=15)
        except OSError as e:
            print(f"[入口] 统一网关转发失败：{e}", file=sys.stderr, flush=True)
            return
        upstream.settimeout(None)
        self.request.settimeout(None)
        back = threading.Thread(target=_pipe, args=(self.request, upstream),
                                daemon=True, name="gateway-back")
        back.start()
        _pipe(upstream, self.request)
        back.join(timeout=5)
        try:
            upstream.close()
        except OSError:
            pass


class _GatewayServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    tcp_port = 0


def start_gateway_proxy(sock_path: str, tcp_port: int) -> bool:
    """在 ${TRIM_APPDEST}/app.sock 上监听，把字节转给容器内的端口。

    失败只告警：统一网关入口不可用，但端口入口照常工作，
    不能因为一个可选入口把整个应用卡住。
    """
    path = Path(sock_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() or path.is_symlink():
            path.unlink()
        server = _GatewayServer(str(path), _GatewayHandler)
        os.chmod(path, 0o666)          # 网关进程可能以别的用户身份连接
    except OSError as e:
        print(f"[入口] 统一网关 Socket 不可用（{path}：{e}），"
              "该入口会被跳过，端口入口不受影响", file=sys.stderr, flush=True)
        return False
    server.tcp_port = tcp_port
    threading.Thread(target=server.serve_forever, daemon=True,
                     name="gateway-sock").start()
    print(f"[入口] 统一网关 Socket 已就绪：{path} → 127.0.0.1:{tcp_port}", flush=True)
    return True


def main() -> None:
    drop_privileges()
    port = int((os.environ.get("PORT") or "8500").strip() or "8500")
    forwarded = (os.environ.get("FORWARDED_ALLOW_IPS") or "127.0.0.1").strip()
    sock_path = (os.environ.get("GATEWAY_SOCK") or "").strip()
    if sock_path:
        start_gateway_proxy(sock_path, port)
    # 一个进程、一份内存状态：端口由 uvicorn 自己监听，网关 Socket 只是把字节原样转进来。
    # 用 uvicorn 的编程接口而不是 exec，是为了让上面的转发线程留在同一进程里。
    import uvicorn

    uvicorn.Server(uvicorn.Config(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        proxy_headers=True,
        forwarded_allow_ips=forwarded,
        server_header=False,
    )).run()


if __name__ == "__main__":
    main()
