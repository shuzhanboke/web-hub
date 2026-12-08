"""双击启动时的环境准备：创建项目虚拟环境、补齐依赖，然后启动 WebHub。

普通用户只需要双击“启动.cmd”，不需要手动敲任何命令。
"""
from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

BASE = Path(__file__).resolve().parent
VENV_DIR = BASE / ".venv"
RUN_PY = BASE / "run.py"
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"


def out(message: str) -> None:
    """按 UTF-8 输出中文提示，避免控制台乱码。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(message, flush=True)


def venv_python() -> Path:
    if sys.platform == "win32":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def ensure_venv() -> Path:
    """确保项目内有可用的 Python 环境；没有就创建。"""
    python = venv_python()
    if python.exists():
        return python
    out("第一次启动，正在准备运行环境，请稍候 ...")
    try:
        venv.create(VENV_DIR, with_pip=True, system_site_packages=True)
    except Exception as exc:
        out(f"创建运行环境失败：{exc}")
        out("将直接使用系统 Python 继续。")
        return Path(sys.executable)
    return venv_python() if venv_python().exists() else Path(sys.executable)


def ensure_psutil(python: Path) -> bool:
    """检查 psutil，缺失时自动安装。"""
    code = subprocess.run([str(python), "-c", "import psutil"], capture_output=True).returncode
    if code == 0:
        return True
    out("正在安装缺少的组件 psutil ...")
    result = subprocess.run([str(python), "-m", "pip", "install", "psutil", "-i", MIRROR])
    if result.returncode != 0:
        out("组件安装失败。请检查网络后重新双击启动；如果一直失败，可以换用 WebHub.exe 版本。")
        return False
    return True


def main() -> int:
    out("WebHub 正在启动 ...")
    python = ensure_venv()
    if not ensure_psutil(python):
        return 1
    out("运行环境就绪，正在打开管理台 ...")
    try:
        return subprocess.call([str(python), str(RUN_PY)], cwd=str(BASE))
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        out(f"启动失败：{exc}")
        return 1


if __name__ == "__main__":
    code = main()
    if code not in (0, 130):
        try:
            input("按回车键关闭窗口 ...")
        except EOFError:
            pass
    raise SystemExit(code)
