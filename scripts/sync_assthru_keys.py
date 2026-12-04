#!/usr/bin/env python3
"""Refresh ONLY the ClearKey license_key values in fermata.m3u from the
assthru source (adg-cloud/astro).

Scope is deliberately narrow:
  - URLs are NEVER touched (no default_ott->default_primary upgrade, no
    linears2 /vsg/<blob>/ refresh) - those cannot be verified from CI and a
    wrong swap breaks a channel the phone can still play.
  - Entries are matched by a STABLE id, never by URL or by name:
      linearjitp-playback.astro.com.my/dash-wv/linear/<ID>/
      linears2-playback.astro.com.my/vsg/<blob>/dash-wv/<jitp-type>/<ID>/
  - Only an EXISTING license_key line is rewritten. Nothing is added, nothing
    is removed, no entry is reordered.

Exit codes: 0 = no change or change written; 1 = aborted (invariant failed).
"""
import hashlib
import os
import re
import sys
import urllib.request

SRC_URLS = [
    "https://raw.githubusercontent.com/adg-cloud/astro/refs/heads/main/astro.m3u",
    "https://tinyurl.com/assthru",
]
TARGET = "fermata.m3u"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"

RE_LIN = re.compile(r"linearjitp-playback\.astro\.com\.my/dash-wv/linear/(\d+)/")
RE_S2 = re.compile(
    r"linears2-playback\.astro\.com\.my/vsg/[^/]+/dash-wv/(jitp-[a-z]+)/(\d+)/")
RE_KEY = re.compile(
    r"(license_key\s*=\s*)([0-9a-fA-F]{16,64})\s*:\s*([0-9a-fA-F]{16,64})")


def stable_key(url):
    if not url:
        return None
    m = RE_LIN.search(url)
    if m:
        return ("L", m.group(1))
    m = RE_S2.search(url)
    if m:
        return ("S", m.group(1), m.group(2))
    return None


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=120).read().decode("utf-8", "replace")


def blocks_of(lines):
    """[(start, end)] - start = line after previous URL line, end = URL line.

    Block-wise (not attribute-wise) because the source writes `license_key`
    BEFORE its `#EXTINF`; an attribute parser loses those keys entirely.
    """
    url_idx = [i for i, l in enumerate(lines) if l.strip().startswith("http")]
    out, prev = [], -1
    for ui in url_idx:
        out.append((prev + 1, ui))
        prev = ui
    return out


def active_key_line(lines, start, end):
    """index of the first ACTIVE (not '###'-commented) license_key line, else None"""
    for i in range(start, end):
        if lines[i].lstrip().startswith("###"):
            continue
        if RE_KEY.search(lines[i]):
            return i
    return None


def source_keys(text):
    """stable_key -> (kid, key) lowercase; ambiguous keys dropped"""
    lines = text.splitlines()
    found, ambiguous = {}, set()
    for start, end in blocks_of(lines):
        k = stable_key(lines[end].strip())
        if not k:
            continue
        i = active_key_line(lines, start, end)
        if i is None:
            continue
        m = RE_KEY.search(lines[i])
        v = (m.group(2).lower(), m.group(3).lower())
        if k in found and found[k] != v:
            ambiguous.add(k)
        found[k] = v
    for k in ambiguous:
        del found[k]
    return found, len(ambiguous)


def main():
    if not os.path.exists(TARGET):
        print(f"ABORT: {TARGET} not found (run from repo root)")
        return 1

    src_text = None
    for u in SRC_URLS:
        try:
            src_text = fetch(u).replace("\r\n", "\n")
            print(f"source ok: {u} ({len(src_text)} chars)")
            break
        except Exception as e:
            print(f"source fail: {u} -> {e}")
    if src_text is None:
        print("ABORT: source unreachable")
        return 1

    src, dropped = source_keys(src_text)
    print(f"source keys usable: {len(src)} (dropped {dropped} ambiguous)")

    raw = open(TARGET, encoding="utf-8", newline="").read()
    lines = raw.split("\n")

    edits = {}   # line index -> new line
    stats = {"matched": 0, "updated": 0, "no_key_line": 0, "unmatched": 0}
    for start, end in blocks_of(lines):
        k = stable_key(lines[end].strip())
        if not k or k not in src:
            stats["unmatched"] += 1
            continue
        stats["matched"] += 1
        i = active_key_line(lines, start, end)
        if i is None:
            stats["no_key_line"] += 1
            continue
        m = RE_KEY.search(lines[i])
        have = (m.group(2).lower(), m.group(3).lower())
        want = src[k]
        if have == want:
            continue
        edits[i] = lines[i][:m.start()] + m.group(1) + f"{want[0]}:{want[1]}" + lines[i][m.end():]
        stats["updated"] += 1

    print(f"entries matched by stable id : {stats['matched']}")
    print(f"entries with no key line     : {stats['no_key_line']}")
    print(f"entries not in source        : {stats['unmatched']}")
    print(f"license_key lines to update  : {stats['updated']}")

    if not edits:
        print("NO CHANGE")
        return 0

    new_lines = list(lines)
    for i, nl in edits.items():
        new_lines[i] = nl
    new_text = "\n".join(new_lines)

    # ---- invariants: nothing but key VALUES may differ ----
    def urls(t):
        return [l.strip() for l in t.split("\n") if l.strip().startswith("http")]

    def extinf(t):
        return sum(1 for l in t.split("\n") if l.strip().startswith("#EXTINF"))

    problems = []
    if len(lines) != len(new_lines):
        problems.append("physical line count changed")
    if extinf(raw) != extinf(new_text):
        problems.append("EXTINF count changed")
    if urls(raw) != urls(new_text):
        problems.append("URL lines changed")
    changed = [i for i in range(len(lines)) if lines[i] != new_lines[i]]
    if sorted(changed) != sorted(edits):
        problems.append("changed lines != planned edits")
    for i in changed:
        a, b = lines[i], new_lines[i]
        if RE_KEY.sub(r"\1K", a) != RE_KEY.sub(r"\1K", b):
            problems.append(f"line {i+1} differs outside the key value")
    if problems:
        print("ABORT - invariant failed:")
        for p in problems:
            print("  -", p)
        return 1

    if os.environ.get("DRY_RUN") == "1":
        print("DRY RUN - not writing")
        for i in sorted(edits)[:15]:
            print(f"  line {i+1}:\n    - {lines[i].strip()[:110]}\n    + {new_lines[i].strip()[:110]}")
        return 0

    open(TARGET, "w", encoding="utf-8", newline="").write(new_text)
    print(f"WROTE {TARGET}: {len(changed)} key line(s) refreshed")
    print("md5 before:", hashlib.md5(raw.encode()).hexdigest())
    print("md5 after :", hashlib.md5(new_text.encode()).hexdigest())
    return 0


if __name__ == "__main__":
    sys.exit(main())
