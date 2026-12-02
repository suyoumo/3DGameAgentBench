"""det_runner.py — 确定性断言的本地执行器（无 LLM）。

协议 4 节判分（缺席检查）与 5 节 golden_replay 准入门共用：
  - serve_dir/stop：在临时端口静态服务一个目录（threading daemon，不切进程 cwd）
  - run_det_assertions：对某个 URL 逐条跑 deterministic 断言，每条断言开新 page
  - run_det_on_page：复用变体，在调用方已加载好的 page 上跑
"""
from __future__ import annotations

import functools
import http.server
import mimetypes
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings, browser_launch_args
from probe_longhorizon.assert_engine import read_host_gl, run_assertion

# .glb/.hdr/.mjs 不在 stdlib MIME 表里，类型错了会破坏 module/loader（同 games/serve.py）。
for _ext, _mime in {
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".hdr": "image/vnd.radiance",
    ".exr": "image/x-exr", ".js": "text/javascript", ".mjs": "text/javascript",
    ".wasm": "application/wasm", ".ktx2": "image/ktx2",
}.items():
    mimetypes.add_type(_mime, _ext)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    """静默版静态文件 handler：访问日志不刷 stderr，保持报告输出干净。"""

    def log_message(self, *args):  # noqa: D102
        pass


def _safe_no_symlink(root: Path, rel: str) -> Path | None:
    """Resolve `rel` under `root` while rejecting `..` traversal and any symlink hop."""
    root_resolved = root.resolve()
    raw = root_resolved
    for seg in Path(rel.lstrip("/")).parts:
        if seg in {"", "."}:
            continue
        if seg == "..":
            return None
        raw = raw / seg
        if raw.is_symlink():
            return None
    target = raw.resolve()
    if not target.is_relative_to(root_resolved):
        return None
    return target


def _make_handler(directory: Path, mounts: dict[str, Path]):
    """构造绑定 directory 的 handler；mounts 里的 URL 前缀（如 /assets/）路由到别的根。

    游戏/golden 页面用绝对路径引用 /assets/_shared/three 等 vendored 资源
    （games/serve.py 把 /assets/ 映射到 benchmarks/），单根目录服务会让它们 404。
    """
    base_dir = directory.resolve()
    resolved_mounts = [(prefix, root.resolve()) for prefix, root in mounts.items()]

    class Handler(_QuietHandler):
        def translate_path(self, path: str) -> str:
            from urllib.parse import unquote
            clean = unquote(path.split("?", 1)[0].split("#", 1)[0])
            if "\x00" in clean:
                return str(base_dir / "__forbidden_symlink__")
            for prefix, root in resolved_mounts:
                if clean.startswith(prefix):
                    rel = clean[len(prefix):]
                    target = _safe_no_symlink(root, rel)
                    if target is None:
                        return str(root / "__forbidden_symlink__")
                    return str(target)
            target = _safe_no_symlink(base_dir, clean)
            if target is None:
                return str(base_dir / "__forbidden_symlink__")
            return str(target)

    return functools.partial(Handler, directory=str(directory))


def serve_dir(directory: Path, mounts: dict[str, Path] | None = None) -> tuple[http.server.ThreadingHTTPServer, int]:
    """在临时端口静态服务 directory，返回 (server, port)。

    目录绑定走 handler 的 directory 参数（而不是 os.chdir），多服务并存互不影响；
    serve_forever 跑在 daemon 线程里，主流程结束时用 stop() 收尾。
    mounts 可挂额外 URL 前缀 → 目录的映射（如 {"/assets/": benchmarks 目录}）。
    """
    handler = _make_handler(directory, mounts or {})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def stop(server: http.server.ThreadingHTTPServer) -> None:
    """停掉 serve_dir 起的服务并释放端口。"""
    server.shutdown()
    server.server_close()


async def run_det_on_page(page, assertions: list[dict]) -> list[dict]:
    """在已加载的 page 上顺序执行断言，返回 verdict dict 列表（顺序与 assertions 一致）。

    host_gl 每页只读一次（read_host_gl 要建一次性 WebGL context），逐条传给
    run_assertion。非 deterministic 断言由引擎自身返回 SKIP，这里不做过滤。
    """
    host_gl = await read_host_gl(page)
    results = []
    for a in assertions:
        results.append(await run_assertion(page, a, host_gl=host_gl))
    return results


async def run_det_assertions(url: str, assertions: list[dict], viewport=(1280, 800),
                             reuse_page: bool = False) -> list[dict]:
    """对 url 执行全部 deterministic 断言，返回 verdict dict 列表。

    默认每条断言开新 page（goto 后等 2s 让游戏初始化/rAF 起来），避免上一条断言的
    setup 污染 __arena_state、让 delta 类断言从被改过的状态起跑。单条断言抛异常
    不中断整批，记 UNVERIFIED/runner_error。启动参数与生产 judge 一致
    （settings.playwright_headless + browser_launch_args 的硬件 GL 通道）。

    传 `reuse_page=True` 时复用同一个 page 按断言逐条 goto 重载——仍是干净页面语义，
    但省掉 repeated new_page/close 成本，适合 golden_replay 这种大量同 URL 断言回放。
    """
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=settings.playwright_headless, args=browser_launch_args()
        )
        try:
            results = []
            if reuse_page:
                page = await browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
                try:
                    for a in assertions:
                        try:
                            await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                            await page.wait_for_timeout(2000)
                            results.append(await run_assertion(page, a))
                        except Exception as e:
                            results.append({
                                "assertion_id": a.get("id", "unknown"),
                                "verdict": "UNVERIFIED",
                                "reason": f"runner_error: {type(e).__name__}: {e}",
                            })
                finally:
                    await page.close()
            else:
                for a in assertions:
                    page = await browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                        await page.wait_for_timeout(2000)
                        results.append(await run_assertion(page, a))
                    except Exception as e:
                        results.append({
                            "assertion_id": a.get("id", "unknown"),
                            "verdict": "UNVERIFIED",
                            "reason": f"runner_error: {type(e).__name__}: {e}",
                        })
                    finally:
                        await page.close()
            return results
        finally:
            await browser.close()
