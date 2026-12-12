"""Run with HepesHVAC.exe --tool to check bundled load generator imports and data."""

from datetime import date
from tempfile import TemporaryDirectory

from app.services.load_service import catalog, generate


options = catalog()
assert options["provinces"] and options["buildings"]
print(f"generator catalog: {len(options['provinces'])} provinces, "
      f"{len(options['buildings'])} building types")
with TemporaryDirectory() as directory:
    target, _, stats, _ = generate(
        directory, province="广西", city="南宁", building="展览会场",
        indoor_t=26, indoor_rh=50, peak_kw=1000,
        start_date=date(options["year"], 4, 1), end_date=date(options["year"], 4, 1),
        operating_start=8, operating_end=18)
    assert target.is_file() and stats["rows"] == 24
    print(f"generated load: {stats['rows']} rows")
