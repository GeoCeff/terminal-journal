from __future__ import annotations

import io
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from terminal_journal.cli import (
    Entry,
    create_entry,
    export_html,
    find_entry,
    format_entry,
    load_entries,
    main,
    normalize_tags,
    read_json,
    save_entry,
)

REAL_OPEN = Path.open


def open_with_failing_write(path: Path, *args, **kwargs):
    handle = REAL_OPEN(path, *args, **kwargs)
    handle.write = Mock(side_effect=OSError("disk full"))
    return handle


class CliTests(unittest.TestCase):
    def test_version_flag_prints_version(self) -> None:
        stdout = io.StringIO()

        with self.assertRaises(SystemExit) as raised, redirect_stdout(stdout):
            main(["--version"])

        self.assertEqual(raised.exception.code, 0)
        self.assertIn("terminal-journal", stdout.getvalue())

    def test_create_entry_writes_markdown_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            now = datetime.fromisoformat("2026-06-18T21:30:00+08:00")

            entry = create_entry(
                journal_dir,
                "A useful note",
                ("work", "wins"),
                now=now,
                title="Useful",
                mood="focused",
                favorite=True,
            )

            self.assertEqual(entry.id, "2026-06-18-213000")
            self.assertTrue(entry.path.exists())
            written = entry.path.read_text(encoding="utf-8")
            self.assertIn("title: Useful", written)
            self.assertIn("mood: focused", written)
            self.assertIn("tags: work, wins", written)
            self.assertIn("favorite: true", written)

    def test_concurrent_same_second_creates_keep_every_body(self) -> None:
        writers = 8
        now = datetime.fromisoformat("2026-06-18T09:00:00+08:00")
        base_id = "2026-06-18-090000"
        barrier = threading.Barrier(writers)

        def synchronized_format(entry):
            # Hold every writer after it picks the base ID and before it writes.
            if entry.id == base_id:
                barrier.wait(timeout=10)
            return format_entry(entry)

        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            bodies = [f"Body {number}" for number in range(writers)]

            with patch("terminal_journal.cli.format_entry", synchronized_format):
                with ThreadPoolExecutor(max_workers=writers) as pool:
                    created = list(pool.map(lambda body: create_entry(journal_dir, body, (), now=now), bodies))

            expected_ids = {base_id} | {f"{base_id}-{number}" for number in range(1, writers)}
            self.assertEqual({entry.id for entry in created}, expected_ids)
            self.assertEqual({path.name for path in journal_dir.iterdir()}, {f"{name}.md" for name in expected_ids})
            self.assertEqual(
                {entry.id: entry.body for entry in load_entries(journal_dir)},
                {entry.id: entry.body for entry in created},
            )
            self.assertEqual(sorted(entry.body for entry in created), bodies)

    def test_create_write_error_leaves_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            now = datetime.fromisoformat("2026-06-18T09:00:00+08:00")

            with patch.object(Path, "open", open_with_failing_write), self.assertRaisesRegex(OSError, "disk full"):
                create_entry(journal_dir, "Lost", (), now=now)

            self.assertEqual(list(journal_dir.iterdir()), [])
            self.assertEqual(create_entry(journal_dir, "Retry", (), now=now).id, "2026-06-18-090000")

    def test_update_errors_keep_original_and_clean_temp_file(self) -> None:
        failures = {
            "write": lambda: patch.object(Path, "open", open_with_failing_write),
            "replace": lambda: patch.object(Path, "replace", side_effect=OSError("locked")),
        }
        for name, failure in failures.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temp_dir:
                journal_dir = Path(temp_dir)
                entry = create_entry(journal_dir, "Original", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
                original = entry.path.read_bytes()

                with failure(), self.assertRaises(OSError):
                    save_entry(replace(entry, body="Changed"))

                self.assertEqual(list(journal_dir.iterdir()), [entry.path])
                self.assertEqual(entry.path.read_bytes(), original)

    def test_update_does_not_touch_another_writers_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            entry = create_entry(journal_dir, "Original", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            other_tmp = journal_dir / f"{entry.path.name}.tmp"
            other_tmp.write_text("other writer", encoding="utf-8")

            save_entry(replace(entry, body="Changed"))

            self.assertEqual(find_entry(journal_dir, entry.id).body, "Changed")
            self.assertEqual(other_tmp.read_text(encoding="utf-8"), "other writer")
            self.assertEqual(set(journal_dir.iterdir()), {entry.path, other_tmp})

    def test_load_entries_sorts_newest_first(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Old note", (), now=datetime.fromisoformat("2026-06-17T09:00:00+08:00"))
            create_entry(journal_dir, "New note", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))

            entries = load_entries(journal_dir)

            self.assertEqual([entry.body for entry in entries], ["New note", "Old note"])

    def test_load_entries_orders_identical_timestamps_repeatably(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            now = datetime.fromisoformat("2026-06-18T09:00:00+08:00")
            for body in ("First", "Second", "Third"):
                create_entry(journal_dir, body, (), now=now)
            paths = sorted(journal_dir.glob("*.md"))

            orders = []
            for listing in (paths, paths[::-1]):
                with patch.object(Path, "glob", return_value=listing):
                    orders.append([entry.id for entry in load_entries(journal_dir)])

            self.assertEqual(orders[0], orders[1])

    def test_export_html_offers_sort_control_defaulting_to_newest(self) -> None:
        def entry(entry_id: str, created: str) -> Entry:
            return Entry(entry_id, created, (), "Synthetic body.", Path(f"{entry_id}.md"))

        rendered = export_html(
            [entry("newer", "2026-06-18T09:00:00+08:00"), entry("older", "2026-06-17T09:00:00+08:00")]
        )

        self.assertIn('<label for="journal-sort">Sort</label>', rendered)
        self.assertIn('<select id="journal-sort" class="sort-select" autocomplete="off">', rendered)
        self.assertIn('<option value="newest" selected>Newest first</option>', rendered)
        self.assertIn('<option value="oldest">Oldest first</option>', rendered)
        self.assertLess(rendered.index('data-entry-id="newer"'), rendered.index('data-entry-id="older"'))
        self.assertIn('sortSelect.addEventListener("change", applySort)', rendered)
        self.assertIn("entriesList.insertBefore(card, emptyStateEl)", rendered)
        # Reset clears filters only; it must not touch the chosen sort order.
        reset_body = rendered.split("function resetAll", 1)[1].split("function toggleMood", 1)[0]
        self.assertNotIn("sortSelect", reset_body)

    def test_export_html_includes_safe_search_highlighting_for_visible_cards(self) -> None:
        entries = [
            Entry(
                "titled",
                "2026-06-18T09:00:00+08:00",
                ("notes",),
                "First line with [a+b] & <tag>.\nSecond line with alpha.\n\nThird paragraph.",
                Path("titled.md"),
                title="Alpha & Beta",
                mood="calm",
                favorite=True,
            ),
            Entry(
                "untitled",
                "2026-06-17T09:00:00+08:00",
                (),
                "Untitled placeholder should not be highlighted.",
                Path("untitled.md"),
            ),
        ]

        rendered = export_html(entries)
        style_blocks = re.findall(r"<style>(.*?)</style>", rendered, flags=re.DOTALL)
        script_blocks = re.findall(r"<script>(.*?)</script>", rendered, flags=re.DOTALL)
        self.assertEqual(len(script_blocks), 1)
        css = "\n".join(style_blocks)
        script = script_blocks[0]

        # Contrast-aware light, dark, forced-colors, and print highlight styling
        self.assertIn("--highlight-bg:", css)
        self.assertIn("--highlight-ink:", css)
        self.assertIn(".search-highlight {", css)
        self.assertIn("@media (forced-colors: active)", css)
        self.assertIn("background: Mark;", css)
        self.assertIn("color: MarkText;", css)
        self.assertIn("box-decoration-break: clone;", css)

        # Safe DOM-only highlighting with no regex compilation or HTML injection
        self.assertIn('document.createElement("mark")', script)
        self.assertIn('mark.className = "search-highlight"', script)
        self.assertIn("document.createTextNode(", script)
        self.assertIn("document.createDocumentFragment()", script)
        self.assertNotIn("RegExp", script)
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("outerHTML", script)
        self.assertNotIn("insertAdjacentHTML", script)
        self.assertNotIn("document.write", script)
        self.assertNotIn("eval(", script)

        # Visible-only reversible highlighting that avoids redundant re-highlighting
        self.assertIn("var effectiveQuery = visible ? query : \"\";", script)
        self.assertIn("if (target.activeQuery === query)", script)
        self.assertIn("map[lIdx + queryLen - 1] + 1", script)
        self.assertIn("target.el.textContent = target.text;", script)
        self.assertIn("syncCardHighlights(rec, query, visible);", script)
        self.assertIn('searchInput.addEventListener("search", handleSearchInput);', script)

        # Preserves escaping, newlines, and untitled placeholder exclusion
        self.assertIn(
            "<p>First line with [a+b] &amp; &lt;tag&gt;.\nSecond line with alpha.</p>\n<p>Third paragraph.</p>",
            rendered,
        )
        self.assertIn('<h2 class="entry-title" data-role="title">Alpha &amp; Beta</h2>', rendered)
        self.assertIn('<h2 class="entry-title entry-title--untitled">Untitled entry</h2>', rendered)

    def test_normalize_tags_deduplicates_and_strips_hashes(self) -> None:
        self.assertEqual(normalize_tags(["#Work", "work", "wins"]), ("work", "wins"))

    def test_search_finds_entry_text(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(
                journal_dir,
                "Remember the quiet win",
                ("wins",),
                now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"),
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "search", "quiet"])

            self.assertEqual(exit_code, 0)
            self.assertIn("quiet win", stdout.getvalue())

    def test_list_filters_by_favorite_and_mood(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(
                journal_dir,
                "Favorite note",
                ("wins",),
                now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"),
                mood="bright",
                favorite=True,
            )
            create_entry(
                journal_dir,
                "Regular note",
                ("wins",),
                now=datetime.fromisoformat("2026-06-18T10:00:00+08:00"),
                mood="tired",
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "list", "--favorites", "--mood", "bright"])

            self.assertEqual(exit_code, 0)
            self.assertIn("Favorite note", stdout.getvalue())
            self.assertNotIn("Regular note", stdout.getvalue())

    def test_edit_updates_title_and_favorite(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            entry = create_entry(journal_dir, "Draft", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "edit", entry.id, "--title", "Done", "--favorite"])

            edited = find_entry(journal_dir, entry.id)
            self.assertEqual(exit_code, 0)
            self.assertIsNotNone(edited)
            self.assertEqual(edited.title, "Done")
            self.assertTrue(edited.favorite)

    def test_delete_requires_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            entry = create_entry(journal_dir, "Draft", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "delete", entry.id])

            self.assertEqual(exit_code, 2)
            self.assertTrue(entry.path.exists())

    def test_templates_can_create_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", temp_dir, "new", "--template", "debug", "--text", "Fixed it"])

            entries = load_entries(Path(temp_dir))
            self.assertEqual(exit_code, 0)
            self.assertEqual(len(entries), 1)
            self.assertIn("Symptom:", entries[0].body)
            self.assertIn("Fixed it", entries[0].body)

    def test_stats_counts_entries_and_words(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Two words", ("tag",), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "stats"])

            output = stdout.getvalue()
            self.assertEqual(exit_code, 0)
            self.assertIn("Entries: 1", output)
            self.assertIn("Words: 2", output)

    def test_import_creates_entry_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "note.md"
            journal_dir = root / "journal"
            source.write_text("Imported body", encoding="utf-8")
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "import", str(source), "--tag", "old"])

            entries = load_entries(journal_dir)
            self.assertEqual(exit_code, 0)
            self.assertEqual(entries[0].title, "note")
            self.assertEqual(entries[0].tags, ("old",))
            self.assertEqual(entries[0].body, "Imported body")

    def test_folder_import_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "notes"
            journal_dir = root / "journal"
            source.mkdir()
            (source / "a.md").write_text("A", encoding="utf-8")
            (source / "b.md").write_text("B", encoding="utf-8")
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "import", str(source), "--folder"])

            self.assertEqual(exit_code, 0)
            self.assertEqual(len(load_entries(journal_dir)), 2)

    def test_streak_counts_consecutive_days(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            today = date.today()
            create_entry(journal_dir, "Today", (), now=datetime.combine(today, datetime.min.time()).astimezone())
            create_entry(
                journal_dir,
                "Yesterday",
                (),
                now=datetime.combine(today - timedelta(days=1), datetime.min.time()).astimezone(),
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "streak"])

            output = stdout.getvalue()
            self.assertEqual(exit_code, 0)
            self.assertIn("Current streak: 2 days", output)
            self.assertIn("Longest streak: 2 days", output)

    def test_random_can_pick_only_favorites(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Boring", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            create_entry(
                journal_dir,
                "Chosen",
                (),
                now=datetime.fromisoformat("2026-06-18T10:00:00+08:00"),
                favorite=True,
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "random", "--favorites"])

            self.assertEqual(exit_code, 0)
            self.assertIn("Chosen", stdout.getvalue())
            self.assertNotIn("Boring", stdout.getvalue())

    def test_list_json_outputs_entries(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Json note", ("api",), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "list", "--json"])

            self.assertEqual(exit_code, 0)
            self.assertIn('"body": "Json note"', stdout.getvalue())

    def test_tag_add_appends_tag(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            entry = create_entry(journal_dir, "Tagged", ("old",), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "tag", "add", entry.id, "new"])

            edited = find_entry(journal_dir, entry.id)
            self.assertEqual(exit_code, 0)
            self.assertEqual(edited.tags, ("new", "old"))

    def test_doctor_reports_valid_entries(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Healthy", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "doctor"])

            self.assertEqual(exit_code, 0)
            self.assertIn("0 problem", stdout.getvalue())

    def test_list_skips_broken_entries(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Good", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            (journal_dir / "bad.md").write_text("broken", encoding="utf-8")
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "list"])

            self.assertEqual(exit_code, 0)
            self.assertIn("Good", stdout.getvalue())

    def test_doctor_flags_unreadable_entry_text(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            (journal_dir / "bad.md").write_bytes(b"\xff")
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "doctor"])

            self.assertEqual(exit_code, 1)
            self.assertIn("cannot be read", stdout.getvalue())

    def test_doctor_flags_bad_created_date(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            (journal_dir / "bad.md").write_text("---\nid: bad\ncreated: nope\ntags:\n---\n\nBad\n", encoding="utf-8")
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "doctor"])

            self.assertEqual(exit_code, 1)
            self.assertIn("1 problem", stdout.getvalue())

    def test_bad_json_config_falls_back_to_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "bad.json"
            path.write_text("{", encoding="utf-8")

            self.assertEqual(read_json(path, {"ok": True}), {"ok": True})

    def test_archive_requires_before_date(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Keep me", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "archive"])

            self.assertEqual(exit_code, 2)
            self.assertEqual(len(load_entries(journal_dir)), 1)

    def test_encrypt_decrypt_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            plain = root / "plain.txt"
            encrypted = root / "plain.tj1"
            decrypted = root / "plain.out"
            plain.write_text("secret", encoding="utf-8")

            with patch("getpass.getpass", return_value="pw"), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["encrypt", str(plain), str(encrypted)]), 0)
                self.assertEqual(main(["decrypt", str(encrypted), str(decrypted)]), 0)

            self.assertEqual(decrypted.read_text(encoding="utf-8"), "secret")

    def test_editor_launch_error_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            entry = create_entry(journal_dir, "Edit me", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stderr = io.StringIO()

            with patch("subprocess.call", side_effect=OSError("nope")), redirect_stderr(stderr):
                exit_code = main(["--dir", str(journal_dir), "edit", entry.id, "--editor", "missing-editor"])

            self.assertEqual(exit_code, 1)
            self.assertIn("could not launch editor", stderr.getvalue())

    def test_export_json_outputs_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(journal_dir, "Json export", (), now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"))
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "export", "--format", "json"])

            self.assertEqual(exit_code, 0)
            self.assertIn('"body": "Json export"', stdout.getvalue())

    def test_export_markdown_preserves_format(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            create_entry(
                journal_dir,
                "Synthetic markdown body",
                ("notes",),
                now=datetime.fromisoformat("2026-06-18T09:00:00+08:00"),
                title="Morning Check",
                mood="calm",
                favorite=True,
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "export", "--format", "markdown"])

            output = stdout.getvalue()
            self.assertEqual(exit_code, 0)
            self.assertIn("# Journal Export", output)
            self.assertIn("Morning Check | Mood: calm | Tags: notes | Favorite", output)
            self.assertIn("Synthetic markdown body", output)

    def test_export_html_produces_standalone_local_reader(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            journal_dir = root / "journal"
            out_file = root / "reader.html"
            create_entry(
                journal_dir,
                "First synthetic entry.\n\nSecond paragraph here.",
                ("work", "wins"),
                now=datetime.fromisoformat("2026-06-17T08:15:00+08:00"),
                title="Morning Draft",
                mood="focused",
                favorite=True,
            )
            create_entry(
                journal_dir,
                "Quiet walk before rain.",
                ("walks",),
                now=datetime.fromisoformat("2026-06-18T19:45:00+08:00"),
                title="",
                mood="calm",
                favorite=False,
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(
                    ["--dir", str(journal_dir), "export", "--format", "html", "--output", str(out_file)]
                )

            self.assertEqual(exit_code, 0)
            self.assertIn("Exported 2 entries", stdout.getvalue())
            rendered = out_file.read_text(encoding="utf-8")

            self.assertIn("<!doctype html>", rendered)
            self.assertIn('name="viewport"', rendered)
            self.assertIn("prefers-color-scheme: dark", rendered)
            self.assertIn('id="journal-search"', rendered)
            self.assertIn('id="filter-favorites"', rendered)
            self.assertIn('data-filter-mood="focused"', rendered)
            self.assertIn('data-filter-mood="calm"', rendered)
            self.assertIn('data-filter-tag="work"', rendered)
            self.assertIn('data-filter-tag="walks"', rendered)
            self.assertIn('id="reset-filters"', rendered)
            self.assertIn("Showing 2 of 2 entries", rendered)
            self.assertIn('id="empty-state"', rendered)
            self.assertIn("<noscript>", rendered)
            self.assertIn("Untitled entry", rendered)
            self.assertIn("Morning Draft", rendered)
            self.assertIn("<p>First synthetic entry.</p>\n<p>Second paragraph here.</p>", rendered)
            self.assertLess(rendered.index("Quiet walk before rain."), rendered.index("Morning Draft"))

            # Standalone/offline guarantees and safe DOM APIs only
            self.assertNotIn("http://", rendered)
            self.assertNotIn("https://", rendered)
            self.assertNotIn("<link ", rendered)
            self.assertNotIn("fetch(", rendered)
            self.assertNotIn("XMLHttpRequest", rendered)
            self.assertNotIn("innerHTML", rendered)
            self.assertNotIn("outerHTML", rendered)
            self.assertNotIn("insertAdjacentHTML", rendered)
            self.assertNotIn("document.write", rendered)

    def test_export_html_empty_journal_shows_empty_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir) / "empty-journal"
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "export", "--format", "html"])

            rendered = stdout.getvalue()
            self.assertEqual(exit_code, 0)
            self.assertIn("0 entries", rendered)
            self.assertIn("No journal entries yet", rendered)
            self.assertNotIn('id="empty-state" class="empty-state" aria-label="Empty journal" hidden', rendered)

    def test_export_html_overview_counts_exported_set(self) -> None:
        def entry(created: str, favorite: bool = False) -> Entry:
            return Entry("synthetic", created, (), "Synthetic body.", Path("synthetic.md"), favorite=favorite)

        cases = [
            ([], (0, 0, 0, "No dated entries")),
            ([entry("<b>bad</b>")], (1, 0, 0, "No dated entries")),
            (
                [
                    entry("2026-06-18T19:45:00+08:00", favorite=True),
                    entry("2026-06-18T08:00:00+08:00"),
                    entry("2026-06-16T08:00:00+08:00"),
                    entry("not-a-date", favorite=True),
                ],
                (4, 2, 2, "June 16, 2026 \u2013 June 18, 2026"),
            ),
        ]
        for entries, (total, days, favorites, span) in cases:
            with self.subTest(total=total):
                rendered = export_html(entries)
                self.assertIn("Totals for the exported set.", rendered)
                self.assertIn(f"<dt>Entries</dt><dd>{total}</dd>", rendered)
                self.assertIn(f"<dt>Writing dates</dt><dd>{days}</dd>", rendered)
                self.assertIn(f"<dt>Favorites</dt><dd>{favorites}</dd>", rendered)
                self.assertIn(f"<dt>Date range</dt><dd>{span}</dd>", rendered)
                self.assertNotIn("<b>bad</b>", rendered)

    def test_export_html_escapes_user_content_and_keeps_script_and_style_static(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            journal_dir = Path(temp_dir)
            journal_dir.mkdir(parents=True, exist_ok=True)
            entry_file = journal_dir / "2026-06-18-120000.md"
            entry_file.write_text(
                "---\n"
                "id: 2026-06-18-120000\n"
                "created: 2026-06-18T12:00:00+08:00\n"
                'title: <script>alert("title")</script> & "quotes"\n'
                'mood: edgy" onmouseover="alert(1)\n'
                'tags: xss"><img src=x onerror=alert(2)>\n'
                "favorite: true\n"
                "---\n\n"
                "</script><script>alert('body')</script> & <b>bold</b>\n",
                encoding="utf-8",
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "export", "--format", "html"])

            rendered = stdout.getvalue()
            self.assertEqual(exit_code, 0)
            self.assertNotIn('<script>alert("title")</script>', rendered)
            self.assertNotIn("<script>alert('body')</script>", rendered)
            self.assertNotIn('onmouseover="alert(1)"', rendered)
            self.assertNotIn("<img src=x onerror=alert(2)>", rendered)
            self.assertIn('&lt;script&gt;alert(&quot;title&quot;)&lt;/script&gt;', rendered)
            self.assertIn("&lt;/script&gt;&lt;script&gt;alert(&#x27;body&#x27;)&lt;/script&gt;", rendered)

            style_blocks = re.findall(r"<style>(.*?)</style>", rendered, flags=re.DOTALL)
            script_blocks = re.findall(r"<script>(.*?)</script>", rendered, flags=re.DOTALL)
            self.assertTrue(style_blocks)
            self.assertEqual(len(script_blocks), 1)
            for block in style_blocks + script_blocks:
                self.assertNotIn("alert(", block)
                self.assertNotIn("edgy", block)
                self.assertNotIn("onerror", block)

    def test_web_command_exports_standalone_reader_and_opens_file_uri(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            journal_dir = root / "journal"
            out_file = root / "custom-view.html"
            create_entry(
                journal_dir,
                "Synthetic web preview entry.",
                ("reading",),
                now=datetime.fromisoformat("2026-06-18T14:00:00+08:00"),
                title="Preview Card",
                mood="curious",
            )
            stdout = io.StringIO()

            with patch("webbrowser.open") as open_mock, redirect_stdout(stdout):
                exit_code = main(["--dir", str(journal_dir), "web", "--output", str(out_file)])

            self.assertEqual(exit_code, 0)
            self.assertTrue(out_file.exists())
            open_mock.assert_called_once_with(out_file.resolve().as_uri())
            rendered = out_file.read_text(encoding="utf-8")
            self.assertIn("Preview Card", rendered)
            self.assertIn('id="journal-search"', rendered)

    def test_show_missing_entry_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            stderr = io.StringIO()

            with redirect_stderr(stderr):
                exit_code = main(["--dir", temp_dir, "show", "missing"])

            self.assertEqual(exit_code, 1)
            self.assertIn("entry not found", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
