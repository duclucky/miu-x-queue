#!/usr/bin/env python3
"""Aggregate recent sources/*.json scout briefs into sources/latest.json.

Usage: python3 scripts/build_sources_latest.py [repo_root]
repo_root defaults to the repository that contains this script.
Standard library only.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

UTC7 = timezone(timedelta(hours=7))
WINDOW_DAYS = 7
LATEST_NAME = "latest.json"
FNAME_RE = re.compile(r"^(\d{8})-(\d{4})(?:-(.+))?\.json$")


def warn(msg):
    print(f"warning: {msg}", file=sys.stderr)


def parse_dt(value):
    """Parse an ISO datetime or YYYY-MM-DD date. Naive values are UTC+7. Returns aware dt or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            dt = datetime.strptime(s, "%Y-%m-%d")
        else:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC7)
    return dt.astimezone(UTC7)


def filename_dt(name):
    m = FNAME_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M").replace(tzinfo=UTC7)
    except ValueError:
        return None


def filename_line(name):
    m = FNAME_RE.match(name)
    if m and m.group(3):
        return m.group(3)
    return None


def normalize_url(url):
    s = url.strip()
    try:
        p = urlsplit(s)
    except ValueError:
        return s.rstrip("/").lower()
    if not p.scheme and not p.netloc:
        return s.rstrip("/").lower()
    path = p.path
    if path.endswith("/"):
        path = path.rstrip("/")
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return urlunsplit((p.scheme.lower(), host, path, p.query, ""))


def item_published(item):
    return parse_dt(item.get("published_date")) if isinstance(item, dict) else None


def main():
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
    src = root / "sources"
    src.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC7)
    cutoff = now - timedelta(days=WINDOW_DAYS)

    files = []  # (sort_dt, name, data, file_dt_or_none)
    for path in sorted(src.glob("*.json")):
        if path.name == LATEST_NAME or not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError, OSError) as e:
            warn(f"skipping {path.name}: cannot parse JSON ({e.__class__.__name__}: {e})")
            continue
        if not isinstance(data, dict):
            warn(f"skipping {path.name}: top level is not a JSON object")
            continue
        items = data.get("items", [])
        if items is None:
            items = []
        if not isinstance(items, list):
            warn(f"skipping {path.name}: 'items' is not a list")
            continue

        fdt = parse_dt(data.get("generated_at_utc7")) or filename_dt(path.name)
        kept = []
        if fdt is not None:
            if fdt < cutoff:
                continue  # stale file
            kept = [it for it in items if isinstance(it, dict)]
            sort_dt = fdt
        else:
            # No file time: fall back to each item's published_date; include items without one.
            for it in items:
                if not isinstance(it, dict):
                    continue
                pdt = item_published(it)
                if pdt is None or pdt.date() >= cutoff.date():
                    kept.append(it)
            if not kept and items:
                continue
            dates = [d for d in (item_published(it) for it in kept) if d is not None]
            sort_dt = max(dates) if dates else datetime.min.replace(tzinfo=UTC7)
            if dates or kept:
                warn(f"{path.name}: no generated_at_utc7 or filename timestamp; used published_date fallback")
        skipped_nonobj = sum(1 for it in items if not isinstance(it, dict))
        if skipped_nonobj:
            warn(f"{path.name}: skipped {skipped_nonobj} non-object item(s)")
        files.append((sort_dt, path.name, data, fdt, kept))

    files.sort(key=lambda f: (f[0], f[1]), reverse=True)

    out_items = []
    seen = set()
    by_line = {}
    included_files = 0
    for sort_dt, name, data, fdt, kept in files:
        included_files += 1
        line = data.get("line") if isinstance(data.get("line"), str) and data.get("line") else filename_line(name)
        gen = data.get("generated_at_utc7") if isinstance(data.get("generated_at_utc7"), str) else None
        if gen is None and fdt is not None:
            gen = fdt.isoformat()
        for it in kept:
            url = it.get("original_url")
            if isinstance(url, str) and url.strip():
                key = ("url", normalize_url(url))
            else:
                key = ("headline", line, it.get("headline"))
            if key in seen:
                continue
            seen.add(key)
            new_item = dict(it)  # every original field preserved, untouched
            new_item["source_file"] = name
            new_item["line"] = line
            new_item["scout_generated_at_utc7"] = gen
            out_items.append(new_item)
            lk = line if line else "unknown"
            by_line[lk] = by_line.get(lk, 0) + 1

    result = {
        "updated_at_utc7": now.replace(microsecond=0).isoformat(),
        "window_days": WINDOW_DAYS,
        "total_files_included": included_files,
        "total_items": len(out_items),
        "by_line": dict(sorted(by_line.items())),
        "items": out_items,
    }
    out_path = src / LATEST_NAME
    text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if out_path.exists():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            old = None
        if isinstance(old, dict):
            a = {k: v for k, v in old.items() if k != "updated_at_utc7"}
            b = {k: v for k, v in result.items() if k != "updated_at_utc7"}
            if a == b:
                print(f"{out_path.relative_to(root)} already up to date ({len(out_items)} items); not rewritten.")
                return 0
    out_path.write_text(text, encoding="utf-8")
    print(f"wrote {out_path.relative_to(root)}: {included_files} file(s), {len(out_items)} item(s), by_line={result['by_line']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
