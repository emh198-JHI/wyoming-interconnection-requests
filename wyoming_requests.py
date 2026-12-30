#!/usr/bin/env python3
"""Build one table of Wyoming interconnection requests from every grid operator.

Sources (all public, no login):
  PacifiCorp            web tables on its OASIS site
  Southwest Power Pool  one CSV file (covers Tri-State, WAPA, Basin Electric)
  Black Hills Power     PDF lists on its OASIS site
  Cheyenne Light        PDF lists on its OASIS site

Safety rules:
  * Each source is read and checked on its own. If a source cannot be read, or
    fails any check, its rows from the previous run are kept unchanged and the
    problem is written to status.json. A bad read never replaces good rows.
  * Every PDF is read two independent ways; rows are accepted only if the two
    readings agree.
  * Every downloaded file is saved untouched under raw/<source>/<date>/.

Needs: pdfplumber, and the pdftotext program (poppler). For Black Hills / Cheyenne Light file names it
also needs playwright with Chrome (their file names change with each posting,
so the newest ones are looked up in the site's public menu); pass --names-from
to reuse a saved menu instead.
"""
import argparse, csv, html, io, json, os, re, sys, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pacificorp_requests as pac  # noqa: E402

OASIS = "https://www.oasis.oati.com/woa/docs/{p}/{p}docs/"
SPP_URL = "https://opsportal.spp.org/Studies/GenerateActiveCSV"

COLS = ["operator", "request_id", "county", "state", "mw", "type", "status",
        "connection_point", "online_date", "request_date", "company",
        "list_date", "source", "source_url", "note"]

WY_COUNTIES = {"albany", "big horn", "campbell", "carbon", "converse", "crook", "fremont",
               "goshen", "hot springs", "johnson", "laramie", "lincoln", "natrona",
               "niobrara", "park", "platte", "sheridan", "sublette", "sweetwater",
               "teton", "uinta", "washakie", "weston"}
SPP_OPERATORS = {"TSGT": "Tri-State", "TRI STATE": "Tri-State", "WAPA": "WAPA",
                 "BEPC": "Basin Electric"}


class SourceError(Exception):
    pass


# ---------------------------------------------------------------- helpers
def norm(s):
    """Squeeze spaces and turn the odd hyphens PDFs use into plain ones."""
    s = (s or "").replace("\u2010", "-").replace("\u2011", "-").replace("\u2013", "-")
    return re.sub(r"\s+", " ", s).strip()


def county_names(text):
    """'Platte/Goshen Counties' -> ['Platte', 'Goshen']"""
    t = re.sub(r"(?i)\bcount(y|ies)\b", "", text or "")
    t = re.sub(r"(?i),?\s*\b(WY|Wyoming)\b", "", t).strip(" ,")
    parts = [p.strip(" ,") for p in re.split(r"/|&|,|\band\b", t)]
    return [p for p in parts if p]


def as_number(text):
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


def save_raw(out, source, name, data, today):
    d = os.path.join(out, "raw", source, today)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, re.sub(r"[^\w.\-()]", "_", name)), "wb") as f:
        f.write(data)


def check_rows(source, rows, previous, min_rows):
    """The list has to prove itself before it is accepted."""
    if len(rows) < min_rows:
        raise SourceError(f"only {len(rows)} Wyoming rows (expected at least {min_rows})")
    seen = set()
    for r in rows:
        rid = r["request_id"]
        if not rid:
            raise SourceError("a row has no request number")
        if (r["operator"], rid) in seen:
            raise SourceError(f"request {rid} appears twice")
        seen.add((r["operator"], rid))
        bad = [c for c in county_names(r["county"]) if c.lower() not in WY_COUNTIES]
        if bad or not county_names(r["county"]):
            raise SourceError(f"request {rid}: '{r['county']}' is not a Wyoming county")
        if r["mw"] != "" and (as_number(r["mw"]) is None or as_number(r["mw"]) < 0):
            raise SourceError(f"request {rid}: MW '{r['mw']}' is not a number")
        if not r["status"]:
            raise SourceError(f"request {rid}: no status")
    old = {(r["operator"], r["request_id"]) for r in previous}
    if len(old) >= 5 and len(old & seen) < 0.7 * len(old):
        raise SourceError(f"only {len(old & seen)} of last run's {len(old)} requests are still "
                          "listed (a list should not lose that many at once)")


# ---------------------------------------------------------------- PacifiCorp
def read_pacificorp(out, today, fetched):
    ctx = pac.ssl_context()
    rows = []
    for label, name in pac.QUEUE_PAGES:
        raw = pac.fetch(name, ctx)
        save_raw(out, "pacificorp", name, raw, today)
        for r in pac.parse_queue(raw, label, pac.BASE + name, fetched):
            if r["state"].upper() != "WY":
                continue
            agreed = r["agreed_online_date"]
            rows.append(dict(
                operator="PacifiCorp", request_id=r["request_id"], county=r["county"],
                state="WY", mw=r["mw_summer"], type=r["type"], status=r["status"],
                connection_point=r["point_of_interconnection"],
                online_date=agreed if re.search(r"\d", agreed) else r["requested_online_date"],
                request_date=r["request_date"], company=r["company"],
                list_date=r["list_as_of"], source="PacifiCorp OASIS",
                source_url=r["source_url"], note=r["status_note"]))
    # PacifiCorp lists two requests under the town "Fort Bridger" (Uinta County).
    for r in rows:
        if r["county"].strip().lower() == "fort bridger":
            r["note"] = (r["note"] + "; " if r["note"] else "") + "operator lists town 'Fort Bridger' as county"
            r["county"] = "Uinta"
    return rows


# ---------------------------------------------------------------- Southwest Power Pool
def read_spp(out, today, fetched, data=None):
    if data is None:
        req = urllib.request.Request(SPP_URL, headers={"User-Agent": "queue-refresh/1.0"})
        with urllib.request.urlopen(req, timeout=180) as r:
            data = r.read()
    save_raw(out, "spp", "GenerateActiveCSV.csv", data, today)
    text = data.decode("utf-8-sig", errors="replace")
    lines = text.split("\n")
    m = re.search(r"Last Updated On\"?,\s*([\d/]+)", lines[0])
    hdr = next((i for i, l in enumerate(lines)
                if l.startswith("Generation Interconnection Number")), None)
    if hdr is None or not m:
        raise SourceError("heading row or 'Last Updated On' date not found")
    recs = [{(k or "").strip(): (v or "").strip() for k, v in r.items()}
            for r in csv.DictReader(io.StringIO("\n".join(lines[hdr:])))]
    need = ["State", "Nearest Town or County", "TO at POI", "Capacity", "Generation Type",
            "Fuel Type", "Substation or Line", "Status", "Request Received",
            "Commercial Operation Date"]
    missing = [c for c in need if recs and c not in recs[0]]
    if missing:
        raise SourceError(f"columns renamed or missing: {missing}")
    if len(recs) < 300:
        raise SourceError(f"only {len(recs)} rows in the whole file")
    rows = []
    for r in recs:
        if r["State"].upper() != "WY":
            continue
        gen, fuel = r["Generation Type"], r["Fuel Type"]
        rows.append(dict(
            operator=SPP_OPERATORS.get(r["TO at POI"].upper(), r["TO at POI"]),
            request_id=r["Generation Interconnection Number"],
            county=", ".join(county_names(r["Nearest Town or County"])), state="WY",
            mw=r["Capacity"], type=gen if fuel in ("", gen) else f"{gen} ({fuel})",
            status=r["Status"].title().replace("Ia ", "IA "),
            connection_point=r["Substation or Line"],
            online_date=r["Commercial Operation Date"], request_date=r["Request Received"],
            company="", list_date=m.group(1), source="Southwest Power Pool",
            source_url=SPP_URL, note=""))
    return rows


# ---------------------------------------------------------------- Black Hills / Cheyenne Light
PDF_FIELDS = [  # output column, pattern the PDF's heading must match
    ("request_id", r"^queue (assignment )?number"),
    ("status", r"^status( of interconnection request)?$"),
    ("company", r"^(company name|owner)$"),
    ("type", r"^(generator facility type|generation type)"),
    ("mw", r"^(maximum )?summer( mw)?$"),
    ("county", r"^county"),
    ("state_col", r"^state$"),
    ("connection_point", r"^point of interconnection"),
    ("online_date", r"in.?service"),
    ("request_date", r"^(queue date|interconnection request date)"),
]


def menu_tree(provider):
    """The site's public document menu, read with a real browser."""
    from playwright.sync_api import sync_playwright
    got = []
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("CHROME", "/usr/bin/google-chrome"),
                              headless=True, args=["--no-sandbox"],
                              proxy={"server": os.environ["HTTPS_PROXY"]} if os.environ.get("HTTPS_PROXY") else None)
        pg = b.new_page()
        pg.on("response", lambda r: got.append(r) if "GetData" in r.url else None)
        pg.goto(f"https://www.oasis.oati.com/webSmartOASIS/HomePage?ProviderName={provider}&Homepage=1",
                wait_until="networkidle", timeout=90000)
        pg.wait_for_timeout(3000)
        text = got[0].text() if got else ""
        b.close()
    return json.loads(text)


def queue_files(tree):
    """(file name, date posted) for each PDF in the menu folder '... Interconnection Queue'."""
    def clean(s):
        return norm(html.unescape(re.sub("<[^>]+>", "", s or "")))
    found = []

    def walk(nodes):
        for x in nodes:
            title = clean(x.get("textValue") or x.get("text"))
            kids = x.get("children") or []
            if re.search(r"(?i)generat\w+ interconnection queue$", title) and kids:
                for k in kids:
                    if str(k.get("FileName")).lower().endswith(".pdf"):
                        m = re.search(r"Updated: ([\d-]+)", k.get("qtooltip") or "")
                        found.append((str(k.get("FileName")), m.group(1) if m else ""))
            walk(kids)
    walk(tree.get("children") or [])
    return found


def pdf_tables(data):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            for t in page.extract_tables():
                yield [[norm(c) for c in row] for row in t]


def pdf_layout_lines(data):
    """Second, independent reading of the same PDF (poppler's pdftotext, not pdfplumber)."""
    import subprocess, tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(data)
        f.flush()
        text = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True,
                              check=True).stdout.decode("utf-8", errors="replace")
    return [norm(l) for l in text.split("\n")]


def read_blackhills_pdf(data, operator, url, fetched):
    rows, list_date = [], ""
    for table in pdf_tables(data):
        hdr_i = next((i for i, r in enumerate(table)
                      if any(re.match(r"(?i)queue (assignment )?number", c) for c in r)), None)
        if hdr_i is None:
            raise SourceError("heading row not found in a table")
        for r in table[:hdr_i + 1]:
            for c in r:
                m = re.fullmatch(r"\d{4}-\d{2}-\d{2}", c)
                if m:
                    list_date = c
        names = list(table[hdr_i])
        if hdr_i > 0:  # merged headings sit in the row above
            names = [n or table[hdr_i - 1][i] for i, n in enumerate(names)]
        col = {}
        for field, pat in PDF_FIELDS:
            hit = [i for i, n in enumerate(names) if re.search(pat, n, flags=re.I)]
            if hit:
                col[field] = hit[0]
        for must in ("request_id", "status", "mw", "county", "connection_point"):
            if must not in col:
                raise SourceError(f"heading for '{must}' not found (headings: {names})")
        for r in table[hdr_i + 1:]:
            if not r[col["request_id"]]:
                continue
            g = lambda f: r[col[f]] if f in col else ""  # noqa: E731
            rows.append(dict(operator=operator, request_id=g("request_id"), county=g("county"),
                             state=g("state_col"), mw=g("mw"), type=g("type"), status=g("status"),
                             connection_point=g("connection_point"), online_date=g("online_date"),
                             request_date=g("request_date"), company=g("company"),
                             list_date=list_date, source=f"{operator} OASIS", source_url=url,
                             note=""))
    if not rows:
        raise SourceError("no rows found")
    # The second reading must show the same request number with the same MW and
    # county beside it. (Cells can wrap, so look a few lines either side.)
    lines = pdf_layout_lines(data)
    for r in rows:
        rid = r["request_id"]
        at = next((i for i, l in enumerate(lines)
                   if re.search(r"(?<![\w-])" + re.escape(rid) + r"(?![\w-])", l)), None)
        if at is None:
            raise SourceError(f"the second reading does not contain request {rid}")
        near = " ".join(lines[max(0, at - 3):at + 4])
        first_county = (county_names(re.sub(r",\s*[A-Z]{2}$", "", r["county"])) or [r["county"]])[0]
        for value in (r["mw"], first_county):
            if value and not re.search(r"(?<![\w.])" + re.escape(value) + r"(?![\w.])", near):
                raise SourceError(f"the two readings disagree on request {rid} (value '{value}')")
    return rows


def wyoming_only(rows, operator):
    """Keep Wyoming rows. Operators are inconsistent about the state, so be explicit."""
    keep = []
    for r in rows:
        county_cell = r["county"]
        listed = r["state"].upper()
        explicit_wy = listed in ("WY", "WYOMING") or re.search(r"\b(WY|Wyoming)\b", county_cell)
        names = county_names(re.sub(r",\s*[A-Z]{2}$", "", county_cell))
        all_wy = bool(names) and all(n.lower() in WY_COUNTIES for n in names)
        other_state = re.search(r",\s*(?!WY)[A-Z]{2}$|Nebraska|South Dakota", county_cell)
        if explicit_wy and all_wy:
            pass
        elif operator == "Cheyenne Light" and not listed and not other_state and all_wy:
            r["note"] = "state not given by operator; county is in Wyoming"
        elif listed == "SD" and all_wy and names[0].lower() in ("campbell", "weston"):
            # Black Hills' older list writes SD for requests at Wyodak, Dry Fork,
            # Pumpkin Buttes, Osage... which are in Wyoming.
            r["note"] = "operator lists state as SD; connection point is in Wyoming"
        else:
            continue
        r["county"], r["state"] = ", ".join(names), "WY"
        keep.append(r)
    return keep


def read_blackhills(provider, operator, out, today, fetched, names):
    base = OASIS.format(p=provider)
    ctx = pac.ssl_context()
    rows = []
    if not names:
        raise SourceError("no queue files found in the menu")
    for name, posted in names:
        req = urllib.request.Request(base + urllib.request.quote(name),
                                     headers={"User-Agent": "queue-refresh/1.0"})
        with urllib.request.urlopen(req, context=ctx, timeout=180) as r:
            data = r.read()
        save_raw(out, provider.lower(), name, data, today)
        got = wyoming_only(read_blackhills_pdf(data, operator, base + name, fetched), operator)
        for r in got:  # the older lists carry no date inside the table
            r["list_date"] = r["list_date"] or posted
        rows += got
    return rows


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="out", help="folder for the table, status and raw copies")
    ap.add_argument("--names-from", help="folder holding saved menus tree_BHBE.json / tree_CLPT.json")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    now = datetime.now(timezone.utc)
    today, fetched = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%dT%H:%MZ")
    table = os.path.join(a.out, "wyoming_interconnection_requests.csv")
    previous = list(csv.DictReader(open(table, encoding="utf-8"))) if os.path.exists(table) else []

    def names(provider):
        if a.names_from:
            return queue_files(json.load(open(os.path.join(a.names_from, f"tree_{provider}.json"))))
        return queue_files(menu_tree(provider))

    sources = [
        ("PacifiCorp OASIS", 50, lambda: read_pacificorp(a.out, today, fetched)),
        ("Southwest Power Pool", 3, lambda: read_spp(a.out, today, fetched)),
        ("Black Hills Power OASIS", 3, lambda: read_blackhills(
            "BHBE", "Black Hills Power", a.out, today, fetched, names("BHBE"))),
        ("Cheyenne Light OASIS", 5, lambda: read_blackhills(
            "CLPT", "Cheyenne Light", a.out, today, fetched, names("CLPT"))),
    ]
    all_rows, status = [], {"run_utc": fetched, "sources": {}}
    for source, min_rows, reader in sources:
        old = [r for r in previous if r["source"] == source]
        try:
            rows = reader()
            check_rows(source, rows, old, min_rows)
            status["sources"][source] = {"ok": True, "rows": len(rows),
                                         "list_dates": sorted({r["list_date"] for r in rows})}
        except Exception as e:  # keep last good rows, never publish a bad read
            rows = old
            status["sources"][source] = {"ok": False, "rows_kept_from_last_run": len(old),
                                         "problem": f"{type(e).__name__}: {e}"}
        all_rows += rows
        s = status["sources"][source]
        print(f"{'OK  ' if s['ok'] else 'KEPT'} {source:26s} {len(rows):4d} rows"
              + ("" if s["ok"] else f"   <- {s['problem']}"))
    tmp = table + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(all_rows)
    os.replace(tmp, table)
    json.dump(status, open(os.path.join(a.out, "status.json"), "w"), indent=1)
    print(f"Wrote {len(all_rows)} rows to {table}")
    return 0 if all(s["ok"] for s in status["sources"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
