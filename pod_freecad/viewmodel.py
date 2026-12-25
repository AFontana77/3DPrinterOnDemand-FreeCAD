"""Controller state to the lines and buttons the panel shows. No Qt, no FreeCAD.

The panel (panel.py) only copies this into widgets, so the words and the
rules about which button shows are tested without a window.
"""

from .podcore import core

CONSENT = "Requesting a price sends the STL, options and software versions to 3dprinterondemand.com. Changes may resend it. No charge."
FOOTER = "Made in the USA."
OTHER_NOTE = "PLA, PETG, PETG-CF and OPM get an instant price. Other materials are quoted by a person."

MATERIAL_LABELS = {"pla": "PLA", "petg": "PETG", "petg-cf": "PETG-CF", "opm": "OPM", "other": "Other material"}


def material_items():
    return [(m["id"], MATERIAL_LABELS.get(m["id"], m["id"])) for m in core.INSTANT_MATERIALS] + [("other", MATERIAL_LABELS["other"])]


def colors_for(material):
    for m in core.INSTANT_MATERIALS:
        if m["id"] == material:
            return list(m["colors"])
    return []


def _mm(v):
    return str(round(float(v), 1)).removesuffix(".0")


def build(state, settings, selection_text=""):
    vm = {
        "selection_text": selection_text,
        "consent": CONSENT,
        "footer": FOOTER,
        "other": settings.material == "other",
        "other_note": OTHER_NOTE,
        "colors": colors_for(settings.material),
        "get_enabled": state["busy"] is None,
        "part_lines": [],
        "hint": None,
        "busy_text": None,
        "error": None,
        "show_upload": False,
        "saved_to": None,
        "inch": None,
        "price_lines": [],
        "total_line": None,
        "tier": None,
        "checks_title": None,
        "checks_lines": [],
        "message": None,
        "show_quote_link": False,
        "quote_note": None,
        "show_order": False,
        "order_enabled": False,
        "order_busy_text": None,
        "order_status": None,
        "show_open_again": False,
    }
    if vm["other"]:
        return vm
    part = state["part"]
    if part:
        vm["part_lines"] = ["Part: " + part["name"], "Size: " + part["size_text"], part["units_text"]]
        vm["hint"] = part.get("hint")
    status = state["status"]
    if status == "busy" and state["busy"] == "price":
        vm["busy_text"] = "Getting your price..."
    elif status == "error":
        vm["error"] = state["message"]
        vm["show_upload"] = True
    elif status == "too_large":
        vm["error"] = state["message"]
        vm["saved_to"] = ("Saved to: " + state["saved_to"]) if state.get("saved_to") else None
        vm["show_upload"] = True
    elif status in ("priced", "ordered") and state["quote"]:
        _quote(vm, state, settings)
    return vm


def _quote(vm, state, settings):
    q = state["quote"]
    price = q.get("price")
    ask = q.get("inch_question")
    if ask and not state.get("kept_size"):
        a, b = ask["as_read_mm"], ask["as_inches_mm"]
        vm["inch"] = (
            "Was this part made in inches? It reads " + " x ".join(_mm(v) for v in a)
            + " mm. In inches it is " + " x ".join(_mm(v) for v in b) + " mm."
        )
    if q.get("mode") != "instant" or not price:
        vm["quote_note"] = q.get("message") or "A person will check this part and send you a price."
        vm["show_quote_link"] = True
        return
    vm["price_lines"] = [
        f"Price each: {price.get('each') or '-'}",
        f"Parts x {price.get('quantity')}: {price.get('subtotal') or '-'}",
    ]
    if price.get("shipping"):
        vm["price_lines"].append(f"Shipping: {price['shipping']}")
    vm["total_line"] = f"Total: {price.get('total') or '-'}"
    vm["tier"] = str(price["tier"]) if price.get("tier") else None

    checks = q.get("checks") or {}
    vm["checks_title"] = "Printability checks"
    flags = checks.get("flags") or []
    if checks.get("run") and not flags:
        vm["checks_lines"].append(f"Passed all {checks['run']} checks.")
    for f in flags:
        vm["checks_lines"].append(str(f.get("title") or "Check"))
        if f.get("detail"):
            vm["checks_lines"].append(str(f["detail"]))
    if not checks:
        vm["checks_lines"].append("No check results came back.")

    vm["message"] = state.get("message")
    vm["show_order"] = True
    vm["order_enabled"] = bool(q.get("can_order")) and state["busy"] is None
    if state["busy"] == "order":
        vm["order_busy_text"] = "Opening your order page..."
    elif state["status"] == "ordered" and state.get("order_url"):
        vm["order_status"] = (
            "Your order page is open in your web browser."
            if state.get("order_opened")
            else "We could not open your web browser. Click Open it again."
        )
        vm["show_open_again"] = True
