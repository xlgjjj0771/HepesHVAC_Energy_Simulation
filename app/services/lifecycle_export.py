"""全生命周期运行费用计算表导出。"""

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


def export_xlsx(data, target):
    """导出按方案分组、按年度展开的生命周期运行费用明细表。"""
    years = int(data["years"])
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "全生命周期运行费用"
    headers = [
        f"全生命期（{years}年）\n运行费用计算\nLifecycle Operating Cost Calculation",
        "主机及输配系统初投资（万元）\nInitial Investment (10k CNY)",
        "主机衰减率（%）\nAnnual Chiller Decay Rate (%)",
        *[f"第{year}年\nYear {year}" for year in range(1, years + 1)],
    ]
    sheet.append(headers)
    sheet.append(["单位", "万元", "%", *(["万元"] * years)])

    header_fill = PatternFill("solid", fgColor="1F4E5F")
    sub_fill = PatternFill("solid", fgColor="D9EAF0")
    thin = Side(style="thin", color="000000")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for row in sheet.iter_rows(min_row=1, max_row=2, max_col=3 + years):
        for cell in row:
            cell.fill = header_fill if cell.row == 1 else sub_fill
            cell.font = Font(name="微软雅黑", size=11, bold=True,
                             color="FFFFFF" if cell.row == 1 else "000000")
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border

    for item in data["systems"]:
        label = item["label"]
        initial = item["initial_investment"]
        decay_percent = item["decay_rate"] * 100
        rows = (
            (label + "\n主机运行费用", initial, decay_percent, item["host_costs"]),
            ("输配系统费用", "", "", item["distribution_costs"]),
            ("主机维保费用", "", "", item["maintenance_costs"]),
            ("逐年累计成本", "", "", item["cumulative_costs"]),
        )
        for name, investment, decay, values in rows:
            sheet.append([name, investment, decay, *values])

    for row in sheet.iter_rows(min_row=3, max_col=3 + years):
        for cell in row:
            cell.border = border
            cell.font = Font(name="微软雅黑", size=11)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if isinstance(cell.value, (int, float)):
                cell.number_format = "0.00"

    sheet.freeze_panes = "D3"
    widths = {1: 30, 2: 22, 3: 16}
    for column, width in widths.items():
        sheet.column_dimensions[get_column_letter(column)].width = width
    for column in range(4, 4 + years):
        sheet.column_dimensions[get_column_letter(column)].width = 12
    sheet.row_dimensions[1].height = 76.5
    sheet.row_dimensions[2].height = 24.75
    for row in range(3, sheet.max_row + 1):
        sheet.row_dimensions[row].height = 33 if (row - 3) % 4 == 0 else 16.5
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(target)
    return target
