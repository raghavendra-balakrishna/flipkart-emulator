"""Fast handling of Flipkart's timed add-on sheet ("Hooray! 1 item added to the cart. Take me to cart in 4 secs").

The sheet offers a protection plan ("Add plan") and accessories ("Add") and closes itself after ~4 s,
faster than one Luna turn (3-5 s). When the user ASKED for a VAS / accessory, this code taps the matching
offers within about a second, then tells the model what it did. Nothing is tapped for add-ons that were
not requested. If the sheet is missed, the model falls back to the cart card / a search (see shop.py goal).
"""
from __future__ import annotations

import re
import time

from ui_guard import BUY_NOW_RE, FINAL_RE, RUPEE_RE, ScreenReader, _rect

ACCESSORY_WORDS = {
    r"screen\s*guard|tempered|glass|protector": ["guard", "tempered", "glass", "protector"],
    r"case|cover": ["case", "cover"],
    r"charger|adapter": ["charger", "adapter"],
    r"cable": ["cable"],
    r"ear\s*(phone|bud|pod)|headphone|head\s*set": ["earphone", "earbud", "headphone", "headset"],
    r"power\s*bank": ["power bank"],
    r"memory\s*card|sd\s*card": ["memory card", "sd card"],
}
SHEET_MARKERS = ["take me to cart", "added to the cart", "add now & get"]
TOAST_MARKERS = ["successfully", "item added to cart"]


def accessory_keywords(kind: str) -> list[str]:
    for pat, words in ACCESSORY_WORDS.items():
        if re.search(pat, kind, re.I):
            return words
    return [w for w in re.findall(r"[a-z]{4,}", kind.lower())] or [kind.lower()]


class AddonAssist:
    def __init__(self, adb, reader: ScreenReader, vas: list[dict], accessories: list[dict],
                 lowest_priced: bool = True, log=print):
        self.adb, self.reader, self.log = adb, reader, log
        self.want_vas = bool(vas)
        self.pending_acc = [(a["kind"], accessory_keywords(a["kind"] + " " + a.get("details", ""))) for a in accessories]
        self.lowest = lowest_priced
        self.done: list[str] = []
        self.active = self.want_vas or bool(self.pending_acc)
        acc_words = sorted({w for _, ws in self.pending_acc for w in ws})
        self.keywords = SHEET_MARKERS + TOAST_MARKERS + ["add plan", "add", "~₹"] + acc_words
        self.kw_arg = ",".join(k.encode().hex() for k in self.keywords)

    # ── reading ──────────────────────────────────────────────────────
    def _read(self):
        lines = self.reader.read(self.kw_arg)
        if lines is None:
            return None
        hits = []
        for line in lines:
            f = line.split("\t")
            if line.startswith("#") or len(f) < 7 or not f[0].isdigit():
                continue
            kw = self.keywords[int(f[0])].lstrip("~")
            b = _rect(f[3])
            if b:
                hits.append({"kw": kw, "text": (f[1] or f[2]).strip(), "b": b, "click": _rect(f[4])})
        return hits

    @staticmethod
    def _sheet_open(hits) -> bool:
        return any(h["kw"] in SHEET_MARKERS for h in hits)

    @staticmethod
    def _price_near(hits, top: int, bottom: int) -> float:
        vals = [float(m.group(1).replace(",", "")) for h in hits if h["kw"] == "₹" and top <= h["b"][1] <= bottom
                for m in [RUPEE_RE.search(h["text"])] if m]
        return max(vals) if vals else float("inf")  # the card's main price, not the 'Or Pay ₹x + coins' line

    def _tap(self, h) -> None:
        b = h["click"] or h["b"]
        x, y = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        self.adb.shell("input", "tap", str(x), str(y))

    @staticmethod
    def _overlaps(a, b) -> bool:
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    @staticmethod
    def _same_button(h, hits) -> bool:
        """Is the button that was tapped still there, unchanged (same text, same place)?"""
        cx, cy = (h["b"][0] + h["b"][2]) / 2, (h["b"][1] + h["b"][3]) / 2
        for o in hits:
            if o["text"].strip().lower() == h["text"].strip().lower():
                ox, oy = (o["b"][0] + o["b"][2]) / 2, (o["b"][1] + o["b"][3]) / 2
                if abs(ox - cx) < 40 and abs(oy - cy) < 40:
                    return True
        return False

    def _tap_verified(self, h, hits):
        """Tap h once no toast covers it, then confirm the button changed (e.g. 'Add' -> 'Remove').
        Returns (confirmed, fresh_hits)."""
        target = h["click"] or h["b"]
        for _ in range(3):
            end = time.monotonic() + 3.5  # toasts ('Product added successfully') sit on the lower buttons
            while any(o["kw"] in TOAST_MARKERS and self._overlaps(o["b"], target) for o in hits) \
                    and time.monotonic() < end:
                time.sleep(0.3)
                hits = self._read() or []
            self._tap(h)
            # confirmed if the button changes ('Add' -> 'Remove'/'Added'/stepper) OR an 'added successfully' toast
            # appears; then never tap again (the accessory button may keep saying 'Add' and would add duplicates)
            end = time.monotonic() + 1.5
            while True:
                time.sleep(0.35)
                hits = self._read() or []
                if not self._same_button(h, hits) or any(o["kw"] in TOAST_MARKERS for o in hits):
                    return True, hits
                if time.monotonic() > end:
                    break
        return False, hits

    # ── one attempt after the agent's actions ────────────────────────
    def after_actions(self, had_click: bool) -> list[str]:
        if not self.active or not had_click:
            return []
        notes: list[str] = []
        deadline = time.monotonic() + 1.6  # the sheet may need a moment to appear
        hits = self._read()
        while hits is not None and not self._sheet_open(hits) and time.monotonic() < deadline:
            time.sleep(0.2)
            hits = self._read()
        if not hits or not self._sheet_open(hits):
            return []

        if self.want_vas:
            plans = [h for h in hits if h["text"].strip().lower() == "add plan"]
            if plans:
                if self.lowest and len(plans) > 1:
                    plans.sort(key=lambda h: self._price_near(hits, h["b"][1] - 250, h["b"][3]))
                p = plans[0]
                price = self._price_near(hits, p["b"][1] - 250, p["b"][3])
                msg = "protection plan" + (f" (₹{price:,.0f})" if price != float("inf") else "")
                if not (FINAL_RE.search(p["text"]) or BUY_NOW_RE.search(p["text"])):
                    ok, hits = self._tap_verified(p, hits)
                    if ok:
                        self.done.append(msg)
                        notes.append(f"tapped 'Add plan' for the {msg}; the button changed, so it looks added")
                        self.want_vas = False
                    else:
                        notes.append(f"tapped 'Add plan' for the {msg} but could NOT confirm it was added")
                    if not self._sheet_open(hits):
                        self.active = self.want_vas or bool(self.pending_acc)
                        self._print(notes)
                        return notes

        still = []
        for kind, words in self.pending_acc:
            titles = [h for h in hits if h["kw"] in words and h["text"].lower() not in ("add", "add plan")]
            adds = [h for h in hits if h["text"].strip().lower() == "add"]
            options = []
            for t in titles:
                for a in adds:
                    if t["b"][1] - 40 <= a["b"][1] <= t["b"][3] + 320 and a["b"][0] > t["b"][0]:
                        options.append((self._price_near(hits, t["b"][1], a["b"][3]), t, a))
                        break
            if not options:
                still.append((kind, words))
                continue
            options.sort(key=lambda o: o[0] if self.lowest else 0)
            price, t, a = options[0]
            msg = f"{kind}: '{t['text'][:70]}'" + (f" (₹{price:,.0f})" if price != float("inf") else "")
            ok, hits = self._tap_verified(a, hits)
            if ok:
                self.done.append(msg)
                notes.append(f"tapped 'Add' for {msg}; the button changed, so it looks added")
            else:
                still.append((kind, words))
                notes.append(f"tapped 'Add' for {msg} but could NOT confirm it was added: add it yourself")
        self.pending_acc = still
        self.active = self.want_vas or bool(self.pending_acc)
        self._print(notes)
        return notes

    def _print(self, notes: list[str]) -> None:
        for n in notes:
            self.log(f"   [assist] {n}")
