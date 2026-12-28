from __future__ import annotations

import argparse
import calendar
import getpass
import hashlib
import hmac
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import uuid
import webbrowser
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from terminal_journal import __version__


DEFAULT_JOURNAL_DIR = "journal"
CONFIG_FILE = ".terminal-journal.json"
CUSTOM_TEMPLATES_FILE = ".terminal-journal-templates.json"
ID_FORMAT = "%Y-%m-%d-%H%M%S"
DATE_FORMAT = "%Y-%m-%d"

THEMES = {
    "plain": {
        "accent": "",
        "muted": "",
        "good": "",
        "warn": "",
        "reset": "",
        "entry": "*",
        "star": "[*]",
        "empty": "-",
        "prompt": ">",
    },
    "cutesy": {
        "accent": "\033[95m",
        "muted": "\033[90m",
        "good": "\033[92m",
        "warn": "\033[93m",
        "reset": "\033[0m",
        "entry": "o",
        "star": "<3",
        "empty": ".",
        "prompt": "~",
    },
    "techy": {
        "accent": "\033[96m",
        "muted": "\033[90m",
        "good": "\033[92m",
        "warn": "\033[91m",
        "reset": "\033[0m",
        "entry": ">",
        "star": "[!]",
        "empty": "-",
        "prompt": "$",
    },
}

TEMPLATES = {
    "daily": "Today I noticed:\n\nWins:\n\nChallenges:\n\nTomorrow I want to:",
    "gratitude": "I am grateful for:\n\nA small good thing:\n\nSomeone I appreciate:",
    "retro": "What worked:\n\nWhat felt stuck:\n\nWhat I learned:\n\nNext experiment:",
    "debug": "Symptom:\n\nHypothesis:\n\nWhat I tried:\n\nResult:\n\nNext step:",
}

PROMPTS = [
    "What is one thing worth remembering from today?",
    "What felt lighter than expected?",
    "What did you learn, fix, ship, or survive?",
    "What would future-you want a note about?",
    "Where did your attention go today?",
]


@dataclass(frozen=True)
class Entry:
    id: str
    created: str
    tags: tuple[str, ...]
    body: str
    path: Path
    title: str = ""
    mood: str = ""
    favorite: bool = False


def supports_color() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def config_path() -> Path:
    return Path(CONFIG_FILE)


def custom_templates_path() -> Path:
    return Path(CUSTOM_TEMPLATES_FILE)


def all_templates() -> dict[str, str]:
    return TEMPLATES | read_json(custom_templates_path(), {})


def style(args: argparse.Namespace, key: str, text: str) -> str:
    theme = THEMES.get(getattr(args, "theme", "plain"), THEMES["plain"])
    color = theme.get(key, "")
    reset = theme.get("reset", "")
    if not color or not supports_color():
        return text
    return f"{color}{text}{reset}"


def symbol(args: argparse.Namespace, key: str) -> str:
    theme = THEMES.get(getattr(args, "theme", "plain"), THEMES["plain"])
    return theme.get(key, THEMES["plain"][key])


def normalize_tags(tags: list[str] | None) -> tuple[str, ...]:
    if not tags:
        return ()

    normalized: list[str] = []
    for tag in tags:
        clean = tag.strip().lower().lstrip("#")
        if not clean:
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", clean):
            raise ValueError(f"Invalid tag: {tag!r}")
        if clean not in normalized:
            normalized.append(clean)
    return tuple(normalized)


def normalize_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ValueError(f"Invalid date: {value!r}. Use YYYY-MM-DD.") from exc


def entry_path(journal_dir: Path, entry_id: str) -> Path:
    return journal_dir / f"{entry_id}.md"


def create_entry(
    journal_dir: Path,
    body: str,
    tags: tuple[str, ...],
    now: datetime | None = None,
    title: str = "",
    mood: str = "",
    favorite: bool = False,
) -> Entry:
    body = body.strip()
    if not body:
        raise ValueError("Entry text cannot be empty.")

    timestamp = now or datetime.now().astimezone()
    base_id = timestamp.strftime(ID_FORMAT)
    created = timestamp.isoformat(timespec="seconds")
    journal_dir.mkdir(parents=True, exist_ok=True)
    suffix = 0
    while True:
        entry_id = f"{base_id}-{suffix}" if suffix else base_id
        path = entry_path(journal_dir, entry_id)
        entry = Entry(entry_id, created, tags, body, path, title.strip(), mood.strip(), favorite)
        try:
            write_exclusive(path, format_entry(entry))
            return entry
        except FileExistsError:
            suffix += 1


def format_entry(entry: Entry) -> str:
    metadata = {
        "id": entry.id,
        "created": entry.created,
        "title": entry.title,
        "mood": entry.mood,
        "tags": ", ".join(entry.tags),
        "favorite": "true" if entry.favorite else "false",
    }
    lines = ["---"]
    for key, value in metadata.items():
        lines.append(f"{key}: {value}")
    lines.extend(["---", "", entry.body.strip(), ""])
    return "\n".join(lines)


def parse_entry(path: Path) -> Entry:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Entry cannot be read: {path}") from exc
    if not raw.startswith("---\n"):
        raise ValueError(f"Entry is missing metadata: {path}")

    try:
        _, metadata, body = raw.split("---\n", 2)
    except ValueError as exc:
        raise ValueError(f"Entry metadata is incomplete: {path}") from exc

    values: dict[str, str] = {}
    for line in metadata.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip()

    entry_id = values.get("id") or path.stem
    created = values.get("created") or ""
    try:
        date.fromisoformat(created[:10])
    except ValueError as exc:
        raise ValueError(f"Entry has invalid created date: {path}") from exc
    tags = tuple(tag.strip() for tag in values.get("tags", "").split(",") if tag.strip())
    favorite = values.get("favorite", "false").lower() in {"1", "true", "yes", "y"}
    return Entry(
        entry_id,
        created,
        tags,
        body.strip(),
        path,
        title=values.get("title", ""),
        mood=values.get("mood", ""),
        favorite=favorite,
    )


def save_entry(entry: Entry) -> None:
    write_entry(entry.path, format_entry(entry))


def write_exclusive(path: Path, content: str) -> None:
    """Write a new file, raising FileExistsError rather than overwriting."""
    handle = path.open("x", encoding="utf-8")
    try:
        with handle:
            handle.write(content)
    except BaseException:
        # The exclusive open succeeded, so this partial file is ours to remove.
        with suppress(OSError):
            path.unlink()
        raise


def write_entry(path: Path, content: str) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    write_exclusive(tmp, content)
    try:
        tmp.replace(path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise


def load_entries(journal_dir: Path, strict: bool = True) -> list[Entry]:
    if not journal_dir.exists():
        return []

    entries = []
    # Sorted paths keep entries with identical timestamps in a repeatable order.
    for path in sorted(journal_dir.glob("*.md")):
        try:
            entries.append(parse_entry(path))
        except ValueError:
            if strict:
                raise
    return sorted(entries, key=lambda entry: entry.created, reverse=True)


def find_entry(journal_dir: Path, entry_id: str) -> Entry | None:
    direct = entry_path(journal_dir, entry_id)
    if direct.exists():
        return parse_entry(direct)

    matches = [entry for entry in load_entries(journal_dir, strict=False) if entry.id.startswith(entry_id)]
    if len(matches) == 1:
        return matches[0]
    return None


def filter_entries(
    entries: list[Entry],
    tag: str | None = None,
    mood: str | None = None,
    since: str | None = None,
    until: str | None = None,
    favorites_only: bool = False,
) -> list[Entry]:
    if tag:
        wanted = normalize_tags([tag])[0]
        entries = [entry for entry in entries if wanted in entry.tags]
    if mood:
        entries = [entry for entry in entries if entry.mood.lower() == mood.lower()]
    if since:
        entries = [entry for entry in entries if entry.created[:10] >= since]
    if until:
        entries = [entry for entry in entries if entry.created[:10] <= until]
    if favorites_only:
        entries = [entry for entry in entries if entry.favorite]
    return entries


def entry_summary(entry: Entry, args: argparse.Namespace) -> str:
    marker = symbol(args, "star") if entry.favorite else symbol(args, "entry")
    tags = f" #{' #'.join(entry.tags)}" if entry.tags else ""
    mood = f" mood:{entry.mood}" if entry.mood else ""
    title = f" {entry.title} -" if entry.title else ""
    first_line = entry.body.splitlines()[0] if entry.body else ""
    return f"{marker} {entry.id} {entry.created}{tags}{mood}{title} {first_line}".strip()


def read_text_from_args(args: argparse.Namespace) -> str:
    if args.template:
        base = all_templates()[args.template]
        if args.text:
            return f"{base}\n\n{args.text}"
        return base
    if args.text is not None:
        return args.text
    if not sys.stdin.isatty():
        return sys.stdin.read()
    prompt = prompt_for_today()
    print(f"{symbol(args, 'prompt')} {prompt}")
    print("Write your entry. Finish with Ctrl+Z then Enter on Windows, or Ctrl+D on macOS/Linux.")
    return sys.stdin.read()


def prompt_for_today() -> str:
    day_index = date.today().toordinal() % len(PROMPTS)
    return PROMPTS[day_index]


def command_new(args: argparse.Namespace) -> int:
    try:
        tags = normalize_tags(args.tag)
        body = read_text_from_args(args)
        entry = create_entry(args.dir, body, tags, title=args.title, mood=args.mood, favorite=args.favorite)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(style(args, "good", f"Created {entry.id} at {entry.path}"))
    return 0


def command_list(args: argparse.Namespace) -> int:
    try:
        entries = filter_entries(
            load_entries(args.dir, strict=False),
            tag=args.tag,
            mood=args.mood,
            since=normalize_date(args.since),
            until=normalize_date(args.until),
            favorites_only=args.favorites,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.limit:
        entries = entries[: args.limit]

    if not entries:
        print(f"{symbol(args, 'empty')} No entries found.")
        return 0

    if args.json:
        print(json.dumps([entry_to_dict(entry) for entry in entries], indent=2))
        return 0

    for entry in entries:
        print(entry_summary(entry, args))
    return 0


def entry_to_dict(entry: Entry) -> dict[str, object]:
    return {
        "id": entry.id,
        "created": entry.created,
        "title": entry.title,
        "mood": entry.mood,
        "tags": list(entry.tags),
        "favorite": entry.favorite,
        "body": entry.body,
        "path": str(entry.path),
    }


def command_today(args: argparse.Namespace) -> int:
    today = date.today().isoformat()
    args.since = today
    args.until = today
    return command_list(args)


def command_show(args: argparse.Namespace) -> int:
    entry = find_entry(args.dir, args.entry_id)
    if not entry:
        print(f"error: entry not found: {args.entry_id}", file=sys.stderr)
        return 1

    tags = f"Tags: {', '.join(entry.tags)}" if entry.tags else "Tags: none"
    mood = f"Mood: {entry.mood}" if entry.mood else "Mood: none"
    favorite = f"Favorite: {'yes' if entry.favorite else 'no'}"
    title = f"{entry.title}\n" if entry.title else ""
    print(
        style(args, "accent", f"{title}{entry.id}")
        + f"\nCreated: {entry.created}\n{tags}\n{mood}\n{favorite}\n\n{entry.body}"
    )
    return 0


def command_search(args: argparse.Namespace) -> int:
    try:
        entries = filter_entries(load_entries(args.dir, strict=False), tag=args.tag, mood=args.mood)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    query = args.query.lower()
    matches = [
        entry
        for entry in entries
        if query in entry.body.lower()
        or query in entry.created.lower()
        or query in entry.title.lower()
        or query in entry.mood.lower()
        or query in " ".join(entry.tags)
    ]

    if not matches:
        print(f"{symbol(args, 'empty')} No matches found.")
        return 0

    for entry in matches:
        line = entry_summary(entry, args)
        if args.highlight:
            line = re.sub(re.escape(args.query), lambda match: f"[{match.group(0)}]", line, flags=re.IGNORECASE)
        print(line)
    return 0


def command_random(args: argparse.Namespace) -> int:
    entries = filter_entries(load_entries(args.dir, strict=False), favorites_only=args.favorites)
    if not entries:
        print(f"{symbol(args, 'empty')} No entries found.")
        return 0

    print(entry_summary(random.choice(entries), args))
    return 0


def command_on_this_day(args: argparse.Namespace) -> int:
    today_key = date.today().strftime("%m-%d")
    matches = [entry for entry in load_entries(args.dir, strict=False) if entry.created[5:10] == today_key]
    if not matches:
        print(f"{symbol(args, 'empty')} No entries found for this day.")
        return 0

    for entry in matches:
        print(entry_summary(entry, args))
    return 0


def command_edit(args: argparse.Namespace) -> int:
    entry = find_entry(args.dir, args.entry_id)
    if not entry:
        print(f"error: entry not found: {args.entry_id}", file=sys.stderr)
        return 1

    if args.editor:
        editor = args.editor if isinstance(args.editor, str) else os.environ.get("EDITOR") or "notepad"
        try:
            return subprocess.call([editor, str(entry.path)])
        except OSError as exc:
            print(f"error: could not launch editor: {exc}", file=sys.stderr)
            return 1

    updates = {}
    if args.title is not None:
        updates["title"] = args.title.strip()
    if args.mood is not None:
        updates["mood"] = args.mood.strip()
    if args.text is not None:
        updates["body"] = args.text.strip()
    if args.tag is not None:
        updates["tags"] = normalize_tags(args.tag)
    if args.favorite:
        updates["favorite"] = True
    if args.unfavorite:
        updates["favorite"] = False

    if not updates:
        print("No changes requested.")
        return 0

    edited = replace(entry, **updates)
    save_entry(edited)
    print(style(args, "good", f"Updated {edited.id}"))
    return 0


def command_delete(args: argparse.Namespace) -> int:
    entry = find_entry(args.dir, args.entry_id)
    if not entry:
        print(f"error: entry not found: {args.entry_id}", file=sys.stderr)
        return 1

    if not args.yes:
        print(f"Refusing to delete {entry.id} without --yes.")
        return 2

    entry.path.unlink()
    print(style(args, "warn", f"Deleted {entry.id}"))
    return 0


def command_tag(args: argparse.Namespace) -> int:
    entry = find_entry(args.dir, args.entry_id)
    if not entry:
        print(f"error: entry not found: {args.entry_id}", file=sys.stderr)
        return 1

    tags = set(entry.tags)
    changed = normalize_tags(args.tag)
    if args.action == "add":
        tags.update(changed)
    else:
        tags.difference_update(changed)
    save_entry(replace(entry, tags=tuple(sorted(tags))))
    print(f"Tags: {', '.join(sorted(tags)) if tags else 'none'}")
    return 0


def command_tags(args: argparse.Namespace) -> int:
    counts: dict[str, int] = {}
    for entry in load_entries(args.dir, strict=False):
        for tag in entry.tags:
            counts[tag] = counts.get(tag, 0) + 1

    if not counts:
        print(f"{symbol(args, 'empty')} No tags found.")
        return 0

    for tag, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        print(f"#{tag} {count}")
    return 0


def command_moods(args: argparse.Namespace) -> int:
    counts: dict[str, int] = {}
    for entry in load_entries(args.dir, strict=False):
        if entry.mood:
            counts[entry.mood] = counts.get(entry.mood, 0) + 1

    if not counts:
        print(f"{symbol(args, 'empty')} No moods found.")
        return 0

    for mood, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        print(f"{mood} {count}")
    return 0


def command_stats(args: argparse.Namespace) -> int:
    since = f"{args.year:04d}-01-01" if args.year else None
    until = f"{args.year:04d}-12-31" if args.year else None
    if args.month:
        year = args.year or date.today().year
        since = f"{year:04d}-{args.month:02d}-01"
        until = f"{year:04d}-{args.month:02d}-{calendar.monthrange(year, args.month)[1]:02d}"
    entries = filter_entries(load_entries(args.dir, strict=False), since=since, until=until)
    words = sum(len(entry.body.split()) for entry in entries)
    favorites = sum(1 for entry in entries if entry.favorite)
    tag_count = len({tag for entry in entries for tag in entry.tags})
    mood_count = len({entry.mood for entry in entries if entry.mood})

    print(style(args, "accent", "Journal Stats"))
    print(f"Entries: {len(entries)}")
    print(f"Words: {words}")
    print(f"Favorites: {favorites}")
    print(f"Unique tags: {tag_count}")
    print(f"Unique moods: {mood_count}")
    if entries:
        print(f"Newest: {entries[0].created}")
        print(f"Oldest: {entries[-1].created}")
    return 0


def command_mood_trend(args: argparse.Namespace) -> int:
    buckets: dict[str, dict[str, int]] = {}
    for entry in load_entries(args.dir, strict=False):
        if not entry.mood:
            continue
        key = entry.created[:7] if args.by == "month" else entry.created[:10]
        buckets.setdefault(key, {})[entry.mood] = buckets.setdefault(key, {}).get(entry.mood, 0) + 1
    for key in sorted(buckets):
        moods = ", ".join(f"{mood}:{count}" for mood, count in sorted(buckets[key].items()))
        print(f"{key} {moods}")
    return 0


def entry_dates(entries: list[Entry]) -> set[date]:
    days = set()
    for entry in entries:
        try:
            days.add(date.fromisoformat(entry.created[:10]))
        except ValueError:
            pass
    return days


def command_streak(args: argparse.Namespace) -> int:
    days = entry_dates(load_entries(args.dir, strict=False))
    today = date.today()
    current = 0
    cursor = today
    while cursor in days:
        current += 1
        cursor -= timedelta(days=1)

    longest = 0
    run = 0
    previous = None
    for day in sorted(days):
        run = run + 1 if previous and day == previous + timedelta(days=1) else 1
        longest = max(longest, run)
        previous = day

    print(f"Current streak: {current} day{'s' if current != 1 else ''}")
    print(f"Longest streak: {longest} day{'s' if longest != 1 else ''}")
    return 0


def command_calendar(args: argparse.Namespace) -> int:
    try:
        year = args.year or date.today().year
        month = args.month or date.today().month
        counts: dict[int, int] = {}
        for entry in load_entries(args.dir, strict=False):
            created = date.fromisoformat(entry.created[:10])
            if created.year == year and created.month == month:
                counts[created.day] = counts.get(created.day, 0) + 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(style(args, "accent", calendar.month_name[month] + f" {year}"))
    print("Mo Tu We Th Fr Sa Su")
    for week in calendar.monthcalendar(year, month):
        cells = []
        for day in week:
            if day == 0:
                cells.append("  ")
            elif day in counts:
                cell = f"{day:02d}" if not args.heatmap else f"{day:02d}{min(counts[day], 9)}"
                cells.append(style(args, "good", cell))
            else:
                cells.append(f"{day:02d}")
        print(" ".join(cells))
    return 0


def command_prompt(args: argparse.Namespace) -> int:
    print(prompt_for_today())
    return 0


def command_templates(args: argparse.Namespace) -> int:
    templates = all_templates()
    if args.action == "add":
        if not args.name or args.text is None:
            print("error: templates add needs NAME and TEXT", file=sys.stderr)
            return 2
        templates[args.name] = args.text
        custom = read_json(custom_templates_path(), {})
        custom[args.name] = args.text
        write_json(custom_templates_path(), custom)
    elif args.action == "delete":
        if not args.name:
            print("error: templates delete needs NAME", file=sys.stderr)
            return 2
        custom = read_json(custom_templates_path(), {})
        custom.pop(args.name, None)
        write_json(custom_templates_path(), custom)

    for name, template in templates.items():
        preview = template.splitlines()[0]
        print(f"{name}: {preview}")
    return 0


_MONTH_NAMES = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

_HTML_READER_CSS = """\
:root {
  --font-serif: Georgia, "Iowan Old Style", "Palatino Linotype", "Book Antiqua", Palatino, "Times New Roman", serif;
  --font-sans: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
  --bg: #f6f6f3;
  --surface: #ffffff;
  --surface-subtle: #efefe9;
  --surface-hover: #e6e6df;
  --ink: #161614;
  --ink-secondary: #3a3a36;
  --ink-muted: #5c5c56;
  --border: #dcdcd4;
  --border-subtle: #e9e9e3;
  --border-strong: #161614;
  --accent: #161614;
  --accent-contrast: #ffffff;
  --focus-ring: #161614;
  --highlight-bg: #f5e6ad;
  --highlight-ink: #161614;
  --highlight-border: #ccb35a;
  --shadow-card: 0 1px 2px rgba(22, 22, 20, 0.04);
  color-scheme: light dark;
}

@media (prefers-color-scheme: dark) {
  :root {
    --bg: #111110;
    --surface: #181817;
    --surface-subtle: #232321;
    --surface-hover: #2d2d2a;
    --ink: #f1f1ed;
    --ink-secondary: #d0d0c9;
    --ink-muted: #9b9b93;
    --border: #2e2e2a;
    --border-subtle: #252522;
    --border-strong: #f1f1ed;
    --accent: #f1f1ed;
    --accent-contrast: #111110;
    --focus-ring: #f1f1ed;
    --highlight-bg: #544316;
    --highlight-ink: #faf6e8;
    --highlight-border: #9a7f34;
    --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.28);
  }
}

*,
*::before,
*::after {
  box-sizing: border-box;
}

html {
  -webkit-text-size-adjust: 100%;
}

body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: var(--font-sans);
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}

[hidden] {
  display: none !important;
}

:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

.skip-link {
  position: absolute;
  left: -9999px;
  top: 0;
}

.skip-link:focus {
  left: 1rem;
  top: 1rem;
  z-index: 100;
  padding: 0.55rem 0.9rem;
  border-radius: 4px;
  background: var(--accent);
  color: var(--accent-contrast);
  text-decoration: none;
  font-size: 0.875rem;
  font-weight: 500;
}

.reader-shell {
  max-width: 52rem;
  margin: 0 auto;
  padding: clamp(1.5rem, 4vw, 3.25rem) clamp(1rem, 4vw, 2rem) 4rem;
}

.masthead {
  border-top: 2px solid var(--border-strong);
  border-bottom: 1px solid var(--border);
  padding: 1.35rem 0 1.45rem;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-end;
  gap: 0.9rem 2rem;
}

.masthead-kicker {
  margin: 0 0 0.4rem;
  font-family: var(--font-mono);
  font-size: 0.72rem;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--ink-muted);
}

.masthead-title {
  margin: 0;
  font-family: var(--font-serif);
  font-size: clamp(2rem, 5vw, 2.85rem);
  font-weight: 400;
  letter-spacing: -0.025em;
  line-height: 1.08;
  color: var(--ink);
}

.overview {
  margin-top: 1.25rem;
}

.overview-title {
  margin: 0;
  font-size: 0.95rem;
  font-weight: 600;
}

.overview-note,
.overview-stats dt {
  margin: 0;
  font-size: 0.8rem;
  color: var(--ink-muted);
}

.overview-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem 2rem;
  margin: 0.7rem 0 0;
}

.overview-stats dd {
  margin: 0;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.noscript-note {
  margin: 1.1rem 0 0;
  padding: 0.75rem 1rem;
  border: 1px solid var(--border);
  border-radius: 5px;
  background: var(--surface-subtle);
  font-size: 0.85rem;
  color: var(--ink-secondary);
}

.controls {
  margin: 1.6rem 0 1.1rem;
  padding: 1.15rem 1.25rem;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 6px;
  box-shadow: var(--shadow-card);
  display: flex;
  flex-direction: column;
  gap: 0.95rem;
}

.controls-primary {
  display: flex;
  flex-wrap: wrap;
  align-items: stretch;
  gap: 0.65rem;
}

.search-field {
  position: relative;
  flex: 1 1 16rem;
  min-width: 0;
  display: flex;
  align-items: center;
}

.search-icon {
  position: absolute;
  left: 0.8rem;
  width: 1rem;
  height: 1rem;
  color: var(--ink-muted);
  pointer-events: none;
}

.search-input {
  width: 100%;
  min-height: 2.5rem;
  padding: 0.55rem 0.85rem 0.55rem 2.35rem;
  font-family: var(--font-sans);
  font-size: 0.9375rem;
  color: var(--ink);
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 5px;
  transition: border-color 140ms ease, background-color 140ms ease;
}

.search-input::placeholder {
  color: var(--ink-muted);
}

.search-input:focus {
  border-color: var(--border-strong);
  background: var(--surface);
}

.controls-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.55rem;
}

.filter-chip {
  appearance: none;
  font-family: var(--font-sans);
  font-size: 0.84rem;
  line-height: 1.2;
  min-height: 2.25rem;
  padding: 0.4rem 0.8rem;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--ink-secondary);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  max-width: 100%;
  overflow-wrap: anywhere;
  text-align: left;
  transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
}

.controls-actions .filter-chip {
  min-height: 2.5rem;
}

.filter-chip:hover {
  background: var(--surface-hover);
  border-color: var(--ink-muted);
  color: var(--ink);
}

.filter-chip[aria-pressed="true"] {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-contrast);
}

.chip-count {
  font-family: var(--font-mono);
  font-size: 0.74rem;
  color: var(--ink-muted);
}

.filter-chip[aria-pressed="true"] .chip-count {
  color: inherit;
  opacity: 0.78;
}

.reset-button {
  appearance: none;
  font-family: var(--font-sans);
  font-size: 0.84rem;
  font-weight: 500;
  line-height: 1.2;
  min-height: 2.5rem;
  padding: 0.45rem 0.9rem;
  border-radius: 5px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--ink);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background-color 120ms ease, border-color 120ms ease, opacity 120ms ease;
}

.reset-button:hover {
  background: var(--surface-subtle);
  border-color: var(--ink-muted);
}

.reset-button:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.reset-button:disabled:hover {
  background: transparent;
  border-color: var(--border);
}

.sort-field {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 0.84rem;
  color: var(--ink-secondary);
}

.sort-select {
  font-family: var(--font-sans);
  font-size: 0.84rem;
  min-height: 2.5rem;
  padding: 0.4rem 0.6rem;
  border-radius: 5px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--ink);
  cursor: pointer;
}

.sort-select:hover {
  border-color: var(--ink-muted);
}

.filter-row {
  display: flex;
  align-items: flex-start;
  gap: 0.75rem;
  padding-top: 0.85rem;
  border-top: 1px solid var(--border-subtle);
}

.filter-group-label {
  font-family: var(--font-mono);
  font-size: 0.72rem;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--ink-muted);
  min-width: 3.6rem;
  padding-top: 0.55rem;
  flex-shrink: 0;
}

.chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
  min-width: 0;
}

.status-bar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 0.35rem 1rem;
  margin: 0 0 1.15rem;
  padding: 0 0.15rem;
}

.status-count {
  margin: 0;
  font-family: var(--font-mono);
  font-size: 0.8rem;
  color: var(--ink-muted);
}

.active-filters {
  margin: 0;
  font-size: 0.82rem;
  color: var(--ink-secondary);
  overflow-wrap: anywhere;
}

.match-navigation {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 0.5rem;
  padding: 0.5rem 0;
  margin-bottom: 1rem;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
}

.match-navigation [aria-disabled="true"] {
  opacity: 0.5;
  cursor: not-allowed;
}

@media screen {
  .entry-card[aria-current="true"] {
    outline: 2px solid var(--focus-ring);
    outline-offset: 2px;
  }
}

.entries-list {
  display: flex;
  flex-direction: column;
  gap: 1.2rem;
}

.entry-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: clamp(1.2rem, 3vw, 1.85rem);
  box-shadow: var(--shadow-card);
}

.entry-card--favorite {
  border-left: 3px solid var(--border-strong);
}

.entry-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem 1rem;
  margin-bottom: 0.75rem;
}

.entry-date {
  font-family: var(--font-mono);
  font-size: 0.78rem;
  letter-spacing: 0.03em;
  color: var(--ink-muted);
}

.entry-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
}

.meta-pill {
  font-family: var(--font-sans);
  font-size: 0.76rem;
  line-height: 1.2;
  padding: 0.28rem 0.65rem;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface-subtle);
  color: var(--ink-secondary);
  display: inline-flex;
  align-items: center;
  gap: 0.32rem;
  max-width: 100%;
  overflow-wrap: anywhere;
}

.mood-pill {
  appearance: none;
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
}

.mood-pill:hover {
  background: var(--surface-hover);
  border-color: var(--ink-muted);
  color: var(--ink);
}

.mood-pill[aria-pressed="true"] {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-contrast);
}

.pill-key {
  font-family: var(--font-mono);
  font-size: 0.68rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  opacity: 0.72;
}

.favorite-badge {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-contrast);
  font-weight: 500;
}

.entry-title {
  margin: 0 0 0.85rem;
  font-family: var(--font-serif);
  font-size: clamp(1.25rem, 2.6vw, 1.52rem);
  font-weight: 400;
  line-height: 1.28;
  letter-spacing: -0.015em;
  color: var(--ink);
  overflow-wrap: anywhere;
}

.entry-title--untitled {
  color: var(--ink-muted);
  font-style: italic;
}

.entry-body {
  font-size: 0.985rem;
  line-height: 1.72;
  color: var(--ink-secondary);
  max-width: 66ch;
  overflow-wrap: anywhere;
}

.entry-body p {
  margin: 0;
  white-space: pre-wrap;
}

.entry-body p + p {
  margin-top: 0.9em;
}

.search-highlight {
  background: var(--highlight-bg);
  color: var(--highlight-ink);
  border-radius: 2px;
  padding: 0.02em 0.08em;
  box-shadow: inset 0 -1px 0 var(--highlight-border);
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
}

.entry-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  margin-top: 1.25rem;
  padding-top: 0.85rem;
  border-top: 1px solid var(--border-subtle);
}

.tag-pill {
  appearance: none;
  font-family: var(--font-mono);
  font-size: 0.76rem;
  line-height: 1.2;
  padding: 0.3rem 0.62rem;
  border-radius: 4px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--ink-secondary);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.12rem;
  max-width: 100%;
  overflow-wrap: anywhere;
  transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
}

.tag-pill:hover {
  background: var(--surface-subtle);
  border-color: var(--ink-muted);
  color: var(--ink);
}

.tag-pill[aria-pressed="true"] {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-contrast);
}

.tag-hash {
  opacity: 0.65;
}

.empty-state {
  text-align: center;
  padding: 3rem 1.5rem;
  background: var(--surface);
  border: 1px dashed var(--border);
  border-radius: 6px;
}

.empty-state-title {
  margin: 0 0 0.45rem;
  font-family: var(--font-serif);
  font-size: 1.35rem;
  font-weight: 400;
  color: var(--ink);
}

.empty-state-text {
  margin: 0 0 1.25rem;
  font-size: 0.9375rem;
  color: var(--ink-muted);
}

.empty-state-text:last-child {
  margin-bottom: 0;
}

.reader-footer {
  margin-top: 3rem;
  padding-top: 1.25rem;
  border-top: 1px solid var(--border);
  font-family: var(--font-mono);
  font-size: 0.75rem;
  color: var(--ink-muted);
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 0.5rem 1rem;
}

@media (max-width: 640px) {
  .controls {
    padding: 1rem;
  }

  .controls-actions {
    width: 100%;
  }

  .controls-actions .filter-chip,
  .controls-actions .sort-field,
  .controls-actions .reset-button {
    flex: 1 1 auto;
    justify-content: center;
  }

  .sort-select {
    flex: 1 1 auto;
  }

  .filter-row {
    flex-direction: column;
    gap: 0.45rem;
  }

  .filter-group-label {
    padding-top: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .search-input,
  .filter-chip,
  .reset-button,
  .mood-pill,
  .tag-pill {
    transition: none;
  }
}

@media (forced-colors: active) {
  .search-highlight {
    background: Mark;
    color: MarkText;
    box-shadow: none;
  }
}

@media print {
  body {
    background: #ffffff;
    color: #000000;
  }

  .skip-link,
  .controls,
  .match-navigation,
  .noscript-note,
  .reset-button {
    display: none !important;
  }

  .entry-card {
    box-shadow: none;
    break-inside: avoid;
    border-color: #cccccc;
  }

  .search-highlight {
    background: #f5e6ad;
    color: #000000;
    box-shadow: none;
  }
}
"""

_HTML_READER_SCRIPT = """\
(function () {
  "use strict";

  var searchInput = document.getElementById("journal-search");
  var favoritesBtn = document.getElementById("filter-favorites");
  var sortSelect = document.getElementById("journal-sort");
  var entriesList = document.getElementById("entries-list");
  var matchNav = document.getElementById("match-navigation");
  var previousMatch = document.getElementById("previous-match");
  var nextMatch = document.getElementById("next-match");
  var matchPosition = document.getElementById("match-position");
  var matches = [];
  var currentMatch = null;
  var statusEl = document.getElementById("reader-status");
  var activeSummaryEl = document.getElementById("active-filters");
  var emptyStateEl = document.getElementById("empty-state");
  var resetButtons = Array.prototype.slice.call(
    document.querySelectorAll("[data-reset-filters]")
  );
  var moodButtons = Array.prototype.slice.call(
    document.querySelectorAll("[data-filter-mood]")
  );
  var tagButtons = Array.prototype.slice.call(
    document.querySelectorAll("[data-filter-tag]")
  );
  var cards = Array.prototype.slice.call(
    document.querySelectorAll(".entry-card")
  );

  var state = {
    query: "",
    mood: "",
    moodLabel: "",
    tag: "",
    tagLabel: "",
    favoritesOnly: false
  };

  function createHighlightTarget(node) {
    var text = node.textContent || "";
    return {
      el: node,
      text: text,
      lower: text.toLowerCase(),
      activeQuery: ""
    };
  }

  function findMatchRanges(text, lower, query) {
    var ranges = [];
    var queryLen = query.length;
    if (!queryLen) {
      return ranges;
    }

    if (lower.length === text.length) {
      var pos = 0;
      var idx = lower.indexOf(query, pos);
      while (idx !== -1) {
        ranges.push([idx, idx + queryLen]);
        pos = idx + queryLen;
        idx = lower.indexOf(query, pos);
      }
      return ranges;
    }

    var map = [];
    var i;
    var j;
    for (i = 0; i < text.length; i += 1) {
      var lowChar = text.charAt(i).toLowerCase();
      for (j = 0; j < lowChar.length; j += 1) {
        map.push(i);
      }
    }
    map.push(text.length);

    var lPos = 0;
    var lIdx = lower.indexOf(query, lPos);
    var lastEnd = 0;
    while (lIdx !== -1) {
      var start = map[lIdx];
      var end = map[lIdx + queryLen - 1] + 1;
      if (start < lastEnd) {
        start = lastEnd;
      }
      if (end > start) {
        ranges.push([start, end]);
        lastEnd = end;
      }
      lPos = lIdx + queryLen;
      lIdx = lower.indexOf(query, lPos);
    }
    return ranges;
  }

  function clearTargetHighlight(target) {
    if (!target.activeQuery) {
      return;
    }
    target.el.textContent = target.text;
    target.activeQuery = "";
  }

  function applyTargetHighlight(target, query) {
    if (!query) {
      clearTargetHighlight(target);
      return;
    }
    if (target.activeQuery === query) {
      return;
    }

    var ranges = findMatchRanges(target.text, target.lower, query);
    if (!ranges.length) {
      clearTargetHighlight(target);
      return;
    }

    var fragment = document.createDocumentFragment();
    var cursor = 0;
    ranges.forEach(function (range) {
      if (range[0] > cursor) {
        fragment.appendChild(
          document.createTextNode(target.text.slice(cursor, range[0]))
        );
      }
      var mark = document.createElement("mark");
      mark.className = "search-highlight";
      mark.appendChild(
        document.createTextNode(target.text.slice(range[0], range[1]))
      );
      fragment.appendChild(mark);
      cursor = range[1];
    });
    if (cursor < target.text.length) {
      fragment.appendChild(
        document.createTextNode(target.text.slice(cursor))
      );
    }

    target.el.textContent = "";
    target.el.appendChild(fragment);
    target.activeQuery = query;
  }

  function syncCardHighlights(rec, query, visible) {
    var effectiveQuery = visible ? query : "";
    rec.highlightTargets.forEach(function (target) {
      applyTargetHighlight(target, effectiveQuery);
    });
  }

  var records = cards.map(function (card) {
    var titleNode = card.querySelector('[data-role="title"]');
    var bodyNode = card.querySelector('[data-role="body"]');
    var cardTagNodes = Array.prototype.slice.call(
      card.querySelectorAll("[data-card-tag]")
    );
    var cardMoodNode = card.querySelector("[data-card-mood]");
    var highlightTargets = [];

    if (titleNode) {
      highlightTargets.push(createHighlightTarget(titleNode));
    }
    if (bodyNode) {
      var bodyParagraphs = Array.prototype.slice.call(
        bodyNode.querySelectorAll("p")
      );
      if (bodyParagraphs.length) {
        bodyParagraphs.forEach(function (paragraph) {
          highlightTargets.push(createHighlightTarget(paragraph));
        });
      } else if (bodyNode.textContent && bodyNode.textContent.trim()) {
        highlightTargets.push(createHighlightTarget(bodyNode));
      }
    }

    return {
      el: card,
      title: titleNode ? titleNode.textContent.toLowerCase() : "",
      body: bodyNode ? bodyNode.textContent.toLowerCase() : "",
      mood: (card.dataset.mood || "").toLowerCase(),
      favorite: card.dataset.favorite === "true",
      tags: cardTagNodes.map(function (node) {
        return (node.dataset.cardTag || "").toLowerCase();
      }),
      tagNodes: cardTagNodes,
      moodNode: cardMoodNode,
      highlightTargets: highlightTargets
    };
  });

  function hasActiveFilters() {
    return Boolean(
      state.query || state.mood || state.tag || state.favoritesOnly
    );
  }

  function syncButtons() {
    if (favoritesBtn) {
      favoritesBtn.setAttribute(
        "aria-pressed",
        state.favoritesOnly ? "true" : "false"
      );
    }

    moodButtons.forEach(function (btn) {
      var val = (btn.dataset.filterMood || "").toLowerCase();
      btn.setAttribute("aria-pressed", state.mood === val ? "true" : "false");
    });

    tagButtons.forEach(function (btn) {
      var val = (btn.dataset.filterTag || "").toLowerCase();
      btn.setAttribute("aria-pressed", state.tag === val ? "true" : "false");
    });

    records.forEach(function (rec) {
      if (rec.moodNode) {
        var m = (rec.moodNode.dataset.cardMood || "").toLowerCase();
        rec.moodNode.setAttribute(
          "aria-pressed",
          state.mood === m && m !== "" ? "true" : "false"
        );
      }
      rec.tagNodes.forEach(function (node) {
        var t = (node.dataset.cardTag || "").toLowerCase();
        node.setAttribute(
          "aria-pressed",
          state.tag === t && t !== "" ? "true" : "false"
        );
      });
    });

    var active = hasActiveFilters();
    resetButtons.forEach(function (btn) {
      if (btn.id === "reset-filters") {
        btn.disabled = !active;
      }
    });
  }

  function updateStatus(visibleCount) {
    var total = records.length;
    if (statusEl) {
      if (total === 0) {
        statusEl.textContent = "0 entries";
      } else {
        var noun = total === 1 ? "entry" : "entries";
        statusEl.textContent =
          "Showing " + visibleCount + " of " + total + " " + noun;
      }
    }

    if (activeSummaryEl) {
      var parts = [];
      if (state.favoritesOnly) {
        parts.push("favorites");
      }
      if (state.mood) {
        parts.push("mood: " + (state.moodLabel || state.mood));
      }
      if (state.tag) {
        parts.push("tag: #" + (state.tagLabel || state.tag));
      }
      if (state.query) {
        parts.push('search: "' + state.query + '"');
      }
      activeSummaryEl.textContent = parts.length
        ? "Filtered by " + parts.join(" \u00b7 ")
        : "";
      activeSummaryEl.hidden = parts.length === 0;
    }

    if (emptyStateEl && total > 0) {
      emptyStateEl.hidden = visibleCount !== 0;
    }
  }

  function updateMatches() {
    matches = state.query
      ? Array.prototype.slice.call(entriesList.querySelectorAll(".entry-card:not([hidden])"))
      : [];
    matchNav.hidden = matches.length === 0;
    showMatch(null);
  }

  function showMatch(card) {
    if (currentMatch) {
      currentMatch.removeAttribute("aria-current");
      currentMatch.style.scrollMarginTop = "";
    }
    currentMatch = card;
    var index = matches.indexOf(card);
    matchPosition.textContent = matches.length ? (index + 1) + " of " + matches.length : "";
    // Keep focus on the activated button even when it reaches a boundary.
    previousMatch.setAttribute("aria-disabled", index <= 0 ? "true" : "false");
    nextMatch.setAttribute("aria-disabled", index >= matches.length - 1 ? "true" : "false");
    if (card) {
      card.setAttribute("aria-current", "true");
      card.style.scrollMarginTop = (matchNav.offsetHeight + 8) + "px";
      card.scrollIntoView({ block: "start" });
    }
  }

  function moveMatch(step) {
    var card = matches[matches.indexOf(currentMatch) + step];
    if (card) {
      showMatch(card);
    }
  }

  previousMatch.addEventListener("click", function () { moveMatch(-1); });
  nextMatch.addEventListener("click", function () { moveMatch(1); });

  function applyFilters() {
    var query = state.query.toLowerCase();
    var visibleCount = 0;

    records.forEach(function (rec) {
      var matchesQuery =
        !query ||
        rec.title.indexOf(query) !== -1 ||
        rec.body.indexOf(query) !== -1;
      var matchesMood = !state.mood || rec.mood === state.mood;
      var matchesTag = !state.tag || rec.tags.indexOf(state.tag) !== -1;
      var matchesFavorite = !state.favoritesOnly || rec.favorite;

      var visible =
        matchesQuery && matchesMood && matchesTag && matchesFavorite;
      rec.el.hidden = !visible;
      syncCardHighlights(rec, query, visible);
      if (visible) {
        visibleCount += 1;
      }
    });

    syncButtons();
    updateMatches();
    updateStatus(visibleCount);
  }

  // Cards are exported newest first, so oldest first is the exact reverse.
  // Only a sort change moves cards, which leaves focus alone while filtering.
  function applySort() {
    if (!sortSelect || !entriesList) {
      return;
    }
    var ordered = cards.slice();
    if (sortSelect.value === "oldest") {
      ordered.reverse();
    }
    ordered.forEach(function (card) {
      entriesList.insertBefore(card, emptyStateEl);
    });
    updateMatches();
  }

  function resetAll(focusSearch) {
    state.query = "";
    state.mood = "";
    state.moodLabel = "";
    state.tag = "";
    state.tagLabel = "";
    state.favoritesOnly = false;
    if (searchInput) {
      searchInput.value = "";
    }
    applyFilters();
    if (focusSearch && searchInput) {
      searchInput.focus();
    }
  }

  function toggleMood(value) {
    var raw = value || "";
    var normalized = raw.toLowerCase();
    if (state.mood === normalized) {
      state.mood = "";
      state.moodLabel = "";
    } else {
      state.mood = normalized;
      state.moodLabel = raw;
    }
    applyFilters();
  }

  function toggleTag(value) {
    var raw = value || "";
    var normalized = raw.toLowerCase();
    if (state.tag === normalized) {
      state.tag = "";
      state.tagLabel = "";
    } else {
      state.tag = normalized;
      state.tagLabel = raw;
    }
    applyFilters();
  }

  if (searchInput) {
    var handleSearchInput = function () {
      var nextQuery = searchInput.value.trim();
      if (nextQuery === state.query) {
        return;
      }
      state.query = nextQuery;
      applyFilters();
    };
    searchInput.addEventListener("input", handleSearchInput);
    searchInput.addEventListener("search", handleSearchInput);
    searchInput.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && searchInput.value) {
        event.preventDefault();
        state.query = "";
        searchInput.value = "";
        applyFilters();
      }
    });
  }

  if (sortSelect) {
    sortSelect.addEventListener("change", applySort);
  }

  if (favoritesBtn) {
    favoritesBtn.addEventListener("click", function () {
      state.favoritesOnly = !state.favoritesOnly;
      applyFilters();
    });
  }

  moodButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      toggleMood(btn.dataset.filterMood);
    });
  });

  tagButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      toggleTag(btn.dataset.filterTag);
    });
  });

  records.forEach(function (rec) {
    if (rec.moodNode) {
      rec.moodNode.addEventListener("click", function () {
        toggleMood(rec.moodNode.dataset.cardMood);
      });
    }
    rec.tagNodes.forEach(function (node) {
      node.addEventListener("click", function () {
        toggleTag(node.dataset.cardTag);
      });
    });
  });

  resetButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      resetAll(btn.id !== "reset-filters");
    });
  });

  applySort();
  applyFilters();
})();
"""


def _format_entry_timestamp(created: str) -> tuple[str, str]:
    raw = created.strip()
    if not raw:
        return ("", "")
    normalized = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        if len(raw) == 10:
            parsed_date = date.fromisoformat(raw)
            return (f"{_MONTH_NAMES[parsed_date.month]} {parsed_date.day}, {parsed_date.year}", "")
        parsed_dt = datetime.fromisoformat(normalized)
        date_label = f"{_MONTH_NAMES[parsed_dt.month]} {parsed_dt.day}, {parsed_dt.year}"
        time_label = parsed_dt.strftime("%H:%M")
        return (date_label, time_label)
    except ValueError:
        return (raw, "")


def _format_date_span(entries: list[Entry]) -> str:
    parsed: list[date] = []
    for entry in entries:
        try:
            parsed.append(date.fromisoformat(entry.created[:10]))
        except ValueError:
            continue
    if not parsed:
        return ""
    oldest = min(parsed)
    newest = max(parsed)
    oldest_str = f"{_MONTH_NAMES[oldest.month]} {oldest.day}, {oldest.year}"
    newest_str = f"{_MONTH_NAMES[newest.month]} {newest.day}, {newest.year}"
    if oldest == newest:
        return oldest_str
    return f"{oldest_str} \u2013 {newest_str}"


def _collect_unique_labels(values: list[str]) -> list[tuple[str, str, int]]:
    buckets: dict[str, list[object]] = {}
    for raw in values:
        clean = raw.strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in buckets:
            buckets[key] = [clean, 1]
        else:
            buckets[key][1] = int(buckets[key][1]) + 1
    return [
        (key, str(info[0]), int(info[1]))
        for key, info in sorted(buckets.items(), key=lambda item: item[0])
    ]


def _format_entry_body_html(body: str) -> str:
    stripped = body.strip()
    if not stripped:
        return ""
    paragraphs = [part.strip("\r\n") for part in re.split(r"\r?\n[ \t]*\r?\n", stripped) if part.strip()]
    return "\n".join(f"<p>{html.escape(paragraph, quote=True)}</p>" for paragraph in paragraphs)


def _render_html_entry(entry: Entry) -> str:
    entry_id_attr = html.escape(entry.id, quote=True)
    created_attr = html.escape(entry.created, quote=True)
    mood_clean = entry.mood.strip()
    mood_attr = html.escape(mood_clean, quote=True)
    favorite_attr = "true" if entry.favorite else "false"
    card_class = "entry-card entry-card--favorite" if entry.favorite else "entry-card"

    date_label, time_label = _format_entry_timestamp(entry.created)
    if date_label and time_label:
        display_time = f"{html.escape(date_label, quote=True)} \u00b7 {html.escape(time_label, quote=True)}"
    else:
        display_time = html.escape(date_label or entry.created, quote=True)

    badges: list[str] = []
    if mood_clean:
        mood_text = html.escape(mood_clean, quote=True)
        badges.append(
            f'<button type="button" class="meta-pill mood-pill" '
            f'data-card-mood="{mood_attr}" aria-pressed="false" '
            f'aria-label="Filter by mood: {mood_attr}">'
            f'<span class="pill-key">Mood</span> {mood_text}</button>'
        )
    if entry.favorite:
        badges.append(
            '<span class="meta-pill favorite-badge" aria-label="Favorite entry">'
            '<span aria-hidden="true">\u2605</span> Favorite</span>'
        )

    badges_html = ""
    if badges:
        badges_html = f'\n          <div class="entry-badges">{"".join(badges)}</div>'

    title_clean = entry.title.strip()
    if title_clean:
        title_html = f'<h2 class="entry-title" data-role="title">{html.escape(title_clean, quote=True)}</h2>'
    else:
        title_html = '<h2 class="entry-title entry-title--untitled">Untitled entry</h2>'

    body_html = _format_entry_body_html(entry.body)

    tags_html = ""
    clean_tags = [tag.strip() for tag in entry.tags if tag.strip()]
    if clean_tags:
        tag_items = []
        for tag in clean_tags:
            tag_esc = html.escape(tag, quote=True)
            tag_items.append(
                f'<button type="button" class="tag-pill" '
                f'data-card-tag="{tag_esc}" aria-pressed="false" '
                f'aria-label="Filter by tag: {tag_esc}">'
                f'<span class="tag-hash" aria-hidden="true">#</span>{tag_esc}</button>'
            )
        tags_html = (
            '\n        <footer class="entry-tags" aria-label="Entry tags">\n'
            f'          {"".join(tag_items)}\n'
            "        </footer>"
        )

    return (
        f'      <article class="{card_class}" data-entry-id="{entry_id_attr}" '
        f'data-mood="{mood_attr}" data-favorite="{favorite_attr}">\n'
        '        <header class="entry-header">\n'
        f'          <time class="entry-date" datetime="{created_attr}">{display_time}</time>{badges_html}\n'
        "        </header>\n"
        f"        {title_html}\n"
        '        <div class="entry-body" data-role="body">\n'
        f"          {body_html}\n"
        f"        </div>{tags_html}\n"
        "      </article>"
    )


def export_html(entries: list[Entry]) -> str:
    total = len(entries)
    favorite_count = sum(1 for entry in entries if entry.favorite)
    moods = _collect_unique_labels([entry.mood for entry in entries if entry.mood.strip()])
    tags = _collect_unique_labels([tag for entry in entries for tag in entry.tags if tag.strip()])
    date_span = _format_date_span(entries)

    entry_word = "entry" if total == 1 else "entries"
    overview_html = "\n".join(
        f"        <div><dt>{label}</dt><dd>{html.escape(str(value), quote=True)}</dd></div>"
        for label, value in (
            ("Entries", total),
            ("Writing dates", len(entry_dates(entries))),
            ("Favorites", favorite_count),
            ("Tags", len(tags)),
            ("Date range", date_span or "No dated entries"),
        )
    )

    initial_status = "0 entries" if total == 0 else f"Showing {total} of {total} {entry_word}"

    mood_row_html = ""
    if moods:
        mood_chips = "".join(
            f'<button type="button" class="filter-chip" '
            f'data-filter-mood="{html.escape(label, quote=True)}" aria-pressed="false">'
            f'<span>{html.escape(label, quote=True)}</span>'
            f'<span class="chip-count" aria-hidden="true">{count}</span></button>'
            for _key, label, count in moods
        )
        mood_row_html = (
            '\n      <div class="filter-row" role="group" aria-labelledby="mood-filter-label">\n'
            '        <span id="mood-filter-label" class="filter-group-label">Mood</span>\n'
            f'        <div class="chip-list">{mood_chips}</div>\n'
            "      </div>"
        )

    tag_row_html = ""
    if tags:
        tag_chips = "".join(
            f'<button type="button" class="filter-chip" '
            f'data-filter-tag="{html.escape(label, quote=True)}" aria-pressed="false">'
            f'<span><span class="tag-hash" aria-hidden="true">#</span>{html.escape(label, quote=True)}</span>'
            f'<span class="chip-count" aria-hidden="true">{count}</span></button>'
            for _key, label, count in tags
        )
        tag_row_html = (
            '\n      <div class="filter-row" role="group" aria-labelledby="tag-filter-label">\n'
            '        <span id="tag-filter-label" class="filter-group-label">Tags</span>\n'
            f'        <div class="chip-list">{tag_chips}</div>\n'
            "      </div>"
        )

    entries_html = "\n".join(_render_html_entry(entry) for entry in entries)

    if total == 0:
        empty_state_html = (
            '      <section id="empty-state" class="empty-state" aria-label="Empty journal">\n'
            '        <h2 class="empty-state-title">No journal entries yet</h2>\n'
            '        <p class="empty-state-text">Entries exported from your journal will appear here.</p>\n'
            "      </section>"
        )
    else:
        empty_state_html = (
            '      <section id="empty-state" class="empty-state" aria-label="No matching entries" hidden>\n'
            '        <h2 class="empty-state-title">No matching entries</h2>\n'
            '        <p class="empty-state-text">Try adjusting your search or clearing the active filters.</p>\n'
            '        <button type="button" class="reset-button" data-reset-filters>Clear all filters</button>\n'
            "      </section>"
        )

    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>Terminal Journal</title>\n"
        "  <style>\n"
        f"{_HTML_READER_CSS}"
        "  </style>\n"
        "  <noscript>\n"
        "    <style>\n"
        "      .controls { display: none; }\n"
        "    </style>\n"
        "  </noscript>\n"
        "</head>\n"
        "<body>\n"
        '  <a class="skip-link" href="#entries-list">Skip to entries</a>\n'
        '  <div class="reader-shell">\n'
        '    <header class="masthead">\n'
        '      <div class="masthead-copy">\n'
        '        <p class="masthead-kicker">Local Archive \u00b7 Offline Reader</p>\n'
        '        <h1 class="masthead-title">Terminal Journal</h1>\n'
        "      </div>\n"
        "    </header>\n"
        "    <noscript>\n"
        '      <p class="noscript-note">JavaScript is disabled. Showing all entries in static reading mode.</p>\n'
        "    </noscript>\n"
        '    <section class="overview" aria-labelledby="overview-title">\n'
        '      <h2 id="overview-title" class="overview-title">Library overview</h2>\n'
        '      <p class="overview-note">Totals for the exported set. Filters do not change them.</p>\n'
        '      <dl class="overview-stats">\n'
        f"{overview_html}\n"
        "      </dl>\n"
        "    </section>\n"
        '    <section class="controls" aria-label="Filter journal entries">\n'
        '      <div class="controls-primary">\n'
        '        <div class="search-field">\n'
        '          <label for="journal-search" class="sr-only">Search titles and entry bodies</label>\n'
        '          <svg class="search-icon" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">\n'
        '            <circle cx="9" cy="9" r="5.75"></circle>\n'
        '            <path d="M13.5 13.5L17 17"></path>\n'
        "          </svg>\n"
        '          <input id="journal-search" class="search-input" type="search" placeholder="Search titles and entries\u2026" autocomplete="off" spellcheck="false" aria-describedby="reader-status">\n'
        "        </div>\n"
        '        <div class="controls-actions">\n'
        '          <button type="button" id="filter-favorites" class="filter-chip" aria-pressed="false">\n'
        '            <span aria-hidden="true">\u2605</span>\n'
        "            <span>Favorites</span>\n"
        f'            <span class="chip-count" aria-hidden="true">{favorite_count}</span>\n'
        "          </button>\n"
        '          <div class="sort-field">\n'
        '            <label for="journal-sort">Sort</label>\n'
        '            <select id="journal-sort" class="sort-select" autocomplete="off">\n'
        '              <option value="newest" selected>Newest first</option>\n'
        '              <option value="oldest">Oldest first</option>\n'
        "            </select>\n"
        "          </div>\n"
        '          <button type="button" id="reset-filters" class="reset-button" data-reset-filters disabled>Reset filters</button>\n'
        "        </div>\n"
        f"      </div>{mood_row_html}{tag_row_html}\n"
        "    </section>\n"
        '    <div class="status-bar">\n'
        f'      <p id="reader-status" class="status-count" role="status" aria-live="polite" aria-atomic="true">{initial_status}</p>\n'
        '      <p id="active-filters" class="active-filters" hidden></p>\n'
        "    </div>\n"
        '    <div id="match-navigation" class="match-navigation" role="group" aria-label="Matching entries" hidden>\n'
        '      <button type="button" id="previous-match" class="reset-button" aria-label="Previous matching entry" aria-disabled="true">Previous</button>\n'
        '      <span id="match-position" class="status-count" role="status" aria-atomic="true"></span>\n'
        '      <button type="button" id="next-match" class="reset-button" aria-label="Next matching entry">Next</button>\n'
        "    </div>\n"
        '    <main id="entries-list" class="entries-list" aria-label="Journal entries">\n'
        f"{entries_html}\n"
        f"{empty_state_html}\n"
        "    </main>\n"
        '    <footer class="reader-footer">\n'
        "      <span>Terminal Journal</span>\n"
        "      <span>Standalone local HTML reader</span>\n"
        "    </footer>\n"
        "  </div>\n"
        "  <script>\n"
        f"{_HTML_READER_SCRIPT}"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def command_export(args: argparse.Namespace) -> int:
    entries = list(reversed(load_entries(args.dir, strict=False)))
    output = args.output
    if args.format == "json":
        content = json.dumps([entry_to_dict(entry) for entry in entries], indent=2) + "\n"
    elif args.format == "html":
        content = export_html(list(reversed(entries)))
    else:
        content = export_markdown(entries)

    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content, encoding="utf-8")
        print(f"Exported {len(entries)} entries to {output}")
    else:
        print(content, end="")
    return 0


def export_markdown(entries: list[Entry]) -> str:
    lines = ["# Journal Export", ""]

    for entry in entries:
        pieces = [entry.created]
        if entry.title:
            pieces.append(entry.title)
        if entry.mood:
            pieces.append(f"Mood: {entry.mood}")
        if entry.tags:
            pieces.append(f"Tags: {', '.join(entry.tags)}")
        if entry.favorite:
            pieces.append("Favorite")
        lines.extend([f"## {' | '.join(pieces)}", "", entry.body, ""])

    return "\n".join(lines).strip() + "\n"


def command_import(args: argparse.Namespace) -> int:
    if not args.input.exists():
        print(f"error: input file not found: {args.input}", file=sys.stderr)
        return 1
    if args.folder and not args.input.is_dir():
        print(f"error: --folder needs a directory: {args.input}", file=sys.stderr)
        return 2

    try:
        tags = normalize_tags(args.tag)
        files = sorted(path for path in args.input.rglob("*") if path.is_file()) if args.folder else [args.input]
        for path in files:
            body = path.read_text(encoding="utf-8")
            create_entry(args.dir, body, tags, title=args.title or path.stem, mood=args.mood)
    except (UnicodeDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(style(args, "good", f"Imported {len(files)} file(s)"))
    return 0


def command_backup(args: argparse.Namespace) -> int:
    if not args.dir.exists():
        print("error: journal directory does not exist", file=sys.stderr)
        return 1
    if not args.dir.is_dir():
        print("error: journal path is not a directory", file=sys.stderr)
        return 2

    destination = args.output or Path(f"{args.dir.name}-backup-{datetime.now().strftime(ID_FORMAT)}")
    if destination.exists():
        print(f"error: backup destination already exists: {destination}", file=sys.stderr)
        return 2

    shutil.copytree(args.dir, destination)
    print(style(args, "good", f"Backed up {args.dir} to {destination}"))
    return 0


def command_restore(args: argparse.Namespace) -> int:
    if not args.input.exists():
        print(f"error: backup not found: {args.input}", file=sys.stderr)
        return 1
    if not args.input.is_dir():
        print(f"error: backup is not a directory: {args.input}", file=sys.stderr)
        return 2
    if args.dir.exists() and any(args.dir.iterdir()) and not args.yes:
        print("Refusing to restore over a non-empty journal without --yes.")
        return 2
    if args.dir.exists():
        shutil.rmtree(args.dir)
    shutil.copytree(args.input, args.dir)
    print(f"Restored {args.input} to {args.dir}")
    return 0


def command_archive(args: argparse.Namespace) -> int:
    if not args.before:
        print("Refusing to archive without --before YYYY-MM-DD.")
        return 2
    try:
        before = normalize_date(args.before)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    archive_dir = args.output or args.dir / "archive"
    moved = 0
    for entry in load_entries(args.dir, strict=False):
        if entry.created[:10] >= before:
            continue
        target = archive_dir / entry.created[:4] / entry.path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(entry.path), target)
        moved += 1
    print(f"Archived {moved} entries to {archive_dir}")
    return 0


def command_doctor(args: argparse.Namespace) -> int:
    broken = 0
    for path in args.dir.glob("*.md"):
        try:
            parse_entry(path)
        except ValueError as exc:
            broken += 1
            print(f"{path}: {exc}")
    print(f"Checked {len(list(args.dir.glob('*.md')))} entries, {broken} problem(s).")
    return 1 if broken else 0


def command_init(args: argparse.Namespace) -> int:
    args.dir.mkdir(parents=True, exist_ok=True)
    cfg = read_json(config_path(), {})
    cfg.setdefault("journal_dir", str(args.dir))
    cfg.setdefault("theme", args.theme)
    write_json(config_path(), cfg)
    print(f"Initialized {args.dir}")
    return 0


def command_config(args: argparse.Namespace) -> int:
    cfg = read_json(config_path(), {})
    if args.key:
        if args.value is None:
            print("error: config set needs KEY and VALUE", file=sys.stderr)
            return 2
        cfg[args.key] = args.value
        write_json(config_path(), cfg)
    print(json.dumps(cfg, indent=2))
    return 0


def command_todo(args: argparse.Namespace) -> int:
    pattern = re.compile(r"^\s*[-*]\s+\[( |x)\]\s+(.*)", re.IGNORECASE)
    for entry in load_entries(args.dir, strict=False):
        for line in entry.body.splitlines():
            match = pattern.match(line)
            if match and (args.all or match.group(1) == " "):
                print(f"{entry.id} {'done' if match.group(1).lower() == 'x' else 'todo'} - {match.group(2)}")
    return 0


def command_sync(args: argparse.Namespace) -> int:
    try:
        subprocess.check_call(["git", "add", str(args.dir)])
        if not subprocess.check_output(["git", "status", "--porcelain", "--", str(args.dir)]).strip():
            print("No journal changes to sync.")
            return 0
        subprocess.check_call(["git", "commit", "-m", args.message])
        subprocess.check_call(["git", "push"])
        return 0
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"error: git sync failed: {exc}", file=sys.stderr)
        return 1


def command_web(args: argparse.Namespace) -> int:
    output = args.output or Path("journal.html")
    args.output = output
    args.format = "html"
    command_export(args)
    webbrowser.open(output.resolve().as_uri())
    return 0


def command_remind(args: argparse.Namespace) -> int:
    print(f"Reminder: run `journal new` at {args.time}. Use your OS scheduler for recurring reminders.")
    return 0


def kdf(passphrase: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, 200_000, dklen=32)


def xor_crypt(data: bytes, key: bytes) -> bytes:
    out = bytearray()
    for block, offset in enumerate(range(0, len(data), 32)):
        # ponytail: HMAC stream is fine for local file privacy; use a vetted crypto lib if this becomes a real secret store.
        stream = hmac.new(key, block.to_bytes(8, "big"), hashlib.sha256).digest()
        out.extend(byte ^ stream[i] for i, byte in enumerate(data[offset : offset + 32]))
    return bytes(out)


def command_encrypt(args: argparse.Namespace) -> int:
    if not args.input.is_file():
        print(f"error: input file not found: {args.input}", file=sys.stderr)
        return 1
    passphrase = getpass.getpass("Passphrase: ")
    salt = os.urandom(16)
    data = args.input.read_bytes()
    key = kdf(passphrase, salt)
    cipher = xor_crypt(data, key)
    tag = hmac.new(key, cipher, hashlib.sha256).digest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(b"TJ1" + salt + tag + cipher)
    print(f"Encrypted {args.input} to {args.output}")
    return 0


def command_decrypt(args: argparse.Namespace) -> int:
    if not args.input.is_file():
        print(f"error: input file not found: {args.input}", file=sys.stderr)
        return 1
    passphrase = getpass.getpass("Passphrase: ")
    blob = args.input.read_bytes()
    if not blob.startswith(b"TJ1") or len(blob) < 51:
        print("error: not a terminal-journal encrypted file", file=sys.stderr)
        return 2
    salt, tag, cipher = blob[3:19], blob[19:51], blob[51:]
    key = kdf(passphrase, salt)
    if not hmac.compare_digest(tag, hmac.new(key, cipher, hashlib.sha256).digest()):
        print("error: wrong passphrase or corrupt file", file=sys.stderr)
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(xor_crypt(cipher, key))
    print(f"Decrypted {args.input} to {args.output}")
    return 0


def add_filter_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tag", help="Only include entries with this tag.")
    parser.add_argument("--mood", help="Only include entries with this mood.")
    parser.add_argument("--since", help="Only include entries on or after YYYY-MM-DD.")
    parser.add_argument("--until", help="Only include entries on or before YYYY-MM-DD.")
    parser.add_argument("--favorites", action="store_true", help="Only include starred entries.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Write and review local Markdown journal entries.")
    parser.add_argument("--version", action="version", version=f"terminal-journal {__version__}")
    parser.add_argument("--dir", type=Path, default=Path(DEFAULT_JOURNAL_DIR), help="Journal directory.")
    parser.add_argument("--theme", choices=sorted(THEMES), default="plain", help="Output theme.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    new_parser = subparsers.add_parser("new", help="Create a new journal entry.")
    new_parser.add_argument("--text", help="Entry text. Reads stdin when omitted.")
    new_parser.add_argument("--title", default="", help="Short title for the entry.")
    new_parser.add_argument("--mood", default="", help="Mood label, such as calm, tired, or focused.")
    new_parser.add_argument("--tag", action="append", help="Tag to add. Can be used more than once.")
    new_parser.add_argument("--favorite", action="store_true", help="Star this entry.")
    new_parser.add_argument("--template", choices=sorted(all_templates()), help="Start from a built-in template.")
    new_parser.set_defaults(func=command_new)

    list_parser = subparsers.add_parser("list", help="List recent entries.")
    add_filter_arguments(list_parser)
    list_parser.add_argument("--limit", type=int, help="Maximum number of entries to show.")
    list_parser.add_argument("--json", action="store_true", help="Print entries as JSON.")
    list_parser.set_defaults(func=command_list)

    today_parser = subparsers.add_parser("today", help="List entries from today.")
    add_filter_arguments(today_parser)
    today_parser.add_argument("--limit", type=int, help="Maximum number of entries to show.")
    today_parser.set_defaults(func=command_today)

    show_parser = subparsers.add_parser("show", help="Show one entry. Prefix IDs are accepted.")
    show_parser.add_argument("entry_id")
    show_parser.set_defaults(func=command_show)

    search_parser = subparsers.add_parser("search", help="Search entry text, dates, tags, titles, and moods.")
    search_parser.add_argument("query")
    search_parser.add_argument("--tag", help="Only search entries with this tag.")
    search_parser.add_argument("--mood", help="Only search entries with this mood.")
    search_parser.add_argument("--highlight", action="store_true", help="Bracket matching search terms.")
    search_parser.set_defaults(func=command_search)

    random_parser = subparsers.add_parser("random", help="Show a random entry.")
    random_parser.add_argument("--favorites", action="store_true", help="Only pick from starred entries.")
    random_parser.set_defaults(func=command_random)

    on_this_day_parser = subparsers.add_parser("on-this-day", help="Show entries written on today's month/day.")
    on_this_day_parser.set_defaults(func=command_on_this_day)

    edit_parser = subparsers.add_parser("edit", help="Update entry metadata or replace body text.")
    edit_parser.add_argument("entry_id")
    edit_parser.add_argument("--text", help="Replacement entry text.")
    edit_parser.add_argument("--title", help="Replacement title.")
    edit_parser.add_argument("--mood", help="Replacement mood.")
    edit_parser.add_argument("--tag", action="append", help="Replacement tag. Can be used more than once.")
    edit_parser.add_argument("--editor", nargs="?", const=True, help="Open the raw entry file in an editor.")
    favorite_group = edit_parser.add_mutually_exclusive_group()
    favorite_group.add_argument("--favorite", action="store_true", help="Star this entry.")
    favorite_group.add_argument("--unfavorite", action="store_true", help="Remove this entry's star.")
    edit_parser.set_defaults(func=command_edit)

    delete_parser = subparsers.add_parser("delete", help="Delete one entry.")
    delete_parser.add_argument("entry_id")
    delete_parser.add_argument("--yes", action="store_true", help="Confirm deletion.")
    delete_parser.set_defaults(func=command_delete)

    tag_parser = subparsers.add_parser("tag", help="Add or remove tags on one entry.")
    tag_parser.add_argument("action", choices=["add", "remove"])
    tag_parser.add_argument("entry_id")
    tag_parser.add_argument("tag", nargs="+")
    tag_parser.set_defaults(func=command_tag)

    export_parser = subparsers.add_parser("export", help="Export entries to Markdown.")
    export_parser.add_argument("--output", type=Path, help="Output Markdown file. Prints to stdout when omitted.")
    export_parser.add_argument("--format", choices=["markdown", "json", "html"], default="markdown")
    export_parser.set_defaults(func=command_export)

    import_parser = subparsers.add_parser("import", help="Import a text or Markdown file as a new entry.")
    import_parser.add_argument("input", type=Path)
    import_parser.add_argument("--title", help="Entry title. Defaults to the input file name.")
    import_parser.add_argument("--mood", default="", help="Mood label.")
    import_parser.add_argument("--tag", action="append", help="Tag to add. Can be used more than once.")
    import_parser.add_argument("--folder", action="store_true", help="Import every file under the input folder.")
    import_parser.set_defaults(func=command_import)

    backup_parser = subparsers.add_parser("backup", help="Copy the journal folder to a backup folder.")
    backup_parser.add_argument("--output", type=Path, help="Backup directory.")
    backup_parser.set_defaults(func=command_backup)

    restore_parser = subparsers.add_parser("restore", help="Restore a backup folder into the journal folder.")
    restore_parser.add_argument("input", type=Path)
    restore_parser.add_argument("--yes", action="store_true", help="Allow replacing a non-empty journal.")
    restore_parser.set_defaults(func=command_restore)

    archive_parser = subparsers.add_parser("archive", help="Move old entries into an archive folder.")
    archive_parser.add_argument("--before", help="Archive entries before YYYY-MM-DD.")
    archive_parser.add_argument("--output", type=Path, help="Archive directory.")
    archive_parser.set_defaults(func=command_archive)

    tags_parser = subparsers.add_parser("tags", help="Show tag counts.")
    tags_parser.set_defaults(func=command_tags)

    moods_parser = subparsers.add_parser("moods", help="Show mood counts.")
    moods_parser.set_defaults(func=command_moods)

    stats_parser = subparsers.add_parser("stats", help="Show journal stats.")
    stats_parser.add_argument("--year", type=int)
    stats_parser.add_argument("--month", type=int, choices=range(1, 13))
    stats_parser.set_defaults(func=command_stats)

    mood_trend_parser = subparsers.add_parser("mood-trend", help="Show mood counts by day or month.")
    mood_trend_parser.add_argument("--by", choices=["day", "month"], default="month")
    mood_trend_parser.set_defaults(func=command_mood_trend)

    streak_parser = subparsers.add_parser("streak", help="Show current and longest daily writing streaks.")
    streak_parser.set_defaults(func=command_streak)

    calendar_parser = subparsers.add_parser("calendar", help="Show a month view with entry days highlighted.")
    calendar_parser.add_argument("--year", type=int, help="Calendar year.")
    calendar_parser.add_argument("--month", type=int, choices=range(1, 13), help="Calendar month.")
    calendar_parser.add_argument("--heatmap", action="store_true", help="Append entry count intensity to days.")
    calendar_parser.set_defaults(func=command_calendar)

    prompt_parser = subparsers.add_parser("prompt", help="Show today's journaling prompt.")
    prompt_parser.set_defaults(func=command_prompt)

    templates_parser = subparsers.add_parser("templates", help="List, add, or delete templates.")
    templates_parser.add_argument("action", nargs="?", choices=["list", "add", "delete"], default="list")
    templates_parser.add_argument("name", nargs="?")
    templates_parser.add_argument("text", nargs="?")
    templates_parser.set_defaults(func=command_templates)

    doctor_parser = subparsers.add_parser("doctor", help="Validate journal entry files.")
    doctor_parser.set_defaults(func=command_doctor)

    init_parser = subparsers.add_parser("init", help="Create the journal folder and local config.")
    init_parser.set_defaults(func=command_init)

    config_parser = subparsers.add_parser("config", help="Show or set local defaults.")
    config_parser.add_argument("key", nargs="?")
    config_parser.add_argument("value", nargs="?")
    config_parser.set_defaults(func=command_config)

    todo_parser = subparsers.add_parser("todo", help="Extract Markdown task items from entries.")
    todo_parser.add_argument("--all", action="store_true", help="Include completed tasks.")
    todo_parser.set_defaults(func=command_todo)

    sync_parser = subparsers.add_parser("sync", help="Git add, commit, and push the journal folder.")
    sync_parser.add_argument("--message", default="Update journal")
    sync_parser.set_defaults(func=command_sync)

    web_parser = subparsers.add_parser("web", help="Export HTML and open it in a browser.")
    web_parser.add_argument("--output", type=Path)
    web_parser.set_defaults(func=command_web)

    remind_parser = subparsers.add_parser("remind", help="Print a reminder command for OS schedulers.")
    remind_parser.add_argument("--time", default="20:00")
    remind_parser.set_defaults(func=command_remind)

    encrypt_parser = subparsers.add_parser("encrypt", help="Encrypt one file with a passphrase.")
    encrypt_parser.add_argument("input", type=Path)
    encrypt_parser.add_argument("output", type=Path)
    encrypt_parser.set_defaults(func=command_encrypt)

    decrypt_parser = subparsers.add_parser("decrypt", help="Decrypt one encrypted file with a passphrase.")
    decrypt_parser.add_argument("input", type=Path)
    decrypt_parser.add_argument("output", type=Path)
    decrypt_parser.set_defaults(func=command_decrypt)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = read_json(config_path(), {})
    if args.dir == Path(DEFAULT_JOURNAL_DIR) and cfg.get("journal_dir"):
        args.dir = Path(cfg["journal_dir"])
    if args.theme == "plain" and cfg.get("theme"):
        args.theme = cfg["theme"]
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
