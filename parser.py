import json
import re
from typing import Any, Iterable
from models import NextProduct, parse_gbp

KNOWN_BRANDS = (
    "Bath & Body Works",
    "Polo Ralph Lauren",
    "Joe Browns",
    "New Balance",
    "Calvin Klein",
    "Tommy Hilfiger",
    "Under Armour",
    "The North Face",
    "River Island",
    "Phase Eight",
    "White Stuff",
    "FatFace",
    "Ted Baker",
    "Reiss",
    "Lipsy",
    "Nike",
    "Adidas",
    "Converse",
    "Skechers",
    "Levi's",
    "Levis",
    "Puma",
    "Reebok",
    "Vans",
    "Asics",
    "Hoka",
    "On",
    "Barbour",
    "Superdry",
    "Jack & Jones",
    "Only & Sons",
    "Mango",
    "Boden",
    "Joules",
    "Hobbs",
    "Whistles",
    "Dune London",
    "Clarks",
    "Dr. Martens",
    "Ugg",
    "Crocs",
)


def infer_department(url: str, query_label: str) -> str:
    combined = f"{url} {query_label}".lower()
    if any(k in combined for k in ("/mens", "mens ", "men's", "boys")):
        return "Mens"
    if any(k in combined for k in ("/womens", "womens ", "women's", "girls", "lipsy")):
        return "Womens"
    if any(k in combined for k in ("/baby", "baby", "school uniform", "kids")):
        return "Kids & Baby"
    if any(k in combined for k in ("/home", "bedding", "duvet", "curtain", "cushion", "rug", "towel", "lighting", "chair", "kitchen")):
        return "Home"
    return "General"


def infer_brand(title: str, raw_brand: str = "") -> str:
    cleaned_raw = raw_brand.strip()
    if cleaned_raw and cleaned_raw.lower() != "next":
        return cleaned_raw
    lower_title = title.lower()
    for b in KNOWN_BRANDS:
        if lower_title.startswith(b.lower() + " ") or f" {b.lower()} " in lower_title:
            return b
    return "Next"


def clean_product_title(raw_title: str) -> str:
    # Strip trailing Next UK title metadata e.g. " (V17902) | £110" or " | £89"
    cleaned = re.sub(r"\s*\([A-Za-z0-9]{5,8}\)\s*(?:\|\s*£.*)?$", "", raw_title).strip()
    cleaned = re.sub(r"\s*\|\s*£\s*\d+(?:\.\d{2})?(?:\s*-\s*£\s*\d+(?:\.\d{2})?)?$", "", cleaned).strip()
    return cleaned or raw_title.strip()


def _walk_json_for_products(node: Any) -> Iterable[dict[str, Any]]:
    if isinstance(node, dict):
        has_id = any(k in node for k in ("itemNumber", "styleCode", "productCode", "id"))
        has_title = any(k in node for k in ("title", "name", "productName", "description"))
        has_price = any(k in node for k in ("price", "minPrice", "suitTotalPrice", "priceData", "formattedPrice"))
        if has_id and has_title and has_price:
            yield node
        for val in node.values():
            yield from _walk_json_for_products(val)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_json_for_products(item)


def _normalize_url(raw_url: str, style_id: str, item_id: str) -> str:
    if raw_url:
        if raw_url.startswith("http"):
            return raw_url
        if raw_url.startswith("/"):
            return f"https://www.next.co.uk{raw_url}"
        return f"https://www.next.co.uk/{raw_url}"
    if style_id and item_id:
        return f"https://www.next.co.uk/style/{style_id}/{item_id}"
    return f"https://www.next.co.uk/search?w={item_id}"


def map_raw_item(raw: dict[str, Any], query_label: str, default_dept: str) -> NextProduct | None:
    raw_id = str(
        raw.get("itemNumber")
        or raw.get("productCode")
        or raw.get("id")
        or raw.get("styleCode")
        or ""
    ).strip()
    if not raw_id or len(raw_id) < 4:
        return None

    style_id = str(raw.get("styleCode") or raw.get("styleId") or "").strip()
    option_code = str(raw.get("optionCode") or raw.get("colourCode") or raw.get("optionNumber") or "00").strip()
    raw_title = str(raw.get("title") or raw.get("name") or raw.get("productName") or "").strip()
    title = clean_product_title(raw_title)
    if not title or len(title) < 3:
        return None

    brand = infer_brand(title, str(raw.get("brand") or raw.get("brandName") or ""))
    dept = str(raw.get("department") or raw.get("gender") or default_dept).strip()
    category = str(raw.get("category") or raw.get("categoryName") or "General").strip()
    url = _normalize_url(str(raw.get("url") or raw.get("pdpUrl") or ""), style_id, raw_id)

    raw_price = raw.get("price") or raw.get("formattedPrice") or raw.get("priceData") or raw.get("minPrice")
    is_range = "-" in str(raw_price or "")
    price_val = parse_gbp(raw_price)
    was_val = parse_gbp(raw.get("wasPrice") or raw.get("originalPrice") or raw.get("previousPrice"))
    suit_val = parse_gbp(raw.get("suitTotalPrice") or raw.get("totalPrice"))

    stock_raw = str(raw.get("stockStatus") or raw.get("availability") or "In Stock").strip()
    stock_status = "Sold Out" if any(x in stock_raw.lower() for x in ("out", "sold", "unavailable")) else "In Stock"

    try:
        return NextProduct(
            item_id=raw_id,
            option_code=option_code,
            title=title,
            brand=brand,
            department=dept.title() if dept else default_dept,
            category=category.title() if category else "General",
            url=url,
            price=price_val,
            was_price=was_val,
            suit_total_price=suit_val,
            price_type="range" if (is_range and price_val is not None) else "single",
            stock_status=stock_status,
            matched_queries=query_label,
        )
    except Exception:
        return None


def parse_json_payload(payload: Any, page_url: str, query_label: str) -> list[NextProduct]:
    default_dept = infer_department(page_url, query_label)
    products: dict[str, NextProduct] = {}
    for node in _walk_json_for_products(payload):
        prod = map_raw_item(node, query_label, default_dept)
        if prod and prod.sku_key not in products:
            products[prod.sku_key] = prod
    return list(products.values())


def parse_dom_cards(dom_items: list[dict[str, Any]], page_url: str, query_label: str) -> list[NextProduct]:
    default_dept = infer_department(page_url, query_label)
    products: dict[str, NextProduct] = {}
    seen_styles: set[str] = set()

    for card in dom_items:
        href = str(card.get("href") or "")
        match = re.search(r"/style/([a-zA-Z0-9]+)/([a-zA-Z0-9]+)", href)
        style_id = match.group(1).lower() if match else ""
        item_id = match.group(2) if match else str(card.get("itemId") or "").strip()
        if not item_id:
            continue

        raw_title = str(card.get("title") or "").strip()
        card_text = str(card.get("text") or "")
        combined_text = f"{raw_title} {card_text}"

        # Skip colour swatch sub-links (short colour labels with no price and already-seen style_id)
        prices = re.findall(r"£\s*\d+(?:\.\d{2})?(?:\s*-\s*£\s*\d+(?:\.\d{2})?)?", combined_text)
        if not prices and (style_id in seen_styles or len(raw_title.split()) <= 3):
            continue

        title = clean_product_title(raw_title)
        if not title or len(title) < 4:
            continue

        was_match = re.search(r"was\s*£\s*(\d+(?:\.\d{2})?)", combined_text, re.IGNORECASE)
        is_suit = "suit" in combined_text.lower() and "total" in combined_text.lower()

        raw_main = prices[0] if prices else None
        is_range = "-" in str(raw_main or "")
        main_price_val = parse_gbp(raw_main)
        was_price_val = parse_gbp(was_match.group(1)) if was_match else None
        brand = infer_brand(title)

        try:
            prod = NextProduct(
                item_id=item_id,
                title=title,
                brand=brand,
                department=default_dept,
                url=_normalize_url(href, style_id, item_id),
                price=None if is_suit else main_price_val,
                was_price=was_price_val,
                suit_total_price=main_price_val if is_suit else None,
                price_type="range" if (is_range and not is_suit and main_price_val is not None) else "single",
                matched_queries=query_label,
            )
            if prod.sku_key not in products:
                products[prod.sku_key] = prod
                if style_id:
                    seen_styles.add(style_id)
        except Exception:
            continue

    return list(products.values())


def parse_next_response(raw_text: str, page_url: str, query_label: str) -> list[NextProduct]:
    default_dept = infer_department(page_url, query_label)
    products: dict[str, NextProduct] = {}

    stripped = raw_text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            return parse_json_payload(json.loads(stripped), page_url, query_label)
        except json.JSONDecodeError:
            pass

    for script_body in re.findall(r"<script[^>]*>(.*?)</script>", raw_text, flags=re.DOTALL | re.IGNORECASE):
        body = script_body.strip()
        if not body or '"itemNumber"' not in body:
            continue
        if body.startswith("{") or body.startswith("["):
            try:
                data = json.loads(body)
                for node in _walk_json_for_products(data):
                    prod = map_raw_item(node, query_label, default_dept)
                    if prod and prod.sku_key not in products:
                        products[prod.sku_key] = prod
            except Exception:
                continue

    return list(products.values())