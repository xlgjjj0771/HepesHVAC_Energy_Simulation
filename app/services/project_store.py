"""工程目录的创建、打开、保存与另存。"""

import re
import shutil
from datetime import date
from pathlib import Path

from app.domain import schema

PROJECT_SUFFIX = "project.json"
SUBDIRS = (
    "config",
    "input/Equipment Specification Sheet",
    "input/Cooling Load",
    "models",
    "performance_archive",
)


def project_file_name(name):
    """按“工程名+project.json”规则生成工程文件名，替换 Windows 非法字符。"""
    stem = re.sub(r'[<>:"/\\|?*]', "_", str(name or "").strip())
    return f"{stem}{PROJECT_SUFFIX}" if stem else PROJECT_SUFFIX


def find_project_file(directory):
    """定位工程文件：优先“目录名+project.json”，否则取最近修改的 *project.json（兼容旧命名）。"""
    directory = Path(directory)
    preferred = directory / f"{directory.name}{PROJECT_SUFFIX}"
    if preferred.is_file():
        return preferred
    candidates = [path for path in directory.glob(f"*{PROJECT_SUFFIX}") if path.is_file()]
    if not candidates:
        raise FileNotFoundError(f"工程目录中未找到 *project.json 工程文件：{directory}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def create(directory, name):
    directory = Path(directory)
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError(f"目标目录非空：{directory}")
    for sub in SUBDIRS:
        (directory / sub).mkdir(parents=True, exist_ok=True)
    project = schema.blank_project(name)
    project["project"]["created"] = date.today().isoformat()
    schema.save(directory / project_file_name(name), project)
    return project


def open_project(directory):
    return schema.load(find_project_file(directory))


def save(project, directory):
    directory = Path(directory)
    target = directory / project_file_name(project["project"].get("name", ""))
    schema.save(target, project)
    for path in directory.glob(f"*{PROJECT_SUFFIX}"):
        # 清理旧命名或改名前遗留的工程文件，保证目录内仅保留当前一份
        if path != target and path.is_file():
            path.unlink()
    return target


def save_as(project, source, target):
    source, target = Path(source), Path(target)
    resolved_target = target.resolve()
    if source.resolve() == resolved_target:
        return save(project, target)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"目标目录非空：{target}")

    def ignore(directory, names):
        # 允许选用源工程下的空目录，但不得把目标本身再次复制进去；
        # 输出与未保存结果的备份目录不随“另存为”复制。
        return {"output", ".output_saved",
                *(name for name in names
                  if (Path(directory) / name).resolve() == resolved_target)}

    target.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, dirs_exist_ok=True, ignore=ignore)
    return save(project, target)


def is_project(directory):
    return any(Path(directory).glob(f"*{PROJECT_SUFFIX}"))
