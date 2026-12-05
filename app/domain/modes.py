"""控制模式代码与对外名称。

引擎以 `M0/M1/M2/M3/M4` 作为模式代码（配置、结果文件名、审核表模式列均用代码），
界面、报表与文档统一显示这里的中文名称。
"""

MODE_ORDER = ("M0", "M1", "M2", "M3", "M4")
MODE_LABELS = {
    "M0": "人工开机",
    "M1": "变频自动",
    "M2": "基础群控",
    "M3": "组合优化",
    "M4": "全局寻优",
}
MODE_TABLE = tuple((code, MODE_LABELS[code]) for code in MODE_ORDER)


def mode_label(mode):
    """模式代码 → 对外名称；未知代码原样返回。"""
    return MODE_LABELS.get(mode, mode or "")
