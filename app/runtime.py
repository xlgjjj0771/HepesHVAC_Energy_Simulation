"""运行时基准目录：源码运行取仓库根，冻结后取可执行文件所在目录。"""

import sys
from pathlib import Path

RESOURCE_DIRS = ("projects", "templates", "building_load_generator_v2_16",
                 "LionOPT_Engine_V11.14.12")


def base_dir():
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parents[1]
    candidates = [Path(sys.executable).resolve().parent]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.append(Path(bundle_dir))
    for candidate in candidates:
        if any((candidate / name).exists() for name in RESOURCE_DIRS):
            return candidate
    return candidates[0]
