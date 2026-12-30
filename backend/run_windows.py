"""Windows-native launcher (docs/23 Local Development, T-FIX).

psycopg3's async driver cannot run on the default ProactorEventLoop, and
uvicorn 0.30 on Python 3.11 uses asyncio.Runner without consulting the
event-loop policy. This launcher passes a SelectorEventLoop factory
explicitly so the API can run natively on Windows (no Docker).

Usage (from backend/):
    python run_windows.py            # 127.0.0.1:8000
    python run_windows.py 9000       # custom port
Linux/macOS: just use `uvicorn app.main:app`; this file is a no-op there.
"""

import asyncio
import sys
from collections.abc import Callable

import uvicorn


def _selector_loop_factory() -> asyncio.AbstractEventLoop:
    return asyncio.SelectorEventLoop()


def _setup_windows_fonts() -> None:
    """让 GTK 的 fontconfig 能发现用户级字体目录（Noto Sans CJK 等）。

    Windows 上 WeasyPrint/Pango 走 GTK 自带的 fontconfig，默认只扫描系统字体目录；
    用户级安装的字体（无需管理员）需要通过 FONTCONFIG_FILE 指向自定义配置才能被发现，
    否则 PDF 中文会回退到 Microsoft YaHei 而非 Docker 镜像约定的 Noto Sans CJK。
    """
    import os
    from pathlib import Path

    if sys.platform != "win32" or os.environ.get("FONTCONFIG_FILE"):
        return
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    if not str(local):
        return
    font_dir = local / "Microsoft" / "Windows" / "Fonts"
    if not (font_dir / "NotoSansCJKsc-Regular.otf").exists():
        return
    cache = Path(__file__).resolve().parent / ".data" / "fontconfig-cache"
    conf_dir = local / "fontconfig"
    conf = conf_dir / "fonts.conf"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        conf_dir.mkdir(exist_ok=True)
        conf.write_text(
            "<?xml version='1.0'?>\n<!DOCTYPE fontconfig SYSTEM 'fonts.dtd'>\n<fontconfig>\n"
            f"  <dir>{font_dir}</dir>\n  <cachedir>{cache}</cachedir>\n</fontconfig>\n",
            encoding="utf-8",
        )
    except OSError as exc:  # 文件被占用/权限不足：字体设置是可选增强，不得阻塞启动
        print(f"[run_windows] fontconfig setup skipped: {exc}", file=sys.stderr)
        return
    os.environ["FONTCONFIG_FILE"] = str(conf)


def main() -> None:
    _setup_windows_fonts()
    from app.main import app

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info")
    server = uvicorn.Server(config)
    loop_factory: Callable[[], asyncio.AbstractEventLoop] | None = None
    if sys.platform == "win32":
        loop_factory = _selector_loop_factory
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(server.serve())


if __name__ == "__main__":
    main()
