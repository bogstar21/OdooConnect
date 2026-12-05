"""Which Odoo models the tool can import, and in what order.

To support a new model: add it here, in dependency order (a model must come
AFTER every model it references via "match by legacy ID").
"""

SUPPORTED_MODELS = {
    "product.category": {
        "label": "Product categories",
        "keywords": ["categor"],
        "self_ref": "parent_id",
    },
    "res.partner": {
        "label": "Partners (customers & vendors)",
        "keywords": ["partner", "customer", "client", "vendor", "supplier", "contact"],
        "self_ref": "parent_id",
    },
    "product.template": {
        "label": "Products",
        "keywords": ["product", "item", "article"],
        "self_ref": None,
    },
}

# Dependency order = order of the dict above.
IMPORT_ORDER = list(SUPPORTED_MODELS)

BATCH_SIZE = 100
EXTERNAL_ID_MODULE = "__import__"
# Passed to every load() call: no chatter noise, same flag Odoo's importer uses.
LOAD_CONTEXT = {"tracking_disable": True, "import_file": True}


def suggest_model(filename: str) -> str:
    """Very simple filename guess (no AI): first model whose keyword appears."""
    name = filename.lower()
    # Dict order puts categories first, so "product_categories.csv" is not
    # mistaken for products.
    for model, cfg in SUPPORTED_MODELS.items():
        if any(k in name for k in cfg["keywords"]):
            return model
    return ""
