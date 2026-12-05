"""暂存计算工程及发布已完成的结果。"""

import shutil

from app.services import audit_export


def stage_engine(root, workspace, modes):
    project = workspace / "project"
    for name in ("input", "config", "models"):
        source = root / name
        if source.is_dir():
            shutil.copytree(source, project / name)
    if len(modes) > 1 and "M0" not in modes:
        modes = ("M0", *modes)
    for mode in modes:
        source = root / "output" / mode
        if source.is_dir():
            shutil.copytree(source, project / "output" / mode)
    return project


def publish_engine(project, root):
    # 模型索引、输入路径和对比摘要放在其引用的文件之后发布。
    delayed = {"input_paths.json", "model_registry.json", "mode_comparison.json"}
    workbook = project / audit_export.EQUIPMENT_DIR / audit_export.CONFIG_NAME
    files = [workbook] if workbook.is_file() else []
    for name in ("config", "models", "output"):
        files.extend(path for path in (project / name).rglob("*") if path.is_file())
    for source in sorted(files, key=lambda path: path.name in delayed):
        target = root / source.relative_to(project)
        if target.is_file():
            old, new = target.stat(), source.stat()
            if (old.st_size, old.st_mtime_ns) == (new.st_size, new.st_mtime_ns):
                continue
        target.parent.mkdir(parents=True, exist_ok=True)
        source.replace(target)
