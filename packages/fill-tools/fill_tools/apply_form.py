"""apply_html_form and validate_completed_form: type-specific operations, each read back. Nothing here can press Submit."""

from __future__ import annotations

import re
import time
from typing import Any

from playwright.sync_api import Error, Locator, Page

from .inspect_form import Field, FormSchema, inspect_form

WRITE_TEXT = r"""plan => {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  const changed = new MutationObserver(() => {});
  changed.observe(document, {subtree:true, childList:true, attributes:true, characterData:true});
  const written = [];
  const matches = (el, text, kind) => el.isConnected && el.type === kind &&
    (kind === 'tel' ? /\d/.test(text) && text.replace(/\D/g, '') === el.value.replace(/\D/g, '')
                    : el.value === text);
  try {
    for (const [selector, text, kind] of plan) {
      const el = document.querySelector(selector);
      if (!el || !['text','email','url','tel','number'].includes(kind) || el.type !== kind ||
          el.value || el.matches(':disabled,[readonly],[aria-disabled=true],[aria-readonly=true]') ||
          !el.getClientRects().length || getComputedStyle(el).visibility !== 'visible' ||
          el.closest('[hidden],[aria-hidden=true]')) break;
      setter.call(el, text);
      el.dispatchEvent(new InputEvent('input', {
        bubbles:true, composed:true, data:text, inputType:'insertText'
      }));
      if (matches(el, text, kind))
        el.dispatchEvent(new Event('change', {bubbles:true}));
      written.push([el, text, kind]);
      if (changed.takeRecords().length || !el.isConnected ||
          el.value !== text || !el.validity.valid) break;
    }
    return written.map(([el, text, kind]) => matches(el, text, kind) && el.validity.valid);
  } finally {
    changed.disconnect();
  }
}"""


def apply_batch(page: Page, plan: list[tuple[Field, str]]) -> list[bool]:
    """Return readbacks for the attempted prefix. Reinspect before processing any remainder."""
    if not plan:
        return []
    frame = plan[0][0].frame
    if any(not field.plain or field.frame != frame or field.occupied() for field, _ in plan):
        raise ValueError("Batch requires empty plain text fields in one frame")
    return page.frames[frame].evaluate(
        WRITE_TEXT, [(f.selector, value, f.type) for f, value in plan]
    )


def needs_observation(page: Page, schema: FormSchema) -> bool:
    if schema.reactive or len(schema.frames) > 1:
        return True
    if schema.has_next:
        return False
    if schema.dormant or page.evaluate("""() => Array.from(document.scripts).some(
        s => s.src || !['application/json','application/ld+json'].includes(s.type.toLowerCase())
    )"""):
        return True
    try:
        connection = page.context.new_cdp_session(page)
        try:
            events: list[tuple[str, str, bool]] = []
            for root in ("document", "window"):
                node = connection.send("Runtime.evaluate", {"expression": root})["result"]
                result = connection.send(
                    "DOMDebugger.getEventListeners",
                    {"objectId": node["objectId"], "depth": -1, "pierce": True},
                )
                events.extend(
                    (root, item["type"], item["useCapture"])
                    for item in result["listeners"]
                    if item["type"] != "submit"
                )
            return sorted(events) != [("document", "change", True), ("document", "input", True)]
        finally:
            connection.detach()
    except Error:
        return True


def wait_for_reveal(page: Page) -> None:
    page.evaluate("""() => new Promise(resolve => {
      const start = performance.now();
      let timer;
      const done = () => {
        clearTimeout(timer);
        clearTimeout(limit);
        observer.disconnect();
        resolve();
      };
      const limit = setTimeout(done, 800);
      const observer = new MutationObserver(() => {
        clearTimeout(timer);
        const elapsed = performance.now() - start;
        timer = setTimeout(done, Math.min(800 - elapsed, Math.max(80, 350 - elapsed)));
      });
      observer.observe(document, {subtree:true, childList:true, attributes:true});
      timer = setTimeout(done, 350);
    })""")


def unchanged(page: Page, fields: list[Field]) -> bool:
    if len(page.frames) != 1 or any(f.frame or f.component_group for f in fields):
        return False
    return bool(
        page.evaluate(
            "xs => window.__ffCurrent?.(xs) || false",
            [(f.selector, f.value) for f in fields],
        )
    )


def _choose(page: Page, field: Field, box: Locator, value: str) -> None:
    popup = box
    if field.type == "combobox":
        if not field.owner or any(c.isspace() for c in field.owner):
            raise ValueError("Cannot identify a unique list for this control")
        owner = page.frames[field.frame].evaluate("id => CSS.escape(id)", field.owner)
        popup = page.frames[field.frame].locator(f"#{owner}[role=listbox]")
        box.click(timeout=2000)
        if box.evaluate("e => e.matches('input:not([readonly])')"):
            box.fill(value, timeout=2000)
        popup.wait_for(state="visible", timeout=2000)
        if (
            box.evaluate("e => e.getAttribute('aria-controls') || e.getAttribute('aria-owns')")
            != field.owner
        ):
            raise ValueError("Dropdown changed while opening")
    option = popup.get_by_role("option", name=value, exact=True)
    option.wait_for(state="visible", timeout=2000)
    if option.is_disabled():
        raise ValueError("Option unavailable")
    expanded = box.get_attribute("aria-expanded")
    option.click(timeout=2000)
    until = time.monotonic() + 0.5
    while time.monotonic() < until:
        selected = popup.get_by_role(
            "option", name=value, exact=True, selected=True, include_hidden=True
        )
        if selected.count() == 1 or (
            expanded == "true"
            and box.get_attribute("aria-expanded", timeout=500) == "false"
            and not popup.is_visible()
        ):
            return
        page.wait_for_timeout(25)
    raise ValueError("The widget did not confirm selection")


def _locator(page, field):
    return page.frames[field.frame].locator(field.selector)


def _radio(page, field, value) -> None:
    index = field.options.index(value)
    page.frames[field.frame].locator(field.selector).nth(index).check()


def _fill_rows(box: Locator, field: Field, rows: list[dict[str, Any]]) -> None:
    for index, row in enumerate(rows):
        if index >= field.rows:
            box.click()
        scope = box.locator(
            "xpath=ancestor::*[self::fieldset or self::div][.//input or .//textarea][1]"
        )
        inputs = scope.locator("input,textarea")
        width = len(field.columns)
        for column, label in enumerate(field.columns):
            text = row.get(
                label, next((v for k, v in row.items() if k.lower() == label.lower()), "")
            )
            if text not in (None, ""):
                cell = inputs.nth(index * width + column)
                if cell.input_value(timeout=1500) or not cell.is_visible():
                    raise ValueError("Row changed or already contains data")
                cell.fill(str(text), timeout=1500)


def apply_field(page: Page, field: Field, value: Any) -> None:
    box = _locator(page, field)
    if (
        field.type in {"select", "radio", "ariaradio", "combobox", "listbox"}
        and field.options.count(value) > 1
    ):
        raise ValueError("Ambiguous option")
    if field.type == "radio":
        _radio(page, field, value)
    elif field.type == "checks":
        for item in value:
            page.frames[field.frame].locator(field.selector).nth(field.options.index(item)).check()
    elif field.type == "checkbox":
        box.check() if str(value).lower() in ("true", "yes", "1") else box.uncheck()
    elif field.type == "select":
        box.select_option(label=value)
    elif field.type == "ariaradio":
        box.get_by_role("radio", name=value, exact=True).click()
    elif field.type in {"combobox", "listbox"}:
        _choose(page, field, box, value)
    elif field.type == "repeat":
        _fill_rows(box, field, value)
    else:
        box.fill(", ".join(map(str, value)) if isinstance(value, list) else str(value))


def _same_rows(field: Field, wanted: Any, got: Any) -> bool:
    if not field.columns or len(got or []) != len(wanted):
        return False
    for row, actual in zip(wanted, got, strict=True):
        by_label = {k.casefold(): str(v) for k, v in row.items()}
        if not by_label.keys() <= {c.casefold() for c in field.columns}:
            return False
        if [by_label.get(c.casefold(), "") for c in field.columns] != actual:
            return False
    return True


def same(field: Field, wanted: Any, got: Any) -> bool:
    if field.type == "repeat":
        return _same_rows(field, wanted, got)
    if field.type == "checks":
        return set(got or []) == set(wanted)
    if field.type == "tel":  # masks reformat what was typed
        digits = re.sub(r"\D", "", str(wanted))
        return bool(digits) and re.sub(r"\D", "", str(got)) == digits
    if field.type == "checkbox":
        return bool(got) == (str(wanted).lower() in ("true", "yes", "1"))
    if isinstance(wanted, list):
        return str(got) == ", ".join(map(str, wanted))
    return str(got) == str(wanted)


def click_next(page: Page, before: FormSchema) -> FormSchema:
    if before.unresolved() or not before.has_next:
        raise ValueError("Resolve required controls before advancing")
    previous = {f.key for f in before.fields}
    target = page.frames[0].locator('[data-ff-next="1"][type=button]')
    target.click(timeout=2500)
    deadline = time.monotonic() + 1.5
    while True:
        after = inspect_form(page)
        if after.alert or time.monotonic() >= deadline:
            return after
        if (after.fields or after.uploads) and {f.key for f in after.fields} != previous:
            return after
        page.wait_for_timeout(40)
