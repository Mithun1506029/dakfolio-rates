#!/usr/bin/env python3
"""Reads the official small-savings interest-rate table of the National
Savings Institute (nsiindia.gov.in) and writes rates.json for Dakfolio.

    python3 update_rates.py --out rates.json                # downloads the page
    python3 update_rates.py --html saved_page.htm --out rates.json

Only the Python standard library is used. The file is written only when every
check passes; otherwise the old file stays and the exit code is not 0.
Exit codes: 0 ok (written, or nothing new), 2 page not as expected,
3 a rate moved by more than 1 point (a human must look), 4 download failed.
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.request
from html.parser import HTMLParser

PAGE_URL = "https://www.nsiindia.gov.in/InternalPage.aspx?Id_Pk=132"
SOURCE_SITE = "National Savings Institute (nsiindia.gov.in), Scheme Wise Interest Rate table"

# Row label on the NSI page -> id used in the app.
ROWS = {
    "savings account": "sb",
    "1 year time deposit": "td1",
    "2 year time deposit": "td2",
    "3 year time deposit": "td3",
    "5 year time deposit": "td5",
    "5 year recurring deposit": "rd5",
    "5 year senior citizens savings scheme": "scss",
    "5 year monthly income account": "mis",
    "5 year national savings certificate": "nsc",
    "public provident fund": "ppf",
    "sukanya samriddhi account scheme": "ssa",
    "kisan vikas patra": "kvp",
}
# The seven schemes of the Compare screen.
COMPARE_IDS = ["td1", "td2", "td3", "td5", "rd5", "nsc", "kvp"]
QUARTERS = ["april-june", "july-sep", "oct-dec", "jan-mar"]
MAX_JUMP = 1.0


class Fail(Exception):
    def __init__(self, msg, code=2):
        super().__init__(msg)
        self.code = code


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self._stack, self._cell, self._row = [], [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._stack:
            self._cell = ""

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", html.unescape(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self._stack:
            self._stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())

    def handle_data(self, data):
        if self._cell is not None:
            self._cell += data


def quarter_dates(start_year, q):
    """Financial year starting April of start_year; q = 0..3."""
    if q == 0:
        return dt.date(start_year, 4, 1), dt.date(start_year, 6, 30)
    if q == 1:
        return dt.date(start_year, 7, 1), dt.date(start_year, 9, 30)
    if q == 2:
        return dt.date(start_year, 10, 1), dt.date(start_year, 12, 31)
    return dt.date(start_year + 1, 1, 1), dt.date(start_year + 1, 3, 31)


def parse_page(raw):
    p = Tables()
    p.feed(raw)
    table = None
    for t in p.tables:
        labels = [r[0].lower() for r in t if r]
        if "savings account" in labels and "kisan vikas patra" in labels:
            table = t
            break  # the first one is the current block ("w.e.f. ... onwards")
    if table is None:
        raise Fail("The rate table was not found on the page.")
    if len(table) < 14:
        raise Fail("The rate table has fewer rows than expected.")

    years_row, quarters_row = table[0], table[1]
    years = [re.sub(r"\s+", "", c) for c in years_row[1:] if c.strip()]
    for y in years:
        m = re.fullmatch(r"(\d{4})-(\d{4})", y)
        if not m or int(m.group(2)) != int(m.group(1)) + 1:
            raise Fail("Unexpected financial-year heading: %r" % y)
    start_years = [int(y[:4]) for y in years]
    quarters = [c.lower().replace(" ", "") for c in quarters_row[1:] if c.strip()]
    if len(quarters) != 4 * len(years) or any(
        q != QUARTERS[i % 4] for i, q in enumerate(quarters)
    ):
        raise Fail("Unexpected quarter headings.")

    found, months, counts = {}, {}, set()
    for row in table[2:]:
        if not row:
            continue
        key = re.sub(r"\s+", " ", row[0]).strip().lower()
        if key not in ROWS:
            continue
        sid = ROWS[key]
        vals = []
        for cell in row[1:]:
            m = re.match(r"^(\d+(?:\.\d+)?)\b", cell.strip())
            if not m:
                continue
            vals.append(float(m.group(1)))
            if sid == "kvp":
                mm = re.search(r"(\d+)\s*months", cell)
                if mm:
                    months["kvp"] = int(mm.group(1))
        if not vals:
            raise Fail("No rate found in the row %r." % row[0])
        counts.add(len(vals))
        found[sid] = vals[-1]  # the latest published quarter
    if set(found) != set(ROWS.values()):
        raise Fail("Missing schemes: %s" % sorted(set(ROWS.values()) - set(found)))
    if len(counts) != 1:
        raise Fail("Rows have different numbers of quarters: %s" % sorted(counts))
    n = counts.pop()
    if not 1 <= n <= len(quarters):
        raise Fail("Unexpected number of published quarters: %d" % n)
    for sid, r in found.items():
        if not 0 < r <= 15:
            raise Fail("The rate for %s is not sensible: %s" % (sid, r))
    if "kvp" not in months:
        raise Fail("KVP maturity months not found.")
    idx = n - 1
    start, end = quarter_dates(start_years[idx // 4], idx % 4)
    return found, months, start, end


def _context(cafile):
    """Normal certificate checking. [cafile] only ADDS a certificate file
    (the site's missing intermediate certificate); checking stays on."""
    import ssl
    ctx = ssl.create_default_context()
    # Newer Python versions also demand strict X.509 extras that some
    # government certificates lack. The chain and the host name are still
    # fully checked.
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    if cafile:
        ctx.load_verify_locations(cafile=cafile)
    return ctx


def fetch(url, cafile=None):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Accept": "text/html",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=40, context=_context(cafile)) as r:
            data = r.read(5_000_000)
    except Exception as e:  # network problem
        raise Fail("Download failed: %s" % e, 4)
    return data.decode("utf-8", errors="replace")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", help="a saved copy of the page instead of downloading")
    ap.add_argument("--url", default=PAGE_URL)
    ap.add_argument("--out", default="rates.json")
    ap.add_argument("--cafile", help="extra CA certificates (PEM)")
    ap.add_argument("--today", help="YYYY-MM-DD (for tests)")
    a = ap.parse_args()
    today = dt.date.fromisoformat(a.today) if a.today else dt.date.today()
    try:
        if a.html:
            with open(a.html, encoding="utf-8", errors="replace") as f:
                raw = f.read()
        else:
            raw = fetch(a.url, a.cafile)
        rates, months, start, end = parse_page(raw)

        prev = None
        if os.path.exists(a.out):
            try:
                with open(a.out, encoding="utf-8") as f:
                    prev = json.load(f)
            except Exception:
                prev = None
        if prev:
            old = prev.get("all_rates", {})
            for sid, r in rates.items():
                if sid in old and abs(old[sid] - r) > MAX_JUMP:
                    raise Fail(
                        "The rate for %s moved from %s to %s. Please check the "
                        "official notification and edit rates.json by hand."
                        % (sid, old[sid], r),
                        3,
                    )
            if (
                prev.get("all_rates") == rates
                and prev.get("effective_from") == start.isoformat()
                and prev.get("effective_to") == end.isoformat()
            ):
                print("Nothing new: the file is already up to date.")
                return 0
        version = int(prev.get("version", 1)) + 1 if prev else 2
        out = {
            "schema": 2,
            "version": version,
            "verified": True,
            "effective_from": start.isoformat(),
            "effective_to": end.isoformat(),
            "verified_on": today.isoformat(),
            "source": "%s, period %s to %s. Read from the official page on %s."
            % (SOURCE_SITE, start.strftime("%d %b %Y"), end.strftime("%d %b %Y"),
               today.strftime("%d %b %Y")),
            "schemes": [{"id": i, "rate": rates[i]} for i in COMPARE_IDS],
            "all_rates": {k: rates[k] for k in ROWS.values()},
            "maturity_months": months,
        }
        tmp = a.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1)
            f.write("\n")
        os.replace(tmp, a.out)
        print("Written %s: version %d, %s to %s" % (a.out, version, start, end))
        return 0
    except Fail as e:
        print("NOT UPDATED: %s" % e, file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
