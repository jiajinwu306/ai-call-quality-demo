"""Fictional brand configuration for the public demo.

All brands and rules in this module are synthetic. A real deployment should
load these options from the brand's quality standard or an external config
store instead of hard-coding them here.
"""

DEFAULT_BRAND_CONFIG = {
    "exclude_no_intent": False,
    "exclude_marked_phones": False,
}

DEMO_BRAND_CONFIG = {
    "品牌 A": {
        **DEFAULT_BRAND_CONFIG,
        "exclude_no_intent": True,
        "exclude_marked_phones": True,
    },
    "品牌 B": {
        **DEFAULT_BRAND_CONFIG,
    },
}


def get_brand_config(brand: str) -> dict:
    """Return a copy of the effective configuration for a brand."""
    return {
        **DEFAULT_BRAND_CONFIG,
        **DEMO_BRAND_CONFIG.get((brand or "").strip(), {}),
    }
