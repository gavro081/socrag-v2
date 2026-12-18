"""Markdown header convention shared by the repository uploader and Docs Lambda."""
import re
from pathlib import Path

HEADER = re.compile(r"\A\s*<!--(.*?)-->\s*", re.DOTALL)
FIELDS = {
    "title": "title",
    "authority_url": "source_url",
    "document_date": "document_date",
    "current_status": "current_status",
    "last_verified": "last_verified",
    "assistant_note": "assistant_note",
    "doc_type": "doc_type",
}


def attributes_for(filename: str, header: str) -> dict:
    attributes = {}
    for field in header.split(" | "):
        key, sep, value = field.partition(":")
        key, value = key.strip(), value.strip()
        if sep and key in FIELDS and value not in {"", "unresolved", "none"}:
            attributes[FIELDS[key]] = value
    attributes.setdefault("title", Path(filename).stem)
    return attributes
