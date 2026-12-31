"""工程目录的创建、打开、保存与另存。"""

import re
import shutil
import uuid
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


def save_as(project, source, target, *, saved_only=False):
    source, target = Path(source), Path(target)
    resolved_target = target.resolve()
    if source.resolve() == resolved_target:
        return save(project, target)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"目标目录非空：{target}")

    from app.services import result_service

    source = source.resolve()

    def ignore(directory, names):
        directory = Path(directory).resolve()
        ignored = {name for name in names if (directory / name).resolve() == resolved_target}
        if directory == source:
            # 输出单独复制；不把旧备份、未完成运行或暂存事务带入另存工程。
            ignored.update({"output", ".output_saved"})
            ignored.update(name for name in names if name.startswith((".lion-run-", ".lion-save-")))
        return ignored

    target.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, dirs_exist_ok=True, ignore=ignore)
    # 当前工程另存：复制当前最新输出；工程管理列表复制：只用所选工程的已保存版本。
    output = (result_service.saved_output_dir(source) if saved_only else result_service.output_dir(source))
    if output.is_dir():
        shutil.copytree(output, target / "output",
                        ignore=shutil.ignore_patterns(result_service.PENDING_MARKER))
    return save(project, target)


def publish_saved_project(staged, target, overwrite=False):
    """发布已完成的副本。确认覆盖后才临时移开原工程；失败时恢复。"""
    staged, target = Path(staged), Path(target)
    if target.is_symlink() or target.resolve() != target:
        raise FileExistsError(f"目标不能是链接目录：{target}")
    if not target.exists():
        staged.rename(target)
        return
    if not overwrite or not target.is_dir() or not is_project(target):
        raise FileExistsError(f"同名文件或文件夹已存在：{target}")
    # 再确认目标仍是可读取的工程，避免覆盖期间被换成其他文件。
    try:
        open_project(target)
    except (OSError, ValueError) as exc:
        raise OSError(f"同名工程无法读取，未覆盖：{target}") from exc
    # 备份在目标同级、独立于自动清理的暂存目录；恢复失败时保留备份。
    backup = target.parent / (".lion-overwrite-" + uuid.uuid4().hex)
    target.rename(backup)
    try:
        staged.rename(target)
    except OSError as exc:
        try:
            backup.rename(target)
        except OSError as rollback:
            raise OSError(f"覆盖未完成，原工程保存在：{backup}；恢复失败：{rollback}") from exc
        raise
    shutil.rmtree(backup, ignore_errors=True)


def is_project(directory):
    return any(Path(directory).glob(f"*{PROJECT_SUFFIX}"))
