"""Human review feedback for one material package: 1-5 ratings and primary overrides."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Dict, Optional

FEEDBACK_FILE = "feedback.json"


def load_feedback(folder: Path) -> Dict[str, dict]:
    path = Path(folder) / FEEDBACK_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", 1)
    data.setdefault("ratings", {})
    data.setdefault("selections", {})
    return data


def save_feedback(folder: Path, data: dict) -> None:
    folder = Path(folder)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, folder / FEEDBACK_FILE)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def record_feedback(folder: Path, segment_id: int, candidate_id: str, rating: Optional[int] = None,
                    clear_rating: bool = False, select: Optional[bool] = None) -> dict:
    if rating is not None and not 1 <= int(rating) <= 5:
        raise ValueError("Rating must be an integer from 1 to 5.")
    data = load_feedback(folder)
    now = datetime.now(timezone.utc).isoformat()
    segment_key = str(int(segment_id))
    if rating is not None or clear_rating:
        ratings = data["ratings"].setdefault(segment_key, {})
        if clear_rating:
            ratings.pop(candidate_id, None)
        else:
            ratings[candidate_id] = {"rating": int(rating), "updated_at": now}
        if not ratings:
            data["ratings"].pop(segment_key, None)
    if select is True:
        data["selections"][segment_key] = {"candidate_id": candidate_id, "updated_at": now}
    elif select is False and data["selections"].get(segment_key, {}).get("candidate_id") == candidate_id:
        data["selections"].pop(segment_key, None)
    save_feedback(folder, data)
    return data
