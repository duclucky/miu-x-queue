# inbox/ — safe way to publish a @MiuReadsTape post

**Create ONE new file here. Never edit any existing file, never touch queue-content.json.**

A GitHub Action (`.github/workflows/inbox-to-queue.yml`) validates the file and appends it to
`queue-content.json` as a new pending job. A browser extension then posts it within about 5 minutes,
so a valid file here IS a published post.

## File name

`inbox/<YYYYMMDD-HHMM>-<short-slug>.json` (Asia/Saigon time), e.g. `inbox/20261212-1400-magnitude-ssd.json`.

## Format

```json
{
  "text": "The final post, exactly as it should be posted (50-2500 characters).",
  "source_url": "https://x.com/someone/status/123456789",
  "line": "L2"
}
```

- `text` (required): the full real post. Not a placeholder, no `<id>`-style template braces.
- `source_url` (optional): rejected if the same source was used in the last 3 days.
- `line` (optional): `L1`..`L6`.
- `created_at` (optional): ISO time, ignored.

## What happens

- Files are processed in filename order, **one job per run**, at least **90 minutes** apart; the rest wait here.
- Invalid files move to `inbox/rejected/` with a `.reason.txt` next to them (invalid JSON, bad length,
  placeholder text, duplicate text, source used in the last 3 days, ...).
- Valid file: id `miu-YYYYMMDD-NN` is assigned, the job is appended to the end of `jobs`
  (all existing bytes stay identical), the inbox file is deleted and `state/inbox-log.json` records it.
