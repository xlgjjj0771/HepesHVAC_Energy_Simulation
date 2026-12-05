"""Excel 导出的统一美化样式。

与“机房配置审核表”保持一致：微软雅黑、单元格垂直居中，表头深蓝绿 1F4E5F、
填写值浅黄 FFF2CC、细边框 BFBFBF、说明文字灰色 666666。
"""

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

FONT_NAME = "微软雅黑"
HEADER_FILL = PatternFill("solid", fgColor="1F4E5F")
HEADER_FONT = Font(name=FONT_NAME, bold=True, color="FFFFFF")
INPUT_FILL = PatternFill("solid", fgColor="FFF2CC")
NOTE_FONT = Font(name=FONT_NAME, color="666666", size=9)
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def normalize_color(value, fallback=None):
    """把 openpyxl 颜色值规范为 8 位 ARGB 字符串；无法识别时返回 fallback。"""
    if not value:
        return fallback
    text = str(value).lstrip("#")
    if len(text) == 8:
        return ("FF" + text[2:]) if text[:2].lower() in ("00", "ff") else text.upper()
    if len(text) == 6:
        return "FF" + text.upper()
    return fallback


def style_header(cell):
    """表头单元格：深蓝绿底白字、居中换行、细边框。"""
    cell.fill = HEADER_FILL
    cell.font = HEADER_FONT
    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    cell.border = BORDER


def apply_sheet_style(worksheet):
    """统一整个 sheet：微软雅黑、垂直居中；保留填充色、字号、粗体与水平对齐。"""
    for row in worksheet.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            font = cell.font
            color = normalize_color(font.color.rgb if font and font.color else None, "FF000000")
            cell.font = Font(name=FONT_NAME,
                             size=(font.size if font and font.size else None),
                             bold=bool(font and font.bold), color=color)
            fill_color = None
            if cell.fill and cell.fill.patternType:
                fill_color = normalize_color(cell.fill.fgColor.rgb if cell.fill.fgColor else None)
            if fill_color:
                cell.fill = PatternFill("solid", fgColor=fill_color)
            alignment = cell.alignment if cell.alignment else Alignment()
            cell.alignment = Alignment(horizontal=alignment.horizontal,
                                       vertical="center", wrap_text=alignment.wrap_text)
            cell.border = BORDER