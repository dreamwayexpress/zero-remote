#!/usr/bin/env python3
"""Native Universal IR Remote Controller TUI for M5Stack CardputerZero (320x170).

Hierarchy:
  House -> Room -> Device (AC Mini-Split or Custom IR TV/Audio/Fan)

Features:
  - Add / Rename / Delete Houses, Rooms, Devices, and Learned Buttons in-app
  - Built-in IR Learner (/dev/lirc* RX) with live Test-Send before saving
  - Built-in AC Protocol Scanner (bundled IRremoteESP8266 + HeatpumpIR packs)
  - Hardware PWM0 38 kHz TX (pwm_ir_send) with ir-ctl fallback
"""
import argparse
import curses
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

os.environ.setdefault("ESCDELAY", "25")

import ir_engine as ir
import store

AUTO_INTERVAL_S = 0.85

AC_LEARN_SLOTS = [
    ("off", "Power OFF"),
    ("cool_72", "Cool 72F / 22C"),
    ("cool_70", "Cool 70F / 21C"),
    ("cool_74", "Cool 74F / 23C"),
    ("cool_68", "Cool 68F / 20C"),
    ("cool_76", "Cool 76F / 24C"),
    ("heat_70", "Heat 70F / 21C"),
    ("heat_72", "Heat 72F / 22C"),
    ("heat_68", "Heat 68F / 20C"),
    ("heat_74", "Heat 74F / 23C"),
    ("fan", "Fan Only"),
]


def safe_put(win, y: int, x: int, text: str, attr: int = 0) -> None:
    """Bounds-safe curses addstr safe down to 30x8 terminals."""
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x < 0 or x >= w:
        return
    max_len = w - x - (1 if y == h - 1 else 0)
    if max_len <= 0:
        return
    try:
        win.addstr(y, x, text[:max_len], attr)
    except curses.error:
        pass


class UniversalRemoteApp:
    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run
        self.db = store.load_db()
        self.ac_profiles = store.load_ac_profiles()
        self.ac_by_id: Dict[str, dict] = {p["id"]: p for p in self.ac_profiles}
        self.lirc_tx, self.lirc_rx = ir.detect_lirc_devices()

        # Brand jump table for AC scanner
        self.brand_starts: List[Tuple[str, int]] = []
        seen_b = None
        for idx, p in enumerate(self.ac_profiles):
            if p["brand"] != seen_b:
                self.brand_starts.append((p["brand"], idx))
                seen_b = p["brand"]

        # Navigation stack & cursors
        self.view = "rooms"  # houses | rooms | devices | ctrl_ac | ctrl_custom | ac_scan
        self.house_idx = 0
        self.room_idx = 0
        self.dev_idx = 0
        self.btn_idx = 0
        self.cur_room_id: Optional[str] = None
        self.cur_dev_id: Optional[str] = None

        # AC scanner state
        self.scan_idx = 0
        self.scan_sent = False
        self.auto_scan = False
        self.next_auto_at = 0.0

        self.status = f"TX:{'PWM0' if ir.use_hw_pwm() else (self.lirc_tx or 'NONE')} RX:{self.lirc_rx or 'NONE'}"
        self.status_ok = True

    def init_colors(self) -> None:
        self.c_hdr = curses.A_REVERSE | curses.A_BOLD
        self.c_sel = curses.A_REVERSE | curses.A_BOLD
        self.c_ok = curses.A_BOLD
        self.c_err = curses.A_BOLD
        self.c_cool = curses.A_BOLD
        self.c_heat = curses.A_BOLD
        self.c_fan = curses.A_BOLD
        self.c_dim = curses.A_DIM
        self.c_hi = curses.A_REVERSE | curses.A_BOLD
        if curses.has_colors():
            try:
                curses.start_color()
                curses.use_default_colors()
                curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)    # header
                curses.init_pair(2, curses.COLOR_GREEN, -1)                   # ok / fan
                curses.init_pair(3, curses.COLOR_RED, -1)                     # err / off
                curses.init_pair(4, curses.COLOR_CYAN, -1)                    # cool
                curses.init_pair(5, curses.COLOR_YELLOW, -1)                  # heat
                curses.init_pair(6, curses.COLOR_BLACK, curses.COLOR_YELLOW)  # highlight
                curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_WHITE)   # selection
                self.c_hdr = curses.color_pair(1) | curses.A_BOLD
                self.c_ok = curses.color_pair(2) | curses.A_BOLD
                self.c_err = curses.color_pair(3) | curses.A_BOLD
                self.c_cool = curses.color_pair(4) | curses.A_BOLD
                self.c_heat = curses.color_pair(5) | curses.A_BOLD
                self.c_fan = curses.color_pair(2) | curses.A_BOLD
                self.c_hi = curses.color_pair(6) | curses.A_BOLD
                self.c_sel = curses.color_pair(7) | curses.A_BOLD
            except curses.error:
                pass

    def set_status(self, msg: str, ok: bool = True) -> None:
        self.status = msg
        self.status_ok = ok

    @property
    def duty(self) -> int:
        return int(self.db.get("duty", 50))

    def toggle_duty(self) -> None:
        self.db["duty"] = 33 if self.duty == 50 else 50
        store.save_db(self.db)
        self.set_status(f"IR duty -> {self.duty}%", True)

    def active_house(self) -> dict:
        return store.find_house(self.db, self.db.get("active_house_id"))

    def active_room(self) -> Optional[dict]:
        h = self.active_house()
        for r in h["rooms"]:
            if r["id"] == self.cur_room_id:
                return r
        return None

    def active_device(self) -> Optional[dict]:
        r = self.active_room()
        if not r:
            return None
        for d in r["devices"]:
            if d["id"] == self.cur_dev_id:
                return d
        return None

    # -------------------- INLINE PROMPTS (320x170 SAFE) --------------------

    def prompt_text(self, win, title: str, initial: str = "", max_len: int = 22) -> Optional[str]:
        """Compact inline text input bar (Enter=Save, Esc=Cancel)."""
        buf = list(initial[:max_len])
        win.timeout(-1)
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        try:
            while True:
                h, w = win.getmaxyx()
                win.erase()
                safe_put(win, 0, 0, f" {title}".ljust(w), self.c_hdr)
                safe_put(win, 2, 0, "> " + "".join(buf) + "_", curses.A_BOLD)
                safe_put(win, h - 2, 0, "Type name  ^U:Clear", self.c_dim)
                safe_put(win, h - 1, 0, "ENT:Save  BKSP:Del  ESC:Cancel", curses.A_BOLD)
                win.refresh()
                ch = win.getch()
                if ch == 27:  # Esc
                    return None
                elif ch in (10, 13, curses.KEY_ENTER):
                    res = "".join(buf).strip()
                    return res if res else None
                elif ch == 21:  # Ctrl-U clears input
                    buf.clear()
                elif ch in (curses.KEY_BACKSPACE, 127, 8):
                    if buf:
                        buf.pop()
                elif 32 <= ch <= 126 and len(buf) < max_len:
                    buf.append(chr(ch))
        finally:
            try:
                curses.curs_set(0)
            except curses.error:
                pass

    def prompt_confirm(self, win, question: str) -> bool:
        h, w = win.getmaxyx()
        win.timeout(-1)
        win.erase()
        safe_put(win, 0, 0, " CONFIRM".ljust(w), self.c_err | curses.A_REVERSE)
        safe_put(win, 2, 0, question, curses.A_BOLD)
        safe_put(win, h - 1, 0, "Press Y to confirm, any key=No", self.c_hi)
        win.refresh()
        ch = win.getch()
        return ch in (ord("y"), ord("Y"))

    def prompt_choice(self, win, title: str, options: List[Tuple[str, str]]) -> Optional[str]:
        """Compact scrollable choice picker; supports 1-9, J/K, Up/Down, Enter, Esc."""
        idx = 0
        win.timeout(-1)
        while True:
            h, w = win.getmaxyx()
            win.erase()
            safe_put(win, 0, 0, f" {title}".ljust(w), self.c_hdr)
            list_h = max(1, h - 3)
            top = max(0, min(idx - list_h // 2, max(0, len(options) - list_h)))
            for row_i in range(list_h):
                oi = top + row_i
                if oi >= len(options):
                    break
                _key, lbl = options[oi]
                prefix = f"{oi+1}:" if oi < 9 else "  "
                line = f"{'>' if oi == idx else ' '} {prefix}{lbl}"
                safe_put(win, 1 + row_i, 0, line.ljust(w - 1), self.c_sel if oi == idx else 0)
            safe_put(win, h - 1, 0, "ENT/1-9:Pick  J/K:Move  ESC:Back", self.c_dim)
            win.refresh()
            ch = win.getch()
            if ch in (27, ord("q"), ord("Q")):
                return None
            elif ch in (10, 13, curses.KEY_ENTER, ord(" ")):
                return options[idx][0]
            elif ch in (curses.KEY_UP, ord("k"), ord("K")):
                idx = (idx - 1) % len(options)
            elif ch in (curses.KEY_DOWN, ord("j"), ord("J")):
                idx = (idx + 1) % len(options)
            elif ord("1") <= ch <= ord("9"):
                pick = ch - ord("1")
                if pick < len(options):
                    return options[pick][0]

    # -------------------- IR LEARNER MODAL --------------------

    def run_ir_learner(self, win, dev: dict, slot_label: str) -> Optional[List[int]]:
        """Interactive IR capture screen with Test-Send (T), Recapture (R), Save (Y)."""
        win.timeout(-1)
        while True:
            h, w = win.getmaxyx()
            win.erase()
            safe_put(win, 0, 0, f" LEARN: {slot_label}".ljust(w), self.c_hi)
            safe_put(win, 2, 0, "Aim remote at top IR window", curses.A_BOLD)
            safe_put(win, 3, 0, "and PRESS button now (8s)...", self.c_cool)
            safe_put(win, h - 1, 0, f"RX: {self.lirc_rx or 'NONE'}  Waiting...", self.c_dim)
            win.refresh()

            ok, timings, msg = ir.capture_ir_signal(self.lirc_rx, timeout_s=8.0, dry_run=self.dry_run)
            if not ok or not timings:
                win.erase()
                safe_put(win, 0, 0, f" LEARN: {slot_label}".ljust(w), self.c_err | curses.A_REVERSE)
                safe_put(win, 2, 0, msg, self.c_err)
                safe_put(win, h - 1, 0, "R/SPC:Retry   ESC/Q:Cancel", curses.A_BOLD)
                win.refresh()
                ch = win.getch()
                if ch in (ord("r"), ord("R"), ord(" "), 10, 13):
                    continue
                return None

            # Captured! Let user Test-Send (T), Retry (R), or Save (Y/Enter)
            test_msg = msg
            test_ok = True
            while True:
                h, w = win.getmaxyx()
                win.erase()
                safe_put(win, 0, 0, f" CAPTURED: {slot_label}".ljust(w), self.c_hdr)
                safe_put(win, 2, 0, test_msg, self.c_ok if test_ok else self.c_err)
                if h >= 9:
                    safe_put(win, 3, 0, f"Hdr: {timings[0]}/{timings[1]}us ({len(timings)}p)", self.c_dim)
                safe_put(win, h - 2, 0, "Y/ENT:Save  T:Test-Send", curses.A_BOLD)
                safe_put(win, h - 1, 0, "R:Re-capture  ESC/Q:Cancel")
                win.refresh()
                ch = win.getch()
                if ch in (ord("y"), ord("Y"), ord("s"), ord("S"), 10, 13, curses.KEY_ENTER):
                    return timings
                elif ch in (ord("r"), ord("R")):
                    break
                elif ch in (ord("t"), ord("T")):
                    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as tf:
                        tf.write(" ".join(str(v) for v in timings) + "\n")
                        tpath = Path(tf.name)
                    try:
                        tok, tdet = ir.send_ir_file(
                            tpath,
                            carrier=dev.get("carrier", 38000),
                            duty=self.duty,
                            lirc_tx=self.lirc_tx,
                            dry_run=self.dry_run,
                        )
                        test_ok = tok
                        test_msg = "TEST SENT! Did device react?" if tok else f"TX ERR: {tdet}"
                    finally:
                        tpath.unlink(missing_ok=True)
                elif ch in (27, ord("q"), ord("Q")):
                    return None

    # -------------------- LIST RENDER HELPER --------------------

    def draw_list_screen(
        self,
        win,
        header: str,
        items: List[str],
        sel_idx: int,
        empty_msg: str,
        keys1: str,
        keys2: str,
    ) -> None:
        h, w = win.getmaxyx()
        safe_put(win, 0, 0, f" {header}".ljust(w), self.c_hdr)

        # Reserve row 0 (header), bottom 3 rows (status + 2 keybar lines)
        list_h = max(1, h - 4)
        if not items:
            safe_put(win, 2, 1, empty_msg, self.c_dim)
        else:
            sel_idx = max(0, min(sel_idx, len(items) - 1))
            top = max(0, min(sel_idx - list_h // 2, max(0, len(items) - list_h)))
            for row_i in range(list_h):
                ii = top + row_i
                if ii >= len(items):
                    break
                prefix = "> " if ii == sel_idx else "  "
                line = (prefix + items[ii]).ljust(w - 1)
                safe_put(win, 1 + row_i, 0, line, self.c_sel if ii == sel_idx else 0)

        status_row = h - 3
        safe_put(win, status_row, 0, self.status, self.c_ok if self.status_ok else self.c_err)
        safe_put(win, h - 2, 0, keys1, curses.A_BOLD)
        safe_put(win, h - 1, 0, keys2)

    # -------------------- VIEW 1: HOUSES --------------------

    def draw_houses(self, win) -> None:
        houses = self.db["houses"]
        self.house_idx = max(0, min(self.house_idx, len(houses) - 1))
        items = [f"{h['name']} ({len(h['rooms'])} rm)" for h in houses]
        self.draw_list_screen(
            win,
            f"HOUSES [{self.house_idx+1}/{len(houses)}]",
            items,
            self.house_idx,
            "No houses yet. Press A to add.",
            "ENT:Open  A:Add  E:Ren  X:Del",
            "J/K:Move  B:Back  Q:Quit",
        )

    def handle_houses_key(self, win, ch: int) -> bool:
        houses = self.db["houses"]
        if ch in (ord("q"), ord("Q")):
            return False
        elif ch in (27, ord("b"), ord("B"), curses.KEY_BACKSPACE, 127, 8):
            self.view = "rooms"
        elif ch in (curses.KEY_UP, ord("k"), ord("K")):
            self.house_idx = (self.house_idx - 1) % len(houses)
        elif ch in (curses.KEY_DOWN, ord("j"), ord("J")):
            self.house_idx = (self.house_idx + 1) % len(houses)
        elif ch in (10, 13, curses.KEY_ENTER, ord(" "), curses.KEY_RIGHT):
            self.db["active_house_id"] = houses[self.house_idx]["id"]
            store.save_db(self.db)
            self.room_idx = 0
            self.view = "rooms"
            self.set_status(f"House: {houses[self.house_idx]['name']}", True)
        elif ch in (ord("a"), ord("A")):
            name = self.prompt_text(win, "NEW HOUSE NAME")
            if name:
                store.add_house(self.db, name)
                self.house_idx = len(self.db["houses"]) - 1
                self.set_status(f"Added house: {name}", True)
        elif ch in (ord("e"), ord("E")):
            hobj = houses[self.house_idx]
            name = self.prompt_text(win, "RENAME HOUSE", hobj["name"])
            if name:
                hobj["name"] = name
                store.save_db(self.db)
                self.set_status(f"Renamed -> {name}", True)
        elif ch in (ord("x"), ord("X")):
            hobj = houses[self.house_idx]
            if len(houses) <= 1:
                self.set_status("Keep at least 1 house", False)
            elif self.prompt_confirm(win, f"Delete house '{hobj['name']}'?"):
                store.delete_house(self.db, hobj["id"])
                self.house_idx = max(0, min(self.house_idx, len(self.db["houses"]) - 1))
                self.set_status("House deleted", True)
        return True

    # -------------------- VIEW 2: ROOMS --------------------

    def draw_rooms(self, win) -> None:
        house = self.active_house()
        rooms = house["rooms"]
        if rooms:
            self.room_idx = max(0, min(self.room_idx, len(rooms) - 1))
        else:
            self.room_idx = 0
        items = [f"{r['name']} ({len(r['devices'])} dev)" for r in rooms]
        cnt_lbl = f"[{self.room_idx+1}/{len(rooms)}]" if rooms else "[0]"
        self.draw_list_screen(
            win,
            f"{house['name'][:14]} ROOMS {cnt_lbl}",
            items,
            self.room_idx,
            "No rooms. Press A to add room!",
            "ENT:Open  A:AddRm  E:Ren  X:Del",
            "J/K:Move  H:Houses  D:Duty Q:Qt",
        )

    def handle_rooms_key(self, win, ch: int) -> bool:
        house = self.active_house()
        rooms = house["rooms"]
        if ch in (ord("q"), ord("Q")):
            return False
        elif ch in (ord("h"), ord("H"), 27, ord("b"), ord("B"), curses.KEY_LEFT, curses.KEY_BACKSPACE, 127, 8):
            for i, hobj in enumerate(self.db["houses"]):
                if hobj["id"] == house["id"]:
                    self.house_idx = i
                    break
            self.view = "houses"
        elif ch in (ord("d"), ord("D")):
            self.toggle_duty()
        elif ch in (curses.KEY_UP, ord("k"), ord("K")) and rooms:
            self.room_idx = (self.room_idx - 1) % len(rooms)
        elif ch in (curses.KEY_DOWN, ord("j"), ord("J")) and rooms:
            self.room_idx = (self.room_idx + 1) % len(rooms)
        elif ch in (10, 13, curses.KEY_ENTER, ord(" "), curses.KEY_RIGHT) and rooms:
            self.cur_room_id = rooms[self.room_idx]["id"]
            self.dev_idx = 0
            self.view = "devices"
            self.set_status(f"Room: {rooms[self.room_idx]['name']}", True)
        elif ch in (ord("a"), ord("A")):
            name = self.prompt_text(win, "ADD ROOM NAME")
            if name:
                store.add_room(self.db, house, name)
                self.room_idx = len(house["rooms"]) - 1
                self.set_status(f"Added room: {name}", True)
        elif ch in (ord("e"), ord("E")) and rooms:
            robj = rooms[self.room_idx]
            name = self.prompt_text(win, "RENAME ROOM", robj["name"])
            if name:
                robj["name"] = name
                store.save_db(self.db)
                self.set_status(f"Renamed -> {name}", True)
        elif ch in (ord("x"), ord("X")) and rooms:
            robj = rooms[self.room_idx]
            if self.prompt_confirm(win, f"Delete room '{robj['name']}'?"):
                store.delete_room(self.db, house, robj["id"])
                self.room_idx = max(0, min(self.room_idx, max(0, len(house["rooms"]) - 1)))
                self.set_status("Room deleted", True)
        return True

    # -------------------- VIEW 3: DEVICES --------------------

    def draw_devices(self, win) -> None:
        room = self.active_room()
        if not room:
            self.view = "rooms"
            return
        devs = room["devices"]
        if devs:
            self.dev_idx = max(0, min(self.dev_idx, len(devs) - 1))
        else:
            self.dev_idx = 0
        items = []
        for d in devs:
            if d["type"] == "ac":
                tag = d.get("protocol_label") or (f"{len(d.get('learned', {}))}L" if d.get("learned") else "New")
                items.append(f"[AC] {d['name'][:14]} ({tag[:8]})")
            else:
                items.append(f"[IR] {d['name'][:14]} ({len(d.get('buttons', []))}b)")
        cnt_lbl = f"[{self.dev_idx+1}/{len(devs)}]" if devs else "[0]"
        self.draw_list_screen(
            win,
            f"{room['name'][:14]} DEVS {cnt_lbl}",
            items,
            self.dev_idx,
            "No devices. Press A to add!",
            "ENT:Ctrl  A:AddDev  E:Ren  X:Del",
            "J/K:Move  B/BKSP:Rooms  Q:Quit",
        )

    def open_device(self, dev: dict) -> None:
        self.cur_dev_id = dev["id"]
        self.btn_idx = 0
        if dev["type"] == "ac":
            self.view = "ctrl_ac"
            self.set_status(f"AC: {dev['name']} (D{self.duty})", True)
        else:
            self.view = "ctrl_custom"
            self.set_status(f"IR: {dev['name']} (L=Learn)", True)

    def handle_devices_key(self, win, ch: int) -> bool:
        room = self.active_room()
        if not room:
            self.view = "rooms"
            return True
        devs = room["devices"]
        if ch in (ord("q"), ord("Q")):
            return False
        elif ch in (27, ord("b"), ord("B"), curses.KEY_LEFT, curses.KEY_BACKSPACE, 127, 8):
            self.view = "rooms"
            self.set_status(f"House: {self.active_house()['name']}", True)
        elif ch in (curses.KEY_UP, ord("k"), ord("K")) and devs:
            self.dev_idx = (self.dev_idx - 1) % len(devs)
        elif ch in (curses.KEY_DOWN, ord("j"), ord("J")) and devs:
            self.dev_idx = (self.dev_idx + 1) % len(devs)
        elif ch in (10, 13, curses.KEY_ENTER, ord(" "), curses.KEY_RIGHT) and devs:
            self.open_device(devs[self.dev_idx])
        elif ch in (ord("a"), ord("A")):
            dtype = self.prompt_choice(
                win,
                "NEW DEVICE TYPE",
                [("ac", "AC / Mini-Split"), ("custom", "Custom IR (TV/Fan/Audio)")],
            )
            if dtype:
                name = self.prompt_text(win, "DEVICE NAME")
                if name:
                    new_dev = store.add_device(self.db, room, name, dtype)
                    self.dev_idx = len(room["devices"]) - 1
                    self.open_device(new_dev)
        elif ch in (ord("e"), ord("E")) and devs:
            dobj = devs[self.dev_idx]
            name = self.prompt_text(win, "RENAME DEVICE", dobj["name"])
            if name:
                dobj["name"] = name
                store.save_db(self.db)
                self.set_status(f"Renamed -> {name}", True)
        elif ch in (ord("x"), ord("X")) and devs:
            dobj = devs[self.dev_idx]
            if self.prompt_confirm(win, f"Delete '{dobj['name']}'?"):
                store.delete_device(self.db, room, dobj["id"])
                self.dev_idx = max(0, min(self.dev_idx, max(0, len(room["devices"]) - 1)))
                self.set_status("Device deleted", True)
        return True

    # -------------------- VIEW 4: CUSTOM IR CONTROL --------------------

    def draw_ctrl_custom(self, win) -> None:
        dev = self.active_device()
        room = self.active_room()
        if not dev or not room:
            self.view = "devices"
            return
        btns = dev.get("buttons", [])
        if btns:
            self.btn_idx = max(0, min(self.btn_idx, len(btns) - 1))
        else:
            self.btn_idx = 0
        items = [f"{i+1}: {b['name']}" if i < 9 else f"   {b['name']}" for i, b in enumerate(btns)]
        self.draw_list_screen(
            win,
            f"{room['name'][:9]}>{dev['name'][:14]}",
            items,
            self.btn_idx,
            "No buttons. Press L to learn IR!",
            "SPC/1-9:Send L:Learn E:Ren X:Del",
            "J/K:Move  D:Duty  B:Back  Q:Quit",
        )

    def send_custom_button(self, dev: dict, btn: dict) -> None:
        fpath = store.APP_DIR / btn["file"]
        ok, detail = ir.send_ir_file(
            fpath,
            carrier=dev.get("carrier", 38000),
            duty=self.duty,
            lirc_tx=self.lirc_tx,
            dry_run=self.dry_run,
        )
        self.set_status(f"SENT: {btn['name']}" if ok else f"ERR: {detail}", ok)

    def handle_ctrl_custom_key(self, win, ch: int) -> bool:
        dev = self.active_device()
        if not dev:
            self.view = "devices"
            return True
        btns = dev.setdefault("buttons", [])
        if ch in (ord("q"), ord("Q")):
            return False
        elif ch in (27, ord("b"), ord("B"), curses.KEY_BACKSPACE, 127, 8):
            self.view = "devices"
        elif ch in (ord("d"), ord("D")):
            self.toggle_duty()
        elif ch in (curses.KEY_UP, ord("k"), ord("K")) and btns:
            self.btn_idx = (self.btn_idx - 1) % len(btns)
        elif ch in (curses.KEY_DOWN, ord("j"), ord("J")) and btns:
            self.btn_idx = (self.btn_idx + 1) % len(btns)
        elif ch in (ord(" "), 10, 13, curses.KEY_ENTER) and btns:
            self.send_custom_button(dev, btns[self.btn_idx])
        elif ord("1") <= ch <= ord("9"):
            idx = ch - ord("1")
            if idx < len(btns):
                self.btn_idx = idx
                self.send_custom_button(dev, btns[idx])
        elif ch in (ord("l"), ord("L"), ord("a"), ord("A")):
            bname = self.prompt_text(win, "BUTTON NAME (e.g. Power)")
            if bname:
                timings = self.run_ir_learner(win, dev, bname)
                if timings:
                    rel = store.save_learned_signal(dev["id"], bname, timings)
                    btns.append({"name": bname, "file": rel})
                    store.save_db(self.db)
                    self.btn_idx = len(btns) - 1
                    self.set_status(f"Saved btn: {bname}", True)
                else:
                    self.set_status("Learn cancelled", False)
        elif ch in (ord("e"), ord("E")) and btns:
            bobj = btns[self.btn_idx]
            name = self.prompt_text(win, "RENAME BUTTON", bobj["name"])
            if name:
                bobj["name"] = name
                store.save_db(self.db)
                self.set_status(f"Renamed -> {name}", True)
        elif ch in (ord("x"), ord("X")) and btns:
            bobj = btns[self.btn_idx]
            if self.prompt_confirm(win, f"Delete btn '{bobj['name']}'?"):
                btns.pop(self.btn_idx)
                store.save_db(self.db)
                self.btn_idx = max(0, min(self.btn_idx, max(0, len(btns) - 1)))
                self.set_status("Button deleted", True)
        return True

    # -------------------- VIEW 5: AC CONTROL --------------------

    def resolve_ac_commands(self, dev: dict) -> dict:
        """Merge bundled protocol commands with any device-specific learned slots."""
        cmds = {"off": None, "fan": None, "cool": {}, "heat": {}}
        pid = dev.get("protocol_id")
        if pid and pid in self.ac_by_id:
            prof = self.ac_by_id[pid]
            pcmds = prof.get("commands", {})
            if pcmds.get("off"):
                cmds["off"] = store.AC_PACKS_DIR / pcmds["off"]
            if pcmds.get("fan"):
                cmds["fan"] = store.AC_PACKS_DIR / pcmds["fan"]
            for t, info in pcmds.get("cool", {}).items():
                cmds["cool"][t] = {"path": store.AC_PACKS_DIR / info["file"], "label": info["label"]}
            for t, info in pcmds.get("heat", {}).items():
                cmds["heat"][t] = {"path": store.AC_PACKS_DIR / info["file"], "label": info["label"]}

        # Overlay learned slots (override/supplement protocol pack)
        for slot, rel in dev.get("learned", {}).items():
            fpath = store.APP_DIR / rel
            if slot == "off":
                cmds["off"] = fpath
            elif slot == "fan":
                cmds["fan"] = fpath
            elif slot.startswith("cool_"):
                deg = slot.split("_", 1)[1]
                cmds["cool"][deg] = {"path": fpath, "label": f"{deg}F*"}
            elif slot.startswith("heat_"):
                deg = slot.split("_", 1)[1]
                cmds["heat"][deg] = {"path": fpath, "label": f"{deg}F*"}
        return cmds

    def sorted_ac_temps(self, cmds: dict, mode: str) -> List[str]:
        return sorted(cmds.get(mode, {}).keys(), key=lambda x: int(x) if x.isdigit() else 999)

    def send_ac_action(self, dev: dict, mode: str, temp: Optional[str] = None) -> None:
        cmds = self.resolve_ac_commands(dev)
        st = dev.setdefault("ac_state", {"mode": "cool", "cool_temp": "72", "heat_temp": "70"})
        carrier = dev.get("carrier", 38000)

        if mode == "off":
            p = cmds.get("off")
            if not p:
                self.set_status("No OFF code (S=Scan L=Learn)", False)
                return
            ok, det = ir.send_ir_file(p, carrier=carrier, duty=self.duty, lirc_tx=self.lirc_tx, dry_run=self.dry_run)
            st["mode"] = "off"
            store.save_db(self.db)
            self.set_status("SENT: POWER OFF" if ok else f"ERR: {det}", ok)
            return

        if mode == "fan":
            p = cmds.get("fan")
            if not p:
                self.set_status("No FAN code (S=Scan L=Learn)", False)
                return
            ok, det = ir.send_ir_file(p, carrier=carrier, duty=self.duty, lirc_tx=self.lirc_tx, dry_run=self.dry_run)
            st["mode"] = "fan"
            store.save_db(self.db)
            self.set_status("SENT: FAN ONLY" if ok else f"ERR: {det}", ok)
            return

        if mode in ("cool", "heat"):
            temps = self.sorted_ac_temps(cmds, mode)
            if not temps:
                self.set_status(f"No {mode.upper()} codes (S=Scan L=Learn)", False)
                return
            key = f"{mode}_temp"
            if temp is None or temp not in temps:
                cur = str(st.get(key, "72" if mode == "cool" else "70"))
                temp = cur if cur in temps else temps[len(temps) // 2]
            info = cmds[mode][temp]
            ok, det = ir.send_ir_file(info["path"], carrier=carrier, duty=self.duty, lirc_tx=self.lirc_tx, dry_run=self.dry_run)
            st["mode"] = mode
            st[key] = temp
            store.save_db(self.db)
            self.set_status(f"SENT: {mode.upper()} {info['label']}" if ok else f"ERR: {det}", ok)

    def draw_ctrl_ac(self, win) -> None:
        h, w = win.getmaxyx()
        dev = self.active_device()
        room = self.active_room()
        if not dev or not room:
            self.view = "devices"
            return

        cmds = self.resolve_ac_commands(dev)
        st = dev.setdefault("ac_state", {"mode": "cool", "cool_temp": "72", "heat_temp": "70"})
        mode = st.get("mode", "cool")
        proto_lbl = dev.get("protocol_label") or ("Learned" if dev.get("learned") else "UNPAIRED")

        safe_put(win, 0, 0, f" {room['name'][:9]}>{dev['name'][:14]}".ljust(w), self.c_hdr)

        if proto_lbl == "UNPAIRED":
            safe_put(win, 2, 0, "Not paired yet!", self.c_hi)
            safe_put(win, 3, 0, "Press S to Scan AC protocols", self.c_cool)
            if h >= 9:
                safe_put(win, 4, 0, "or L to Learn from a remote", self.c_dim)
        else:
            if mode == "cool":
                temps = self.sorted_ac_temps(cmds, "cool")
                t = st.get("cool_temp") if st.get("cool_temp") in temps else (temps[0] if temps else None)
                lbl = cmds["cool"][t]["label"] if t else "--"
                safe_put(win, 1, 0, f"MODE: COOL   TEMP: {lbl}", self.c_cool)
            elif mode == "heat":
                temps = self.sorted_ac_temps(cmds, "heat")
                t = st.get("heat_temp") if st.get("heat_temp") in temps else (temps[0] if temps else None)
                lbl = cmds["heat"][t]["label"] if t else "--"
                safe_put(win, 1, 0, f"MODE: HEAT   TEMP: {lbl}", self.c_heat)
            elif mode == "fan":
                safe_put(win, 1, 0, "MODE: FAN ONLY", self.c_fan)
            else:
                safe_put(win, 1, 0, "MODE: POWER OFF", self.c_err)

            if mode in ("cool", "heat"):
                temps = self.sorted_ac_temps(cmds, mode)
                cur = st.get(f"{mode}_temp")
                x = 0
                for i, tv in enumerate(temps):
                    tok = f"{i+1}:{tv} "
                    if x + len(tok) >= w:
                        tok = f"{tv} "
                    safe_put(win, 2, x, tok, self.c_hi if tv == cur else self.c_dim)
                    x += len(tok)
            else:
                safe_put(win, 2, 0, f"Code: {proto_lbl}", self.c_dim)

            if h >= 10:
                safe_put(win, 3, 0, f"Set: {proto_lbl[:20]} (D{self.duty})", self.c_dim)

        safe_put(win, h - 3, 0, self.status, self.c_ok if self.status_ok else self.c_err)
        safe_put(win, h - 2, 0, "O:Off C:Cool H:Heat F:Fan +/-:Tmp", curses.A_BOLD)
        safe_put(win, h - 1, 0, "1-5:Tmp S:Scan L:Learn B:Bk Q:Qt")

    def handle_ctrl_ac_key(self, win, ch: int) -> bool:
        dev = self.active_device()
        if not dev:
            self.view = "devices"
            return True
        if ch in (ord("q"), ord("Q")):
            return False
        elif ch in (27, ord("b"), ord("B"), curses.KEY_BACKSPACE, 127, 8):
            self.view = "devices"
        elif ch in (ord("o"), ord("O"), ord("0")):
            self.send_ac_action(dev, "off")
        elif ch in (ord("c"), ord("C")):
            self.send_ac_action(dev, "cool")
        elif ch in (ord("h"), ord("H")):
            self.send_ac_action(dev, "heat")
        elif ch in (ord("f"), ord("F")):
            self.send_ac_action(dev, "fan")
        elif ch in (ord("d"), ord("D")):
            self.toggle_duty()
        elif ch in (ord("+"), ord("="), curses.KEY_UP, curses.KEY_RIGHT, ord("k"), ord("K")):
            cmds = self.resolve_ac_commands(dev)
            m = dev["ac_state"].get("mode", "cool")
            if m not in ("cool", "heat"):
                m = "cool"
            temps = self.sorted_ac_temps(cmds, m)
            if temps:
                cur = dev["ac_state"].get(f"{m}_temp")
                idx = temps.index(cur) if cur in temps else 0
                self.send_ac_action(dev, m, temps[min(len(temps) - 1, idx + 1)])
        elif ch in (ord("-"), ord("_"), curses.KEY_DOWN, curses.KEY_LEFT, ord("j"), ord("J")):
            cmds = self.resolve_ac_commands(dev)
            m = dev["ac_state"].get("mode", "cool")
            if m not in ("cool", "heat"):
                m = "cool"
            temps = self.sorted_ac_temps(cmds, m)
            if temps:
                cur = dev["ac_state"].get(f"{m}_temp")
                idx = temps.index(cur) if cur in temps else 0
                self.send_ac_action(dev, m, temps[max(0, idx - 1)])
        elif ord("1") <= ch <= ord("9"):
            cmds = self.resolve_ac_commands(dev)
            m = dev["ac_state"].get("mode", "cool")
            if m not in ("cool", "heat"):
                m = "cool"
            temps = self.sorted_ac_temps(cmds, m)
            pick = ch - ord("1")
            if pick < len(temps):
                self.send_ac_action(dev, m, temps[pick])
        elif ch in (ord(" "), 10, 13, curses.KEY_ENTER):
            self.send_ac_action(dev, dev["ac_state"].get("mode", "cool"))
        elif ch in (ord("s"), ord("S")):
            if not self.ac_profiles:
                self.set_status("No AC packs in ac_packs/", False)
            else:
                self.scan_idx = 0
                self.scan_sent = False
                self.auto_scan = False
                self.view = "ac_scan"
                self.set_status("SPC:Send A:Auto T:TXTest Y:Lock", True)
        elif ch in (ord("l"), ord("L")):
            slot = self.prompt_choice(win, "LEARN AC STATE", AC_LEARN_SLOTS)
            if slot:
                slot_lbl = dict(AC_LEARN_SLOTS).get(slot, slot)
                timings = self.run_ir_learner(win, dev, slot_lbl)
                if timings:
                    rel = store.save_learned_signal(dev["id"], slot, timings)
                    dev.setdefault("learned", {})[slot] = rel
                    store.save_db(self.db)
                    self.set_status(f"Learned: {slot_lbl}", True)
                else:
                    self.set_status("Learn cancelled", False)
        return True

    # -------------------- VIEW 6: AC PROTOCOL SCANNER --------------------

    def send_scan_probe(self, idx: int) -> None:
        prof = self.ac_profiles[idx]
        ok, det = ir.send_ir_file(
            store.AC_PACKS_DIR / prof["probe"],
            carrier=prof.get("carrier", 38000),
            duty=self.duty,
            lirc_tx=self.lirc_tx,
            dry_run=self.dry_run,
        )
        self.scan_sent = True
        if ok:
            self.set_status(
                f"AUTO #{idx+1}! Y=Lock SPC=Stop" if self.auto_scan else f"SENT #{idx+1}! Beep? Press Y!",
                True,
            )
        else:
            self.auto_scan = False
            self.set_status(f"TX ERR: {det}", False)

    def draw_ac_scan(self, win) -> None:
        h, w = win.getmaxyx()
        prof = self.ac_profiles[self.scan_idx]
        total = len(self.ac_profiles)
        tag = "AUTO" if self.auto_scan else "SCAN"
        safe_put(
            win,
            0,
            0,
            f" {tag} [{self.scan_idx+1:3d}/{total}] {prof['brand'][:10]} D{self.duty}".ljust(w),
            self.c_hi if self.auto_scan else self.c_hdr,
        )
        mark = "*" if self.scan_sent else ">"
        safe_put(win, 1, 0, f"{mark} {prof['label']}", curses.A_BOLD)
        safe_put(win, 2, 0, f"Cmd: {prof['probe_desc']} ({prof['pulses']}p)", self.c_cool)
        if h >= 10:
            nxt = self.ac_profiles[(self.scan_idx + 1) % total]
            safe_put(win, 3, 0, f"Next: {nxt['label']}", self.c_dim)

        st_attr = self.c_hi if (self.scan_sent and self.status_ok) else (self.c_ok if self.status_ok else self.c_err)
        safe_put(win, h - 3, 0, self.status, st_attr)
        if self.auto_scan:
            safe_put(win, h - 2, 0, "AUTO ON: Y:LOCK! SPC:Pause P:Back", curses.A_BOLD)
        else:
            safe_put(win, h - 2, 0, "SPC:Send A:Auto R:Re O:Off T:Test", curses.A_BOLD)
        safe_put(win, h - 1, 0, "Y:LOCK! P:Prev B:Brand ESC:Back")

    def handle_ac_scan_key(self, ch: int) -> bool:
        total = len(self.ac_profiles)
        dev = self.active_device()
        if not dev:
            self.auto_scan = False
            self.view = "devices"
            return True

        if ch in (27, ord("q"), ord("Q")):
            self.auto_scan = False
            self.view = "ctrl_ac"
            self.set_status("Exited scanner", True)
            return True

        if self.auto_scan:
            if ch in (ord("y"), ord("Y")):
                self.auto_scan = False
                prof = self.ac_profiles[self.scan_idx]
                dev["protocol_id"] = prof["id"]
                dev["protocol_label"] = prof["label"]
                dev["carrier"] = prof.get("carrier", 38000)
                store.save_db(self.db)
                self.view = "ctrl_ac"
                self.set_status(f"LOCKED: {prof['label']}", True)
                return True
            self.auto_scan = False
            if ch in (ord("p"), ord("P"), curses.KEY_LEFT, curses.KEY_UP):
                self.scan_idx = (self.scan_idx - 1) % total
                self.scan_sent = False
            self.set_status(f"Paused #{self.scan_idx+1}. P/R/O/Y", True)
            return True

        if ch in (ord(" "), 10, 13, curses.KEY_ENTER):
            if self.scan_sent:
                self.scan_idx = (self.scan_idx + 1) % total
            self.send_scan_probe(self.scan_idx)
        elif ch in (ord("a"), ord("A")):
            self.auto_scan = True
            if self.scan_sent:
                self.scan_idx = (self.scan_idx + 1) % total
            self.send_scan_probe(self.scan_idx)
            self.next_auto_at = time.monotonic() + AUTO_INTERVAL_S
        elif ch in (ord("r"), ord("R")):
            self.send_scan_probe(self.scan_idx)
        elif ch in (ord("o"), ord("O")):
            prof = self.ac_profiles[self.scan_idx]
            off_rel = prof.get("commands", {}).get("off")
            if not off_rel:
                self.set_status("No OFF code in set", False)
            else:
                ok, det = ir.send_ir_file(
                    store.AC_PACKS_DIR / off_rel,
                    carrier=prof.get("carrier", 38000),
                    duty=self.duty,
                    lirc_tx=self.lirc_tx,
                    dry_run=self.dry_run,
                )
                self.set_status(f"SENT OFF #{self.scan_idx+1}!" if ok else f"ERR: {det}", ok)
        elif ch in (ord("t"), ord("T")):
            prof = self.ac_profiles[self.scan_idx]
            ok, msg = ir.run_loopback_test(
                store.AC_PACKS_DIR / prof["probe"],
                rx_dev=self.lirc_rx,
                lirc_tx=self.lirc_tx,
                carrier=prof.get("carrier", 38000),
                duty=self.duty,
                dry_run=self.dry_run,
            )
            self.set_status(msg, ok)
        elif ch in (ord("y"), ord("Y")):
            prof = self.ac_profiles[self.scan_idx]
            dev["protocol_id"] = prof["id"]
            dev["protocol_label"] = prof["label"]
            dev["carrier"] = prof.get("carrier", 38000)
            store.save_db(self.db)
            self.view = "ctrl_ac"
            self.set_status(f"LOCKED: {prof['label']}", True)
        elif ch in (ord("p"), ord("P"), curses.KEY_LEFT, curses.KEY_UP, curses.KEY_BACKSPACE, 127, 8):
            self.scan_idx = (self.scan_idx - 1) % total
            self.scan_sent = False
            self.set_status(f"Moved #{self.scan_idx+1}. SPC=Send", True)
        elif ch in (ord("n"), ord("N"), curses.KEY_RIGHT, curses.KEY_DOWN):
            self.scan_idx = (self.scan_idx + 1) % total
            self.scan_sent = False
            self.set_status(f"Skipped #{self.scan_idx+1}. SPC=Send", True)
        elif ch in (ord("b"), ord("B"), 9):
            cur_b = self.ac_profiles[self.scan_idx]["brand"]
            for i, (b, _) in enumerate(self.brand_starts):
                if b == cur_b:
                    nb, nidx = self.brand_starts[(i + 1) % len(self.brand_starts)]
                    self.scan_idx = nidx
                    self.scan_sent = False
                    self.set_status(f"Brand -> {nb}", True)
                    break
        elif ch in (ord("d"), ord("D")):
            self.toggle_duty()
        return True

    # -------------------- MAIN LOOP --------------------

    def run(self, stdscr) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(True)
        self.init_colors()

        while True:
            stdscr.erase()
            if self.view == "houses":
                self.draw_houses(stdscr)
            elif self.view == "rooms":
                self.draw_rooms(stdscr)
            elif self.view == "devices":
                self.draw_devices(stdscr)
            elif self.view == "ctrl_ac":
                self.draw_ctrl_ac(stdscr)
            elif self.view == "ctrl_custom":
                self.draw_ctrl_custom(stdscr)
            elif self.view == "ac_scan":
                self.draw_ac_scan(stdscr)
            stdscr.refresh()

            stdscr.timeout(100 if (self.view == "ac_scan" and self.auto_scan) else -1)
            ch = stdscr.getch()
            if ch == -1:
                if self.view == "ac_scan" and self.auto_scan and time.monotonic() >= self.next_auto_at:
                    self.scan_idx = (self.scan_idx + 1) % len(self.ac_profiles)
                    self.send_scan_probe(self.scan_idx)
                    self.next_auto_at = time.monotonic() + AUTO_INTERVAL_S
                continue
            if ch == curses.KEY_RESIZE:
                continue

            keep_going = True
            if self.view == "houses":
                keep_going = self.handle_houses_key(stdscr, ch)
            elif self.view == "rooms":
                keep_going = self.handle_rooms_key(stdscr, ch)
            elif self.view == "devices":
                keep_going = self.handle_devices_key(stdscr, ch)
            elif self.view == "ctrl_ac":
                keep_going = self.handle_ctrl_ac_key(stdscr, ch)
            elif self.view == "ctrl_custom":
                keep_going = self.handle_ctrl_custom_key(stdscr, ch)
            elif self.view == "ac_scan":
                keep_going = self.handle_ac_scan_key(ch)
            if not keep_going:
                break


def main():
    parser = argparse.ArgumentParser(description="CardputerZero Universal IR Remote TUI")
    parser.add_argument("--dry-run", action="store_true", help="UI test mode without real IR TX/RX")
    parser.add_argument("--check", action="store_true", help="Verify DB, AC packs, and IR hardware")
    args = parser.parse_args()

    if args.check:
        db = store.load_db()
        profs = store.load_ac_profiles()
        tx, rx = ir.detect_lirc_devices()
        h = store.find_house(db, db.get("active_house_id"))
        print(f"DB OK: {len(db['houses'])} house(s), active='{h['name']}' ({len(h['rooms'])} rooms)")
        print(f"AC Packs: {len(profs)} bundled protocols")
        print(f"TX Backend: {'HW PWM0 (pwm_ir_send)' if ir.use_hw_pwm() else (tx or 'NONE')}")
        print(f"RX Device: {rx or 'NONE'}")
        return

    os.environ.setdefault("ESCDELAY", "25")
    app = UniversalRemoteApp(dry_run=args.dry_run)
    curses.wrapper(app.run)


if __name__ == "__main__":
    main()
