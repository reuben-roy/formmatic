"""inspect_form: read a page into a form schema, from what any web page exposes: labels, ARIA, tables and legends."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from playwright.sync_api import Error, Page

from .projections import mark_components
from .recognition import ATTRIBUTES, Classifier, configured, confirmed, features
from .subjects import mark_subjects

EXTRACT = r"""attributes => {
  const deep = (root, out = []) => { root.querySelectorAll('*').forEach((el) => { out.push(el); if (el.shadowRoot) deep(el.shadowRoot, out); }); return out; };
  const els = deep(document);
  const squash = (t) => (t || '').normalize('NFC')
    .replace(/[\u200b\ufeff\u00ad]/g, '').replace(/[\u2010\u2011]/g, '-')
    .replace(/[\u2018\u2019]/g, "'").replace(/\s+/g, ' ').replace(/\s*\*\s*$/, '').trim();
  const up = (el) => el.parentElement || (el.getRootNode() && el.getRootNode().host) || null;
  const shown = (el) => {
    for (let n = el; n; n = up(n)) {
      if (n.hidden || n.getAttribute?.('aria-hidden') === 'true') return false;
      const s = getComputedStyle(n);
      if (s.display === 'none' || s.visibility === 'hidden') return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.right > 0 && r.left > -1000;
  };
  const byId = (el, id) => el.getRootNode().getElementById?.(id) || document.getElementById(id);
  const quote = (v) => String(v).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  const ownText = (label) => {
    const copy = label.cloneNode(true);
    copy.querySelectorAll('input,select,textarea,ul,button').forEach((c) => c.remove());
    return squash(copy.textContent);
  };
  const named = (el) => {
    const ids = el.getAttribute('aria-labelledby');
    if (ids) { const t = ids.split(/\s+/).map((i) => byId(el, i)?.textContent || '').join(' '); if (squash(t)) return squash(t); }
    if (el.getAttribute('aria-label')) return squash(el.getAttribute('aria-label'));
    if (el.labels && el.labels.length) { const t = ownText(el.labels[0]); if (t) return t; }
    const wrap = el.closest('label'); if (wrap) { const t = ownText(wrap); if (t) return t; }
    const cell = el.closest('td'); const head = cell?.parentElement?.querySelector('th');
    if (head) return squash(head.textContent);
    return squash(el.getAttribute('placeholder') || el.title || '');
  };
  const legend = (el) => { const f = el.closest('fieldset'); return f ? squash(f.querySelector('legend')?.textContent) : ''; };
  const headings = new WeakMap();
  for (const el of els) {
    if (!el.matches('h1,h2,h3,h4,h5,h6,legend,[role=heading]') || !shown(el)) continue;
    const parent = up(el);
    if (!parent) continue;
    if (!headings.has(parent)) headings.set(parent, []);
    headings.get(parent).push(el);
  }
  const section = el => {
    const parts = [];
    for (let n = el; n && n !== document.body; n = up(n)) {
      const list = headings.get(up(n));
      const title = list?.findLast(h => h.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING);
      if (n.tagName === 'FORM' && title?.tagName === 'H1') break;
      if (n.matches('[role=group],[role=region],section,fieldset')) {
        const group = n.hasAttribute('aria-labelledby') || n.hasAttribute('aria-label');
        if (group && named(n)) parts.unshift(named(n));
      }
      if (n.tagName === 'FIELDSET') {
        const subject = n.querySelector(':scope > legend');
        if (subject) parts.unshift(squash(subject.textContent));
      }
      if (title && (title.tagName !== 'H1' || !parts.length))
        parts.unshift(squash(title.textContent));
      if (n.tagName === 'FORM') break;
    }
    return [...new Set(parts)].join(' / ');
  };
  if (!window.__ffEdits) {
    window.__ffEdits = new WeakMap();
    const capture = event => {
      const el = event.composedPath()[0];
      if (event.isTrusted) window.__ffEdits.set(el, el.value);
      else window.__ffEdits.delete(el);
    };
    document.addEventListener('input', capture, true);
    document.addEventListener('change', capture, true);
  }
  const ids = new Set(), duplicates = new Set();
  for (const el of els) {
    if (el.id && ids.has(el.id)) duplicates.add(el.id);
    if (el.id) ids.add(el.id);
  }
  const hint = (el) => {
    const described = el.getAttribute('aria-describedby');
    if (described) return squash(byId(el, described)?.textContent);
    const start = el.closest('label') || el;
    for (const node of [start.nextElementSibling, el.closest('fieldset')?.querySelector('legend')?.nextElementSibling]) {
      if (node && !node.matches('input,select,textarea,label,button,fieldset,table,ul,h1,h2,h3,h4,h5,h6,[role=heading],legend') &&
          !node.querySelector('input,select,textarea') && node.textContent.length < 160)
        return squash(node.textContent);
    }
    return '';
  };
  const required = (el) => el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test((el.labels?.[0]?.textContent || '').trim());
  // A control with no name or id gets a mark of our own, kept between inspections so its key stays stable.
  const tag = (el) => { el.dataset.ffMark ||= String(window.__ffMarks = (window.__ffMarks || 0) + 1); return `[data-ff-mark="${el.dataset.ffMark}"]`; };
  const quick = new Map();
  const selector = el => el.id && !duplicates.has(el.id)
    ? `[id="${quote(el.id)}"]` : tag(el);
  const editable = el =>
    !el.matches(':disabled,[aria-disabled=true],[aria-readonly=true]') &&
    (!el.hasAttribute('readonly') || el.matches(
      'input[role=combobox]:is([aria-controls],[aria-owns])[aria-expanded]'
    )) &&
    !['password','file','hidden','submit','image','reset'].includes(el.type) &&
    (el.type !== 'button' || el.matches('[role=combobox]')) &&
    !/(^|\s)(cc-|current-password|new-password|one-time-code)/.test(el.autocomplete || '');
  const containers = new Map();
  const scope = el => {
    const parent = el.closest('fieldset') || el.form || el.getRootNode();
    if (!containers.has(parent)) containers.set(parent, String(containers.size));
    return containers.get(parent);
  };
  const details = el => {
    if (el.getRootNode() === document && el.matches('input,textarea')) quick.set(selector(el), el);
    return {
      metadata: attributes && Object.fromEntries(attributes.filter(k => el.hasAttribute(k))
        .map(k => [k, el.getAttribute(k).slice(0,160)])),
      tag: el.localName,
      nearby: !!attributes && !named(el) && !!squash(
        el.previousSibling?.textContent || el.previousElementSibling?.textContent
      ),
      scope: scope(el),
      autocomplete: el.autocomplete || '',
      edited: window.__ffEdits.get(el) === el.value && el.value !== undefined,
      plain: ['text','email','url','tel','number'].includes(el.type) && el.getRootNode() === document &&
        !el.matches('[role],[list],[multiple],[pattern],[min],[max],[step],[maxlength],[oninput],[onchange],[onblur],[onfocus],[inputmode],[data-mask]')
    };
  };
  const fields = [];
  const uploads = [];
  const tokens = window.__ffUploads ||= new WeakMap();
  const blockers = [];
  const popups = new Set(els.filter(e => e.matches('[role=combobox]'))
    .map(e => byId(e, e.getAttribute('aria-controls') || e.getAttribute('aria-owns'))));
  for (const el of els) {
    if (!el.matches('input[type=file]:not(:disabled)')) continue;
    if (shown(el)) {
      if (!tokens.has(el)) tokens.set(el, Array.from(crypto.getRandomValues(new Uint32Array(4))));
      uploads.push({token:tokens.get(el), selector:selector(el), label:named(el) || 'File', section:section(el),
        required:!!required(el), accept:el.accept, occupied:!!el.files.length});
    } else if (required(el) && !el.files.length && [...el.labels].some(shown)) {
      blockers.push(named(el) || 'Required file');
    }
  }
  const taken = new Set();

  // Repeating rows: an "Add ..." button beside one or more sets of inputs.
  for (const btn of els.filter((e) => e.tagName === 'BUTTON' && e.type === 'button' && !e.disabled && /^\+?\s*(add|another)\b/i.test(squash(e.textContent)) && shown(e))) {
    const box = btn.closest('fieldset') || btn.parentElement;
    const inputs = [...box.querySelectorAll('input,textarea')].filter(shown);
    if (!inputs.length || !inputs.every(editable)) continue;
    if (inputs.some(i => i.matches('[role=combobox]'))) continue;
    if (inputs.some(i => i.type !== 'text' && i.tagName !== 'TEXTAREA' && i.type !== 'date' &&
        i.type !== 'number')) continue;
    const row = inputs[0].closest('tr,li') || inputs[0].closest('label')?.parentElement || inputs[0].parentElement;
    const cols = inputs.filter((i) => row.contains(i));
    const rows = [...row.parentElement.children].filter((r) => r.matches?.(row.tagName) && r.querySelector('input,textarea'));
    if (box.querySelectorAll('input,textarea').length !== inputs.length ||
        rows.length * cols.length !== inputs.length || !cols.every(named)) continue;
    inputs.forEach((i) => taken.add(i));
    fields.push({ type: 'repeat', label: legend(inputs[0]) || squash(box.querySelector('p')?.textContent), section: section(box), required: false,
      selector: tag(btn), columns: cols.map(named), hint: hint(inputs[0]), options: [],
      value: rows.map((r) => [...r.querySelectorAll('input,textarea')].map((i) => i.value)).filter((r) => r.some(Boolean)) , rows: rows.length });
  }

  const groups = new Map();
  for (const el of els) {
    if (!el.matches('input,select,textarea,[role=radiogroup],[role=combobox],[role=listbox],[contenteditable]:not([contenteditable=false])') ||
        popups.has(el) ||
        taken.has(el) || !editable(el) || !shown(el)) continue;
    if (el.matches('select[multiple]')) {
      blockers.push(named(el) || 'Multiple selection');
      continue;
    }
    if (el.matches('[role=listbox],[role=combobox]') && !el.matches('select')) {
      const combo = el.matches('[role=combobox]');
      const owner = combo ? el.getAttribute('aria-controls') || el.getAttribute('aria-owns') : '';
      const list = combo ? byId(el, owner) : el;
      const options = list ? [...list.querySelectorAll('[role=option]')] : [];
      const selected = options.filter(o => o.getAttribute('aria-selected') === 'true');
      if (el.getAttribute('aria-multiselectable') === 'true' || selected.length > 1) {
        blockers.push(named(el) || 'Multiple selection');
        continue;
      }
      const display = combo && el.tagName !== 'INPUT' ? squash(el.textContent) : '';
      const placeholder = /^(choose|select)( an?)?( option)?[.…]*$/i.test(display);
      fields.push({type: combo ? 'combobox' : 'listbox', label:named(el), section:section(el),
        required:required(el), selector:selector(el), hint:hint(el), owner:owner || '',
        value:squash(selected[0]?.textContent || el.value || el.getAttribute('aria-valuetext') ||
          (placeholder ? '' : display)),
        options:options.filter(o => o.getAttribute('aria-disabled') !== 'true')
          .map(o => squash(o.textContent))});
    } else if (el.isContentEditable) {
      if (el.parentElement?.isContentEditable) continue;
      fields.push({type:'textarea', label:named(el), section:section(el), required:required(el),
        selector:selector(el), hint:hint(el), value:el.innerText.trim(), options:[]});
    } else if (el.matches('input[type=radio],input[type=checkbox]')) {
      const key = `${el.type}:${el.name || tag(el)}:${el.form ? tag(el.form) : ""}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(el);
    } else if (el.matches('[role=radiogroup]')) {
      const options = [...el.querySelectorAll('[role=radio]')];
      fields.push({ type: 'ariaradio', label: named(el), question: squash(el.closest('div')?.parentElement?.parentElement?.querySelector('p')?.textContent), section: section(el), required: false,
        selector: selector(el), options: options.map((o) => squash(o.textContent)), hint: '',
        value: squash(options.find((o) => o.getAttribute('aria-checked') === 'true')?.textContent) });
    } else if (el.matches('select')) {
      const opts = [...el.options].filter((o) => o.value !== '' || o.text.trim());
      const real = opts.filter((o, i) => !(i === 0 && (o.value === '' || /^(choose|select)/i.test(o.text))));
      fields.push({ ...details(el), type: 'select', label: named(el), group: legend(el), section: section(el), required: required(el), selector: selector(el), hint: hint(el),
        options: real.map((o) => squash(o.text)), value: el.selectedIndex >= 0 && real.includes(el.options[el.selectedIndex]) ? squash(el.options[el.selectedIndex].text) : '' });
    } else if (el.matches('textarea,input') && !el.matches('input[type=hidden],input[type=submit],input[type=button],input[type=file],input[type=reset]')) {
      fields.push({ ...details(el), type: el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text'), label: named(el), section: section(el), required: required(el), selector: selector(el), hint: hint(el), value: el.value, options: [] });
    }
  }
  for (const [key, members] of groups) {
    const first = members[0];
    const cell = first.closest('td'); const tr = cell?.parentElement;
    const inRow = tr && [...tr.querySelectorAll('input')].length > 1 && tr.querySelector('th');
    const heads = inRow ? [...tr.closest('table').querySelectorAll('thead th')].map((t) => squash(t.textContent)) : [];
    const optionText = (el) => {
      if (inRow) return heads[[...tr.children].indexOf(el.closest('td'))] || el.value;
      const t = el.labels?.[0] ? ownText(el.labels[0]) : ''; return t || el.value;
    };
    const mark = tag(first);
    for (const member of members) member.dataset.ffGroup = first.dataset.ffMark;
    const lone = first.type === 'checkbox' && members.length === 1;
    const question = inRow ? squash(tr.closest('table').parentElement.querySelector('p')?.textContent) : '';
    fields.push({ type: lone ? 'checkbox' : first.type === 'radio' ? 'radio' : 'checks', label: inRow ? squash(tr.querySelector('th').textContent) : lone ? named(first) : legend(first),
      question, section: section(first), required: required(first), hint: hint(first), selector: lone ? mark : `input[data-ff-group="${first.dataset.ffMark}"]`,
      options: lone ? [] : members.map(optionText), values: members.map((m) => m.value),
      value: lone ? first.checked : first.type === 'radio' ? (members.filter((m) => m.checked).map(optionText)[0] || '') : members.filter((m) => m.checked).map(optionText) });
  }
  const buttons = els.filter((e) => (e.tagName === 'BUTTON' || e.matches('input[type=button],input[type=submit]')) && shown(e));
  for (const old of document.querySelectorAll('[data-ff-next]'))
    old.removeAttribute('data-ff-next');
  const candidates = buttons.filter(b => b.type === 'button' && !b.disabled &&
    b.getAttribute('aria-disabled') !== 'true' &&
    /^(next|continue)( step)?(?:\s*[→\u203a»>])?$/i.test(squash(b.textContent || b.value)));
  const next = candidates.length === 1 && candidates[0];
  if (candidates.length > 1) blockers.push('Multiple possible Next buttons');
  if (next) next.dataset.ffNext = '1';
  const alert = els.filter((e) => e.getAttribute('role') === 'alert').map((e) => squash(e.textContent)).filter(Boolean)[0] || '';
  const dormant = els.some(e =>
    e.matches('input,select,textarea') && editable(e) && !shown(e));
  for (const f of fields) {
    if (!f.label && !f.question && f.required && !f.value) blockers.push('Unlabelled required control');
    const control = quick.get(f.selector);
    if (control?.value && (control.validity?.valid === false ||
        control.getAttribute('aria-invalid') === 'true')) blockers.push(f.label || 'Invalid field');
  }
  window.__ffWatch?.disconnect();
  const watch = new MutationObserver(() => quick.clear());
  watch.observe(document, {attributes:true,childList:true,subtree:true,characterData:true});
  window.__ffWatch = watch;
  window.__ffCurrent = items => !watch.takeRecords().length && items.every(([selector,value]) => {
    const e = quick.get(selector);
    return e && e.isConnected && e.value === value && shown(e) && editable(e);
  });
  const reactive = els.some(e => e.matches('[oninput],[onchange],[aria-busy=true]'));
  return { dormant, reactive, uploads, blockers, fields: fields.filter((f) => f.selector && (f.label || f.question || f.metadata)),
    has_next: !!next, alert, title: document.title };
}"""


@dataclass
class Field:
    key: str
    type: str
    label: str
    selector: str
    frame: int
    section: str = ""
    question: str = ""
    group: str = ""
    hint: str = ""
    required: bool = False
    options: list[str] = field(default_factory=list)
    values: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    rows: int = 0
    value: Any = ""
    autocomplete: str = ""
    separate: bool = False
    phone_channel: str = ""
    edited: bool = False
    purpose: str = ""
    plain: bool = False
    owner: str = ""
    scope: str = ""
    paired: bool = False
    incomplete_group: bool = False
    component_group: tuple[str, ...] = ()

    def occupied(self) -> bool:
        return self.value not in (None, "", [], False)

    def asked(self) -> str:
        return " / ".join(
            part for part in (self.section, self.question, self.group, self.label) if part
        )

    def public(self) -> dict:
        row = {"field_key": self.key, "question": self.asked(), "type": self.type}
        if self.purpose:
            row["suggested_purpose"] = self.purpose
        if self.hint:
            row["hint"] = self.hint
        if self.options:
            row["options"] = self.options
        if self.columns:
            row["columns"] = self.columns
        return row


@dataclass
class FormSchema:
    fields: list[Field]
    has_next: bool
    alert: str
    frames: list[Any]
    dormant: bool = False
    uploads: list[dict[str, Any]] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    reactive: bool = False

    def unresolved(self) -> list[str]:
        return [
            *self.blockers,
            *(u["label"] for u in self.uploads if u["required"] and not u["occupied"]),
            *(f.asked() for f in self.fields if f.required and not f.occupied()),
        ]

    def to_dict(self) -> dict:
        return {
            "fields": [asdict(f) for f in self.fields],
            "has_next": self.has_next,
            "uploads": self.uploads,
            "blockers": self.blockers,
            "alert": self.alert,
        }


def _recognize(raw: dict[str, Any], model: Classifier, blockers: list[str]) -> bool:
    attrs = raw["metadata"]
    prediction = model.predict(features(raw["tag"], attrs))
    if prediction.sensitive and (prediction.sensitive_match or prediction.confidence >= 0.5):
        if not raw["value"]:
            blockers.append("Review sensitive field")
        return False
    if not raw["label"] and not raw["section"] and not raw["hint"] and not raw["nearby"]:
        raw["label"] = confirmed(attrs, prediction)
    if prediction.confidence >= 0.75 and prediction.category != "Other":
        raw["purpose"] = prediction.category
    return bool(raw["label"] or raw.get("question"))


def inspect_form(page: Page) -> FormSchema:
    """One schema across the page and its same-origin frames. Each field's key stays the same between inspections."""
    fields: list[Field] = []
    uploads: list[dict[str, Any]] = []
    blockers: list[str] = []
    reactive = False
    has_next, alert, frames, dormant = False, "", list(page.frames), False
    model = configured()
    for index, frame in enumerate(frames):
        try:
            found = frame.evaluate(EXTRACT, ATTRIBUTES if model else None)
        except Error as exc:
            raise RuntimeError(f"Cannot inspect form frame {index}") from exc
        uploads.extend({**u, "frame": index} for u in found["uploads"])
        blockers.extend(found["blockers"])
        reactive = reactive or found["reactive"]
        dormant = dormant or found["dormant"]
        has_next = has_next or (found["has_next"] and index == 0)
        alert = alert or found["alert"]
        start = len(fields)
        for raw in found["fields"]:
            if model and raw.get("metadata") is not None and not _recognize(raw, model, blockers):
                continue
            row = {k: v for k, v in raw.items() if k in Field.__dataclass_fields__}
            key = [
                index,
                row["selector"],
                row["type"],
                row["section"],
                row["label"],
                row.get("group"),
                row.get("question"),
                row.get("autocomplete"),
            ]
            if row.get("owner"):
                key.append(row["owner"])
            fields.append(Field(key=repr(key), frame=index, **row))
        mark_components(fields[start:])
    mark_subjects(fields)
    return FormSchema(fields, has_next, alert, frames, dormant, uploads, blockers, reactive)
