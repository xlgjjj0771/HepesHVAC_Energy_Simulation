"""运行历史：保存在工程目录 runs/history.json，不写入 project.json。"""

import json
from pathlib import Path

HISTORY_DIR = "runs"
HISTORY_FILE = "history.json"


def history_path(root):
    return Path(root) / HISTORY_DIR / HISTORY_FILE


def load(root):
    path = history_path(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def append(root, record):
    path = history_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    records = load(root)
    records.append(record)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return record
