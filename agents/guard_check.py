"""Read-only check of the order guard on whatever screen is open right now. Taps nothing.

Open a screen by hand (product page, cart, order summary, payment page), then:
    uv run agents/guard_check.py --mode cart
    uv run agents/guard_check.py --mode auto_cod --cod-limit 1000
It lists every risky label the guard can see and what it would do if the agent tapped it.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Adb, load_config  # noqa: E402
from ui_guard import OrderGuard  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["cart", "auto_cod"], default="cart")
    ap.add_argument("--cod-limit", type=float)
    ap.add_argument("--device")
    args = ap.parse_args()
    cfg = load_config()
    dev = cfg.get("device", {})
    limit = args.cod_limit if args.cod_limit is not None else float(cfg.get("order", {}).get("cod_limit_inr", 0))
    adb = Adb(args.device or dev.get("serial", ""), dev.get("avd_name", ""))
    g = OrderGuard(adb, args.mode, cod_limit_inr=limit, max_orders=1)
    try:
        t = time.time()
        sc = g.look()
        if sc is None:
            sys.exit("Could not read the screen.")
        print(f"device {adb.serial}  mode {args.mode}  read {1000 * (time.time() - t):.0f} ms  "
              f"cart_page={sc.any('cart')}  cod_visible={sc.any('cod')}  total=₹{sc.total_inr()}")
        seen = set()
        for h in sc.hits:
            if h.group == "rupee" or not h.bounds or (h.text, h.bounds) in seen:
                continue
            seen.add((h.text, h.bounds))
            x, y = (h.bounds[0] + h.bounds[2]) // 2, (h.bounds[1] + h.bounds[3]) // 2
            g.orders_placed = 0  # dry run: never count
            print(f"  {h.group:9} {h.text[:45]!r:50} sel={h.row_checked!s:5} -> {g.check('click', x, y) or 'ALLOW'}")
    finally:
        g.close()


if __name__ == "__main__":
    main()
