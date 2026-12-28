import re
import shutil
import subprocess
import unittest
from pathlib import Path

from terminal_journal.cli import Entry, export_html


class ReaderMatchNavigationTests(unittest.TestCase):
    def test_navigation_is_hidden_until_search_and_labels_both_buttons(self):
        html = export_html([])
        self.assertRegex(html, r'<div id="match-navigation"[^>]* hidden>')
        self.assertIn('aria-label="Previous matching entry"', html)
        self.assertIn('aria-label="Next matching entry"', html)
        self.assertRegex(html, r'id="match-position"[^>]*role="status"')

    @unittest.skipUnless(shutil.which("node"), "Node needed to exercise the inline reader")
    def test_visible_matches_in_display_order(self):
        entries = [
            Entry(str(i), "2026-01-01T12:00:00+00:00", (), body, Path("synthetic.md"))
            for i, body in enumerate(("[a+b] twice [a+b]", "ab", "[A+B]"))
        ]
        html = export_html(entries)
        script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
        bodies = re.findall(r"<p>(.*?)</p>", html, re.S)
        self.assertTrue(all(entry.body in bodies for entry in entries))
        fixture = r"""
const assert = require("node:assert/strict");
function element(textContent = "") {
  return {
    textContent, dataset: {}, style: {},
    addEventListener(event, fn) { this[event] = fn; },
    setAttribute(key, value) { this[key] = value; },
    removeAttribute(key) { delete this[key]; },
    appendChild(child) { this.textContent += child.textContent; },
    querySelectorAll() { return []; }
  };
}
const visits = [];
const cards = BODIES.map((text, i) => {
  const body = element(text);
  const card = element();
  card.dataset = {favorite: String(i === 2), mood: i === 0 ? "calm" : ""};
  card.querySelector = selector => selector.includes("body") ? body : null;
  card.scrollIntoView = () => visits.push(i);
  return card;
});
const order = cards.slice();
const ids = {};
const get = id => ids[id] ||= element();
const list = get("entries-list");
list.insertBefore = card => order.push(order.splice(order.indexOf(card), 1)[0]);
list.querySelectorAll = selector => {
  assert.equal(selector, ".entry-card:not([hidden])");
  return order.filter(card => !card.hidden);
};
const mood = element();
mood.dataset.filterMood = "calm";
const tag = element();
tag.dataset.filterTag = "absent";
const document = {
  getElementById: get, createDocumentFragment: element, createTextNode: element,
  createElement: () => element(),
  querySelectorAll: selector => ({
    ".entry-card": cards, "[data-filter-mood]": [mood], "[data-filter-tag]": [tag]
  })[selector] || []
};
"""
        checks = r"""
const nav = get("match-navigation"), search = get("journal-search");
const prev = get("previous-match"), next = get("next-match");
const position = () => get("match-position").textContent;
assert.ok(nav.hidden);
search.value = "[a+b]";
search.input();
assert.equal(nav.hidden, false);
assert.equal(position(), "0 of 2");
assert.equal(prev["aria-disabled"], "true");
prev.click();
next.click();
assert.equal(position(), "1 of 2");
next.click();
assert.equal(next["aria-disabled"], "true");
next.click();
prev.click();
assert.equal(cards[0]["aria-current"], "true");
get("journal-sort").value = "oldest";
get("journal-sort").change();
next.click();
assert.deepEqual(visits, [0, 2, 0, 2]);
get("filter-favorites").click();
assert.equal(cards[2]["aria-current"], undefined);
assert.equal(position(), "0 of 1");
next.click();
get("filter-favorites").click();
next.click();
mood.click();
assert.equal(position(), "0 of 1");
next.click();
tag.click();
assert.ok(nav.hidden);
tag.click();
assert.equal(position(), "0 of 1");
next.click();
search.value = "twice";
search.input();
assert.equal(position(), "0 of 1");
search.keydown({key: "Escape", preventDefault() {}});
assert.ok(nav.hidden);
assert.deepEqual(visits, [0, 2, 0, 2, 2, 2, 0, 0]);
"""
        fixture = fixture.replace("BODIES", repr([entry.body for entry in entries]))
        subprocess.run(["node", "-"], input=fixture + script + checks, text=True, check=True)
