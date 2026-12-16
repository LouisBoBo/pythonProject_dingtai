#!/usr/bin/env python3
"""终端调试：鼎泰消息中心 MessagePush（不经过告警流水线）。

用法（在项目根目录）：

  .\\.dingtai_env\\Scripts\\python.exe scripts\\debug_msg_push.py
  .\\.dingtai_env\\Scripts\\python.exe scripts\\debug_msg_push.py --tcp-only
  .\\.dingtai_env\\Scripts\\python.exe scripts\\debug_msg_push.py --title 钻孔报警 --content "设备测试紧急停止"
  .\\.dingtai_env\\Scripts\\python.exe scripts\\debug_msg_push.py --url http://192.168.20.236:6685/api/msg/MessagePush/Push

默认读取项目根 .env 中的 WECOM_MSG_API_*；命令行参数可覆盖。
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import dotenv_values  # noqa: E402

try:
    import httpx
except ImportError:  # pragma: no cover
    print("缺少 httpx，请先: .\\.dingtai_env\\Scripts\\pip.exe install -r requirements.txt")
    sys.exit(2)


def _load_env() -> dict[str, str]:
    path = ROOT / ".env"
    values: dict[str, str] = {}
    if path.exists():
        for key, value in dotenv_values(str(path)).items():
            if value is not None:
                values[key] = value
    return values


def _tcp_probe(host: str, port: int, timeout: float) -> tuple[bool, str]:
    started = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed = time.perf_counter() - started
            return True, f"TCP OK {host}:{port} ({elapsed:.2f}s)"
    except OSError as exc:
        elapsed = time.perf_counter() - started
        return False, f"TCP FAIL {host}:{port} ({elapsed:.2f}s): {exc}"


def main() -> int:
    env = _load_env()
    parser = argparse.ArgumentParser(description="调试消息中心 MessagePush API")
    parser.add_argument(
        "--url",
        default=(env.get("WECOM_MSG_API_URL") or "").strip(),
        help="完整推送 URL",
    )
    parser.add_argument(
        "--title",
        default=(env.get("WECOM_MSG_API_TITLE") or "设备故障告警").strip() or "设备故障告警",
        help="Title",
    )
    parser.add_argument(
        "--content",
        default="终端调试：请忽略此测试消息",
        help="Content",
    )
    parser.add_argument(
        "--token",
        default=(env.get("WECOM_MSG_API_TOKEN") or "").strip(),
        help="可选 Authorization token",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(env.get("WECOM_MSG_API_TIMEOUT_SEC") or 10),
        help="超时秒数",
    )
    parser.add_argument(
        "--tcp-only",
        action="store_true",
        help="只测 TCP 连通，不发 POST",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将要发送的 JSON，不请求",
    )
    args = parser.parse_args()

    url = (args.url or "").strip()
    if not url:
        print("未配置 URL。请在 .env 设置 WECOM_MSG_API_URL，或传 --url")
        return 2

    parsed = urlparse(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    print(f"URL     : {url}")
    print(f"Host    : {host}:{port}")
    print(f"Timeout : {args.timeout}s")
    print(f"Title   : {args.title}")
    print(f"Content : {args.content}")
    print(f"Token   : {'(set)' if args.token else '(empty)'}")
    print("-" * 48)

    ok, msg = _tcp_probe(host, port, min(args.timeout, 5.0))
    print(msg)
    if not ok:
        print("结论: 主机不可达。请确认在厂区网/VPN，或检查 IP/端口。")
        return 1
    if args.tcp_only:
        print("结论: TCP 可达（未发 POST）。")
        return 0

    payload = {"Title": args.title, "Content": args.content}
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    print("Payload:")
    print(body)
    if args.dry_run:
        print("结论: dry-run，未发送。")
        return 0

    headers = {"Content-Type": "application/json; charset=utf-8"}
    token = (args.token or "").strip()
    if token:
        headers["Authorization"] = (
            token if token.lower().startswith("bearer ") else f"Bearer {token}"
        )

    started = time.perf_counter()
    try:
        response = httpx.post(
            url,
            content=body.encode("utf-8"),
            headers=headers,
            timeout=args.timeout,
        )
    except Exception as exc:  # noqa: BLE001
        elapsed = time.perf_counter() - started
        print(f"POST FAIL ({elapsed:.2f}s): {type(exc).__name__}: {exc}")
        return 1

    elapsed = time.perf_counter() - started
    print(f"HTTP    : {response.status_code} ({elapsed:.2f}s)")
    print(f"Body    : {(response.text or '')[:1000]}")
    if response.is_success:
        print("结论: 调用成功（HTTP 2xx）。请到企微/消息接收端确认是否落库展示。")
        return 0
    print("结论: 调用失败（非 2xx）。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
