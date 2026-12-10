from app.services import boundary_audit

def test_chiller_min_evaporator_flow_uses_builtin_bound_without_workbook():
    project = {
        "devices": [{
            "id": "CH-01",
            "kind": "chiller",
            "params": {"蒸发器最小流量": 1, "冷冻水额定流量": 100},
        }],
        "system": {},
    }

    assert "CH-01 蒸发器最小流量低于下限" in boundary_audit.audit(
        project, ".", workbook_path="missing-checklist.xlsx")
