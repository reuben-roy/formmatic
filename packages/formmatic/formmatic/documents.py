from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fill_tools.inspect_form import FormSchema, inspect_form
from playwright.sync_api import Page

TYPES = {
    ".pdf": ("application/pdf", b"%PDF-"),
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
}
LIMIT = 10 * 1024 * 1024
Data = dict[str, Any]


def offers(schema: FormSchema, scope: str) -> dict[str, Data]:
    result: dict[str, Data] = {}
    for i, upload in enumerate(schema.uploads, 1):
        if upload["frame"] or upload["occupied"]:
            continue
        payload = json.dumps([scope, upload, i], sort_keys=True).encode()
        result[hashlib.sha256(payload).hexdigest()[:24]] = upload
    return result


def public_uploads(schema: FormSchema, scope: str) -> list[Data]:
    return [
        {"id": key, **{k: u[k] for k in ("label", "section", "accept", "required")}}
        for key, u in offers(schema, scope).items()
    ]


def _read(path: Path, accept: str) -> tuple[str, bytes]:
    suffix = path.suffix.lower()
    if suffix not in TYPES or path.is_symlink() or not path.is_file():
        raise ValueError("Choose a regular PDF, PNG or JPEG file")
    mime, magic = TYPES[suffix]
    allowed = {s.strip().lower() for s in accept.split(",") if s.strip()}
    if allowed and not allowed.intersection({mime, suffix, mime.partition("/")[0] + "/*", "*/*"}):
        raise ValueError("The form does not accept this file type")
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT or not data.startswith(magic):
        raise ValueError("Invalid file header or larger than 10 MiB")
    return mime, data


def attach(page: Page, scope: str, target: str, path: Path, origin: str) -> Data:
    if not origin.startswith("https://") or page.evaluate("location.origin") != origin:
        raise ValueError("An exact HTTPS origin is required")
    schema = inspect_form(page)
    upload = offers(schema, scope).get(target)
    if not upload:
        raise ValueError("Stale, occupied or unknown upload. Read the form again.")
    mime, data = _read(path, upload["accept"])
    locator = page.locator(upload["selector"])
    if locator.count() != 1:
        raise ValueError("Ambiguous upload")
    node = locator.element_handle(timeout=1000)
    if not node or not node.evaluate(
        """(el, [origin, token]) => el.isConnected &&
        JSON.stringify(window.__ffUploads.get(el))===JSON.stringify(token) &&
        location.origin===origin && el.matches('input[type=file]:enabled') &&
        el.getClientRects().length && !el.files.length &&
        (!el.form || new URL(el.form.action,location.href).origin===origin)""",
        [origin, upload["token"]],
    ):
        raise ValueError("Upload target changed or belongs to a different origin")
    node.set_input_files({"name": path.name, "mimeType": mime, "buffer": data}, timeout=3000)
    expected = hashlib.sha256(data).hexdigest()
    for delay in (100, 400):
        page.wait_for_timeout(delay)
        current = inspect_form(page)
        match = [
            u
            for u in current.uploads
            if {**u, "occupied": False, "token": upload["token"]} == upload and u["occupied"]
        ]
        if len(match) != 1 or locator.count() != 1 or page.evaluate("location.origin") != origin:
            raise ValueError("The page did not retain the attachment. Check before retrying.")
        actual = locator.evaluate(
            """async el => {
          if(el.files?.length!==1) return null;
          const file=el.files[0];
          const hash=await crypto.subtle.digest('SHA-256',await file.arrayBuffer());
          return [file.name,file.type,Array.from(new Uint8Array(hash),
            b=>b.toString(16).padStart(2,'0')).join('')];
        }""",
            timeout=1500,
        )
        if actual != [path.name, mime, expected]:
            raise ValueError("Attachment verification failed. Check before retrying.")
    return {"status": "attached", "label": upload["label"], "origin": origin}
