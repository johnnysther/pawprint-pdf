"""Split by file size. Keeps each saved file within the set size while making as few files as possible. Called when used."""
import re
from bisect import bisect_right
from dataclasses import replace

from .engine import BAD, _key, opened, painted
from .ops import assemble, reorder

MB = 1024 * 1024
WINDOW = 6  # How many files' worth of pages to cut out at a time for trials. Reading the whole document on every trial build takes long


def _weights(data, pages, step):
    """Objects used by each page and their sizes. ({page: object numbers}, {object number: bytes})"""
    uses, size, kids = {}, {}, {}
    with opened(data) as d:
        for n in pages:
            step(0, 0)
            x = d.page_xref(n)
            try:
                uses[n] = painted(d, x, kids) | {x} | {y for y, *_ in d[n].annot_xrefs() if y}
            except BAD:
                uses[n] = {x}
            for y in uses[n] - size.keys():
                size[y] = _bytes(d, y)
    return uses, size


def _bytes(d, x):
    try:
        if not d.xref_is_stream(x):
            return len(d.xref_object(x, compressed=True)) + 30
        kind, v = _key(d, x, "Length")
        n = _key(d, int(v.split()[0]), "")[1] if kind == "xref" else v
        return (int(n) if re.fullmatch(r"\d+", n) else len(d.xref_stream_raw(x))) + 200
    except BAD:
        return 100


def _cut(sources, leaves):
    """(originals with only the pages used by leaves cut out, leaves with the new numbers written)."""
    out, at = list(sources), {}
    for s in {x.src for x in leaves} - {-1}:
        ps = sorted({x.page for x in leaves if x.src == s})
        with opened(sources[s]) as d:
            whole = len(d) == len(ps)
        out[s] = sources[s] if whole else reorder(sources[s], ps)
        at |= {(s, p): i for i, p in enumerate(ps)}
    return out, [replace(x, page=at[x.src, x.page]) if x.src >= 0 else x for x in leaves]


def split(sources, leaves, limit, build=assemble, step=lambda i, n: None):
    """Yield in turn (start, end, content to save) of leaves split from the front. build(originals, leaves) is a function that makes the content to save (applying a
password or adding bookmarks).
    Estimate from the sizes of objects used by each page, then adjust by actually building. A page larger than limit becomes a file of its own."""
    n, at, ratio = len(leaves), 0, 1.0
    known = {s: _weights(sources[s], sorted({x.page for x in leaves if x.src == s}), step) for s in sorted({x.src for x in leaves} - {-1})}
    first = last = 0  # Range of pages in the cut-out originals
    srcs, lv = [], []
    while at < n:
        guess, seen, total = [], set(), 1000  # Expected size when adding one page at a time from at
        for x in leaves[at:]:
            new = {(x.src, y) for y in known[x.src][0][x.page]} - seen if x.src >= 0 else set()
            seen |= new
            total += 100 + sum(known[s][1][y] for s, y in new)
            guess.append(total)
            if total * ratio > limit * WINDOW:
                break
        lo, hi, got = 0, n - at, None  # lo pages fit, and more than hi pages overflows
        k = min(max(1, bisect_right(guess, limit / ratio)), hi)
        while lo < hi:
            step(at, n)
            if at + k > last:
                first, last = at, min(n, at + max(len(guess), 2 * k))
                srcs, lv = _cut(sources, leaves[first:last])
            b = build(srcs, lv[at - first:at - first + k])
            if k <= len(guess):
                ratio = min(4.0, max(.02, len(b) / guess[k - 1]))
            here = guess[min(k, len(guess)) - 1]
            aim = bisect_right(guess, here + (limit - len(b)) / ratio)
            if len(b) <= limit:
                lo, got = k, b
                aim = 2 * k if aim >= len(guess) > 0 and at + aim < n else aim
            else:
                hi = k - 1
                got = b if k == 1 else got
            k = min(max(aim, lo + 1), hi)
        lo = max(lo, 1)
        yield at, at + lo, got
        at += lo
