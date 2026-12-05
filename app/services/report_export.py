"""运行结果导出：Excel（中英双语表头）与中文 PDF 报告。"""

import json
import tempfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

from app.domain.categories import KIND_LABELS
from app.domain.modes import mode_label
from app.services import result_service

# 配色与字体沿用“机房配置审核表”：表头深蓝绿 1F4E5F、填写值浅黄 FFF2CC、细边框 BFBFBF。
FONT_NAME = "微软雅黑"
HEADER_FILL = PatternFill("solid", fgColor="1F4E5F")
HEADER_FONT = Font(name=FONT_NAME, bold=True, color="FFFFFF")
HIGHLIGHT_FILL = PatternFill("solid", fgColor="FFF2CC")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
PDF_FONT = "CN"
PDF_FALLBACK = "STSong-Light"

# 报告附带运行前审核表中的系统参数和设备配置。
AUDIT_SHEETS = ("系统与运行参数", "设备配置")
AUDIT_WORKBOOK_DIR = "input/Equipment Specification Sheet"
AUDIT_WORKBOOK_NAME = "机房配置审核表.xlsx"


def _bilingual(label, key):
    return f"{label}/{key}"


def _project_config(root):
    try:
        from app.services.project_store import find_project_file
        data = json.loads(find_project_file(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _project_name(root):
    return (_project_config(root).get("project") or {}).get("name") or Path(root).name


def _run_time(root):
    path = result_service.comparison_path(root)
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def default_report_path(root, suffix):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return result_service.report_dir(root) / f"运行分析报告_{stamp}{suffix}"


def _write_header(worksheet, headers):
    worksheet.append(headers)
    for column, _ in enumerate(headers, start=1):
        cell = worksheet.cell(row=1, column=column)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    worksheet.row_dimensions[1].height = 30
    worksheet.freeze_panes = "A2"


def _normalize_color(value, fallback=None):
    """把 openpyxl 颜色值规范为 8 位 ARGB 字符串；无法识别时返回 fallback。"""
    if not value:
        return fallback
    text = str(value).lstrip("#")
    if len(text) == 8:
        return ("FF" + text[2:]) if text[:2].lower() in ("00", "ff") else text.upper()
    if len(text) == 6:
        return "FF" + text.upper()
    return fallback


def _apply_report_style(worksheet):
    """统一整个 sheet 的检查表风格：微软雅黑、垂直居中，配色沿用审核表。

    保留各单元格已有的水平对齐、自动换行、填充色与粗体（如封面字段名、
    KPI 数字右对齐、审核表复制的表头与填写区），仅固定字体与垂直居中。
    """
    fonts, fills, alignments = {}, {}, {}
    for row in worksheet.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            font = cell.font
            color = _normalize_color(font.color.rgb if font and font.color else None,
                                     "FF000000")
            font_key = bool(font and font.bold), color
            if font_key not in fonts:
                fonts[font_key] = Font(name=FONT_NAME, bold=font_key[0], color=color)
            cell.font = fonts[font_key]
            fill = cell.fill
            fill_color = None
            if fill and fill.patternType:
                fill_color = _normalize_color(fill.fgColor.rgb if fill.fgColor else None)
            if fill_color:
                if fill_color not in fills:
                    fills[fill_color] = PatternFill("solid", fgColor=fill_color)
                cell.fill = fills[fill_color]
            alignment = cell.alignment if cell.alignment else Alignment()
            alignment_key = alignment.horizontal, alignment.wrap_text
            if alignment_key not in alignments:
                alignments[alignment_key] = Alignment(horizontal=alignment.horizontal,
                                                      vertical="center", wrap_text=alignment.wrap_text)
            cell.alignment = alignments[alignment_key]
            cell.border = BORDER


def _autosize(worksheet, headers, limit=42):
    for column, header in enumerate(headers, start=1):
        width = min(limit, max(10, len(str(header)) * 1.6))
        worksheet.column_dimensions[get_column_letter(column)].width = width


def _comparison_rows(bundle):
    return bundle.comparison


def _write_cover(workspace, bundle):
    workspace.title = "封面"
    rows = [
        ("项目名称/project", _project_name(bundle.root)),
        ("运行时间/run_time", _run_time(bundle.root)),
        ("引擎版本/engine_version", bundle.report.get("version") or "—"),
        ("对比基准/comparison_baseline", bundle.baseline),
        ("运行状态/status", result_service.STATUS_LABELS.get(bundle.status, bundle.status)),
        ("运行模式/modes", "、".join(mode_label(mode) for mode in bundle.modes)),
        ("输出目录/output_dir", str(result_service.output_dir(bundle.root))),
        ("说明/note", "数值直接读取引擎输出文件，界面与报告层未重算能耗或 SCOP。"),
    ]
    _write_header(workspace, ["字段/field", "内容/content"])
    for key, value in rows:
        workspace.append([key, value])
        workspace.cell(row=workspace.max_row, column=1).font = Font(bold=True)
    workspace.column_dimensions["A"].width = 38
    workspace.column_dimensions["B"].width = 78
    for row in workspace.iter_rows(min_row=2, max_row=workspace.max_row):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = BORDER


def _write_kpi(worksheet, bundle):
    headers = [_bilingual(label, key) for key, label in result_service.COMPARISON_COLUMNS]
    _write_header(worksheet, headers)
    best = None
    for record in _comparison_rows(bundle):
        total = record.get("total_energy_kwh")
        if isinstance(total, (int, float)) and (best is None or total < best):
            best = total
    for record in _comparison_rows(bundle):
        row = []
        for key, _label in result_service.COMPARISON_COLUMNS:
            value = record.get(key)
            row.append(value if key in result_service.COMPARISON_NUMERIC else
                       (result_service.STATUS_LABELS.get(value, value) if key == "status" else value))
        worksheet.append(row)
        current = worksheet.max_row
        for column, (key, _label) in enumerate(result_service.COMPARISON_COLUMNS, start=1):
            cell = worksheet.cell(row=current, column=column)
            cell.border = BORDER
            if key in result_service.COMPARISON_NUMERIC:
                cell.number_format = "0.000" if key == "scop" else "0.00"
                cell.alignment = Alignment(horizontal="right")
            else:
                cell.alignment = Alignment(horizontal="left")
        if record.get("total_energy_kwh") == best and best is not None:
            for column in range(1, len(headers) + 1):
                worksheet.cell(row=current, column=column).fill = HIGHLIGHT_FILL
    _autosize(worksheet, headers)

    total_column = next(index for index, (key, _label)
                        in enumerate(result_service.COMPARISON_COLUMNS, start=1)
                        if key == "total_energy_kwh")
    chart = BarChart()
    chart.title = "各模式总电耗（kWh）"
    chart.y_axis.title = "kWh"
    chart.height = 7.5
    chart.width = 18
    data = Reference(worksheet, min_col=total_column, min_row=1,
                     max_row=1 + len(_comparison_rows(bundle)))
    categories = Reference(worksheet, min_col=1, min_row=2,
                           max_row=1 + len(_comparison_rows(bundle)))
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(categories)
    worksheet.add_chart(chart, f"A{len(_comparison_rows(bundle)) + 3}")


def _report_detail_columns(root, summary, results):
    """汇总工程设备与运行记录，为各模式生成同一套明细列。"""
    by_kind = {kind: set() for kind in ("chiller", "chw_pump", "cw_pump", "tower")}
    for device in _project_config(root).get("devices") or []:
        if device.get("kind") in by_kind and device.get("id"):
            by_kind[device["kind"]].add(device["id"])
    model_groups = {KIND_LABELS[kind]: ids for kind, ids in by_kind.items()}
    for device_id, model in (summary.get("equipment_models") or {}).items():
        group = model_groups.get((model or {}).get("kind"))
        if group is not None:
            group.add(device_id)
    for result in results:
        if result.schedule is not None:
            for group, observed in zip(by_kind.values(),
                                       result_service.detail_device_ids(result.schedule.rows)):
                group.update(observed)
    return result_service.report_detail_columns(*(sorted(group) for group in by_kind.values()))


def _write_detail(worksheet, result, columns):
    headers = [header for _key, header in columns]
    _write_header(worksheet, headers)
    schedule = result.schedule
    if schedule is None:
        worksheet.append(["无明细文件"])
        return
    text_keys = {"time", "chillers"}
    numeric_keys = {key for key, _header in columns if key not in text_keys}
    float_keys = {key for key, _header in columns if "_cop" in key or key == "group_cop"}
    right_alignment = Alignment(horizontal="right")
    for current, row in enumerate(schedule.rows, start=2):
        cells = result_service.detail_cells(row)
        values = [cells.get(key) if key in numeric_keys else (cells.get(key) or "")
                  for key, _header in columns]
        worksheet.append(values)
        for column, (key, _header) in enumerate(columns, start=1):
            cell = worksheet.cell(row=current, column=column)
            if key in numeric_keys:
                cell.number_format = "0.000" if key in float_keys else "0.00"
                cell.alignment = right_alignment
    _autosize(worksheet, headers)
    worksheet.auto_filter.ref = worksheet.dimensions


def _copy_sheet(source, target):
    """按值复制审核表 sheet（保留列宽、行高、冻结窗格与源表配色）。"""
    for row in source.iter_rows():
        for cell in row:
            if cell.value is not None:
                value = cell.value
                label_cell = (cell.row <= 4 or
                              source.title == "系统与运行参数" and cell.column != 3 or
                              source.title == "设备配置" and cell.column == 7)
                if label_cell and isinstance(value, str):
                    value = result_service.normalize_temperature_label(value)
                copied = target.cell(row=cell.row, column=cell.column, value=value)
                fill_color = None
                if cell.fill and cell.fill.patternType:
                    fill_color = _normalize_color(cell.fill.fgColor.rgb if cell.fill.fgColor else None)
                if fill_color:
                    copied.fill = PatternFill("solid", fgColor=fill_color)
    for key, dimension in source.column_dimensions.items():
        if dimension.width:
            target.column_dimensions[key].width = dimension.width
    for key, dimension in source.row_dimensions.items():
        if dimension.height:
            target.row_dimensions[key].height = dimension.height
    target.freeze_panes = source.freeze_panes


def _copy_audit_sheets(workbook, root):
    """把本次运行使用的系统参数和设备配置审核表并入工作簿。"""
    path = Path(root) / AUDIT_WORKBOOK_DIR / AUDIT_WORKBOOK_NAME
    if path.is_file():
        source_book = load_workbook(path, data_only=True)
        try:
            for name in AUDIT_SHEETS:
                if name not in source_book.sheetnames:
                    continue
                target = workbook.create_sheet(name)
                _copy_sheet(source_book[name], target)
        finally:
            source_book.close()


def _dispatch_summary(bundle):
    """读取本次运行的设备建模摘要，用于补全明细表设备列。"""
    folder = result_service.output_dir(bundle.root)
    modes = list(bundle.modes)
    if bundle.baseline in modes:
        modes.remove(bundle.baseline)
        modes.insert(0, bundle.baseline)
    for mode in modes:
        path = folder / mode / result_service.DISPATCH_FILE
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
    return {}


def export_excel(root, target=None):
    """导出 Excel 工作簿；返回实际写入路径。"""
    bundle = result_service.load_bundle(root)
    target = Path(target) if target else default_report_path(root, ".xlsx")
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    workbook.properties.creator = "HepesHVAC"
    workbook.properties.title = "运行分析报告"
    workbook.properties.created = datetime.now().replace(microsecond=0)
    workbook.properties.modified = workbook.properties.created

    cover = workbook.active
    _write_cover(cover, bundle)
    _write_kpi(workbook.create_sheet("KPI"), bundle)
    summary = _dispatch_summary(bundle)
    results = [bundle.result(mode) for mode in bundle.modes]
    columns = _report_detail_columns(bundle.root, summary, results)
    for result in results:
        _write_detail(workbook.create_sheet(f"明细_{result.mode}"), result, columns)
    _copy_audit_sheets(workbook, bundle.root)
    for worksheet in workbook.worksheets:
        _apply_report_style(worksheet)
    workbook.save(target)
    return target


def _register_cn_font():
    """注册中文字体；找不到系统字体时回退到 reportlab 内置 CID 字体。"""
    candidates = (
        (r"C:\Windows\Fonts\msyh.ttc", 0),
        (r"C:\Windows\Fonts\simhei.ttf", None),
        (r"C:\Windows\Fonts\simsun.ttc", 0),
    )
    for path, index in candidates:
        if not Path(path).is_file():
            continue
        try:
            if index is None:
                pdfmetrics.registerFont(TTFont(PDF_FONT, path))
            else:
                pdfmetrics.registerFont(TTFont(PDF_FONT, path, subfontIndex=index))
            return PDF_FONT
        except Exception:  # 字体损坏或格式不支持时继续尝试
            continue
    pdfmetrics.registerFont(UnicodeCIDFont(PDF_FALLBACK))
    return PDF_FALLBACK


def _styles(font):
    return {
        "title": ParagraphStyle("title", fontName=font, fontSize=18, leading=24,
                                alignment=1, spaceAfter=10, textColor=colors.HexColor("#1f2937")),
        "h2": ParagraphStyle("h2", fontName=font, fontSize=12, leading=18, spaceBefore=10,
                             spaceAfter=6, textColor=colors.HexColor("#1f6f8b")),
        "body": ParagraphStyle("body", fontName=font, fontSize=9, leading=14),
        "small": ParagraphStyle("small", fontName=font, fontSize=7, leading=10),
        "cell": ParagraphStyle("cell", fontName=font, fontSize=7, leading=9),
    }


def _pdf_table(data, styles, widths=None, align_right=None):
    wrapped = [[Paragraph(escape(str(cell)), styles["cell"]) for cell in row] for row in data]
    table = Table(wrapped, repeatRows=1, colWidths=widths)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f6f8b")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    if align_right:
        for column in align_right:
            table.setStyle(TableStyle([("ALIGN", (column, 1), (column, -1), "RIGHT")]))
    return table


def _clean(values):
    return [float("nan") if value is None else float(value) for value in values]


def _chart_images(bundle, mode, folder):
    """用 matplotlib 生成关键曲线 PNG，供 PDF 嵌入。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    result = bundle.result(mode)
    table = result.schedule
    if table is None or not table.rows:
        return []
    times = table.times()
    if not any(times):
        times = list(range(len(table.rows)))
    series = table.series()
    blank = [None] * len(times)

    def values(key):
        return series.get(key) or blank

    images = []

    def save(fig, name):
        path = folder / f"{mode}_{name}.png"
        fig.savefig(path, dpi=140, bbox_inches="tight", metadata={"Software": None})
        plt.close(fig)
        images.append((path, name))

    # 1. 冷负荷与湿球温度
    fig, axis = plt.subplots(figsize=(8.2, 2.6))
    axis.plot(times, _clean(values("load_kw")), color="#1b6f85", linewidth=1.0)
    axis.set_ylabel("冷负荷（kW）")
    axis2 = axis.twinx()
    axis2.plot(times, _clean(values("wet_bulb_c")), color="#d08a24", linewidth=0.9)
    axis2.set_ylabel("湿球温度（℃）")
    axis.set_title("冷负荷与湿球温度")
    fig.tight_layout()
    save(fig, "负荷与湿球")

    # 2. 功率构成（堆叠面积）
    components = (("chiller_kw", "主机"), ("chw_pump_kw", "冷冻泵"),
                  ("cw_pump_kw", "冷却泵"), ("tower_fan_kw", "塔风机"))
    fig, axis = plt.subplots(figsize=(8.2, 2.8))
    stacks = [_clean(values(key)) for key, _label in components]
    axis.stackplot(times, *stacks, labels=[label for _key, label in components],
                   colors=["#1b6f85", "#5aa2b5", "#d08a24", "#8c8c8c"], alpha=0.9)
    axis.set_ylabel("功率（kW）")
    axis.set_title("逐时段功率构成")
    axis.legend(loc="upper right", fontsize=7, ncol=4)
    fig.tight_layout()
    save(fig, "功率构成")

    # 3. COP
    fig, axis = plt.subplots(figsize=(8.2, 2.4))
    axis.plot(times, _clean(values("group_cop")), color="#2f7d4f", linewidth=1.0)
    axis.set_ylabel("主机组合 COP")
    axis.set_title("主机组合 COP")
    fig.tight_layout()
    save(fig, "COP")

    # 4. 冷冻水与冷却水温度
    fig, axis = plt.subplots(figsize=(8.2, 2.8))
    for key, label, color in (("chw_supply_c", "冷冻水供水", "#1b6f85"),
                              ("chw_return_c", "冷冻水回水", "#5aa2b5"),
                              ("cw_supply_c", "冷却水供水", "#d08a24"),
                              ("cw_return_c", "冷却水回水", "#b03a2e")):
        axis.plot(times, _clean(values(key)), label=label, color=color, linewidth=0.9)
    axis.set_ylabel("温度（℃）")
    axis.set_title("冷冻水与冷却水温度")
    axis.legend(loc="upper right", fontsize=7, ncol=4)
    if isinstance(times[0], datetime):
        axis.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    fig.tight_layout()
    save(fig, "水温")
    return images


def _conclusion(bundle, modes, comparison, baseline):
    rows = [record for record in comparison
            if isinstance(record.get("total_energy_kwh"), (int, float))]
    if not rows:
        return "本次运行没有可用的能耗记录。"
    best = min(rows, key=lambda record: record["total_energy_kwh"])
    baseline_record = next((record for record in rows
                            if record.get("mode") == baseline), None)
    status = result_service.STATUS_LABELS.get(bundle.status, bundle.status)
    lines = [f"本次运行包含 {len(comparison)} 个模式："
             f"{'、'.join(mode_label(mode) for mode in modes)}；状态 {status}。"]
    text = (f"总电耗最低为 {mode_label(best.get('mode'))}（{best['total_energy_kwh']:.2f} kWh）")
    if baseline_record and baseline_record is not best:
        saving = best.get("saving_vs_baseline_pct")
        text += f"，相对 {mode_label(baseline)}（{baseline_record['total_energy_kwh']:.2f} kWh）"
        text += (f"节能 {saving:.2f}%。" if isinstance(saving, (int, float))
                 else "。")
    else:
        text += "。"
    lines.append(text)
    warnings = sum(int(record.get("warning_count") or 0) for record in comparison)
    alerts = sum(int(record.get("capacity_alert_count") or 0) for record in comparison)
    lines.append(f"告警合计 {warnings} 条，超载告警 {alerts} 条。")
    for record in comparison:
        lines.append(f"{mode_label(record.get('mode'))}：有效 {result_service.format_count(record.get('valid_intervals'))}、"
                     f"排除 {result_service.format_count(record.get('excluded_intervals'))}、"
                     f"SCOP {result_service.format_value(record.get('scop'))}、"
                     f"节能率 {result_service.format_value(record.get('saving_vs_baseline_pct'))}%。")
    return "\n".join(lines)


def export_pdf(root, target=None):
    """导出中文 PDF 报告；返回实际写入路径。"""
    bundle = result_service.load_bundle(root)
    modes = [mode for mode in bundle.modes if mode not in ("M1A", "M5")]
    comparison = [record for record in bundle.comparison if record.get("mode") in modes]
    baseline = bundle.baseline if bundle.baseline in modes else (modes[0] if modes else None)
    target = Path(target) if target else default_report_path(root, ".pdf")
    target.parent.mkdir(parents=True, exist_ok=True)
    font = _register_cn_font()
    styles = _styles(font)
    rl_config.invariant = 1

    with tempfile.TemporaryDirectory(prefix="lion_report_") as temp:
        temp_dir = Path(temp)
        chart_mode = baseline
        images = _chart_images(bundle, chart_mode, temp_dir) if chart_mode else []
        story = [
            Paragraph("HepesHVAC 空调冷源能耗仿真 · 运行分析报告", styles["title"]),
            _pdf_table([
                ["字段/field", "内容/content"],
                ["项目/project", _project_name(bundle.root)],
                ["运行时间/run_time", _run_time(bundle.root)],
                ["引擎版本/engine_version", bundle.report.get("version") or "—"],
                ["对比基准/comparison_baseline", baseline or "—"],
                ["运行状态/status", result_service.STATUS_LABELS.get(bundle.status, bundle.status)],
                ["运行模式/modes", "、".join(mode_label(mode) for mode in modes) or "—"],
            ], styles, widths=[5.0 * cm, 12.6 * cm]),
            Paragraph("一、KPI 汇总", styles["h2"]),
        ]
        kpi_columns = [("mode", "模式"), ("status", "状态"), ("total_energy_kwh", "总电耗"),
                       ("scop", "SCOP"), ("saving_vs_baseline_pct", "节能率%"),
                       ("chiller_energy_kwh", "主机"), ("chw_pump_energy_kwh", "冷冻泵"),
                       ("cw_pump_energy_kwh", "冷却泵"), ("tower_fan_energy_kwh", "塔风机"),
                       ("startup_energy_kwh", "其他电耗")]
        kpi_rows = [[label for _key, label in kpi_columns]]
        for record in comparison:
            row = []
            for index, (key, _label) in enumerate(kpi_columns):
                value = record.get(key)
                if key == "status":
                    value = result_service.STATUS_LABELS.get(value, value)
                elif key == "mode":
                    value = mode_label(value)
                elif isinstance(value, (int, float)):
                    value = result_service.format_value(value)
                row.append(value if value is not None else "—")
            kpi_rows.append(row)
        story.append(_pdf_table(kpi_rows, styles,
                                widths=[2.9 * cm, 1.5 * cm] + [1.48 * cm] * 8,
                                align_right=range(2, len(kpi_columns))))
        story.append(Spacer(1, 6))
        story.append(_pdf_table([
            ["模式", "有效时段", "排除时段", "告警", "超载告警", "耗时/s", "对齐电耗/kWh"],
            *[[mode_label(record.get("mode")),
               result_service.format_count(record.get("valid_intervals")),
               result_service.format_count(record.get("excluded_intervals")),
               result_service.format_count(record.get("warning_count")),
               result_service.format_count(record.get("capacity_alert_count")),
               result_service.format_value(record.get("calculation_time_s")),
               result_service.format_value(record.get("aligned_energy_kwh"))]
              for record in comparison],
        ], styles, widths=[2.6 * cm, 2.4 * cm, 2.6 * cm, 2.6 * cm, 2.9 * cm, 2.2 * cm, 3.0 * cm],
            align_right=range(1, 7)))

        if images:
            story.append(PageBreak())
            story.append(Paragraph(escape(f"二、关键曲线（{mode_label(chart_mode)}）"), styles["h2"]))
            for path, name in images:
                story.append(Paragraph(escape(name), styles["body"]))
                story.append(Image(str(path), width=17.0 * cm, height=5.6 * cm))
                story.append(Spacer(1, 4))

        story.append(Paragraph("三、结论", styles["h2"]))
        for line in _conclusion(bundle, modes, comparison, baseline).splitlines():
            story.append(Paragraph(escape(line), styles["body"]))

        def footer(canvas, doc):
            canvas.saveState()
            canvas.setFont(font, 8)
            canvas.drawString(1.6 * cm, 1.0 * cm, "HepesHVAC 空调冷源能耗仿真 · 运行分析报告")
            canvas.drawRightString(A4[0] - 1.6 * cm, 1.0 * cm, f"第 {doc.page} 页")
            canvas.restoreState()

        document = SimpleDocTemplate(str(target), pagesize=A4,
                                     leftMargin=1.6 * cm, rightMargin=1.6 * cm,
                                     topMargin=1.6 * cm, bottomMargin=1.6 * cm,
                                     title="HepesHVAC 运行分析报告", author="HepesHVAC")
        document.build(story, onFirstPage=footer, onLaterPages=footer)
    return target
