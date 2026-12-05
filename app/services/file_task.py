"""子进程入口，供可取消的导入、导出和负荷生成复用。"""

import csv
import hashlib
import json
import shutil
import sys
from datetime import date
from pathlib import Path


def execute(operation, arguments):
    if operation == "generate_load":
        from app.services import load_service

        for name in ("start_date", "end_date"):
            arguments[name] = date.fromisoformat(arguments[name])
        path, summary, stats, params = load_service.generate(**arguments)
        return {"path": str(path), "summary": summary, "stats": stats, "params": params}

    if operation == "generate_standalone_load":
        import runpy

        script = arguments.pop("script")
        generator = runpy.run_path(script)
        target = Path(arguments.pop("target"))
        db = Path(arguments.pop("db"))
        book = Path(arguments.pop("book"))
        for name in ("start_day", "end_day"):
            arguments[name] = date.fromisoformat(arguments[name])
        rows, summary = generator["build_rows"](db, book, **arguments)
        generator["write_analysis_csv"](target, rows)
        return generator["completion_info"](summary)

    if operation == "hydraulic_xlsx":
        from openpyxl import Workbook

        book = Workbook(write_only=True)
        sheet = book.create_sheet("水力计算")
        for row in arguments["rows"]:
            sheet.append(row)
        book.save(arguments["target"])
        return True

    if operation == "psychrometric_xlsx":
        import runpy

        sys.path.insert(0, str(Path(arguments["script"]).parent))
        module = runpy.run_path(arguments["script"])
        module["write_xlsx"](arguments["target"], arguments["rows"])
        return True

    if operation == "import_load":
        from app.services import load_service

        source = Path(arguments["source"])
        stats = load_service.validate(source)
        target = arguments.get("target")
        if target:
            if source.suffix.lower() == ".csv":
                load_service.csv_to_xlsx(source, target)
            else:
                shutil.copyfile(source, target)
        return stats

    if operation in ("excel", "pdf"):
        from app.services import report_export

        export = report_export.export_excel if operation == "excel" else report_export.export_pdf
        export(**arguments)
        return True

    if operation == "lifecycle_xlsx":
        from app.services.lifecycle_export import export_xlsx

        export_xlsx(arguments["data"], arguments["target"])
        return True

    if operation == "detail_csv":
        from app.services import result_service

        detail = result_service.read_schedule(arguments["source"])
        columns = result_service.DETAIL_COLUMNS
        with Path(arguments["target"]).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow([f"{label}/{key}" for key, label in columns])
            for index in arguments["indices"]:
                writer.writerow([detail.rows[index].get(key) or "" for key, _ in columns])
        return True

    if operation == "save_project_as":
        from app.services import project_store

        root = Path(arguments["target"])
        source, project = arguments["source"], arguments["project"]
        if source:
            project_store.save_as(project, source, root)
        else:
            for name in project_store.SUBDIRS:
                (root / name).mkdir(parents=True, exist_ok=True)
            project_store.save(project, root)
        return True

    if operation == "validate_performance":
        from app.services import performance_service

        source = Path(arguments["source"])
        target = arguments.get("target")
        if target:
            shutil.copyfile(source, target)
        path = Path(target) if target else source
        info = performance_service.validate(path, arguments["kind"])
        info["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        return info

    if operation == "export_performance":
        from app.services import device_export

        result = device_export.export(**arguments)
        return {"performance": result["performance"]}

    if operation == "copy":
        shutil.copyfile(arguments["source"], arguments["target"])
        return True

    raise ValueError(f"未知文件任务：{operation}")


def main(argv=None):
    workspace = Path((sys.argv[1:] if argv is None else argv)[0])
    try:
        request = json.loads((workspace / "request.json").read_text(encoding="utf-8"))
        result = {"value": execute(request["operation"], request["arguments"])}
    except Exception as exc:
        result = {"error": str(exc) or type(exc).__name__}
    (workspace / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
