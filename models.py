import re
from typing import Any, Optional
from pydantic import BaseModel, model_validator


def parse_gbp(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return round(float(val), 2) if val > 0 else None
    if isinstance(val, dict):
        for key in ("amount", "now", "min", "minPrice", "price", "value"):
            if key in val:
                parsed = parse_gbp(val[key])
                if parsed is not None:
                    return parsed
        return None
    nums = re.findall(r"\d+(?:\.\d+)?", str(val).replace(",", ""))
    return round(float(nums[0]), 2) if nums else None


class NextProduct(BaseModel):
    sku_key: str = ""
    item_id: str
    option_code: str = "00"
    title: str
    brand: str = "Next"
    department: str = "General"
    category: str = "General"
    url: str
    price: Optional[float] = None
    was_price: Optional[float] = None
    suit_total_price: Optional[float] = None
    effective_price: Optional[float] = None
    price_type: str = "single"
    stock_status: str = "In Stock"
    matched_queries: str = ""

    @model_validator(mode="before")
    @classmethod
    def normalize_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        item_id = str(data.get("item_id") or "").strip().upper()
        option_code = str(data.get("option_code") or "00").strip().upper()
        if len(item_id) == 8 and option_code == "00":
            option_code = item_id[6:]
            item_id = item_id[:6]

        data["item_id"] = item_id
        data["option_code"] = option_code or "00"
        data["sku_key"] = f"{data['item_id']}:{data['option_code']}"

        raw_price_str = str(data.get("price") or "")
        p = parse_gbp(data.get("price"))
        was = parse_gbp(data.get("was_price"))
        suit = parse_gbp(data.get("suit_total_price"))

        if ("-" in raw_price_str or data.get("price_type") == "range") and p is not None:
            data["price_type"] = "range"
            data["effective_price"] = p
        elif p is not None:
            data["price_type"] = "single"
            data["effective_price"] = p
        elif suit is not None:
            data["price_type"] = "suit_set"
            data["effective_price"] = suit
        else:
            data["price_type"] = "unavailable"
            data["effective_price"] = None

        data["price"] = p
        data["was_price"] = was
        data["suit_total_price"] = suit

        if not data.get("brand"):
            data["brand"] = "Next"
        if not data.get("department"):
            data["department"] = "General"
        if not data.get("category"):
            data["category"] = "General"

        return data