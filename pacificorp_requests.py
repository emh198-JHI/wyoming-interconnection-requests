#!/usr/bin/env python3
"""Fetch PacifiCorp's public request lists from its OASIS site and write CSV files.

Outputs (in --out folder):
  pacificorp_interconnection_requests_<STATE>.csv  generation interconnection requests
  pacificorp_transmission_service_requests.csv     long-term transmission service requests (active)

Only the Python standard library is needed for the interconnection lists.
The transmission service list is an Excel file and needs `openpyxl`.

The OASIS site uses its operator's (OATI) own certificate authority, which
computers do not trust by default. Verification stays ON: the script trusts
only the OATI issuing certificate saved beside it (oati_issuing_ca.pem).
"""
import argparse, csv, html, io, os, re, ssl, sys, urllib.request
from datetime import datetime, timezone

BASE = "https://www.oasis.oati.com/woa/docs/PPW/PPWdocs/"
HERE = os.path.dirname(os.path.abspath(__file__))

# (label shown in the "queue" column, file name on OASIS)
QUEUE_PAGES = [
    ("Transition Cluster", "pacificorpcliaq.htm"),
    ("Cluster 1", "pacificorpcliaq1.htm"),
    ("Cluster 2", "pacificorpcliaq2.htm"),
    ("Cluster 3", "pacificorpcliaq3.htm"),
    ("Cluster 4", "pacificorpcliaq4.htm"),
    ("Transition Cluster 2", "pacificorpcliaqT2.htm"),
    ("Cluster 6", "Cluster_Study_6_-_Queue.htm"),
    ("Surplus", "pacificorpslgiaq.htm"),
    ("Provisional", "pacificorpplgiaq.htm"),
    ("Fast Track", "pacificorpftiaq.htm"),
    ("Serial (open)", "pacificorplgiaq.htm"),
    ("Serial (agreement signed, not in service)", "pacificorplgiaqenis.htm"),
]
ARCHIVE_PAGES = [
    ("Serial (in service)", "pacificorplgiaqis.htm"),
    ("Serial (withdrawn)", "pacificorplgiaqw.htm"),   # about 60 MB
]
TSR_FILE = "TSR_Queue.xlsx"

OUT_COLS = ["request_id", "queue", "cluster_area", "request_date", "status", "company",
            "service_type", "application_rules", "qualifying_facility", "mw_summer",
            "mw_winter", "county", "state", "region", "point_of_interconnection",
            "requested_online_date", "agreed_online_date", "type", "status_note",
            "list_as_of", "source_url", "fetched_utc"]

# header text on the page (lower case, spaces squeezed) -> output column
HEADER_MAP = {
    "cluster area": "cluster_area", "request date": "request_date",
    "request status": "status", "company name": "company",
    "service type": "service_type", "application rules": "application_rules",
    "qualifying facility": "qualifying_facility",
    "qualifying facility status": "qualifying_facility",
    "s": "mw_summer", "summer": "mw_summer", "summer mw": "mw_summer",
    "w": "mw_winter", "winter": "mw_winter", "winter mw": "mw_winter",
    "county": "county", "st": "state", "region": "region",
    "point of interconnection": "point_of_interconnection",
    "customer requested commercial operations date": "requested_online_date",
    "agreed to commercial operations date": "agreed_online_date",
    "type": "type", "request status explanation": "status_note",
}


def ssl_context():
    ctx = ssl.create_default_context(cafile=os.path.join(HERE, "oati_issuing_ca.pem"))
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN  # trust the issuing cert itself
    return ctx


def fetch(name, ctx):
    req = urllib.request.Request(BASE + name, headers={"User-Agent": "queue-refresh/1.0"})
    with urllib.request.urlopen(req, context=ctx, timeout=300) as r:
        return r.read()


def table_rows(raw):
    text = raw.decode("cp1252", errors="replace")
    body = text[text.find("<body"):]
    for tr in re.finditer(r"<tr.*?</tr>", body, flags=re.S | re.I):
        cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<.*?>", "", c, flags=re.S))).strip()
                 for c in re.findall(r"<t[dh].*?</t[dh]>", tr.group(0), flags=re.S | re.I)]
        while cells and not cells[-1]:
            cells.pop()
        yield cells


def parse_queue(raw, label, url, fetched):
    rows = list(table_rows(raw))
    as_of = ""
    for r in rows[:3]:
        m = re.search(r"\d{1,2}/\d{1,2}/\d{4}", " ".join(r))
        if m:
            as_of = m.group(0)
            break
    hdr_i = next((i for i, r in enumerate(rows)
                  if "ST" in r and "County" in r and "Request Date" in r), None)
    if hdr_i is None:
        raise ValueError(f"{url}: header row not found (page layout changed?)")
    cols = [HEADER_MAP.get(h.lower()) for h in rows[hdr_i]]
    cols[0] = "request_id"
    out = []
    for r in rows[hdr_i + 1:]:
        if len(r) < 8 or not r[0] or not re.search(r"\d", r[0]):
            continue  # blank rows and the footnotes under the table
        rec = dict.fromkeys(OUT_COLS, "")
        for c, v in zip(cols, r):
            if c:
                rec[c] = v
        if rec["status_note"] == "0":
            rec["status_note"] = ""
        rec.update(queue=label, list_as_of=as_of, source_url=url, fetched_utc=fetched)
        out.append(rec)
    return out


def write_csv(path, cols, records):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(records)
    os.replace(tmp, path)  # old file is kept if anything above failed


def tsr_records(raw, fetched):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    ws = wb["TSR QUEUE"]
    rows = list(ws.iter_rows(values_only=True))
    hdr_i = next(i for i, r in enumerate(rows) if r and str(r[0]).strip() == "Queue")
    as_of = next((c for r in rows[:hdr_i] for c in r if isinstance(c, datetime)), None)
    hdr = [re.sub(r"\s+", " ", str(h)).strip() if h else "" for h in rows[hdr_i]]
    keep = [(i, h) for i, h in enumerate(hdr) if h]
    cols = [h for _, h in keep] + ["list_as_of", "source_url", "fetched_utc"]
    out = []
    for r in rows[hdr_i + 1:]:
        if not r or r[0] is None or not re.search(r"\d", str(r[0])):
            continue
        rec = {}
        for i, h in keep:
            v = r[i] if i < len(r) else None
            rec[h] = v.date().isoformat() if isinstance(v, datetime) else ("" if v is None else str(v).strip())
        rec.update(list_as_of=as_of.date().isoformat() if as_of else "",
                   source_url=BASE + TSR_FILE, fetched_utc=fetched)
        out.append(rec)
    return cols, out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--state", default="WY", help="two-letter state, or ALL (default WY)")
    ap.add_argument("--out", default=".", help="folder for the CSV files")
    ap.add_argument("--archives", action="store_true",
                    help="also read the in-service and withdrawn serial archives (large)")
    ap.add_argument("--no-tsr", action="store_true", help="skip the transmission service list")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ctx = ssl_context()
    fetched = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")

    records = []
    for label, name in QUEUE_PAGES + (ARCHIVE_PAGES if a.archives else []):
        recs = parse_queue(fetch(name, ctx), label, BASE + name, fetched)
        print(f"{label:45s} {len(recs):5d} requests")
        records += recs
    if len(records) < 200:  # the lists held about 1,000 rows in Dec 2026
        sys.exit("Too few rows read; keeping the previous file.")
    state = a.state.upper()
    chosen = records if state == "ALL" else [r for r in records if r["state"].upper() == state]
    path = os.path.join(a.out, f"pacificorp_interconnection_requests_{state}.csv")
    write_csv(path, OUT_COLS, chosen)
    print(f"Wrote {len(chosen)} rows to {path}")

    if not a.no_tsr:
        cols, recs = tsr_records(fetch(TSR_FILE, ctx), fetched)
        if len(recs) < 50:
            sys.exit("Too few transmission service rows read; keeping the previous file.")
        path = os.path.join(a.out, "pacificorp_transmission_service_requests.csv")
        write_csv(path, cols, recs)
        print(f"Wrote {len(recs)} rows to {path}")


if __name__ == "__main__":
    main()
