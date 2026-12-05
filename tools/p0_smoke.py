"""P0 贯通验证：工程 JSON -> 审核表 -> 引擎 audit/calculate。"""

import argparse
import json
from pathlib import Path

from app.domain import schema
from app.services import audit_export, engine_adapter, project_store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", default=str(Path(__file__).resolve().parents[1] / "projects" / "示例工程"))
    parser.add_argument("--calculate", default="", help="逗号分隔的模式，如 M1,M2")
    parser.add_argument("--optimizer", default="milp_pso")
    args = parser.parse_args()

    root = Path(args.project)
    project = schema.load(project_store.find_project_file(root))
    workbook = audit_export.export(project, root)
    print("审核表:", workbook)

    inspection = engine_adapter.audit(root)
    summary = engine_adapter.summarize(inspection)
    print("设备数量:", json.dumps(summary["equipment_counts"], ensure_ascii=False))
    print("连接方式:", json.dumps(summary["connections"], ensure_ascii=False))
    print("模型等级:", json.dumps(summary["grades"], ensure_ascii=False))
    print("负荷行数:", summary["load_rows"], "断点:", summary["load_discontinuities"])
    print("C级需复核:", summary["review_required"])
    print("输入缺项:", json.dumps(summary["issues"], ensure_ascii=False))

    if args.calculate:
        modes = tuple(item.strip() for item in args.calculate.split(",") if item.strip())
        comparison = engine_adapter.calculate(root, modes, optimizer=args.optimizer)
        for item in comparison.get("comparison", []):
            print(f"{item['mode']} {item['mode_name']}: 总电耗 {item.get('total_energy_kwh')} kWh, "
                  f"SCOP {item.get('scop')}, 节能率 {item.get('saving_vs_M1')}")


if __name__ == "__main__":
    main()
