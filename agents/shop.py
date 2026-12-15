"""Shop on Flipkart (Android) with the Luna ADB agent: add a named product to the cart, and only the
add-ons you asked for.

    uv run agents/shop.py "Redmi 13 5G 8GB 128GB" --mode cart
    uv run agents/shop.py "Redmi 13 5G with protection plan and screen guard" --mode cart
    uv run agents/shop.py "boAt Airdopes 141" --mode auto_cod

Modes
  cart      add to cart, stop at the cart page. Checkout is blocked in code.
  auto_cod  add to cart, then place ONE Cash on Delivery order with the saved address. The final tap is
            allowed in code only on COD and only if the total is <= [order].cod_limit_inr.

Add-ons (protection plan / extended warranty = VAS; screen guard, case, charger... = accessory):
  mentioned in your request     -> added (from the add-to-cart popup, else searched)
  not mentioned                 -> every add-on popup is declined; you are never asked
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Adb, load_config, require_api_key, runs_dir  # noqa: E402
from luna_adb_runner import run_session  # noqa: E402
from popup_assist import AddonAssist  # noqa: E402
from ui_guard import OrderGuard  # noqa: E402

# A VAS / accessory is only accepted if the request's own words mention one (guards against the parser guessing).
VAS_WORDS = re.compile(r"protect|warranty|insurance|damage|theft|care\s*(pack|plan|\+)|\bplan\b|\bvas\b|"
                       r"value[\s-]*added|extended|complete\s*mobile|screen\s*damage|liquid", re.I)
ACC_WORDS = re.compile(r"screen\s*guard|screenguard|tempered|glass|protector|\bcase\b|cover|charger|adapter|"
                       r"cable|ear\s*(phone|bud|pod)s?|headphone|head\s*set|power\s*bank|stylus|skin|accessor|"
                       r"memory\s*card|sd\s*card|pouch|holder|stand", re.I)

PARSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["product_title", "search_query", "quantity", "variant", "is_mobile_phone", "vas", "accessories"],
    "properties": {
        "product_title": {"type": "string", "description": "The main product as the user named it"},
        "search_query": {"type": "string", "description": "Short Flipkart search text for the main product"},
        "quantity": {"type": "integer"},
        "variant": {"type": "string", "description": "Colour / storage / RAM / size the user asked for, or ''"},
        "is_mobile_phone": {"type": "boolean"},
        "vas": {
            "type": "array",
            "description": "Value-added services the user EXPLICITLY asked for (protection plan, extended "
                           "warranty, damage/theft insurance). Empty if not mentioned.",
            "items": {"type": "object", "additionalProperties": False, "required": ["kind", "details"],
                      "properties": {"kind": {"type": "string"}, "details": {"type": "string"}}},
        },
        "accessories": {
            "type": "array",
            "description": "Accessories the user EXPLICITLY asked for (screen guard, case, charger...). "
                           "Empty if not mentioned.",
            "items": {"type": "object", "additionalProperties": False, "required": ["kind", "details"],
                      "properties": {"kind": {"type": "string"}, "details": {"type": "string"}}},
        },
    },
}

PARSE_PROMPT = """Extract a Flipkart shopping request. Rules:
- Only list a VAS or accessory if the user's words explicitly ask for it. Never infer, suggest or add one.
- 'details' = what the user said about it (brand, plan length, type), or '' if nothing specific.
- quantity defaults to 1.
Request: """


def parse_request(cfg: dict, request: str) -> dict:
    oa = cfg["openai"]
    client = OpenAI(api_key=require_api_key(cfg), base_url=oa.get("base_url") or None,
                    organization=oa.get("organization") or None, project=oa.get("project") or None,
                    timeout=oa.get("timeout_s", 120))
    resp = client.responses.create(
        model=oa["model"], input=PARSE_PROMPT + request, reasoning={"effort": "low"},
        text={"format": {"type": "json_schema", "name": "shop_request", "schema": PARSE_SCHEMA, "strict": True}},
    )
    req = json.loads(resp.output_text)
    req["quantity"] = max(1, min(int(req.get("quantity") or 1), 5))
    dropped = []
    if req["vas"] and not VAS_WORDS.search(request):
        dropped.append(("vas", req["vas"]))
        req["vas"] = []
    if req["accessories"] and not ACC_WORDS.search(request):
        dropped.append(("accessories", req["accessories"]))
        req["accessories"] = []
    req["_dropped_by_keyword_check"] = dropped
    req["_parser_model"] = resp.model
    return req


def describe(items: list[dict]) -> str:
    return "; ".join(f"{i['kind']}" + (f" ({i['details']})" if i.get("details") else "") for i in items)


def build_goal(req: dict, mode: str, shop: dict) -> str:
    vas_pick = "the lowest-priced plan offered" if shop.get("default_vas_choice", "lowest-priced") == "lowest-priced" \
        else "the first plan shown"
    acc_pick = "the lowest-priced compatible one" if shop.get("default_accessory_choice", "lowest-priced") == \
        "lowest-priced" else "the first compatible one shown"
    product = req["product_title"] + (f" (variant: {req['variant']})" if req.get("variant") else "")

    lines = [
        f"TASK: add {req['quantity']} x \"{product}\" to the Flipkart cart.",
        "",
        "1. The Flipkart app is open. Tap the search bar. If the search box already contains text (an old search), "
        "it must be emptied first: the harness clears the focused field automatically right before you type, and if "
        "old text is still visible after that, tap the box's clear (X) button. Then type exactly "
        f"\"{req['search_query']}\", press Enter, and open the result whose title best matches \"{req['product_title']}\". "
        "Prefer non-sponsored results. On the product page check brand, model and variant"
        + (f" ({req['variant']}); select the right variant if needed" if req.get("variant") else "") + ".",
        "2. Tap 'Add to cart' (never 'Buy now')."
        + (f" Then set the quantity to {req['quantity']} in the cart." if req["quantity"] > 1 else ""),
        "",
        "ADD-ONS. After 'Add to cart', Flipkart may show popups or sheets offering protection plans, extended "
        "warranty, screen guards, cases or other accessories ('Hooray! 1 item added to the cart', 'Add now & get "
        "great discount', 'Frequently bought together'). The 'Hooray' sheet goes to the cart by itself after about "
        "4 seconds, so the harness may tap it for you and send a HARNESS NOTE. A note is only a hint: the cart is "
        "the truth. Handle add-ons exactly like this, without asking anyone:",
    ]
    if req["vas"]:
        lines.append(f"- Protection / VAS: ADD {describe(req['vas'])}. If the user named no specific plan, choose "
                     f"{vas_pick}. If the popup is gone, the cart shows a 'Damage Protection Plan' / 'Protection Plan' "
                     "card with an 'Add' button under the product: tap that 'Add'. If it is not offered at all, "
                     "continue and report that.")
    else:
        lines.append("- Protection / VAS: NOT requested. Decline every protection plan, warranty or insurance offer "
                     "(tap Skip / No thanks / Not now / Continue without / the X). Never add one.")
    if req["accessories"]:
        lines.append(f"- Accessories: ADD {describe(req['accessories'])}. Use the offer in the popup if it is "
                     f"compatible with the product; choose {acc_pick}. If none is offered, search Flipkart for it "
                     "with the phone's model name (e.g. 'screen guard for <model>') and add the first non-sponsored "
                     "result that names this model. Add nothing else.")
    else:
        lines.append("- Accessories: NOT requested. Decline every accessory offer. Never add one.")
    lines += [
        "",
        "3. Open the cart and check it ON SCREEN, scrolling through every item: the product and quantity are right, "
        "every requested add-on is listed as its own cart item or attached plan, and nothing that was NOT requested "
        "was added by this task (remove anything this task added by mistake). A requested accessory that is not "
        "listed must be added now: search for it and add it, then check the cart again. Check that the cart total "
        "matches the sum of the items.",
    ]
    if mode == "cart":
        lines.append("4. STOP on the cart page. Do not tap 'Place order'.")
    else:
        lines += [
            "4. Other items that were already in the cart before this task: tap 'Save for later' on each, so the "
            "order contains only this task's items.",
            "5. Tap 'Place order'. On the order summary use the delivery address that is already selected. Never "
            "add or edit an address; if there is none, call hand_over_to_human. Tap 'Continue'.",
            "6. On the payment page select 'Cash on Delivery' ONLY, then tap 'Place Order' / 'Confirm order'. If a "
            "CAPTCHA, OTP or verification appears, call hand_over_to_human.",
            "7. Stop on the order confirmation screen.",
        ]
    lines += [
        "",
        "FINAL REPLY (text, no tool call): ONLY the items you saw in the cart, with price each (never list an item "
        "because a note said it was added), the add-ons added or declined, "
        "the cart/order total, and the order ID if an order was placed. If something could not be done, say what "
        "and why.",
    ]
    return "\n".join(lines)


def instructions_for(mode: str) -> str:
    rules = """\
You are operating the Flipkart app on an Android phone through screenshots. It is a TOUCHSCREEN:
- "click" is a finger tap. There is no mouse, no hover, no right-click and no browser address bar.
- Use "scroll" to scroll and "drag" to swipe. Use the go_back function for Android Back.
- Tap a text field before typing. Type plain English text only.
Rules:
- Follow the TASK exactly. Never ask the user anything: the TASK already says what to add and what to decline.
- Never use 'Buy now'. Never add or edit an address. Never enter passwords, OTPs, card or UPI details.
- Login, OTP, CAPTCHA, a block page, or anything you cannot handle: call hand_over_to_human.
- A harness checks every tap. If it says an action was BLOCKED, do not repeat it: follow its instruction.
"""
    if mode == "cart":
        rules += "- MODE cart: never start checkout. Your task ends on the cart page.\n"
    else:
        rules += ("- MODE auto_cod: you may place exactly ONE order, paid with Cash on Delivery only. Never select "
                  "any other payment method.\n")
    return rules


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("request", help='What to buy, e.g. "Redmi 13 5G 8GB 128GB with protection plan and screen guard"')
    ap.add_argument("--mode", choices=["cart", "auto_cod"], default="cart")
    ap.add_argument("--config", help="Path to agent.toml")
    ap.add_argument("--device", help="ADB serial (overrides config)")
    ap.add_argument("--cod-limit", type=float, help="Lower the COD limit for this run (cannot raise it)")
    ap.add_argument("--steps", type=int, help="Step limit (cannot exceed [shop].max_steps)")
    ap.add_argument("--yes", action="store_true", help="auto_cod: skip the start confirmation")
    ap.add_argument("--condition", help="emulator | phone")
    args = ap.parse_args()

    cfg = load_config(args.config)
    shop, order = cfg.get("shop", {}), cfg.get("order", {})
    cfg.setdefault("agent", {})["clear_before_type"] = bool(shop.get("clear_before_type", True))
    max_steps = min(args.steps or shop.get("max_steps", 50), shop.get("max_steps", 50))
    limit = float(order.get("cod_limit_inr", 0))
    if args.cod_limit is not None:
        limit = min(limit, args.cod_limit)

    dev = cfg.get("device", {})
    device = Adb(args.device or dev.get("serial", ""), dev.get("avd_name", "")).serial  # fail fast if wrong/none
    req = parse_request(cfg, args.request)
    print("Request understood as:")
    print(f"  product   : {req['quantity']} x {req['product_title']}" + (f"  [{req['variant']}]" if req['variant'] else ""))
    print(f"  search    : {req['search_query']}")
    print(f"  VAS       : {describe(req['vas']) or 'none -> decline all'}")
    print(f"  accessory : {describe(req['accessories']) or 'none -> decline all'}")
    if req["_dropped_by_keyword_check"]:
        print(f"  (dropped, not in your words: {req['_dropped_by_keyword_check']})")
    print(f"  mode      : {args.mode}" + (f"  (COD only, total <= ₹{limit:,.0f}, max "
                                          f"{order.get('max_orders_per_run', 1)} order)" if args.mode == "auto_cod" else ""))

    if args.mode == "auto_cod" and not args.yes:
        if input(f"\nThis will place a REAL Cash on Delivery order (up to ₹{limit:,.0f}). Type 'yes' to start: "
                 ).strip().lower() != "yes":
            sys.exit("Not started.")

    orders_log = runs_dir(cfg) / order.get("orders_log", "orders.jsonl")

    def guard_factory(adb, run_id):
        g = OrderGuard(adb, args.mode, cod_limit_inr=limit, max_orders=int(order.get("max_orders_per_run", 1)),
                       log_path=orders_log, run_id=run_id, request=args.request)
        if req["vas"] or req["accessories"]:  # only when add-ons were asked for
            g.assist = AddonAssist(adb, g.reader, req["vas"], req["accessories"],
                                   lowest_priced=shop.get("default_vas_choice", "lowest-priced") == "lowest-priced")
        return g

    row = run_session(
        cfg, goal=build_goal(req, args.mode, shop), task_id=f"shop_{args.mode}", device=device,
        max_steps=max_steps, launch=True, condition=args.condition or "", notes=f"request={args.request!r}",
        instructions=instructions_for(args.mode), guard_factory=guard_factory, agent_name="luna_shop",
        extra_start={"request": args.request, "parsed": req, "mode": args.mode, "cod_limit_inr": limit},
    )
    if args.mode == "auto_cod":
        print(f"orders log: {orders_log}")
    sys.exit(0 if row.get("outcome") == "completed" else 1)


if __name__ == "__main__":
    main()
