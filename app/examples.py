"""Filled-in examples, sample sentences and instructions prepared for each form. The content is in assets/examples.json."""
import json
from functools import cache
from pathlib import Path


@cache
def _all():
    try:
        return json.loads((Path(__file__).parent / "assets" / "examples.json").read_text("utf-8"))
    except (OSError, ValueError):  # Forms must be usable even without examples
        return {}


def get(form):
    """{"sample": {field: value}, "texts": {field: [{"name": sample name, "text": sample}]}, "guide": [text], "law": [{"name": material name, "url": address}]}"""
    return _all().get(form["id"], {})
