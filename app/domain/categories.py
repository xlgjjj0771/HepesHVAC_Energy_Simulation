"""设备分类树，以及与引擎参数取值的映射。"""

KIND_LABELS = {
    "chiller": "主机",
    "chw_pump": "冷冻水泵",
    "cw_pump": "冷却水泵",
    "tower": "冷却塔",
    "terminal": "末端冷负荷",
}

ID_PREFIX = {
    "chiller": "CH",
    "chw_pump": "CHWP",
    "cw_pump": "CWP",
    "tower": "CT",
    "terminal": "LOAD",
}

CHILLER_TREE = {
    "水冷": {"定频": ["螺杆", "离心"], "变频": ["螺杆", "离心", "悬浮"]},
    "风冷": {"定频": ["螺杆", "离心", "悬浮"], "变频": ["螺杆", "离心", "悬浮"]},
    "蒸发冷": {"定频": ["螺杆", "离心", "悬浮"], "变频": ["螺杆", "离心", "悬浮"]},
    "水地源": {"定频": ["螺杆", "离心", "悬浮"], "变频": ["螺杆", "离心", "悬浮"]},
}

PUMP_TREE = ["立式", "卧式"]
TOWER_TREE = {"开式": ["逆流", "横流"], "闭式": ["逆流", "横流"]}

# 引擎 A 级系数表只覆盖水冷机型；其余类别仅作分类与库管理。
ENGINE_CHILLER_TYPE = {
    ("水冷", "定频", "螺杆"): "水冷定频螺杆",
    ("水冷", "定频", "离心"): "水冷定频离心",
    ("水冷", "定频", "悬浮"): "水冷磁悬浮（定频、变频共用）",
    ("水冷", "变频", "螺杆"): "水冷变频螺杆",
    ("水冷", "变频", "离心"): "水冷变频离心",
    ("水冷", "变频", "悬浮"): "水冷磁悬浮（定频、变频共用）",
}

CALCULABLE_FIRST_LEVEL = {"水冷"}


def split_path(category_path):
    return [part for part in str(category_path or "").split("|") if part]


def is_calculable(kind, category_path):
    """只有水冷冷水机组参与建模计算；泵与塔的分类仅作管理维度。"""
    if kind != "chiller":
        return True
    parts = split_path(category_path)
    return len(parts) == 3 and parts[0] in CALCULABLE_FIRST_LEVEL and tuple(parts) in ENGINE_CHILLER_TYPE


def engine_chiller_type(category_path):
    parts = split_path(category_path)
    key = tuple(parts)
    if key not in ENGINE_CHILLER_TYPE:
        raise ValueError(f"冷水机组分类 {category_path!r} 暂不支持计算")
    return ENGINE_CHILLER_TYPE[key]


def tree_for(kind):
    if kind == "chiller":
        return CHILLER_TREE
    if kind == "chw_pump" or kind == "cw_pump":
        return PUMP_TREE
    if kind == "tower":
        return TOWER_TREE
    raise ValueError(f"未知设备类别：{kind}")
