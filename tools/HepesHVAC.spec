# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：onedir，资源与 exe 同级，便于读写工程数据。"""

import shutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ENGINE = ROOT / "LionOPT_Engine_V11.14.12"
sys.path.insert(0, str(ENGINE))
SKIP_PARTS = {"output", "runs", "__pycache__", ".pytest_cache", ".git"}

# exe 文件图标：优先使用指定图标文件，缺失时退回随包资源。
APP_ICON = Path(r"C:\Users\Administrator\Desktop\HepesHVAC.ico")
if not APP_ICON.is_file():
    APP_ICON = ROOT / "app" / "ui" / "resources" / "HepesHVAC.ico"


def _files(path, prefix):
    """按文件收集资源，跳过运行产物与缓存目录。"""
    items = []
    for item in Path(path).rglob("*"):
        if not item.is_file() or any(part in SKIP_PARTS for part in item.parts):
            continue
        relative = item.relative_to(path).parent
        items.append((str(item), str(Path(prefix) / relative)))
    return items


# 工具箱：两个独立工具模块随包放到 exe 同级的 tools 目录，由主程序 --tool 分支运行。
# 焓湿计算目录名含零宽字符，按通配符定位；打包后统一为 ASCII 目录名。
TOOL_SOURCES = (
    (sorted(ROOT.glob("Psychrometric_Calculation*_1.0")), "tools/psychrometric"),
    ((ROOT / "Hydraulic_Calculation_1.0",), "tools/hydraulic"),
)
tool_datas = []
for _folders, _prefix in TOOL_SOURCES:
    for _folder in _folders:
        if _folder.is_dir():
            tool_datas += _files(_folder, _prefix)


datas = (
    # 仅随包提供示例工程；用户已保存的工程不得进入安装包。
    _files(ROOT / "projects" / "示例工程", "projects/示例工程")
    + _files(ROOT / "templates", "templates")
    # 负荷生成器模块编入程序；只有运行需要的天气库作为外部资源。
    + [(str(ROOT / "building_load_generator_v2_16" / "weather_database.db"),
        "building_load_generator_v2_16")]
    + _files(ROOT / "app" / "ui" / "resources", "resources")
    # 通用 COP 系数由 PyInstaller 编入程序，不随包下发可改的表或系数脚本。
    + [(source, target) for source, target in _files(ENGINE, ENGINE.name)
       if Path(source).name not in {"通用冷水机组cop曲线趋势表.xlsx", "chiller_coefficients.py"}]
    + [(str(ROOT / "版本更新记录.md"), ".")]
    + [(str(ROOT / "LICENSE"), ".")]
    + [(str(ROOT / "简要操作手册.pdf"), ".")]
    + tool_datas
)

hiddenimports = (
    ["app.services.engine_task", "app.ui.tk_task",
     # 工具箱脚本以数据文件形式运行，其依赖不会由主程序分析到，需显式收集。
     "tkinter", "tkinter.ttk", "tkinter.messagebox", "tkinter.filedialog",
     "zipfile", "sqlite3",  # 冷负荷生成器以数据脚本动态加载，静态分析看不到此导入。
     # PDF 曲线明确选择 Agg；延迟调用的后端不会始终被静态分析发现。
     "matplotlib.backends.backend_agg"]
    + collect_submodules("engine")
)

a = Analysis(
    [str(ROOT / "app" / "main.py")],
    pathex=[str(ROOT), str(ENGINE)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQml",
        "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
        "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtDataVisualization",
        "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtBluetooth",
        "torch", "torchvision", "tensorflow", "onnxruntime", "numba", "llvmlite",
        "pandas", "dask", "cupy", "fsspec", "IPython", "jupyter", "notebook",
        "matplotlib.tests", "numpy.tests", "scipy.tests", "sklearn.tests",
        "pytest", "sphinx", "docutils",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HepesHVAC",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(APP_ICON) if APP_ICON.is_file() else None,
    contents_directory=".",
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="HepesHVAC",
)

# 清理重复打包时输出目录中遗留的用户工程、账号及“记住我”凭据。
# 只处理 dist/HepesHVAC，不删除源码目录中的用户数据。
_dist = Path(DISTPATH) / "HepesHVAC"
_projects = _dist / "projects"
if _projects.is_dir():
    for _item in _projects.iterdir():
        if _item.name != "示例工程":
            if _item.is_dir():
                shutil.rmtree(_item)
            else:
                _item.unlink()
for _name in ("users.json", "login_state.json", "recent_projects.json"):
    (_dist / _name).unlink(missing_ok=True)

# ---------------------------------------------------------------------------
# 打包后精简：Qt 的依赖图会把本项目从未使用的组件一并拉进包，这里在打包完成后
# 剔除。本项目为 QWidgets + QtCharts 应用，趋势图经 QtWebEngineWidgets 嵌入
# ECharts。QtWebEngineCore 动态依赖 Qt6Quick/Qml 系列 DLL，剪除会导致
# “DLL load failed while importing QtWebEngineWidgets”，故这些文件必须保留。
# opengl32sw.dll（软件 OpenGL 回退）特意保留，以兼容无显卡驱动的虚拟机环境。
# 若日后需要这些能力，删除对应的条目即可恢复。
# ---------------------------------------------------------------------------
PRUNE_FILES = ("Qt6Pdf.dll", "Qt6VirtualKeyboard.dll")
PRUNE_DIRS = ("plugins/platforminputcontexts",)

_pyside = Path(DISTPATH) / "HepesHVAC" / "PySide6"
for _name in PRUNE_FILES:
    _target = _pyside / _name
    if _target.exists():
        _target.unlink()
for _relative in PRUNE_DIRS:
    _target = _pyside / _relative
    if _target.is_dir():
        shutil.rmtree(_target)
_translations = _pyside / "translations"
if _translations.is_dir():
    for _item in _translations.iterdir():  # 界面固定中文，只保留中文翻译
        if _item.is_file() and "zh_CN" not in _item.name:
            _item.unlink()
