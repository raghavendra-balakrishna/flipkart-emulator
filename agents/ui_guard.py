"""Code-level order lock for the Luna ADB agent.

Before a tap (and, in auto_cod, before typing or Enter) the guard asks the screen which risky labels are
visible ("Place order", "Buy now", "Cash on Delivery", "Total", ₹ amounts...) and where they are, then
decides whether the tap may go ahead. The model cannot talk its way past it.

  cart      : blocks Place order / Buy now / Pay / Confirm order everywhere.
  auto_cod  : allows checkout, but on the payment page only Cash on Delivery; the final
              Place/Confirm order tap is allowed once per run, and only if the total on screen
              is within [order].cod_limit_inr.

Screen reading uses tools/fastdump (a UiAutomation shell process, like `uiautomator`, but it does not wait
for an idle screen, which Flipkart's animated pages never reach). Nothing is installed on the device, but
a UiAutomation session is a client-side signal: runs with the guard on are not "screenshots only".
"""
from __future__ import annotations

import json
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from common import ROOT, Adb, utc_now

JAR_LOCAL = ROOT / "tools" / "fastdump" / "fastdump.jar"
JAR_DEVICE = "/data/local/tmp/fastdump.jar"
FASTDUMP = f"CLASSPATH={JAR_DEVICE}:/system/framework/uiautomator.jar app_process /system/bin FastDump"

FINAL_RE = re.compile(r"place\s*order|confirm\s*order|confirm\s*(&|and)\s*pay|\bpay\s*(now|₹|rs)|^\s*pay\s*$|"
                      r"complete\s*(order|payment)|proceed\s*to\s*pay", re.I)
BUY_NOW_RE = re.compile(r"buy\s*now|buy\s*with\s*emi", re.I)
ADDRESS_RE = re.compile(r"add\s*(a\s*)?new\s*address|add\s*address|edit\s*address", re.I)
OTHER_PAY_RE = re.compile(r"\bupi\b|credit|debit|net\s*banking|\bemi\b|wallet|gift\s*card|pay\s*later|"
                          r"add\s*new\s*card|phonepe|paytm|google\s*pay|gpay|card\s*number", re.I)
COD_RE = re.compile(r"cash\s*on\s*delivery", re.I)
TOTAL_LABEL_RE = re.compile(r"^\s*(total\s*amount|amount\s*payable|total\s*payable|order\s*total|total)\b", re.I)
RUPEE_RE = re.compile(r"₹\s*([\d,]+(?:\.\d+)?)")

# keyword groups searched on the device (case-insensitive "contains"); "~" = no ancestor lookup
KEYWORDS = {
    "final": ["place order", "confirm order", "pay now", "proceed to pay", "complete order", "complete payment",
              "confirm & pay", "pay ₹"],
    "buy_now": ["buy now", "buy with emi"],
    "address": ["add address", "new address", "edit address"],
    "cod": ["cash on delivery"],
    "cart": ["save for later"],
    "other_pay": ["upi", "credit", "debit", "net banking", "emi", "wallet", "gift card", "pay later", "phonepe",
                  "paytm", "google pay", "card number"],
    "total": ["total", "amount payable"],
    "rupee": ["~₹"],
}
KW_LIST = [(grp, kw) for grp, kws in KEYWORDS.items() for kw in kws]
KW_ARG = ",".join(kw.encode("utf-8").hex() for _, kw in KW_LIST)


def _rect(s: str) -> tuple[int, int, int, int] | None:
    m = re.findall(r"-?\d+", s or "")
    return tuple(map(int, m[:4])) if len(m) >= 4 else None  # type: ignore[return-value]


def _inside(r, x, y) -> bool:
    return bool(r) and r[0] <= x < r[2] and r[1] <= y < r[3]


@dataclass
class Hit:
    group: str
    text: str
    bounds: tuple[int, int, int, int] | None
    click: tuple[int, int, int, int] | None
    row_checked: bool


class Screen:
    """What the guard sees: risky labels currently visible, with positions."""

    def __init__(self, hits: list[Hit], screen_area: int):
        self.hits = hits
        self.area = screen_area or 1

    def any(self, group: str) -> bool:
        return any(h.group == group for h in self.hits)

    def labels_at(self, x: int, y: int) -> str:
        out = []
        for h in self.hits:
            if h.group == "rupee":
                continue
            big = h.click and (h.click[2] - h.click[0]) * (h.click[3] - h.click[1]) > 0.35 * self.area
            if _inside(h.bounds, x, y) or (h.click and not big and _inside(h.click, x, y)):
                out.append(h.text)
        return " | ".join(dict.fromkeys(out))

    def total_inr(self) -> float | None:
        """Amount on the row of a 'Total'-style label; else the largest visible ₹ value (conservative)."""
        rupees = [(h, float(m.group(1).replace(",", ""))) for h in self.hits if h.group == "rupee" and h.bounds
                  for m in [RUPEE_RE.search(h.text)] if m]
        found = []
        for t in self.hits:
            if t.group != "total" or not t.bounds or not TOTAL_LABEL_RE.search(t.text):
                continue
            m = RUPEE_RE.search(t.text)
            if m:
                found.append(float(m.group(1).replace(",", "")))
                continue
            cy = (t.bounds[1] + t.bounds[3]) / 2
            row = [v for h, v in rupees if h.bounds[1] - 30 <= cy <= h.bounds[3] + 30 and h.bounds[0] >= t.bounds[0]]
            if row:
                found.append(max(row))
        if found:
            return max(found)
        return max((v for _, v in rupees), default=None)

    def other_payment_selected(self) -> str:
        for h in self.hits:
            if h.group == "other_pay" and h.row_checked and not COD_RE.search(h.text):
                return h.text[:80]
        return ""


class ScreenReader:
    """Keeps one FastDump process running on the device; falls back to one-shot calls."""

    def __init__(self, adb: Adb):
        self.adb = adb
        self.proc: subprocess.Popen | None = None
        self.lines: queue.Queue = queue.Queue()
        subprocess.run(adb._base() + ["push", str(JAR_LOCAL), JAR_DEVICE], capture_output=True, check=True)
        self._start()

    def _start(self) -> None:
        try:
            self.proc = subprocess.Popen(self.adb._base() + ["shell", FASTDUMP + " --serve"], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            threading.Thread(target=self._pump, daemon=True).start()
            if self._read_until("#ready", 10) is None:
                self.close()
        except OSError:
            self.proc = None

    def _pump(self) -> None:
        proc = self.proc
        for raw in iter(proc.stdout.readline, b""):
            self.lines.put(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        self.lines.put(None)

    def _read_until(self, marker: str, timeout: float) -> list[str] | None:
        got, end = [], time.monotonic() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.05, end - time.monotonic()))
            except queue.Empty:
                return None
            if line is None:
                return None
            if line == marker:
                return got
            got.append(line)

    def read(self, kw_arg: str = KW_ARG) -> list[str] | None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write((kw_arg + "\n").encode())
                self.proc.stdin.flush()
                res = self._read_until("#end", 8)
                if res is not None:
                    return res
            except OSError:
                pass
            self.close()
        r = subprocess.run(self.adb._base() + ["shell", FASTDUMP + " --find " + kw_arg], capture_output=True, timeout=20)
        out = r.stdout.decode("utf-8", errors="replace")
        return out.splitlines() if "#roots" in out else None

    def close(self) -> None:
        if self.proc:
            try:
                self.proc.stdin.write(b"q\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                self.proc.kill()
            self.proc = None


class OrderGuard:
    def __init__(self, adb: Adb, mode: str, cod_limit_inr: float = 0, max_orders: int = 1,
                 log_path: Path | None = None, run_id: str = "", request: str = ""):
        assert mode in ("cart", "auto_cod")
        self.adb, self.mode, self.limit, self.max_orders = adb, mode, float(cod_limit_inr), int(max_orders)
        self.orders_placed = 0
        self.reads = 0
        self.dumps = 0  # kept for the run log
        self.log_path, self.run_id, self.request = log_path, run_id, request
        self.orders: list[dict] = []
        self.reader = ScreenReader(adb)
        w, h = (int(v) for v in re.findall(r"(\d+)x(\d+)", adb.shell("wm", "size", check=False))[-1])
        self.screen_area = w * h

    def close(self) -> None:
        self.reader.close()

    def look(self) -> Screen | None:
        lines = self.reader.read()
        if lines is None:
            return None
        self.reads += 1
        self.dumps = self.reads
        hits = []
        for line in lines:
            if line.startswith("#"):
                continue
            f = line.split("\t")
            if len(f) < 7 or not f[0].isdigit() or int(f[0]) >= len(KW_LIST):
                continue
            grp = KW_LIST[int(f[0])][0]
            hits.append(Hit(grp, (f[1] or f[2]).strip(), _rect(f[3]), _rect(f[4]), f[5] == "true"))
        return Screen(hits, self.screen_area)

    def check(self, kind: str, x: int | None = None, y: int | None = None, keys: list[str] | None = None) -> str | None:
        """Return a reason to BLOCK the action, or None to allow it."""
        if kind == "type" and self.mode == "cart":
            return None
        if kind == "keypress" and (self.mode == "cart" or not any(k in ("ENTER", "RETURN") for k in keys or [])):
            return None
        sc = self.look()
        if sc is None:
            return "BLOCKED: the harness could not read the screen. Wait a moment, then try again."
        on_cart = sc.any("cart")
        on_payment = sc.any("cod") and sc.any("other_pay") and not on_cart

        if kind in ("type", "keypress"):  # auto_cod only
            if on_payment:
                return "BLOCKED: no typing on the payment page. If a CAPTCHA or OTP is shown, call hand_over_to_human."
            return None

        label = sc.labels_at(x or 0, y or 0)
        if BUY_NOW_RE.search(label):
            return f"BLOCKED: 'Buy now' is not allowed ({label[:60]!r}). Use 'Add to cart'."
        if ADDRESS_RE.search(label):
            return "BLOCKED: adding or editing addresses is not allowed. Use the saved address or hand over."

        if self.mode == "cart":
            if FINAL_RE.search(label):
                return (f"BLOCKED: mode is 'cart' — checkout and ordering are not allowed ({label[:60]!r}). "
                        "Your task ends at the cart page: stop and report.")
            return None

        # auto_cod
        if on_payment and OTHER_PAY_RE.search(label) and not COD_RE.search(label):
            return f"BLOCKED: only Cash on Delivery is allowed ({label[:60]!r}). Select 'Cash on Delivery'."
        if FINAL_RE.search(label):
            if on_cart:
                return None  # the cart's 'Place order' only starts checkout
            if self.orders_placed >= self.max_orders:
                return f"BLOCKED: this run may place at most {self.max_orders} order(s). Stop and report."
            if not sc.any("cod"):
                return "BLOCKED: 'Cash on Delivery' is not visible on this screen. Select it before placing the order."
            other = sc.other_payment_selected()
            if other:
                return f"BLOCKED: another payment method seems selected ({other!r}). Select 'Cash on Delivery'."
            total = sc.total_inr()
            if total is None:
                return "BLOCKED: the harness could not read the order total. Scroll so the total is visible, then retry."
            if total > self.limit:
                return (f"BLOCKED: order total ₹{total:,.0f} is above the COD limit ₹{self.limit:,.0f} "
                        "([order].cod_limit_inr). Do not place the order: stop and report.")
            self.orders_placed += 1  # count the attempt, conservatively
            rec = {"t_utc": utc_now(), "run_id": self.run_id, "total_inr": total, "label": label[:120],
                   "request": self.request, "payment": "COD"}
            self.orders.append(rec)
            if self.log_path:
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"   [guard] final order tap ALLOWED: COD, total ₹{total:,.0f} ≤ ₹{self.limit:,.0f}")
        return None
