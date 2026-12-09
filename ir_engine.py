#!/usr/bin/env python3
"""Hardware IR TX (BCM2835 PWM0 / ir-ctl) and RX Learner (/dev/lirc*) engine."""
import os
import re
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
PWM_DUTY_PATH = Path("/sys/class/pwm/pwmchip0/pwm0/duty_cycle")
CARRIER_DEFAULT = 38000


def find_pwm_binary() -> Optional[Path]:
    for cand in (
        APP_DIR / "pwm_ir_send",
        Path.home() / "minisplit_ir" / "pwm_ir_send",
    ):
        if cand.exists() and os.access(cand, os.X_OK):
            return cand
    return None


def use_hw_pwm() -> bool:
    return find_pwm_binary() is not None and os.access(PWM_DUTY_PATH, os.W_OK)


def detect_lirc_devices() -> Tuple[Optional[str], Optional[str]]:
    """Auto-detect LIRC TX and RX devices under /dev/lirc*."""
    found_tx, found_rx = None, None
    for dev_path in sorted(Path("/dev").glob("lirc[0-9]*")):
        dev = str(dev_path)
        try:
            r = subprocess.run(
                ["ir-ctl", "-d", dev, "-f"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            out = r.stdout or ""
            if "Device can send raw IR" in out and found_tx is None:
                found_tx = dev
            if "Device can receive raw IR" in out and found_rx is None:
                found_rx = dev
        except Exception:
            continue
    return found_tx, found_rx


def send_ir_file(
    file_path: Path,
    carrier: int = CARRIER_DEFAULT,
    duty: int = 50,
    lirc_tx: Optional[str] = None,
    dry_run: bool = False,
) -> Tuple[bool, str]:
    """Transmit a raw pulse/space .txt/.ir file via hardware PWM0 or ir-ctl."""
    if not file_path.exists():
        return False, f"Missing: {file_path.name}"
    if dry_run:
        return True, "DRY-RUN OK"

    pwm_bin = find_pwm_binary()
    if pwm_bin and os.access(PWM_DUTY_PATH, os.W_OK):
        cmd = [str(pwm_bin), "-c", str(carrier), "-D", str(duty), "-s", str(file_path)]
    elif lirc_tx:
        cmd = ["ir-ctl", "-d", lirc_tx, "-c", str(carrier), "-D", str(duty), "-s", str(file_path)]
    else:
        return False, "No IR TX device ready"

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            return True, "OK"
        err = (r.stderr or r.stdout or f"rc={r.returncode}").strip().splitlines()
        return False, (err[-1][:30] if err else f"rc={r.returncode}")
    except subprocess.TimeoutExpired:
        return False, "IR TX timeout"
    except Exception as exc:
        return False, str(exc)[:30]


def parse_mode2_frames(raw_text: str) -> List[List[int]]:
    """Split `ir-ctl -r --mode2` output into clean pulse/space frames.
    Each returned frame starts with a pulse, ends with a pulse (odd count)."""
    frames: List[List[int]] = []
    cur: List[int] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        m_p = re.match(r"^pulse\s+(\d+)$", line)
        m_s = re.match(r"^space\s+(\d+)$", line)
        m_t = re.match(r"^timeout\s+(\d+)$", line)
        if m_p:
            val = int(m_p.group(1))
            if len(cur) % 2 == 0:
                cur.append(val)
            else:
                cur[-1] += val
        elif m_s:
            val = int(m_s.group(1))
            if not cur:
                continue
            # Very large inter-frame gap (>80 ms) separates frames
            if val > 80000:
                if len(cur) >= 7:
                    if len(cur) % 2 == 0:
                        cur.pop()
                    frames.append(cur)
                cur = []
            elif len(cur) % 2 == 1:
                cur.append(val)
            else:
                cur[-1] += val
        elif m_t:
            if len(cur) >= 7:
                if len(cur) % 2 == 0:
                    cur.pop()
                frames.append(cur)
            cur = []
    if len(cur) >= 7:
        if len(cur) % 2 == 0:
            cur.pop()
        frames.append(cur)
    return frames


def capture_ir_signal(
    rx_dev: Optional[str],
    timeout_s: float = 8.0,
    dry_run: bool = False,
) -> Tuple[bool, Optional[List[int]], str]:
    """Listen on /dev/lirc* RX for one remote button press.
    Returns (ok, timings_odd_list, status_msg)."""
    if dry_run:
        sample = [9000, 4500] + [560, 1690, 560, 560] * 16 + [560]
        return True, sample, f"DRY-RUN {len(sample)}p (9000/4500)"

    if not rx_dev or not Path(rx_dev).exists():
        return False, None, "No IR RX (/dev/lirc*) found"

    # Use a 60ms timeout so multi-part AC frames (with ~20ms internal gaps) stay intact.
    # stdbuf -oL prevents glibc 4KB block-buffering on the pipe so pulses arrive immediately.
    proc = None
    try:
        cmd = ["ir-ctl", "-d", rx_dev, "-t", "60000", "-r", "--mode2"]
        if shutil.which("stdbuf"):
            cmd = ["stdbuf", "-oL"] + cmd
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        os.set_blocking(fd, False)

        buf = ""
        deadline = time.monotonic() + timeout_s
        first_rx_at: Optional[float] = None

        while time.monotonic() < deadline:
            # Once we receive data, wait 0.45s for full multi-frame AC packet then finish
            wait_t = 0.05
            rlist, _, _ = select.select([fd], [], [], wait_t)
            if rlist:
                try:
                    chunk = os.read(fd, 8192).decode(errors="replace")
                except BlockingIOError:
                    chunk = ""
                if chunk:
                    buf += chunk
                    if first_rx_at is None and "pulse" in buf:
                        first_rx_at = time.monotonic()
            if first_rx_at is not None and (time.monotonic() - first_rx_at) >= 0.45:
                break

        proc.send_signal(signal.SIGINT)
        try:
            rem, _ = proc.communicate(timeout=1.0)
            buf += rem or ""
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()

        frames = parse_mode2_frames(buf)
        if not frames:
            return False, None, "No IR seen (timeout)"

        # Pick the longest clean frame (ignores short NEC repeat pulses)
        best = max(frames, key=len)
        if len(best) > 2047:
            best = best[:2047]
        if len(best) % 2 == 0:
            best.pop()
        if len(best) < 7:
            return False, None, f"Too short ({len(best)}p)"
        return True, best, f"Got {len(best)}p ({best[0]}/{best[1]}us)"
    except Exception as exc:
        if proc and proc.poll() is None:
            proc.kill()
        return False, None, f"RX err: {str(exc)[:22]}"


def run_loopback_test(
    test_file: Path,
    rx_dev: Optional[str],
    lirc_tx: Optional[str] = None,
    carrier: int = CARRIER_DEFAULT,
    duty: int = 50,
    dry_run: bool = False,
) -> Tuple[bool, str]:
    """Send a test IR file while recording on rx_dev to verify TX hardware."""
    if dry_run:
        return True, "LOOPBACK DRY-RUN OK"
    if not rx_dev or not Path(rx_dev).exists():
        return False, "No RX device"
    if not test_file.exists():
        return False, "Missing test IR file"

    proc = None
    try:
        cmd = ["ir-ctl", "-d", rx_dev, "-r", "--mode2"]
        if shutil.which("stdbuf"):
            cmd = ["stdbuf", "-oL"] + cmd
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.15)
        ok_tx, msg_tx = send_ir_file(test_file, carrier=carrier, duty=duty, lirc_tx=lirc_tx)
        time.sleep(0.25)
        proc.send_signal(signal.SIGINT)
        try:
            out, _ = proc.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()

        if not ok_tx:
            return False, f"TX fail: {msg_tx}"
        frames = parse_mode2_frames(out)
        if not frames:
            return False, "RX 0p! Hold paper 2in away"
        best = max(frames, key=len)
        if len(best) >= 20:
            return True, f"RX OK! {len(best)}p ({best[0]}/{best[1]}us)"
        return False, f"Weak RX: {len(best)}p"
    except Exception as exc:
        if proc and proc.poll() is None:
            proc.kill()
        return False, f"Test err: {str(exc)[:22]}"
