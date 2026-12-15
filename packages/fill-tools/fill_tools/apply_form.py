"""apply_html_form and validate_completed_form: type-specific operations, each read back. Nothing here can press Submit."""

from __future__ import annotations

import re
from typing import Any

from playwright.sync_api import Page

from .inspect_form import Field

WRITE_TEXT = r"""plan => {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  const changed = new MutationObserver(() => {});
  changed.observe(document, {subtree:true, childList:true, attributes:true, characterData:true});
  const written = [];
  try {
    for (const [selector, text] of plan) {
      const el = document.querySelector(selector);
      if (!el || el.type !== 'text' || el.value || el.matches(':disabled,[readonly]') ||
          !el.getClientRects().length || getComputedStyle(el).visibility !== 'visible' ||
          el.closest('[hidden],[aria-hidden=true]')) break;
      setter.call(el, text);
      el.dispatchEvent(new InputEvent('input', {
        bubbles:true, composed:true, data:text, inputType:'insertText'
      }));
      if (el.isConnected && el.value === text)
        el.dispatchEvent(new Event('change', {bubbles:true}));
      written.push([el, text]);
      if (changed.takeRecords().length || !el.isConnected || el.value !== text) break;
    }
    return written.map(([el, text]) => el.isConnected && el.value === text);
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
    return page.frames[frame].evaluate(WRITE_TEXT, [(f.selector, value) for f, value in plan])


def wait_for_reveal(page: Page) -> None:
    page.evaluate("""() => new Promise(resolve => {
      const hidden = Array.from(document.querySelectorAll('input:not([type=hidden]),select,textarea'))
        .filter(e => !e.getClientRects().length);
      if (!hidden.length) return resolve();
      const done = () => { clearTimeout(timer); watcher.disconnect(); resolve(); };
      const watcher = new MutationObserver(() => {
        if (hidden.some(e => e.isConnected && e.getClientRects().length)) done();
      });
      const timer = setTimeout(done, 450);
      watcher.observe(document, {attributes:true, subtree:true, childList:true});
    })""")


def _locator(page, field):
    return page.frames[field.frame].locator(field.selector).first


def _radio(page, field, value) -> None:
    index = field.options.index(value)
    page.frames[field.frame].locator(field.selector).nth(index).check()


def apply_field(page: Page, field: Field, value: Any) -> None:
    box = _locator(page, field)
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
    elif field.type == "combobox":
        box.click()
        box.fill(value)
        page.frames[field.frame].get_by_role("option", name=value, exact=True).first.click()
    elif field.type == "repeat":
        for index, row in enumerate(value):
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
                    inputs.nth(index * width + column).fill(str(text))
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


def click_next(page) -> None:
    """Only a control the inspector marked as Next, and never a submit button."""
    target = page.frames[0].locator('[data-ff-next="1"]:not([type=submit])').first
    target.click()
    page.evaluate("""() => new Promise(resolve => {
      const next = document.querySelector('[data-ff-next="1"]');
      const complete = () => !next || !next.getClientRects().length ||
        document.querySelector('[role=alert]')?.textContent.trim();
      if (complete()) return resolve();
      const done = () => { clearTimeout(timer); watcher.disconnect(); resolve(); };
      const watcher = new MutationObserver(() => { if (complete()) done(); });
      const timer = setTimeout(done, 1500);
      watcher.observe(document, {attributes:true, subtree:true, childList:true});
    })""")
