"""运行结果读取：把引擎输出统一成 KPI、时序与逐时段明细。

唯一数据入口。所有数值直接读 `output/mode_comparison.json`、
`output/<mode>/dispatch_result.json` 与 `dispatch_schedule_*.csv`，
界面与报告层不得自行重算能耗或 SCOP。
"""

import csv
import json
import shutil
from datetime import datetime
from pathlib import Path

from app.domain.modes import MODE_ORDER, mode_label
from app.services import engine_adapter  # noqa: F401  引入后引擎包位于 sys.path


OUTPUT_DIRNAME = "output"
REPORT_DIRNAME = "reports"
COMPARISON_FILE = "mode_comparison.json"
DISPATCH_FILE = "dispatch_result.json"
STATUS_LABELS = {"complete": "完成", "partial": "部分完成", "incomplete": "未完成",
                 "cancelled": "已取消", "failed": "失败", "rejected": "已拒绝（C 级未确认）"}
_NULL_TOKENS = {"", "null", "none", "nan", "n/a", "-", "—"}

# 曲线与明细共用的核心列（CSV 英文列名 → 中文名）。
DETAIL_COLUMNS = (
    ("time", "时间"), ("load_kw", "冷负荷（kW）"),
    ("dry_bulb_c", "干球温度（℃）"), ("wet_bulb_c", "湿球温度（℃）"),
    ("chillers", "运行主机"), ("duty", "占空比"),
    ("chw_supply_c", "冷冻水供水（℃）"), ("chw_return_c", "冷冻水回水（℃）"),
    ("cw_supply_c", "冷却水供水（℃）"), ("cw_return_c", "冷却水回水（℃）"),
    ("chiller_kw", "主机功率（kW）"), ("chw_pump_kw", "冷冻泵功率（kW）"),
    ("cw_pump_kw", "冷却泵功率（kW）"), ("tower_fan_kw", "塔风机功率（kW）"),
    ("interval_energy_kwh", "时段电耗（kWh）"), ("startup_energy_kwh", "其他电耗（kWh）"),
    ("group_cop", "主机组合COP"),
)

SERIES_KEYS = ("load_kw", "wet_bulb_c", "dry_bulb_c", "chiller_kw", "chw_pump_kw", "cw_pump_kw",
               "tower_fan_kw", "interval_energy_kwh", "group_cop", "chw_supply_c",
               "chw_return_c", "chw_terminal_return_c", "cw_supply_c", "cw_return_c",
               "system_cop")

DETAIL_NUMERIC = frozenset((
    "load_kw", "dry_bulb_c", "wet_bulb_c", "duty", "chw_supply_c", "chw_return_c",
    "cw_supply_c", "cw_return_c", "chiller_kw", "chw_pump_kw", "cw_pump_kw",
    "tower_fan_kw", "interval_energy_kwh", "startup_energy_kwh", "group_cop",
))

# 方案展示页“当月时段明细展示区”模板列（《方案展示界面明细表修改261104.csv》）。
SHOW_DETAIL_COLUMNS = (
    ("time", "时间"), ("load_kw", "冷负荷（kW）"),
    ("dry_bulb_c", "干球温度（℃）"), ("wet_bulb_c", "湿球温度（℃）"),
    ("chillers", "运行主机"), ("chw_flow", "冷冻水流量(CMH)"),
    ("chw_supply_c", "冷冻水供水温度（℃）"), ("chw_return_c", "冷冻水回水温度（℃）"),
    ("cw_flow", "冷却水流量(CMH)"), ("cw_supply_c", "冷却水供水温度（℃）"),
    ("cw_return_c", "冷却水回水温度（℃）"),
    ("ch1_plr", "CH-01主机PLR（%）"), ("ch2_plr", "CH-02主机PLR（%）"),
    ("ch3_plr", "CH-03主机PLR（%）"), ("chiller_kw", "主机总功率（kW）"),
    ("chw1_freq", "CHWP-01冷冻泵频率（Hz）"), ("chw2_freq", "CHWP-02冷冻泵频率（Hz）"),
    ("chw3_freq", "CHWP-03冷冻泵频率（Hz）"), ("chw_pump_kw", "冷冻泵总功率（kW）"),
    ("cwf1_freq", "CWP-01冷却泵频率（Hz）"), ("cwf2_freq", "CWP-02冷却泵频率（Hz）"),
    ("cwf3_freq", "CWP-03冷却泵频率（Hz）"), ("cw_pump_kw", "冷却泵总功率（kW）"),
    ("t1_freq", "CT-01塔风机频率（Hz）"), ("t2_freq", "CT-02塔风机频率（Hz）"),
    ("t3_freq", "CT-03塔风机频率（Hz）"), ("tower_fan_kw", "塔风机总功率（kW）"),
    ("startup_energy_kwh", "其他电耗（kWh）"), ("interval_energy_kwh", "时段总电耗（kWh）"),
    ("system_cop", "系统SCOP"),
)

# 运行分析报告“各模式_明细表”系统级列（《运行分析报告中的明细表修改261104.csv》）。
# 设备级列（主机/冷冻泵/冷却泵/塔风机）按工程实际设备清单动态生成，键使用设备 ID。
_REPORT_SYSTEM_COLUMNS = (
    ("time", "时间/time"), ("load_kw", "冷负荷（kW）/load_kw"),
    ("dry_bulb_c", "干球温度（℃）/dry_bulb_c"), ("wet_bulb_c", "湿球温度（℃）/wet_bulb_c"),
    ("chillers", "运行主机/chillers"), ("duty", "占空比/duty"),
    ("chw_flow", "冷冻水流量(CMH)/chw_flow"),
    ("chw_supply_c", "冷冻水供水温度（℃）/chw_supply_c"),
    ("chw_return_c", "冷冻水回水温度（℃）/chw_return_c"),
    ("chw_bypass_m3h", "冷冻水旁通流量(CMH)/chw_bypass_m3h"),
    ("cw_flow", "冷却水流量(CMH)/cw_flow"),
    ("cw_supply_c", "冷却水供水温度（℃）/cw_supply_c"),
    ("cw_return_c", "冷却水回水温度（℃）/cw_return_c"),
)

def report_detail_columns(chillers, chw_pumps, cw_pumps, towers):
    """按工程设备清单生成“各模式_明细表”列。

    chillers/chw_pumps/cw_pumps/towers 为各设备 ID 列表（按 ID 排序），
    设备级列的键为 `{设备ID}_plr/_freq/_power_kw`，标题以实际设备 ID 命名。
    """
    columns = list(_REPORT_SYSTEM_COLUMNS)
    for identifier in chillers:
        columns.append((f"{identifier}_plr", f"{identifier}主机PLR（%）"))
        columns.append((f"{identifier}_power_kw", f"{identifier}主机功率（kW）/chiller_kw"))
    columns.append(("chiller_kw", "主机总功率（kW）/chiller_kw"))
    for identifier in chw_pumps:
        columns.append((f"{identifier}_freq", f"{identifier}冷冻泵频率（Hz）"))
        columns.append((f"{identifier}_power_kw", f"{identifier}冷冻泵功率（kW）/cw_pump_kw"))
    columns.append(("chw_pump_kw", "冷冻泵总功率（kW）/chw_pump_kw"))
    for identifier in cw_pumps:
        columns.append((f"{identifier}_freq", f"{identifier}冷却泵频率（Hz）"))
        columns.append((f"{identifier}_power_kw", f"{identifier}冷却泵功率（kW）/cw_pump_kw"))
    columns.append(("cw_pump_kw", "冷却泵总功率（kW）/cw_pump_kw"))
    for identifier in towers:
        columns.append((f"{identifier}_freq", f"{identifier}塔风机频率（Hz）"))
        columns.append((f"{identifier}_power_kw", f"{identifier}塔风机功率tower_fan_kw"))
    columns.append(("tower_fan_kw", "塔风机总功率（kW）/tower_fan_kw"))
    columns.extend((
        ("startup_energy_kwh", "其他电耗（kWh）/startup_energy_kwh"),
        ("interval_energy_kwh", "时段总电耗（kWh）/interval_energy_kwh"),
        ("group_cop", "主机组合COP/group_cop"),
        ("system_cop", "系统SCOP/system_cop"),
    ))
    return tuple(columns)


def detail_device_ids(rows):
    """扫描调度行，收集各类设备 ID 并集（按 ID 排序）。

    主机工况每行含全部设备；泵/塔在停机时段工况为空，需跨行取并集。
    """
    collected = (set(), set(), set(), set())
    stores = ("chiller_settings", "chw_pump_settings", "cw_pump_settings", "tower_settings")
    for row in rows:
        for target, store in zip(collected, stores):
            target.update(_device_settings(row, store))
    return tuple(tuple(sorted(targets)) for targets in collected)

COMPARISON_COLUMNS = (
    ("mode", "模式代码"), ("mode_name", "控制模式"), ("status", "状态"),
    ("served_cooling_kwh", "总冷负荷（kWh）"), ("total_energy_kwh", "总电耗（kWh）"),
    ("scop", "SCOP"),
    ("saving_vs_baseline_pct", "相对M0节能率（%）"),
    ("chiller_energy_kwh", "主机（kWh）"), ("chw_pump_energy_kwh", "冷冻泵（kWh）"),
    ("cw_pump_energy_kwh", "冷却泵（kWh）"), ("tower_fan_energy_kwh", "塔风机（kWh）"),
    ("startup_energy_kwh", "其他电耗（kWh）"),
    ("valid_intervals", "有效时段"), ("excluded_intervals", "排除时段"),
    ("aligned_intervals", "对齐时段"), ("aligned_energy_kwh", "对齐电耗（kWh）"),
    ("aligned_baseline_energy_kwh", "M0对齐电耗（kWh）"),
    ("warning_count", "告警"), ("capacity_alert_count", "超载告警"),
    ("calculation_time_s", "耗时（s）"),
)

COMPARISON_NUMERIC = frozenset(key for key, _label in COMPARISON_COLUMNS
                               if key not in ("mode", "mode_name", "status"))


class ResultError(Exception):
    """没有可读的运行结果。"""


def output_dir(root):
    return Path(root) / OUTPUT_DIRNAME


def report_dir(root):
    return output_dir(root) / REPORT_DIRNAME


def comparison_path(root):
    return output_dir(root) / COMPARISON_FILE


def has_results(root):
    return bool(root) and comparison_path(root).is_file()


PENDING_MARKER = ".pending_unsaved_results"
BACKUP_DIRNAME = ".output_saved"


def pending_marker_path(root):
    return output_dir(root) / PENDING_MARKER


def backup_dir(root):
    return Path(root) / BACKUP_DIRNAME


def _saved_project_mtime(root):
    from app.services import project_store
    try:
        return project_store.find_project_file(root).stat().st_mtime_ns
    except OSError:
        return None


def mark_results_pending(root):
    """未保存结果的事务标记；同一事务不更新原保存时间。"""
    if root is None:
        return False
    try:
        output_dir(root).mkdir(parents=True, exist_ok=True)
        marker = pending_marker_path(root)
        if not marker.is_file():
            marker.write_text(json.dumps({"saved_project_mtime_ns": _saved_project_mtime(root)}),
                              encoding="utf-8")
        return True
    except OSError:
        return False


def clear_results_pending(root):
    if root is None:
        return
    try:
        pending_marker_path(root).unlink()
    except OSError:
        pass


def backup_results(root):
    """保护本事务开始前的已保存结果；无事务标记的老备份不再有恢复权限。"""
    if root is None:
        return False
    output = output_dir(root)
    backup = backup_dir(root)
    if pending_marker_path(root).is_file():
        return True
    try:
        if backup.is_dir():
            shutil.rmtree(backup)
        if output.is_dir():
            shutil.copytree(output, backup)
        return True
    except OSError:
        # 备份未成功则不能启动可能替换当前有效输出的计算。
        return False


def prepare_unsaved_results(root):
    return backup_results(root) and mark_results_pending(root)


def _pending_results_saved_after(root, marker):
    # 保存已成功但进程在清理标记前退出：以已落盘工程为准。
    current_mtime = _saved_project_mtime(root)
    try:
        value = json.loads(marker.read_text(encoding="utf-8"))
        prior_mtime = value.get("saved_project_mtime_ns") if isinstance(value, dict) else None
        saved_after = (current_mtime is not None and prior_mtime is not None
                       and current_mtime != prior_mtime)
    except (OSError, ValueError):
        # 兼容旧的纯文本标记，不改动历史指纹。
        try:
            saved_after = (current_mtime is not None and current_mtime > marker.stat().st_mtime_ns)
        except OSError:
            saved_after = False
    return saved_after


def saved_output_dir(root):
    """只读定位已保存版本的结果；管理列表复制不触发原工程恢复。"""
    marker = pending_marker_path(root)
    if marker.is_file() and not _pending_results_saved_after(root, marker):
        return backup_dir(root)
    return output_dir(root)


def restore_saved_results(root):
    """只在确有未保存事务时恢复该事务开始前的结果。"""
    if root is None:
        return
    marker = pending_marker_path(root)
    if not marker.is_file():
        return  # 孤立旧备份不允许覆盖当前工程的有效结果。
    if _pending_results_saved_after(root, marker):
        clear_results_pending(root)
        drop_saved_results(root)
        return
    output = output_dir(root)
    backup = backup_dir(root)
    if backup.is_dir():
        shutil.rmtree(output, ignore_errors=True)
        try:
            backup.rename(output)
        except OSError:
            shutil.copytree(backup, output, dirs_exist_ok=True)
            shutil.rmtree(backup, ignore_errors=True)
        return
    shutil.rmtree(output, ignore_errors=True)


def drop_saved_results(root):
    """保存工程后删除旧结果备份，新计算结果成为已保存结果。"""
    if root is not None:
        shutil.rmtree(backup_dir(root), ignore_errors=True)


def format_value(value):
    """数值格式化：|x|≥1 保留 2 位小数，0<|x|<1 保留 2 位有效数字。"""
    if value is None or isinstance(value, bool):
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == 0:
        return "0.00"
    return f"{number:.2f}" if abs(number) >= 1 else f"{number:.2g}"


def format_count(value):
    if value is None:
        return "—"
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return str(value)


def numeric(value):
    """CSV 单元格转 float；空值、null 返回 None。"""
    text = str(value).strip()
    if text.lower() in _NULL_TOKENS:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_time(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def normalize_temperature_label(label):
    """将 V0.22.112 的调度表与审核表标签转回水系统术语。"""
    for new, old in (
        ("蒸发器出水温度控制方式", "冷冻水出水温度控制方式"),
        ("固定蒸发器出水温度", "固定冷冻水出水温度"),
        ("超负荷蒸发器出水目标", "超负荷供水目标"),
        ("冷凝器进水温度下限", "冷却水进主机温度下限"),
        ("冷凝器进水温度上限", "冷却水进主机温度上限"),
        ("冷凝器进水目标温度", "冷却水进主机目标温度"),
        ("冷凝器进水温度偏差", "冷却水进主机温度偏差"),
        ("冷凝器进水温度控制状态", "冷却水进主机温度控制状态"),
        ("蒸发器出水", "冷冻水供水"),
        ("蒸发器进水", "冷冻水进主机混合回水"),
        ("冷凝器进水", "冷却水供水"),
        ("冷凝器出水", "冷却水回水"),
    ):
        label = label.replace(new, old)
    return label


def _split_label(header):
    parts = str(header).split("/", 1)
    if len(parts) == 2:
        return normalize_temperature_label(parts[0].strip()), parts[1].strip()
    return normalize_temperature_label(str(header).strip()), str(header).strip()


class ScheduleTable:
    """一份 `dispatch_schedule` CSV：双语表头 + 原始字符串行。"""

    def __init__(self, path, labels, headers, rows):
        self.path = Path(path)
        self.labels = labels          # [(中文, 英文)]
        self.headers = headers        # 原始表头
        self.rows = rows              # list[dict]，键为英文列名
        self.keys = {english for _cn, english in labels}
        self._times_cache = None
        self._series_cache = None

    def column(self, key):
        """按英文列名取数值列；空值保留 None。"""
        return [numeric(row.get(key)) for row in self.rows]

    def text(self, key):
        return [row.get(key) or "" for row in self.rows]

    def times(self):
        if self._times_cache is None:
            self._times_cache = [parse_time(row.get("time")) for row in self.rows]
        return self._times_cache

    def series(self):
        if self._series_cache is None:
            result = {key: self.column(key) for key in SERIES_KEYS if key in self.keys}
            if "system_cop" not in result:
                result["system_cop"] = [detail_cells(row)["system_cop"] for row in self.rows]
            self._series_cache = result
        return self._series_cache

    def __len__(self):
        return len(self.rows)


def read_schedule(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        headers = next(reader, [])
        labels = [_split_label(header) for header in headers]
        keys = [english for _cn, english in labels]
        rows = []
        for values in reader:
            values = list(values) + [""] * (len(keys) - len(values))
            rows.append(dict(zip(keys, values)))
    return ScheduleTable(path, labels, headers, rows)


def _schedule_path(root, mode, version=None):
    folder = output_dir(root) / mode
    candidates = [path for path in folder.glob("dispatch_schedule_*.csv") if path.is_file()]
    if version:
        expected = f"dispatch_schedule_{version}_{mode}.csv"
        for candidate in candidates:
            if candidate.name == expected:
                return candidate
    # 运行版本会升级，现有引擎仍沿用 V11.11 / V11.13 的调度文件名。
    file_version = "V11.11"
    current = f"dispatch_schedule_{file_version}_{mode}.csv"
    for candidate in candidates:
        if candidate.name == current:
            return candidate
    return max(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name), default=None)


def _kpi_from_summary(summary):
    """缺少 comparison 行时，用 dispatch_result.json 的汇总字段兜底。"""
    kinds = summary.get("energy_by_equipment_kind") or {}
    warnings = summary.get("warnings") or []
    alerts = summary.get("alerts") or []
    return {
        "mode": summary.get("mode"),
        "mode_name": mode_label(summary.get("mode")),
        "status": summary.get("status"),
        "valid_intervals": summary.get("valid_intervals"),
        "excluded_intervals": summary.get("excluded_intervals"),
        "served_cooling_kwh": summary.get("served_cooling_kwh"),
        "chiller_energy_kwh": kinds.get("chiller"),
        "chw_pump_energy_kwh": kinds.get("chw_pump"),
        "cw_pump_energy_kwh": kinds.get("cw_pump"),
        "tower_fan_energy_kwh": kinds.get("tower_fan"),
        "startup_energy_kwh": summary.get("startup_energy_kwh"),
        "total_energy_kwh": summary.get("total_energy_kwh"),
        "scop": summary.get("scop"),
        "saving_vs_baseline_pct": None,
        "aligned_intervals": None,
        "aligned_energy_kwh": None,
        "aligned_baseline_energy_kwh": None,
        "warning_count": len(warnings),
        "capacity_alert_count": len(alerts),
        "calculation_time_s": summary.get("calculation_time_s"),
        "input_issues": summary.get("input_issues"),
        "first_warning": warnings[0].get("message") if warnings else None,
    }


class ModeResult:
    """单个模式的 KPI 与（按需加载的）逐时段明细。"""

    def __init__(self, root, mode, kpi, version=None):
        self.root = Path(root)
        self.mode = mode
        self.kpi = dict(kpi)
        self._version = version
        self._schedule = None
        self._schedule_loaded = False
        self._warnings = None

    @property
    def status(self):
        return self.kpi.get("status") or "unknown"

    @property
    def status_label(self):
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def warnings(self):
        """本模式 `dispatch_result.json` 的告警列表（含分级失效环节 diagnosis）。

        按需读取；此时序 CSV 不含诊断字段，原因文本唯一来源是该文件的 warnings。
        """
        if self._warnings is None:
            path = output_dir(self.root) / self.mode / DISPATCH_FILE
            items = []
            if path.is_file():
                try:
                    items = list(json.loads(path.read_text(encoding="utf-8")).get("warnings") or [])
                except (OSError, ValueError):
                    items = []
            self._warnings = items
        return self._warnings

    @property
    def schedule(self):
        """首次访问时读取 CSV；无文件返回 None。"""
        if not self._schedule_loaded:
            path = _schedule_path(self.root, self.mode, self._version)
            self._schedule = read_schedule(path) if path else None
            if (self._schedule is not None and
                    self.kpi.get("served_cooling_kwh") in (None, "")):
                self.kpi["served_cooling_kwh"] = csv_sum_cooling(self._schedule)
            self._schedule_loaded = True
        return self._schedule

    def series(self):
        table = self.schedule
        return table.series() if table is not None else {}

    def times(self):
        table = self.schedule
        return table.times() if table is not None else []


class ResultBundle:
    """一次运行的全部模式结果。"""

    def __init__(self, root, report):
        self.root = Path(root)
        self.report = report
        self.baseline = report.get("comparison_baseline") or "M0"
        self._results = {}

    @property
    def comparison(self):
        return list(self.report.get("comparison") or [])

    @property
    def modes(self):
        known = {record.get("mode") for record in self.comparison}
        ordered = [mode for mode in MODE_ORDER if mode in known]
        ordered += [record.get("mode") for record in self.comparison
                    if record.get("mode") not in ordered]
        return ordered

    @property
    def status(self):
        return self.report.get("status") or "unknown"

    def result(self, mode):
        if mode not in self._results:
            record = next((item for item in self.comparison
                           if item.get("mode") == mode), None)
            if record is None:
                raise ResultError(f"模式 {mode_label(mode)} 不在本次运行结果中")
            self._results[mode] = ModeResult(self.root, mode, record, self.report.get("version"))
        return self._results[mode]

    def result_from_summary(self, mode):
        """comparison 缺该模式时，从 dispatch_result.json 生成 KPI。"""
        path = output_dir(self.root) / mode / DISPATCH_FILE
        if not path.is_file():
            raise ResultError(f"找不到模式 {mode_label(mode)} 的结果文件：{path}")
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ResultError(f"读取 {path.name} 失败：{exc}") from exc
        return ModeResult(self.root, mode, _kpi_from_summary(summary), summary.get("version"))


def load_bundle(root):
    """读取 `output/mode_comparison.json`；不存在或为空时抛 ResultError。"""
    root = Path(root)
    path = comparison_path(root)
    if not path.is_file():
        raise ResultError(f"尚未找到计算结果：{path}")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResultError(f"读取模式对比结果失败：{exc}") from exc
    if not report.get("comparison"):
        raise ResultError("模式对比结果中没有可展示的模式记录")
    baseline_mode = report.get("comparison_baseline") or "M0"
    baseline_record = next((item for item in report["comparison"]
                            if item.get("mode") == baseline_mode), None)
    baseline_scop = numeric(baseline_record.get("scop")) if baseline_record else None
    for record in report["comparison"]:
        record.setdefault("aligned_baseline_energy_kwh", record.get("aligned_m0_energy_kwh"))
        mode_scop = numeric(record.get("scop"))
        record["saving_vs_baseline_pct"] = (
            100 * (mode_scop - baseline_scop) / baseline_scop
            if baseline_scop and mode_scop is not None else None)
        # 名称统一按模式代码取当前命名，旧结果文件里的历史名称也一并覆盖。
        record["mode_name"] = mode_label(record.get("mode"))
    return ResultBundle(root, report)


def load_historical_bundle(manifest):
    """读取可导入的历史结果包。

    ``manifest`` 为历史工程中的任意 JSON 文件；工程根目录下的各模式
    ``dispatch_schedule_*.csv`` 作为逐时曲线的必要证据，必须与汇总文件一起存在。
    """
    manifest = Path(manifest)
    if manifest.suffix.lower() != ".json":
        raise ResultError("请选择历史工程中的 JSON 文件")
    try:
        json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResultError(f"读取历史 JSON 文件失败：{exc}") from exc
    root = manifest.parent.parent if manifest.parent.name == OUTPUT_DIRNAME else manifest.parent
    bundle = load_bundle(root)
    missing = [mode for mode in bundle.modes
               if _schedule_path(root, mode, bundle.report.get("version")) is None]
    if missing:
        labels = "、".join(mode_label(mode) for mode in missing)
        raise ResultError(f"历史结果包不完整：缺少 {labels} 的 dispatch_schedule_*.csv")
    return bundle


def csv_sum_energy(table):
    """逐时段电耗合计；用于与 KPI 对齐校验。"""
    return sum(value for value in table.column("interval_energy_kwh") if value is not None)


def csv_sum_cooling(table):
    """逐时段累计总冷负荷：Σ(load_kw × hours)。"""
    return sum((load or 0.0) * (hours or 0.0)
               for load, hours in zip(table.column("load_kw"), table.column("hours")))


# 分项能耗：键、功率列名、显示名称（与引擎 energy_by_equipment_kind 口径一致）。
BREAKDOWN_ITEMS = (("chiller", "chiller_kw", "主机"),
                   ("chw_pump", "chw_pump_kw", "冷冻泵"),
                   ("cw_pump", "cw_pump_kw", "冷却泵"),
                   ("tower_fan", "tower_fan_kw", "冷却塔"))


def daily_totals(table):
    """按日聚合：日制冷量 Σ(load_kw×hours)、日耗电量 Σ(interval_energy_kwh)、日 SCOP。"""
    totals = {}
    for stamp, load, hours, energy in zip(table.times(), table.column("load_kw"),
                                          table.column("hours"),
                                          table.column("interval_energy_kwh")):
        if stamp is None:
            continue
        item = totals.setdefault(stamp.date(), {"cooling_kwh": 0.0, "energy_kwh": 0.0})
        item["cooling_kwh"] += (load or 0.0) * (hours or 0.0)
        item["energy_kwh"] += energy or 0.0
    for item in totals.values():
        energy = item["energy_kwh"]
        item["scop"] = item["cooling_kwh"] / energy if energy else 0.0
    return totals


def month_breakdown(table, year, month):
    """按月汇总分项能耗（功率×占空比×时长）与其他电耗；缺测时段不计入。"""
    result = {key: 0.0 for key, _column, _label in BREAKDOWN_ITEMS}
    result["startup"] = 0.0
    hours = table.column("hours")
    duty = table.column("duty")
    columns = {key: table.column(column) for key, column, _label in BREAKDOWN_ITEMS}
    startup = table.column("startup_energy_kwh")
    for index, stamp in enumerate(table.times()):
        if stamp is None or stamp.year != year or stamp.month != month:
            continue
        span = hours[index] or 0.0
        ratio = duty[index] or 0.0
        for key, _column, _label in BREAKDOWN_ITEMS:
            result[key] += (columns[key][index] or 0.0) * ratio * span
        result["startup"] += startup[index] or 0.0
    return result


def daily_series(table, day):
    """指定日期的逐时曲线：各分项能耗（功率×占空比×时长）、总电耗与 SCOP。

    day 为 datetime.date；该日无任何时段时返回 None。各列表按小时升序对齐，
    "hours" 为时间点（小时，含分钟小数），缺失值以 None 保留。
    """
    rows = [(index, stamp) for index, stamp in enumerate(table.times())
            if stamp is not None and stamp.date() == day]
    if not rows:
        return None
    hours = table.column("hours")
    duty = table.column("duty")
    load = table.column("load_kw")
    energy = table.column("interval_energy_kwh")
    columns = {key: table.column(column) for key, column, _label in BREAKDOWN_ITEMS}
    series = {"hours": [], "total": [], "scop": []}
    series.update({key: [] for key, _column, _label in BREAKDOWN_ITEMS})
    for index, stamp in rows:
        span = hours[index] or 0.0
        ratio = duty[index] or 0.0
        series["hours"].append(stamp.hour + stamp.minute / 60)
        for key, _column, _label in BREAKDOWN_ITEMS:
            series[key].append((columns[key][index] or 0.0) * ratio * span)
        total = energy[index]
        series["total"].append(total)
        series["scop"].append((load[index] or 0.0) * span / total if total else None)
    return series


def cumulative_to(table, year, month, day):
    """全年 1 月 1 日至指定日期的累计制冷量、主机电耗与系统总电耗，以及对应 COP。

    口径与引擎汇总值一致：被排除的时段（CSV 中无 interval_energy_kwh）不计入；
    “低负荷仅水泵运行”时段只计电耗、不计供冷量。
    """
    hours = table.column("hours")
    duty = table.column("duty")
    load = table.column("load_kw")
    chiller = table.column("chiller_kw")
    energy = table.column("interval_energy_kwh")
    flags = table.text("flags")
    cooling = chiller_energy = total_energy = 0.0
    found = False
    for index, stamp in enumerate(table.times()):
        if (stamp is None or stamp.year != year
                or (stamp.month, stamp.day) > (month, day)):
            continue
        if "LOW_LOAD_PUMP_ONLY_UNSERVED" in flags[index]:
            total_energy += energy[index] or 0.0
            found = True
            continue
        if energy[index] is None:
            continue
        span = hours[index] or 0.0
        cooling += (load[index] or 0.0) * span
        chiller_energy += (chiller[index] or 0.0) * (duty[index] or 0.0) * span
        total_energy += energy[index] or 0.0
        found = True
    if not found:
        return None
    return {"cooling_kwh": cooling, "chiller_kwh": chiller_energy,
            "energy_kwh": total_energy,
            "chiller_cop": cooling / chiller_energy if chiller_energy else 0.0,
            "system_cop": cooling / total_energy if total_energy else 0.0}


def _device_settings(row, key):
    """解析调度行的设备工况 JSON 列；失败或空返回空字典。"""
    raw = row.get(key) if isinstance(row, dict) else None
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _device_value(device, field):
    if not isinstance(device, dict):
        return None
    return numeric(device.get(field))


def detail_cells(row):
    """按明细模板聚合一行调度数据，返回 {取值键: 值}。

    - 冷冻水流量列按模板口径取冷冻水泵总流量（chw_pump_flow_m3h）；
    - 设备级 PLR/功率/频率从各设备工况 JSON 取值，键为 `{设备ID}_plr/_freq/_power_kw`，
      并保留按 ID 排序前三台的序号键（ch1_plr、chw1_freq…）供方案展示页使用；
    - 系统 SCOP = 冷负荷 × 时长 ÷ 时段总电耗。
    """
    hours = numeric(row.get("hours")) or 0.0
    load = numeric(row.get("load_kw")) or 0.0
    energy = numeric(row.get("interval_energy_kwh")) or 0.0
    chillers = _device_settings(row, "chiller_settings")
    chw_pumps = _device_settings(row, "chw_pump_settings")
    cw_pumps = _device_settings(row, "cw_pump_settings")
    towers = _device_settings(row, "tower_settings")
    chw_flow = numeric(row.get("chw_pump_flow_m3h"))
    if chw_flow is None:
        flows = [_device_value(device, "flow_m3h") for device in chw_pumps.values()]
        chw_flow = sum(flow for flow in flows if flow is not None)

    cells = {
        "time": row.get("time") or "",
        "chillers": row.get("chillers") or "",
        "load_kw": numeric(row.get("load_kw")),
        "dry_bulb_c": numeric(row.get("dry_bulb_c")),
        "wet_bulb_c": numeric(row.get("wet_bulb_c")),
        "duty": numeric(row.get("duty")),
        "chw_flow": chw_flow,
        "chw_supply_c": numeric(row.get("chw_supply_c")),
        "chw_return_c": numeric(row.get("chw_return_c")),
        "chw_bypass_m3h": numeric(row.get("chw_bypass_m3h")),
        "cw_flow": numeric(row.get("cw_flow_m3h")),
        "cw_supply_c": numeric(row.get("cw_supply_c")),
        "cw_return_c": numeric(row.get("cw_return_c")),
        "chiller_kw": numeric(row.get("chiller_kw")),
        "chw_pump_kw": numeric(row.get("chw_pump_kw")),
        "cw_pump_kw": numeric(row.get("cw_pump_kw")),
        "tower_fan_kw": numeric(row.get("tower_fan_kw")),
        "startup_energy_kwh": numeric(row.get("startup_energy_kwh")),
        "interval_energy_kwh": numeric(row.get("interval_energy_kwh")),
        "group_cop": numeric(row.get("group_cop")),
        "system_cop": load * hours / energy if energy else None,
    }
    ranked_chillers = sorted(chillers)
    for index, identifier in enumerate(ranked_chillers, start=1):
        plr = _device_value(chillers[identifier], "plr")
        cells[f"{identifier}_plr"] = 100.0 * plr if plr is not None else None
        cells[f"{identifier}_power_kw"] = _device_value(chillers[identifier], "power_kw")
        if index <= 3:
            cells[f"ch{index}_plr"] = cells[f"{identifier}_plr"]
            cells[f"ch{index}_power_kw"] = cells[f"{identifier}_power_kw"]
    for prefix, devices in (("chw", chw_pumps), ("cwf", cw_pumps)):
        ranked = sorted(devices)
        for identifier in ranked:
            cells[f"{identifier}_freq"] = _device_value(devices[identifier], "frequency_hz")
            cells[f"{identifier}_power_kw"] = _device_value(devices[identifier], "power_kw")
        for index, identifier in enumerate(ranked[:3], start=1):
            cells[f"{prefix}{index}_freq"] = cells[f"{identifier}_freq"]
            cells[f"{prefix}{index}_power_kw"] = cells[f"{identifier}_power_kw"]
    ranked_towers = sorted(towers)
    for identifier in ranked_towers:
        cells[f"{identifier}_freq"] = _device_value(towers[identifier], "frequency_hz")
        cells[f"{identifier}_power_kw"] = _device_value(towers[identifier], "power_kw")
    for index, identifier in enumerate(ranked_towers[:3], start=1):
        cells[f"t{index}_freq"] = cells[f"{identifier}_freq"]
        cells[f"t{index}_power_kw"] = cells[f"{identifier}_power_kw"]
    return cells
