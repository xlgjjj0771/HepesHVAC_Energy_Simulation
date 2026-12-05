"""Only main.py energy calculations append one JSON result per mode."""

from contextlib import contextmanager
import json
import logging
from pathlib import Path

LOGGER = logging.getLogger("fcg.dispatch")
LOGGER.addHandler(logging.NullHandler())
LOGGER.propagate = False


@contextmanager
def operation_log(root, command=None):
    # Model and verification commands retain their API but produce no run log.
    yield


def energy_result_log(root, mode, elapsed_s, result):
    record = {"mode": mode, "elapsed_s": elapsed_s,
              "valid_intervals": result.get("valid_intervals", 0),
              "status": result["status"],
              "total_energy_kwh": result.get("total_energy_kwh")}
    line = json.dumps(record, ensure_ascii=False, allow_nan=False)
    path = Path(root) / "output" / "运行日志.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
    print(line, flush=True)
