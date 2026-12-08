"""把 WebHub 打包成 Windows 单文件 exe。

做法：先用 PyInstaller 生成目录版，再用 NSIS 包成单文件自解压启动器。
这样即使 exe 放在中文路径下，也能正常解压运行。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
DIST = BASE / "dist-onedir"
NSIS = BASE / "tools" / "nsis" / "makensis.exe"
SFX_SCRIPT = BASE / "webhub_sfx.nsi"
OUTPUT = BASE / "WebHub.exe"


def out(message: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(message, flush=True)


def ensure_pyinstaller() -> bool:
    code = subprocess.run([sys.executable, "-c", "import PyInstaller"], capture_output=True).returncode
    if code == 0:
        return True
    out("正在安装打包工具 PyInstaller ...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "pyinstaller", "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]
    )
    return result.returncode == 0


def find_makensis() -> str:
    """优先使用项目自带的 NSIS，其次使用系统 PATH。"""
    if NSIS.is_file():
        return str(NSIS)
    found = shutil.which("makensis")
    return found or ""


def build_onedir() -> bool:
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onedir", "--windowed",
        "--name", "WebHub",
        "--add-data", f"{STATIC}{os.pathsep}static",
        "--distpath", str(DIST),
        "--workpath", str(BASE / "build-onedir"),
        "--specpath", str(BASE / "build-onedir"),
        str(BASE / "run.py"),
    ]
    return subprocess.run(args, cwd=str(BASE)).returncode == 0


def build_sfx(makensis: str) -> bool:
    # 每次构建使用新的解压目录名，避免双击 exe 时复用上一次的旧版本缓存。
    appver = "1.0.0-" + time.strftime("%Y%m%d%H%M%S")
    # NSIS 在某些受限环境里需要可写的临时目录
    temp_dir = Path(tempfile.mkdtemp(prefix="webhub-build-"))
    env = os.environ.copy()
    env["TEMP"] = str(temp_dir)
    env["TMP"] = str(temp_dir)
    try:
        result = subprocess.run(
            [makensis, "/V2", f"/DAPPVER={appver}", str(SFX_SCRIPT)],
            cwd=str(BASE),
            env=env,
        )
        return result.returncode == 0
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> int:
    out("开始打包 WebHub.exe ...")
    if not ensure_pyinstaller():
        out("PyInstaller 安装失败，请检查网络后重试。")
        return 1

    makensis = find_makensis()
    if not makensis:
        out("没有找到 NSIS（makensis.exe）。请保留项目里的 tools/nsis 目录，或安装 NSIS 后重试。")
        return 1

    out("第一步：生成目录版程序 ...")
    if not build_onedir():
        out("目录版构建失败，请查看上面的错误信息。")
        return 1

    out("第二步：生成单文件自解压 exe ...")
    if not build_sfx(makensis):
        out("单文件打包失败，请查看上面的错误信息。")
        return 1

    out(f"打包完成：{OUTPUT}")
    out("双击 WebHub.exe 即可运行，目标电脑不需要安装 Python。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
