"""Wyoming energy community coal closure tracts, from the U.S. Treasury's own list.

What it does, in order:
1. Opens Treasury's "All Treasury-generated energy communities data sets" page.
2. Finds the newest cumulative coal closure file there (EC_CC_V5.xlsx, then V6 ...).
3. Reads it, keeps the Wyoming rows, and writes them to
   data/energy_communities/wyoming_coal_closure_tracts.csv
4. Writes data/energy_communities/status.json saying what happened.

Safety: tracts are only ever added by the IRS, never removed. So if a new read has
fewer Wyoming tracts than the last good table, or looks wrong in any other way,
the last good table is kept and the run fails (GitHub emails the repository owner).
"""
import argparse, csv, datetime, io, json, os, re, sys, urllib.request

PAGE = ("https://home.treasury.gov/policy-issues/tax-policy/data-transparency/"
        "all-treasury-generated-energy-communities-data-sets")
BASE = "https://home.treasury.gov"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,*/*"}
MIN_ROWS = 60           # Wyoming had 68 tracts in file V5 (Aug 2026)
COLUMNS = ["state", "county", "tract_fips", "tract_type", "eligible_date",
           "source_file", "read_on"]


def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def newest_file(html):
    found = {}
    for href, n in re.findall(r"""href\s*=\s*["']?([^"'\s>]*EC_CC_V(\d+)\.xlsx)""", html, flags=re.I):
        found[int(n)] = href
    if not found:
        raise RuntimeError("No EC_CC_V<number>.xlsx link on Treasury's page. "
                           "Treasury may have renamed the file or moved the page.")
    n = max(found)
    href = found[n]
    return n, (href if href.startswith("http") else BASE + href)


def pick(headers, *words, avoid=()):
    for i, h in enumerate(headers):
        t = (h or "").lower()
        if all(w in t for w in words) and not any(a in t for a in avoid):
            return i
    return None


def read_rows(xlsx_bytes):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
    best = None
    for ws in wb.worksheets:
        rows = [[c for c in r] for r in ws.iter_rows(values_only=True)]
        for hi, r in enumerate(rows[:40]):
            cells = [str(c).strip() if c is not None else "" for c in r]
            joined = " ".join(cells).lower()
            if "state" in joined and ("fips" in joined or "tract" in joined) and sum(bool(c) for c in cells) >= 3:
                if best is None or len(rows) > len(best[2]):
                    best = (ws.title, cells, rows[hi + 1:])
                break
    if best is None:
        raise RuntimeError("Could not find the heading row (State / County / tract FIPS) in the file.")
    return best


def clean_date(v):
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.strftime("%Y-%m-%d")
    return "" if v is None else str(v).strip()


def build(sheet, headers, rows, source_file):
    i_state = pick(headers, "state", avoid=("fips",))
    i_county = pick(headers, "county", avoid=("fips",))
    i_fips = pick(headers, "tract", "fips")
    if i_fips is None:
        i_fips = pick(headers, "geoid")
    if i_fips is None:
        i_fips = pick(headers, "fips")
    i_type = pick(headers, "type")
    if i_type is None:
        i_type = pick(headers, "status")
    i_date = pick(headers, "date")
    if i_state is None or i_fips is None:
        raise RuntimeError("Headings changed: %s" % headers)
    today = datetime.date.today().isoformat()
    out = []
    for r in rows:
        if r is None or i_fips >= len(r) or r[i_fips] in (None, ""):
            continue
        fips = re.sub(r"\D", "", str(r[i_fips]).split(".")[0]).zfill(11)
        state = str(r[i_state] or "").strip()
        if not (state.lower() in ("wyoming", "wy") or fips.startswith("56")):
            continue
        if not fips.startswith("56") or len(fips) != 11:
            raise RuntimeError("A Wyoming row has a tract number that is not a Wyoming tract: %r" % (r,))
        out.append({
            "state": "Wyoming",
            "county": str(r[i_county]).strip() if i_county is not None and r[i_county] else "",
            "tract_fips": fips,
            "tract_type": str(r[i_type]).strip() if i_type is not None and r[i_type] else "",
            "eligible_date": clean_date(r[i_date]) if i_date is not None else "",
            "source_file": source_file,
            "read_on": today,
        })
    out.sort(key=lambda d: d["tract_fips"])
    return out


def previous_fips(path):
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as f:
        return {row["tract_fips"] for row in csv.DictReader(f)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/energy_communities")
    ap.add_argument("--file", help="read this local .xlsx instead of Treasury's site (for testing)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    table = os.path.join(a.out, "wyoming_coal_closure_tracts.csv")
    status_path = os.path.join(a.out, "status.json")
    status = {"checked_on": datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")}
    try:
        if a.file:
            name, data = os.path.basename(a.file), open(a.file, "rb").read()
        else:
            html = get(PAGE).decode("utf-8", "replace")
            t = re.search(r"<title>(.*?)</title>", html, flags=re.S)
            status["page_read"] = {"characters": len(html), "title": (t.group(1).strip()[:80] if t else "")}
            version, url = newest_file(html)
            name, data = os.path.basename(url), get(url)
            status["treasury_file"] = url
        sheet, headers, rows = read_rows(data)
        status["sheet"], status["headings"] = sheet, [h for h in headers if h]
        new = build(sheet, headers, rows, name)
        fips = [d["tract_fips"] for d in new]
        old = previous_fips(table)
        if len(new) < MIN_ROWS:
            raise RuntimeError("Only %d Wyoming tracts found; expected at least %d." % (len(new), MIN_ROWS))
        if len(set(fips)) != len(fips):
            raise RuntimeError("The same tract appears twice in the file.")
        missing = sorted(old - set(fips))
        if missing:
            raise RuntimeError("%d tracts from the last good table are gone (tracts are never removed): %s"
                               % (len(missing), ", ".join(missing[:5])))
        with open(table, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(new)
        status.update(ok=True, wyoming_tracts=len(new), new_tracts=sorted(set(fips) - old) if old else [],
                      message="Table written.")
    except Exception as e:  # keep the last good table, say why
        status.update(ok=False, message="%s: %s" % (type(e).__name__, e),
                      kept="Last good table kept unchanged." if os.path.exists(table) else "No table yet.")
    with open(status_path, "w", encoding="utf-8") as f:
        json.dump(status, f, indent=2)
    print(json.dumps(status, indent=2))
    sys.exit(0 if status.get("ok") else 1)


if __name__ == "__main__":
    main()
