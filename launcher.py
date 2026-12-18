# -*- coding: utf-8 -*-
"""DeltaForceScript 启动器（打包成 exe 的入口）

exe 里带的是「环境」，不是「依赖」：
  - 便携版 Python 3.11（官方 embeddable 包）
  - pip / setuptools / wheel（首次装依赖时要用）
  - 项目源码副本（首次运行解压到 exe 所在目录）
业务依赖（PyQt6 / dxcam / paddleocr / paddlepaddle-gpu ...）体积很大，不打进 exe，
第一次运行时装进 <exe目录>\\runtime\\python\\Lib\\site-packages，之后每次启动直接复用。

用法:
  DeltaForceScript.exe             启动界面（首次运行会自动装依赖）
  DeltaForceScript.exe --check     只做环境自检，不安装、不启动
  DeltaForceScript.exe --install-only 安装并验证依赖，不提权、不启动界面
  DeltaForceScript.exe --reinstall 忽略已装状态，强制重装依赖
"""

import ctypes
import json
import os
import shutil
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

APP_NAME = "DeltaForceScript"
PY_ZIP = "python-3.11.9-embed-amd64.zip"
PY_DIR_NAME = "python"
PTH_NAME = "python311._pth"

# 需要随 exe 一起带、首次解压到 exe 目录的文件
SOURCE_FILES = [
    "main_gui.py", "page_flow.py", "gui_monitor.py", "window_capture.py",
    "region_selector.py", "requirement.txt", "regions_2k.json",
    "README.md", "CHANGELOG.md", "使用说明.md", "运行步骤.txt",
]

# 这些是用户自己的标定数据，不能直接覆盖：否则用户重标过的坐标会被内置版本冲掉。
# 处理方式是"内置作底、用户值优先"做 key 合并：既保留用户标定，又能补上新版本新增的区域
USER_DATA_FILES = {"regions_2k.json", "user_config.json"}

# 在便携解释器里检查版本并真实 import；不创建窗口、相机或 OCR 模型。
CHECK_CODE = '''
import importlib, importlib.metadata as metadata, sys
from pathlib import Path
try:
    for line in Path('requirement.txt').read_text(encoding='utf-8-sig').splitlines():
        line = line.split('#', 1)[0].strip()
        if not line:
            continue
        name, wanted = line.split('==')
        actual = metadata.version(name.strip())
        if actual != wanted.strip():
            raise RuntimeError(f'{name}: installed {actual}, required {wanted}')
    for name in ('cv2', 'numpy', 'PyQt6.QtCore', 'dxcam', 'pydirectinput',
                 'win32api', 'PIL', 'paddleocr', 'pydantic'):
        importlib.import_module(name)
except Exception as exc:
    print(f'[check] dependency error: {exc}')
    sys.exit(1)
print('[check] pinned dependencies ok')
'''

PADDLE_CHECK_CODE = '''
import importlib.metadata as metadata, sys
try:
    installed = []
    for name in ('paddlepaddle', 'paddlepaddle-gpu'):
        try:
            installed.append((name, metadata.version(name)))
        except metadata.PackageNotFoundError:
            pass
    if len(installed) != 1 or installed[0][1] != '3.4.0':
        raise RuntimeError(f'expected exactly one Paddle 3.4.0 distribution: {installed}')
    import paddle
    if paddle.__version__ != '3.4.0':
        raise RuntimeError(f'Paddle module/version mismatch: {paddle.__version__}')
    print('[check]', installed[0][0], paddle.__version__)
except Exception as exc:
    print(f'[check] Paddle error: {exc}')
    sys.exit(1)
'''

MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
GPU_INDEX = "https://www.paddlepaddle.org.cn/packages/stable/cu129/"
CPU_INDEX = "https://www.paddlepaddle.org.cn/packages/stable/cpu/"


def setup_console():
    """让控制台按 UTF-8 显示中文

    PyInstaller 打包后的进程默认按系统代码页（中文 Windows 是 GBK）输出，
    而源码里的中文是 UTF-8，两个编码错开就会满屏乱码。这里统一改成 UTF-8：
    既把控制台代码页切到 65001，也让 sys.stdout 按 UTF-8 写。
    """
    try:
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def resolve_ascii_paddlex_cache(base_dir: Path, env: dict) -> str | None:
    """当系统用户目录含中文等非 ASCII 字符时，为 PaddleX/PaddleOCR 自动分配纯英文缓存目录。"""
    current = env.get("PADDLE_PDX_CACHE_HOME", "").strip()
    if current and current.isascii():
        return current
    home_ascii = True
    user_profile = env.get("USERPROFILE") or env.get("HOME") or ""
    if user_profile:
        home_ascii = user_profile.isascii()
    else:
        try:
            home_ascii = str(Path.home()).isascii()
        except Exception:
            home_ascii = True
    if home_ascii and not current:
        return None
    candidates = [base_dir / "paddlex_cache"]
    public_dir = env.get("PUBLIC", r"C:\Users\Public")
    if public_dir:
        candidates.append(Path(public_dir) / "DeltaForceScript" / "paddlex_cache")
    sys_drive = env.get("SystemDrive", "C:")
    candidates.append(Path(sys_drive + "\\") / "DeltaForceCache")
    for cand in candidates:
        cand_str = str(cand)
        if not cand_str.isascii():
            continue
        try:
            cand.mkdir(parents=True, exist_ok=True)
            return cand_str
        except OSError:
            continue
    return None


def child_env():
    """子进程（pip / 界面）同样按 UTF-8 输出，避免日志乱码"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    ascii_cache = resolve_ascii_paddlex_cache(app_dir(), env)
    if ascii_cache:
        env["PADDLE_PDX_CACHE_HOME"] = ascii_cache
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        root = Path(bundle).resolve()
        env["PATH"] = os.pathsep.join(
            entry for entry in env.get("PATH", "").split(os.pathsep)
            if entry and not Path(entry.strip('"')).resolve().is_relative_to(root))
    return env


def start_child(command, **kwargs):
    """外部 Python 不能继承 PyInstaller 解包目录的 DLL 优先级。"""
    reset_dll = is_frozen() and sys.platform == "win32"
    if reset_dll:
        set_directory = ctypes.windll.kernel32.SetDllDirectoryW
        set_directory.argtypes = [ctypes.c_wchar_p]
        set_directory.restype = ctypes.c_bool
        set_directory(None)
    try:
        return subprocess.Popen(command, cwd=str(app_dir()), env=child_env(), **kwargs)
    finally:
        if reset_dll:
            set_directory(str(sys._MEIPASS))


def is_frozen():
    return getattr(sys, "frozen", False)


def app_dir():
    """exe 所在目录（开发模式下就是项目目录）"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def payload_dir():
    """打包进 exe 的物料目录"""
    if is_frozen():
        return Path(sys._MEIPASS) / "payload"
    return Path(__file__).resolve().parent / "packaging"


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def relaunch_as_admin():
    """用 UAC 重新拉起自己（模拟鼠标需要管理员权限）"""
    params = subprocess.list2cmdline(sys.argv[1:])
    previous_reset = os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, params, str(app_dir()), 1)
        return rc > 32
    except Exception:
        return False
    finally:
        if previous_reset is None:
            os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
        else:
            os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = previous_reset


def replace_bytes(target, data):
    """中断写入不能损坏上一份源码或用户标定。"""
    temporary = target.with_name(target.name + ".tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def copy_sources():
    """把 exe 里的源码副本同步到 exe 目录

    代码文件每次都覆盖：以前是"已存在就不覆盖"，结果把新版 exe 放到旧目录后
    仍在跑旧代码（实机上踩过一次，日志里的新逻辑完全没有生效）。
    regions_2k.json 属于用户数据，按 key 合并：内置版本作底、用户标定的值优先，
    既不会冲掉用户标定，又能补上新版本新增的区域。
    """
    src = payload_dir() / "app"
    if not src.exists():
        if not is_frozen():
            return
        raise RuntimeError("缺少内置源码，EXE 打包不完整")
    missing = [name for name in SOURCE_FILES if not (src / name).is_file()]
    if missing:
        raise RuntimeError("内置源码不完整: " + ", ".join(missing))
    for name in SOURCE_FILES:
        source = src / name
        target = app_dir() / name
        if name in USER_DATA_FILES and target.exists():
            try:
                with open(source, encoding="utf-8-sig") as f:
                    builtin = json.load(f)
                with open(target, encoding="utf-8-sig") as f:
                    user = json.load(f)
                merged = json.dumps({**builtin, **user}, indent=2, ensure_ascii=False) + "\n"
                replace_bytes(target, merged.encode("utf-8"))
            except Exception as exc:
                print(f"[warn] 合并 {name} 失败，保留现有文件: {exc}")
            continue
        replace_bytes(target, source.read_bytes())


def ensure_runtime():
    """首次运行解压便携 Python 与 pip，返回 python.exe 路径"""
    root = app_dir() / "runtime"
    py_dir = root / PY_DIR_NAME
    py = py_dir / "python.exe"
    zip_path = payload_dir() / PY_ZIP
    if not zip_path.is_file():
        raise RuntimeError(f"缺少 {PY_ZIP}，EXE 打包不完整")
    py_dir.mkdir(parents=True, exist_ok=True)
    # 逐个修复缺失或损坏的标准库/解释器；不删除已安装的 site-packages。
    with zipfile.ZipFile(zip_path) as archive:
        for entry in archive.infolist():
            if entry.is_dir() or entry.filename == PTH_NAME:
                continue
            target = py_dir / entry.filename
            if (not target.is_file() or target.stat().st_size != entry.file_size
                    or zlib.crc32(target.read_bytes()) != entry.CRC):
                target.parent.mkdir(parents=True, exist_ok=True)
                replace_bytes(target, archive.read(entry))

    # 每次都校准 ._pth，不要只在首次写：
    # 1) embeddable 版默认把 site-packages 关掉，必须显式放开；
    # 2) 存在 ._pth 时 Python 进入 isolated 模式，**脚本所在目录不会自动进 sys.path**，
    #    所以要把 exe 目录（相对 runtime\python 是 ..\..）写进去，
    #    否则 main_gui.py 里 import window_capture 之类的同目录模块会报 ModuleNotFoundError
    replace_bytes(py_dir / PTH_NAME,
                  b"python311.zip\n.\nLib\\site-packages\n..\\..\nimport site\n")
    site = py_dir / "Lib" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    if not (site / "pip" / "__main__.py").is_file() or run_py(py, ["-m", "pip", "--version"])[0]:
        boot = payload_dir() / "bootstrap"
        if not (boot / "pip" / "__main__.py").is_file():
            raise RuntimeError("缺少内置 pip，EXE 打包不完整")
        shutil.copytree(boot, site, dirs_exist_ok=True)
        if run_py(py, ["-m", "pip", "--version"])[0]:
            raise RuntimeError("便携 Python / pip 修复后仍无法运行")
    return py


class Tee:
    """同时写控制台和 install.log，方便用户回传日志"""

    def __init__(self, path):
        self.file = open(path, "a", encoding="utf-8")

    def write(self, line):
        print(line, end="" if line.endswith("\n") else "\n")
        self.file.write(line if line.endswith("\n") else line + "\n")
        self.file.flush()

    def close(self):
        self.file.close()


def run_py(py, args, tee=None):
    proc = start_child([str(py)] + args,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    lines = []
    for line in proc.stdout:
        if tee:
            tee.write(line.rstrip("\n"))
        else:
            print(line, end="")
        lines.append(line)
    proc.wait()
    return proc.returncode, "".join(lines)


def pip_install(py, args, tee):
    print(f"\n[env] pip install {' '.join(args)}")
    return run_py(py, ["-m", "pip", "install"] + args, tee)[0]


def install_deps(py, tee):
    """第一次运行时装依赖：先 PyPI 依赖，再 Paddle 官方源的 GPU 版"""
    req = app_dir() / "requirement.txt"
    run_py(py, ["-m", "pip", "install", "--upgrade", "pip"], tee)

    rc = pip_install(py, ["-r", str(req), "--log", str(app_dir() / "install.log")], tee)
    if rc != 0:
        print("[env] 安装失败，改用清华镜像重试 ...")
        rc = pip_install(py, ["-r", str(req),
                              "--log", str(app_dir() / "install.log"),
                              "-i", MIRROR], tee)
    if rc != 0:
        return False

    # 已能加载的 CPU/GPU 版均保留；仅修复缺失、旧版或混装的 Paddle。
    if run_py(py, ["-c", PADDLE_CHECK_CODE], tee)[0] == 0:
        return True
    if run_py(py, ["-m", "pip", "uninstall", "-y", "paddlepaddle", "paddlepaddle-gpu"], tee)[0]:
        return False
    print("[env] 正在安装 paddlepaddle-gpu 3.4.0（体积很大，请耐心等待）...")
    rc = pip_install(py, ["paddlepaddle-gpu==3.4.0",
                          "--extra-index-url", GPU_INDEX,
                          "--log", str(app_dir() / "install.log")], tee)
    if rc != 0 or run_py(py, ["-c", PADDLE_CHECK_CODE], tee)[0]:
        print("[error] GPU 版安装失败（需要 NVIDIA 显卡与匹配的 CUDA 驱动）")
        print("[env] 回退 CPU 版：性能取决于机器，不需要 NVIDIA 显卡")
        if run_py(py, ["-m", "pip", "uninstall", "-y", "paddlepaddle-gpu"], tee)[0]:
            return False
        rc = pip_install(py, ["paddlepaddle==3.4.0",
                              "--extra-index-url", CPU_INDEX,
                              "--log", str(app_dir() / "install.log")], tee)
        if rc != 0:
            return False
    return True


def check_environment(py):
    if not py.is_file():
        print("[check] 便携 Python 尚未安装")
        return False
    try:
        for code in (CHECK_CODE, PADDLE_CHECK_CODE):
            if run_py(py, ["-c", code])[0]:
                return False
    except OSError as exc:
        print(f"[check] 无法运行便携 Python: {exc}")
        return False
    return True


def main():
    setup_console()
    args = set(sys.argv[1:])
    check_only = "--check" in args
    install_only = "--install-only" in args
    force = "--reinstall" in args

    print(f"== {APP_NAME} 启动器 ==")
    print(f"[env] 程序目录: {app_dir()}")

    # 模拟鼠标需要管理员权限；开发模式（非 exe）不强制，方便调试
    if is_frozen() and not (check_only or install_only) and not is_admin():
        print("[env] 需要管理员权限，正在请求 UAC ...")
        if relaunch_as_admin():
            return 0
        print("[error] 提权失败，请右键 exe 选择「以管理员身份运行」")
        return 1

    if check_only:
        py = app_dir() / "runtime" / PY_DIR_NAME / "python.exe"
        return 0 if check_environment(py) else 1

    copy_sources()
    py = ensure_runtime()
    missing = not check_environment(py)

    if missing or force:
        print("[env] 依赖不完整，开始安装（首次会下载数 GB 依赖，请保持网络连接）")
        tee = Tee(app_dir() / "install.log")
        try:
            ok = install_deps(py, tee)
        finally:
            tee.close()
        ok = ok and check_environment(py)
        if not ok:
            print("[error] 依赖安装失败，完整日志见 install.log，请把该文件发给我们")
            if not install_only:
                input("按回车键退出 ...")
            return 1
        print("[env] 依赖安装完成")
    else:
        print("[env] 依赖已就绪，直接启动")

    if install_only:
        print("[env] 安装和依赖检查完成，未启动界面")
        return 0

    print("[env] 启动界面 ...")
    proc = start_child([str(py), "main_gui.py"])
    rc = proc.wait()
    if rc != 0:
        print(f"[error] 界面异常退出（退出码 {rc}）")
    input("按回车键关闭窗口 ...")
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"[error] 启动失败: {exc}")
        if not {"--check", "--install-only"}.intersection(sys.argv):
            input("按回车键退出 ...")
        sys.exit(1)
