"""HepesHVAC 的本地 stdio MCP 入口：python -m app.mcp_server。"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from app.domain import schema
from app.services import load_service, project_store, result_service, report_export, task_files

mcp = MCPServer("HepesHVAC")


def _root(directory):
    root = Path(directory).expanduser().resolve()
    if not root.is_dir() or not project_store.is_project(root):
        raise ValueError(f"不是 HepesHVAC 工程目录：{root}")
    return root


@mcp.tool()
def open_project(directory: str) -> dict:
    """读取工程配置，不修改文件。directory 为工程目录绝对路径。"""
    return project_store.open_project(_root(directory))


@mcp.tool()
def create_project(directory: str, name: str) -> dict:
    """在空目录创建工程；不会覆盖已有文件。"""
    if not name.strip():
        raise ValueError("工程名不能为空")
    return project_store.create(Path(directory).expanduser().resolve(), name.strip())


@mcp.tool()
def save_project(directory: str, project: dict) -> str:
    """校验并保存完整工程配置。"""
    root = _root(directory)
    schema.validate(project, root, strict=False)
    return str(project_store.save(project, root))


@mcp.tool()
def validate_project(directory: str) -> dict:
    """检查工程配置和输入文件是否满足运行要求。"""
    root = _root(directory)
    schema.validate(project_store.open_project(root), root)
    return {"valid": True}


@mcp.tool()
def import_load(directory: str, source: str) -> dict:
    """校验并导入 CSV/XLSX 冷负荷；同名目标文件已存在时拒绝覆盖。"""
    root = _root(directory)
    origin = Path(source).expanduser().resolve()
    if origin.suffix.lower() not in (".csv", ".xlsx"):
        raise ValueError("只支持 CSV 或 XLSX 负荷文件")
    stats = load_service.validate(origin)
    target = root / "input" / "Cooling Load" / origin.with_suffix(".xlsx").name
    if target.exists():
        raise FileExistsError(f"负荷文件已存在：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if origin.suffix.lower() == ".csv":
        load_service.csv_to_xlsx(origin, target)
    else:
        shutil.copyfile(origin, target)
    project = project_store.open_project(root)
    project["load"] = {"source": "import", "file": target.name,
                       "generated_at": None, "active": True}
    project["system"]["design_peak_source"] = "auto"
    project_store.save(project, root)
    return {"file": str(target), "stats": stats}


@mcp.tool()
def get_results(directory: str) -> dict:
    """读取工程的模式对比结果。"""
    root = _root(directory)
    path = result_service.comparison_path(root)
    if not path.is_file():
        raise FileNotFoundError(f"尚无仿真结果：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


@mcp.tool()
def run_simulation(directory: str, modes: list[str]) -> dict:
    """校验并运行模式；C 级模型需人工决定时停止，不自动降级。耗时较长。"""
    root = _root(directory)
    project = project_store.open_project(root)
    schema.validate(project, root)
    selected = tuple(dict.fromkeys(modes))
    if not selected or any(mode not in ("M0", "M1", "M2", "M3", "M4") for mode in selected):
        raise ValueError("modes 必须选自 M0～M4，且不能为空")
    if "M0" not in selected:
        selected = ("M0", *selected)
    with tempfile.TemporaryDirectory(prefix=".lion-mcp-", dir=root) as directory:
        workspace = Path(directory)
        (workspace / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
        process = subprocess.run(
            [sys.executable, "-m", "app.services.engine_task", "--root", str(root),
             "--modes", ",".join(selected), "--workspace", str(workspace)],
            input="", capture_output=True, text=True, encoding="utf-8")
        events = []
        for line in process.stdout.splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
        if process.returncode or not events or events[-1].get("event") != "done":
            raise RuntimeError(f"仿真未完成：{events[-1] if events else process.stderr[-1000:]}")
        task_files.publish_engine(workspace / "project", root)
    return get_results(str(root))


@mcp.tool()
def export_report(directory: str, format: str, target: str) -> str:
    """导出 excel 或 pdf 报告到指定路径。"""
    root = _root(directory)
    destination = Path(target).expanduser().resolve()
    if format == "excel":
        report_export.export_excel(root, destination)
    elif format == "pdf":
        report_export.export_pdf(root, destination)
    else:
        raise ValueError("format 只支持 excel 或 pdf")
    return str(destination)


if __name__ == "__main__":
    mcp.run(transport="stdio")
