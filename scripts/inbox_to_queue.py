#!/usr/bin/env python3
"""Move validated posts from inbox/*.json into queue-content.json (stdlib only).

Writing a job into queue-content.json PUBLISHES it (a browser extension posts any new
pending job within ~5 minutes), so this script is deliberately conservative:
  * at most MAX_JOBS_PER_RUN job per run, at least MIN_SPACING_MINUTES between inbox jobs
  * the job is appended by text insertion; every existing byte stays identical
  * any doubt -> abort with no changes (exit code 2)
It only touches inbox/, state/inbox-log.json and queue-content.json (write);
queue.json is read only.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except Exception:  # tzdata missing
    TZ = timezone(timedelta(hours=7))

MAX_JOBS_PER_RUN = 1
MIN_SPACING_MINUTES = 50
SOURCE_REUSE_DAYS = 3
MIN_TEXT = 50
MAX_TEXT = 2500
LINES = {"L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8"}
REPO_LINE = "L8"                          # repo roundup for Grok Bot / Muse users
MIN_REPOS, MAX_REPOS = 5, 10              # distinct github.com/owner/repo links an L8 post must carry
REPO_REUSE_DAYS = 3                       # an L8 post may not reuse a repo logged in the last N days
GH_REPO_RE = re.compile(r"https?://(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]+)", re.I)
GH_NON_OWNERS = {"topics", "orgs", "features", "sponsors", "marketplace", "apps", "settings", "about", "collections", "trending", "search"}
OPINION_LINE = "L7"                       # Miu 观点: first-person opinion post, no source
OPINION_SOURCE_SENTINELS = {"", "none", "opinion"}   # accepted values of source_url for L7
LINK_RE = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|cn|dev|ai|io|app|net|org|co|xyz|me)\b(?:/\S*)?", re.I)
BAD_MARKERS = ["PLACEHOLDER", "ORIGINAL_CONTENT", "FULL_CONTENT_FROM_FILE", "TOO_LONG_TO_EMBED"]
TEMPLATE_PATTERNS = [
    re.compile(r"<[A-Za-z_][\w\-. ]{0,40}>"),   # <id>, <final post>
    re.compile(r"\{\{.*?\}\}", re.S),           # double-brace templates
    re.compile(r"\$\{[^}]*\}"),                 # dollar-brace templates
    re.compile(r"\{[A-Za-z_]\w{0,40}\}"),       # single-brace templates
]
ID_RE = re.compile(r"^miu-(\d{8})-(\d+)$")


class Abort(Exception):
    pass


def read_text(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def write_text_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def load_jobs_file(path, label):
    if not os.path.exists(path):
        raise Abort("%s is missing" % label)
    raw = read_text(path)
    try:
        data = json.loads(raw)
    except Exception as e:
        raise Abort("%s is not valid JSON: %s" % (label, e))
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise Abort('%s is not {"jobs": [...]}' % label)
    for j in data["jobs"]:
        if not isinstance(j, dict):
            raise Abort("%s has a non-object job" % label)
    return raw, data["jobs"]


def scan_jobs_array(raw):
    """Return (element_starts, close_idx) of the top-level "jobs" array (string-aware)."""
    n = len(raw)
    i = 0
    stack = []
    found = None
    starts = []
    close_idx = None
    while i < n:
        c = raw[i]
        if c == '"':
            j = i + 1
            while j < n and raw[j] != '"':
                j += 2 if raw[j] == "\\" else 1
            if j >= n:
                raise Abort("unterminated string while scanning queue-content.json")
            s = raw[i + 1:j]
            k = j + 1
            while k < n and raw[k] in " \t\r\n":
                k += 1
            if stack == ["{"] and k < n and raw[k] == ":" and s == "jobs":
                m = k + 1
                while m < n and raw[m] in " \t\r\n":
                    m += 1
                if found is not None:
                    raise Abort('duplicate "jobs" key')
                if m >= n or raw[m] != "[":
                    raise Abort('"jobs" is not an array')
                found = m
            i = j + 1
            continue
        if c in "{[":
            if c == "{" and stack == ["{", "["] and found is not None and close_idx is None:
                starts.append(i)
            stack.append(c)
        elif c in "}]":
            if not stack:
                raise Abort("unbalanced brackets")
            stack.pop()
            if c == "]" and found is not None and close_idx is None and stack == ["{"]:
                close_idx = i
        i += 1
    if found is None or close_idx is None:
        raise Abort('no "jobs" array found')
    return starts, close_idx


def build_insertion(raw, starts, obj):
    """Text to insert right after the last element, matching the file's formatting."""
    if not starts:
        raise Abort("jobs array is empty; formatting cannot be inferred")
    nl = "\r\n" if "\r\n" in raw else "\n"
    last_start = starts[-1]
    line_start = raw.rfind("\n", 0, last_start) + 1
    item_indent = raw[line_start:last_start]
    pretty = line_start > 0 and item_indent.strip() == ""
    if not pretty:
        return "," + json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    m = re.match(r"\{\r?\n([ \t]+)", raw[last_start:])
    unit = "  "
    if m and m.group(1).startswith(item_indent) and len(m.group(1)) > len(item_indent):
        unit = m.group(1)[len(item_indent):]
    body = json.dumps(obj, ensure_ascii=False, indent=unit).replace("\n", nl + item_indent)
    return "," + nl + item_indent + body


def insert_job(raw, old_jobs, obj):
    starts, close_idx = scan_jobs_array(raw)
    p = len(raw[:close_idx].rstrip(" \t\r\n"))  # right after the last element
    ins = build_insertion(raw, starts, obj)
    new = raw[:p] + ins + raw[p:]
    # ---- hard assertions: abort on any mismatch ----
    try:
        old_data = json.loads(raw)
        new_data = json.loads(new)
    except Exception as e:
        raise Abort("post-insert JSON invalid: %s" % e)
    if new_data["jobs"][:-1] != old_jobs or old_data["jobs"] != old_jobs:
        raise Abort("existing jobs changed")
    if len(new_data["jobs"]) != len(old_jobs) + 1 or new_data["jobs"][-1] != obj:
        raise Abort("new job not appended exactly once at the end")
    if list(new_data.keys()) != list(old_data.keys()):
        raise Abort("top-level structure changed")
    if {k: v for k, v in new_data.items() if k != "jobs"} != {k: v for k, v in old_data.items() if k != "jobs"}:
        raise Abort("other top-level keys changed")
    if not (new.startswith(raw[:p]) and new.endswith(raw[p:]) and len(new) == len(raw) + len(ins)):
        raise Abort("old text is not preserved around the insertion point")
    return new


def norm_url(u):
    parts = urlsplit(u.strip())
    host = (parts.hostname or "").lower()
    for pre in ("www.", "mobile.", "m."):
        if host.startswith(pre):
            host = host[len(pre):]
    if host in ("twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com"):
        host = "x.com"
        query = ""
    else:
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")])
    return urlunsplit(("https", host, parts.path.rstrip("/"), query, ""))


def repo_key(owner, name):
    name = name.rstrip(".")
    if name.lower().endswith(".git"):
        name = name[:-4]
    return ("%s/%s" % (owner, name)).lower()


def repos_in(text):
    """Distinct github.com/owner/repo keys (lowercase) linked in text."""
    found = set()
    for m_ in GH_REPO_RE.finditer(text):
        if m_.group(1).lower() in GH_NON_OWNERS:
            continue
        found.add(repo_key(m_.group(1), m_.group(2)))
    return found


def check_file(text_raw, existing_texts, recent_urls, recent_repos=frozenset()):
    """Return (obj, None) if valid else (None, reason)."""
    try:
        data = json.loads(text_raw)
    except Exception as e:
        return None, "not valid JSON: %s" % e
    if not isinstance(data, dict):
        return None, "top-level JSON value must be an object"
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        return None, '"text" must be a non-empty string'
    if len(text) < MIN_TEXT or len(text) > MAX_TEXT:
        return None, "text length %d is outside %d-%d characters" % (len(text), MIN_TEXT, MAX_TEXT)
    for marker in BAD_MARKERS:
        if marker in text:
            return None, "text contains forbidden marker %s" % marker
    for pat in TEMPLATE_PATTERNS:
        m = pat.search(text)
        if m:
            return None, "text contains template braces/placeholder %r" % m.group(0)[:50]
    if text.strip() in existing_texts:
        return None, "text is identical to an existing job in queue-content.json or queue.json"
    line = data.get("line")
    if line is not None and line not in LINES:
        return None, '"line" must be one of L1..L8'
    src = data.get("source_url")
    if line == OPINION_LINE:
        if src is not None and (not isinstance(src, str) or src.strip().lower() not in OPINION_SOURCE_SENTINELS):
            return None, 'L7 opinion post: "source_url" must be "" (or omitted)'
        m = LINK_RE.search(text)
        if m:
            return None, "L7 opinion post must contain no link (%r)" % m.group(0)[:60]
        if re.search(r"来源\s*[:：]", text):
            return None, "L7 opinion post must not have a 来源 line"
        return {"text": text, "source_url": "", "line": line}, None
    # L1..L6 (and files without a line) are source-based and need a source URL
    if not isinstance(src, str) or not re.match(r"^https?://", src.strip(), re.I):
        return None, '"source_url" is required for source-based posts and must be an http(s) URL'
    if norm_url(src) in recent_urls:
        return None, "source_url was already used in the last %d days" % SOURCE_REUSE_DAYS
    if line == REPO_LINE:
        sm = GH_REPO_RE.match(src.strip())
        if not sm or sm.group(1).lower() in GH_NON_OWNERS:
            return None, 'L8 repo roundup: "source_url" must be a https://github.com/<owner>/<repo> link'
        repos = repos_in(text)
        if repo_key(sm.group(1), sm.group(2)) not in repos:
            return None, "L8 repo roundup: the source_url repo must also be linked in the text"
        if not MIN_REPOS <= len(repos) <= MAX_REPOS:
            return None, "L8 repo roundup must link %d-%d distinct github.com/<owner>/<repo> repos (found %d)" % (
                MIN_REPOS, MAX_REPOS, len(repos))
        reused = sorted(repos & set(recent_repos))
        if reused:
            return None, "L8 repo roundup reuses repos already posted in the last %d days: %s" % (
                REPO_REUSE_DAYS, ", ".join(reused[:5]))
        return {"text": text, "source_url": src, "line": line, "repos": sorted(repos)}, None
    return {"text": text, "source_url": src, "line": line}, None


def next_id(now, *job_lists):
    date = now.astimezone(TZ).strftime("%Y%m%d")
    used = 0
    for jobs in job_lists:
        for j in jobs:
            m = ID_RE.match(str(j.get("id", "")))
            if m and m.group(1) == date:
                used = max(used, int(m.group(2)))
    return "miu-%s-%02d" % (date, used + 1)


def load_log(path):
    if not os.path.exists(path):
        return {"entries": []}
    try:
        data = json.loads(read_text(path))
    except Exception as e:
        raise Abort("state/inbox-log.json is not valid JSON: %s" % e)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise Abort('state/inbox-log.json is not {"entries": [...]}')
    return data


def run(root, now):
    inbox = os.path.join(root, "inbox")
    qc_path = os.path.join(root, "queue-content.json")
    q_path = os.path.join(root, "queue.json")
    log_path = os.path.join(root, "state", "inbox-log.json")
    report = {"appended": [], "rejected": [], "skipped": None}

    files = []
    if os.path.isdir(inbox):
        files = sorted(f for f in os.listdir(inbox)
                       if f.endswith(".json") and os.path.isfile(os.path.join(inbox, f)))
    if not files:
        report["skipped"] = "inbox empty"
        return report

    raw, jobs = load_jobs_file(qc_path, "queue-content.json")
    _, other_jobs = load_jobs_file(q_path, "queue.json")
    log = load_log(log_path)
    existing = {str(j.get("text", "")).strip() for j in jobs + other_jobs}

    cutoff = now - timedelta(days=SOURCE_REUSE_DAYS)
    repo_cutoff = now - timedelta(days=REPO_REUSE_DAYS)
    recent_urls = set()
    recent_repos = set()
    last_added = None
    for e in log["entries"]:
        try:
            at = datetime.fromisoformat(e["appended_at"])
        except Exception:
            continue
        if last_added is None or at > last_added:
            last_added = at
        if at >= cutoff and e.get("source_url"):
            recent_urls.add(norm_url(e["source_url"]))
        if at >= repo_cutoff and isinstance(e.get("repos"), list):
            recent_repos.update(str(x).lower() for x in e["repos"])

    rejects = []
    chosen = None
    for name in files:
        obj, reason = check_file(read_text(os.path.join(inbox, name)), existing, recent_urls, recent_repos)
        if reason:
            rejects.append((name, reason))
            continue
        if last_added is not None and now - last_added < timedelta(minutes=MIN_SPACING_MINUTES):
            report["skipped"] = "last inbox job was %d min ago (< %d); %s stays in the inbox" % (
                (now - last_added).total_seconds() // 60, MIN_SPACING_MINUTES, name)
            break
        chosen = (name, obj)
        break  # MAX_JOBS_PER_RUN == 1: the rest wait for later runs

    new_raw = None
    entry = None
    if chosen:
        name, obj = chosen
        job_id = next_id(now, jobs, other_jobs)
        job = {"id": job_id, "status": "pending", "text": obj["text"]}
        new_raw = insert_job(raw, jobs, job)
        entry = {"id": job_id, "source_url": obj["source_url"], "line": obj["line"],
                 "appended_at": now.astimezone(TZ).isoformat(timespec="seconds"), "inbox_file": name}
        if obj.get("repos"):
            entry["repos"] = obj["repos"]

    # ---- apply (everything was validated above; nothing was written before this point) ----
    stamp = now.astimezone(TZ).isoformat(timespec="seconds")
    if rejects:
        rej_dir = os.path.join(inbox, "rejected")
        os.makedirs(rej_dir, exist_ok=True)
        for name, reason in rejects:
            dest = name
            if os.path.exists(os.path.join(rej_dir, dest)):
                dest = now.astimezone(TZ).strftime("%Y%m%d-%H%M%S-") + name
            os.replace(os.path.join(inbox, name), os.path.join(rej_dir, dest))
            write_text_atomic(os.path.join(rej_dir, dest + ".reason.txt"),
                              "Rejected at %s\n%s\n" % (stamp, reason))
            report["rejected"].append((name, reason))
    if chosen:
        write_text_atomic(qc_path, new_raw)
        log["entries"].append(entry)
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        write_text_atomic(log_path, json.dumps(log, ensure_ascii=False, indent=2) + "\n")
        os.remove(os.path.join(inbox, chosen[0]))
        report["appended"].append(entry["id"])
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--now", default=os.environ.get("INBOX_NOW"), help="ISO time (tests only)")
    a = ap.parse_args(argv)
    now = datetime.fromisoformat(a.now) if a.now else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    try:
        rep = run(os.path.abspath(a.root), now)
    except Abort as e:
        print("ABORT (no changes): %s" % e, file=sys.stderr)
        return 2
    for jid in rep["appended"]:
        print("APPENDED %s" % jid)
    for n, r in rep["rejected"]:
        print("REJECTED %s: %s" % (n, r))
    if rep["skipped"]:
        print("SKIPPED: %s" % rep["skipped"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
