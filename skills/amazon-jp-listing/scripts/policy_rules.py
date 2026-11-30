"""Fingerprint rules that affect validation or content review, excluding dates."""
import hashlib
import json
from pathlib import Path


def category_field_layout(policy, category):
    return next((layout for layout in policy.get("category_field_layouts", [])
                 if category in layout["categories"]), {})


def rules_fingerprint(policy, category=None):
    keys = ("default_limits", "editorial_targets", "sites", "semantic_checks", "semantic_guidance", "media_checks",
            "media_limits", "title_compliance", "compatibility_lists", "keyword_inputs")
    rules = {key: policy.get(key) for key in keys}
    layout = category_field_layout(policy, category)
    if layout:
        reference = Path(__file__).resolve().parents[1] / layout["reference"]
        rules["category_field_layout"] = {"settings": layout, "instructions": reference.read_text(encoding="utf-8")}
    raw = json.dumps(rules, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
