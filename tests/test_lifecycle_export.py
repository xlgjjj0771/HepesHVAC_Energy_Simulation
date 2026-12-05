from openpyxl import load_workbook

from app.services.lifecycle_export import export_xlsx


def test_export_xlsx_writes_yearly_operating_cost_rows(tmp_path):
    target = tmp_path / "全生命周期运行费用计算表.xlsx"
    export_xlsx({
        "years": 2,
        "systems": [{
            "label": "M0 人工开机",
            "initial_investment": 10,
            "decay_rate": 0,
            "host_costs": [2, 2],
            "distribution_costs": [1, 1],
            "maintenance_costs": [0.5, 0.5],
            "cumulative_costs": [13.5, 17],
        }],
    }, target)

    sheet = load_workbook(target, data_only=True).active
    assert sheet.title == "全生命周期运行费用"
    assert str(sheet.cell(1, 1).value).startswith("全生命期（2年）\n运行费用计算")
    assert [sheet.cell(2, column).value for column in range(1, 6)] == [
        "单位", "万元", "%", "万元", "万元"]
    assert sheet.cell(3, 1).value == "M0 人工开机\n主机运行费用"
    assert sheet.cell(3, 4).value == 2
    assert sheet.cell(6, 4).value == 13.5
    assert sheet.freeze_panes == "D3"
    assert sheet.row_dimensions[1].height == 76.5
    assert sheet.row_dimensions[2].height == 24.75
    assert sheet.row_dimensions[3].height == 33
    assert sheet.row_dimensions[4].height == 16.5
    assert sheet.column_dimensions["A"].width == 30
    assert sheet.column_dimensions["B"].width == 22
    assert sheet.column_dimensions["C"].width == 16
    assert sheet.column_dimensions["D"].width == 12
    assert sheet.cell(1, 1).fill.fgColor.rgb == "001F4E5F"
    assert sheet.cell(2, 1).fill.fgColor.rgb == "00D9EAF0"
    assert sheet.cell(1, 1).font.name == "微软雅黑"
    assert sheet.cell(1, 1).font.sz == 11
    assert sheet.cell(3, 4).number_format == "0.00"
    assert sheet.cell(3, 4).alignment.horizontal == "center"
    assert sheet.cell(3, 4).border.left.style == "thin"
