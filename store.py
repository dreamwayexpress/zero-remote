#!/usr/bin/env python3
"""JSON data store for Houses -> Rooms -> Devices (AC + Custom IR) on CardputerZero."""
import json
import re
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
LEARNED_DIR = APP_DIR / "learned"
AC_PACKS_DIR = APP_DIR / "ac_packs"
HOME_DB_PATH = DATA_DIR / "home.json"


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return s[:28] or "item"


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def default_db() -> dict:
    """Starter structure with one House and sample Rooms ready to edit/expand."""
    return {
        "version": 1,
        "duty": 50,
        "active_house_id": "house_main",
        "houses": [
            {
                "id": "house_main",
                "name": "My Home",
                "rooms": [
                    {
                        "id": "room_living",
                        "name": "Living Room",
                        "devices": [
                            {
                                "id": "dev_living_ac",
                                "name": "Living Room AC",
                                "type": "ac",
                                "protocol_id": None,
                                "protocol_label": None,
                                "carrier": 38000,
                                "ac_state": {"mode": "cool", "cool_temp": "72", "heat_temp": "70"},
                                "learned": {},
                            },
                            {
                                "id": "dev_living_tv",
                                "name": "Living Room TV",
                                "type": "custom",
                                "carrier": 38000,
                                "buttons": [],
                            },
                        ],
                    },
                    {
                        "id": "room_bedroom",
                        "name": "Bedroom",
                        "devices": [
                            {
                                "id": "dev_bedroom_ac",
                                "name": "Bedroom AC",
                                "type": "ac",
                                "protocol_id": None,
                                "protocol_label": None,
                                "carrier": 38000,
                                "ac_state": {"mode": "cool", "cool_temp": "72", "heat_temp": "70"},
                                "learned": {},
                            },
                        ],
                    },
                ],
            }
        ],
    }


def load_db() -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LEARNED_DIR.mkdir(parents=True, exist_ok=True)
    if not HOME_DB_PATH.exists():
        db = default_db()
        save_db(db)
        return db
    try:
        data = json.loads(HOME_DB_PATH.read_text())
        if isinstance(data, dict) and isinstance(data.get("houses"), list):
            if not data["houses"]:
                data["houses"] = default_db()["houses"]
            data.setdefault("duty", 50)
            data.setdefault("active_house_id", data["houses"][0]["id"])
            return data
    except Exception:
        pass
    db = default_db()
    save_db(db)
    return db


def save_db(db: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = HOME_DB_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(db, indent=2) + "\n")
    tmp.replace(HOME_DB_PATH)


def find_house(db: dict, house_id: Optional[str]) -> dict:
    for h in db["houses"]:
        if h["id"] == house_id:
            return h
    db["active_house_id"] = db["houses"][0]["id"]
    return db["houses"][0]


def add_house(db: dict, name: str) -> dict:
    h = {"id": new_id("house"), "name": name.strip()[:24], "rooms": []}
    db["houses"].append(h)
    db["active_house_id"] = h["id"]
    save_db(db)
    return h


def delete_house(db: dict, house_id: str) -> bool:
    if len(db["houses"]) <= 1:
        return False
    db["houses"] = [h for h in db["houses"] if h["id"] != house_id]
    if db.get("active_house_id") == house_id:
        db["active_house_id"] = db["houses"][0]["id"]
    save_db(db)
    return True


def add_room(db: dict, house: dict, name: str) -> dict:
    r = {"id": new_id("room"), "name": name.strip()[:24], "devices": []}
    house["rooms"].append(r)
    save_db(db)
    return r


def delete_room(db: dict, house: dict, room_id: str) -> None:
    house["rooms"] = [r for r in house["rooms"] if r["id"] != room_id]
    save_db(db)


def add_device(db: dict, room: dict, name: str, dev_type: str) -> dict:
    if dev_type == "ac":
        d = {
            "id": new_id("dev"),
            "name": name.strip()[:24],
            "type": "ac",
            "protocol_id": None,
            "protocol_label": None,
            "carrier": 38000,
            "ac_state": {"mode": "cool", "cool_temp": "72", "heat_temp": "70"},
            "learned": {},
        }
    else:
        d = {
            "id": new_id("dev"),
            "name": name.strip()[:24],
            "type": "custom",
            "carrier": 38000,
            "buttons": [],
        }
    room["devices"].append(d)
    save_db(db)
    return d


def delete_device(db: dict, room: dict, dev_id: str) -> None:
    room["devices"] = [d for d in room["devices"] if d["id"] != dev_id]
    save_db(db)


def save_learned_signal(dev_id: str, slot_name: str, timings: List[int]) -> str:
    """Save odd-length raw pulse/space timings into learned/<dev_id>/<slot>.txt.
    Returns relative path from APP_DIR."""
    vals = [max(50, min(int(v), 500000)) for v in timings if int(v) > 0]
    if len(vals) % 2 == 0 and vals:
        vals.pop()
    if len(vals) < 3:
        raise ValueError("Captured IR signal too short")
    ddir = LEARNED_DIR / dev_id
    ddir.mkdir(parents=True, exist_ok=True)
    fname = f"{slugify(slot_name)}_{int(time.time()) % 10000}.txt"
    fpath = ddir / fname
    lines = [" ".join(str(v) for v in vals[i : i + 16]) for i in range(0, len(vals), 16)]
    fpath.write_text("\n".join(lines) + "\n")
    return str(fpath.relative_to(APP_DIR))


def load_ac_profiles() -> List[dict]:
    """Load bundled AC protocol catalog from ac_packs/index.json."""
    idx_path = AC_PACKS_DIR / "index.json"
    if not idx_path.exists():
        return []
    try:
        data = json.loads(idx_path.read_text())
        return data.get("profiles", [])
    except Exception:
        return []
