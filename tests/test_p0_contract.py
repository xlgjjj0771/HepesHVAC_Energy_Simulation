"""P0 数据契约测试：工程校验、审核表导出、模板生成。"""

import copy
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.domain import schema  # noqa: E402
from app.services import audit_export, project_store, template_service  # noqa: E402

EXAMPLE = BASE / "projects" / "示例工程"


@pytest.fixture()
def project():
    return project_store.open_project(EXAMPLE)


def test_example_project_validates(project):
    schema.validate(project, EXAMPLE)


def test_new_project_defaults_to_35_c_condenser_inlet_max(tmp_path):
    root = tmp_path / "新工程"
    project = project_store.create(root, "新工程")
    assert project_store.open_project(root)["system"]["cw_inlet_max_c"] == 35.0
    project["system"]["cw_inlet_max_c"] = 38.0
    project_store.save(project, root)
    assert project_store.open_project(root)["system"]["cw_inlet_max_c"] == 38.0


def test_new_project_water_side_defaults(tmp_path):
    root = tmp_path / "新工程水侧"
    project_store.create(root, "新工程水侧")
    system = project_store.open_project(root)["system"]
    assert (system["cw_design_head_m"], system["cw_inlet_max_c"]) == (25, 35)
    assert (system["terminal_resistance_m"], system["network_resistance_m"],
            system["plant_resistance_m"]) == (5, 8, 12)
    assert system["chw_design_head_m"] == 25
    assert system["pressure_setpoint_m"] == 5


def test_export_writes_engine_sheets(project):
    project["system"]["min_off_hours"] = .25  # 兼容旧工程输入
    workbook = audit_export.export(project, EXAMPLE)
    book = load_workbook(workbook)
    assert {"系统与运行参数", "设备配置", "控制策略"} <= set(book.sheetnames)
    equipment = book["设备配置"]
    assert str(equipment["F4"].value).startswith("性能表文件")
    assert str(equipment["G4"].value).startswith("参数／运行边界")
    assert str(equipment["H4"].value).startswith("填写值")
    assert book["控制策略"]["C4"].value == "冷冻水末端流量控制方式\nCHW flow control mode"
    assert "导入负荷最大值" in str(book["系统与运行参数"]["E6"].value)
    assert book["系统与运行参数"]["C35"].value == 0.
    assert project["system"]["min_off_hours"] == 0.
    assert equipment.max_row > 5
    book.close()


def test_duplicate_id_rejected(project):
    broken = copy.deepcopy(project)
    broken["devices"][1]["id"] = broken["devices"][0]["id"]
    with pytest.raises(schema.ProjectError, match="设备ID重复"):
        schema.validate(broken, EXAMPLE)


def test_non_water_cooled_rejected(project):
    broken = copy.deepcopy(project)
    broken["devices"][0]["category_path"] = "风冷|变频|螺杆"
    with pytest.raises(schema.ProjectError, match="暂不支持计算"):
        schema.validate(broken, EXAMPLE)


def test_templates_written(tmp_path):
    paths = template_service.write_all(tmp_path)
    assert all(path.is_file() for path in paths.values())
    assert len(paths) == 4


def test_save_as_into_subdirectory_excludes_the_destination(tmp_path):
    source = tmp_path / "源工程"
    project = project_store.create(source, "源工程")
    destination = source / "工程副本"
    destination.mkdir()
    (source / "input" / "原始数据.txt").write_text("原有数据", encoding="utf-8")
    project_store.save_as(project, source, destination)
    assert (destination / "input" / "原始数据.txt").is_file()
    assert not (destination / destination.name).exists()
    assert project_store.open_project(destination)["project"]["name"] == "源工程"
