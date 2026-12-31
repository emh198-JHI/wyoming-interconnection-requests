# Wyoming interconnection requests

One table of every interconnection request in Wyoming, rebuilt every Monday from
the grid operators' own public lists.

**The table:** `data/wyoming_interconnection_requests.csv`
**The health report:** `data/status.json`

| Operator | Where the list comes from | Format |
|---|---|---|
| PacifiCorp | its OASIS site, 12 pages | web tables |
| Tri-State, WAPA, Basin Electric | Southwest Power Pool, one file | CSV |
| Black Hills Power | its OASIS site, files in the "Generation Interconnection Queue" menu folder | PDF |
| Cheyenne Light | its OASIS site, files in the "Generator Interconnection Queue" menu folder | PDF |

## How it protects the table

- Each operator is read and checked separately.
- If an operator's list cannot be read, or fails a check, **that operator's rows
  from the last good run stay in the table unchanged**. The other operators
  still update. Wrong data is never published; the worst case is old data,
  and every row shows its `list_date`.
- Every PDF is read by two different programs and accepted only if they agree.
- Every file downloaded is kept untouched in `data/raw/<operator>/<date>/`.

## How you find out something broke

The Monday run shows a red X on the **Actions** tab, and GitHub emails the
repository owner. Open `data/status.json`. The operator with `"ok": false` has
a `"problem"` line. Find that line below.

## Fix-it guide

| The problem line says | What happened | What to do |
|---|---|---|
| `HTTP Error 404` or `timed out` | The operator's site was down, or a file moved. | Wait. Press **Run workflow** on the Actions tab the next day. If it still fails, open the operator's site and check the list is still posted. |
| `heading for 'county' not found` (or another column) | The operator renamed a column in its PDF. | In `wyoming_requests.py`, find `PDF_FIELDS` near the middle. Add the new heading text to that column's line. The error message prints the headings it saw. |
| `columns renamed or missing: [...]` | Southwest Power Pool renamed a column. | In `read_spp`, change the old column name to the new one. |
| `header row not found (page layout changed?)` | PacifiCorp changed a page. | Open the page named in the message and compare its headings with `HEADER_MAP` in `pacificorp_requests.py`. |
| `'X' is not a Wyoming county` | An operator misspelled a county or used a town name. | Add a correction for that one request, the way "Fort Bridger" is handled in `read_pacificorp`. |
| `the two readings disagree on request ...` | The two PDF readers saw different values. Usually the PDF layout changed. | Open the PDF saved in `data/raw/` and look at that request. If the PDF is fine, rerun; if the layout changed, treat as a renamed column. |
| `only N of last run's M requests are still listed` | A list lost more than 30% of its requests at once. Usually a broken or half-posted file. | Open the operator's list. If the operator really removed them, delete that operator's rows from the table once and rerun. |
| `no queue files found in the menu` | Black Hills renamed its menu folder. | In `queue_files`, change the folder name pattern to the new folder name. |
| `certificate verify failed` | The OASIS site's security certificate was replaced (the saved one expires Oct 2030). | Save the site's new issuing certificate as `oati_issuing_ca.pem`. |

## Once a year

- **PacifiCorp starts a new cluster each year with a new page.** Add its file
  name to `QUEUE_PAGES` at the top of `pacificorp_requests.py`.
- Compare the totals per operator with Berkeley Lab's yearly "Queued Up" file.

## Rules that adjust what an operator wrote (each leaves a note on the row)

- Black Hills labels some Campbell and Weston County requests as South Dakota
  ("SD"). Their connection points are in Wyoming, so they are kept.
- Cheyenne Light gives no state on its cluster lists. Rows whose county is a
  Wyoming county are kept.
- PacifiCorp lists two requests under the town "Fort Bridger"; they are shown
  under Uinta County.

## Run it by hand

    pip install pdfplumber playwright
    python wyoming_requests.py --out data

## Energy community tracts (second job in this repository)

`energy_communities.py` reads the U.S. Treasury's newest coal closure tract list
(file `EC_CC_V5.xlsx`, later `V6` and so on, found on Treasury's
["All Treasury-generated energy communities data sets"](https://home.treasury.gov/policy-issues/tax-policy/data-transparency/all-treasury-generated-energy-communities-data-sets) page),
keeps the Wyoming rows and publishes them at a fixed address:

https://raw.githubusercontent.com/emh198-JHI/wyoming-interconnection-requests/main/data/energy_communities/wyoming_coal_closure_tracts.csv

It runs on the 1st of every month (workflow "Refresh Wyoming energy community tracts")
and can be started by hand with the "Run workflow" button on the Actions tab.
`tract_fips` is the 11-digit Census tract number to join on. County names are cut
short in Treasury's own file ("Big Horn Count"); they are copied as written.

If a run fails, open `data/energy_communities/status.json`. The table is never
replaced by a bad read; the last good one stays.

| Message | What it means | What to do |
|---|---|---|
| No EC_CC_V<number>.xlsx link on Treasury's page | Treasury renamed the file or moved the page | Find the new coal closure tract file on Treasury's site and update `PAGE` or the file name pattern in `energy_communities.py` |
| Headings changed / Could not find the heading row | Treasury changed the file's columns | Open the file, compare its headings with the `pick(...)` lines in `build()` |
| tracts from the last good table are gone | The new file has fewer Wyoming tracts than before, which should never happen | Check Treasury's file by hand before trusting it |
