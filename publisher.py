#!/usr/bin/env python3
"""One-shot, public-fields-only mirror of the existing Sites v25 HTTPS API."""
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
import zipfile

SOURCE = "https://digital-governance-static-research-20261107.upbeatgoose67.chatgpt.site/api/v1"
EXPECTED = {"works": 894, "claims": 8656, "evidence": 9190, "links": 7947}
OUTPUT = Path(".")
WORK_RE = re.compile(r"^W\d{4}(?:-C\d+)?$")
FORBIDDEN_FIELDS = re.compile(
    r"(^|_)(personal_notes?|private_notes?|user_notes?|local_path|private_path|"
    r"r2_(?:key|secret|token|bucket|path)|access_token|refresh_token|api_key|"
    r"credential|secret_key|password|raw_quote|verbatim_quote)(_|$)", re.I)
FORBIDDEN_PATHS = re.compile(
    r"file://|/Users/[^/\s]+/|/home/[^/\s]+/|s3://|\.r2\.cloudflarestorage\.com", re.I)

def need(condition, message):
    if not condition:
        raise RuntimeError(message)

def download(path):
    url = SOURCE + path
    headers = {"User-Agent": "dg-public-v25-mirror/1.0", "Accept": "application/json"}
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=45) as response:
                need(response.status == 200, f"{path}: HTTP {response.status}")
                return response.read()
        except (urllib.error.URLError, TimeoutError) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                raise
            if attempt == 4:
                raise RuntimeError(f"{path}: HTTP fetch failed") from exc
            time.sleep(min(15, (attempt+1)*2))

def read(path):
    data = download(path)
    return json.loads(data), data

def check_public(obj, path):
    if isinstance(obj, dict):
        for k, value in obj.items():
            need(not FORBIDDEN_FIELDS.search(k), f"Private-looking key at {path}.{k}")
            check_public(value, path + "." + k)
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            check_public(value, f"{path}[{i}]")
    elif isinstance(obj, str):
        need(not FORBIDDEN_PATHS.search(obj), f"Private-looking path in {path}")

def ids_from_index(obj):
    values = []
    if isinstance(obj, list):
        values = obj
    elif isinstance(obj, dict):
        for field in ("items", "works", "records", "results", "data"):
            candidate = obj.get(field)
            if isinstance(candidate, list):
                values = candidate
                break
            if isinstance(candidate, dict):
                values = list(candidate.values())
                break
    raw_ids = []
    for item in values:
        if isinstance(item, str):
            raw_ids.append(item)
        elif isinstance(item, dict):
            raw_ids.append(item.get("work_id") or item.get("id") or item.get("wid"))
    print("Public index structure:", type(obj).__name__,
          list(obj.keys())[:15] if isinstance(obj, dict) else "array",
          "items", len(values), "item IDs", len(raw_ids), flush=True)
    noncanonical = [str(x) for x in raw_ids if not isinstance(x, str) or not WORK_RE.fullmatch(x)]
    print("Non-standard public work IDs:", noncanonical[:40], flush=True)
    if len(raw_ids) == 894 and len(set(raw_ids)) == 894 and not noncanonical:
        return sorted(raw_ids)
    # Fail closed rather than synthesize IDs from the private master or work titles.
    all_ids = set(re.findall(r"W\d{4}", json.dumps(obj, ensure_ascii=False)))
    raise RuntimeError(
        f"Public index cannot yield 894 valid distinct work IDs; "
        f"items={len(raw_ids)}, W4 prefixes={len(all_ids)}, "
        f"nonstandard={len(noncanonical)}; no publication")

def get_work(wid):
    obj, raw = read("/works/" + wid)
    need(isinstance(obj, dict) and obj.get("work_id") == wid, f"Wrong work ID: {wid}")
    check_public(obj, wid)
    for k in ("claims", "evidence", "links"):
        need(isinstance(obj.get(k), list), f"{wid}: {k} missing")
    return wid, obj, raw

def main():
    index, raw_index = read("/index.json")
    check_public(index, "index")
    ids = ids_from_index(index)
    need(len(ids) == EXPECTED["works"], "Index count mismatch")
    (OUTPUT / "works").mkdir(exist_ok=True)
    (OUTPUT / "index.json").write_bytes(raw_index)
    print("Fetching exactly 894 publicly readable work objects", flush=True)
    aggregated = {"claims": [], "evidence": [], "links": []}
    works = {}
    with cf.ThreadPoolExecutor(max_workers=8) as executor:
        for wid, obj, raw in executor.map(get_work, ids):
            (OUTPUT / "works" / (wid + ".json")).write_bytes(raw)
            works[wid] = obj
            if len(works) % 100 == 0:
                print(f"Fetched {len(works)}/894", flush=True)
    for wid in ids:
        for k in aggregated:
            aggregated[k].extend(works[wid][k])
    for kind, rows in aggregated.items():
        need(len(rows) == EXPECTED[kind],
             f"{kind}: {len(rows)} actual rows but expected {EXPECTED[kind]}; refusing publication")
        name = "claim_id" if kind == "claims" else ("evidence_id" if kind == "evidence" else None)
        if name:
            keys = [r.get(name) for r in rows]
            need(all(isinstance(x, str) and x for x in keys) and len(set(keys)) == len(keys),
                 f"{kind}: duplicate or missing IDs")
        result = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows)
        (OUTPUT / (kind + ".jsonl")).write_text(result, encoding="utf-8")
        print(f"{kind}: {len(rows)}", flush=True)
    timestamp = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    readme = f"""# Digital Governance Research Library — public API mirror

Version: **v25**. Generated (UTC): **{timestamp}**.

Source: {SOURCE}

This is a publicly downloadable, read-only copy of data fields already available
from the original Sites v25 public HTTPS API. The researcher's private workspace
is NOT mirrored. No research judgments or source text were rewritten.

- index.json: original public index (894 works).
- works/Wxxxx.json: exact public API response for each work (894 files).
- claims.jsonl: 8,656 public claim objects, one per line.
- evidence.jsonl: 9,190 public evidence / locator objects, one per line.
- links.jsonl: 7,947 public links, one per line.
- MANIFEST.sha256: file-by-file SHA-256 for all data and this README.

JSONL records are copied only from the public claims/evidence/links arrays in
the 894 work responses, without importing the private master database.

Excluded: all PDFs (including W0032), private personal annotations, credentials,
R2 secrets, private storage paths and restricted original verbatim passages.
A public research note does not imply human verification; respect original
attributions, evidence scope and physical-versus-printed page distinctions.

Check integrity: run 'sha256sum -c MANIFEST.sha256' in the repository root.
The GitHub Release asset dg-public-v25.zip contains these same 900 files.
"""
    (OUTPUT / "README.md").write_text(readme, encoding="utf-8")
    files = [OUTPUT / "index.json", OUTPUT / "README.md"] + [
        OUTPUT / (kind + ".jsonl") for kind in aggregated] + [
        OUTPUT / "works" / (wid + ".json") for wid in ids]
    need(len(files) == 899 and all(p.exists() for p in files), "Missing output files")
    manifest = "".join(hashlib.sha256(p.read_bytes()).hexdigest() + "  " +
                       p.relative_to(OUTPUT).as_posix() + "\n" for p in sorted(files))
    (OUTPUT / "MANIFEST.sha256").write_text(manifest, encoding="utf-8")
    for line in manifest.splitlines():
        digest, name = line.split("  ", 1)
        need(hashlib.sha256(Path(name).read_bytes()).hexdigest() == digest,
             f"SHA mismatch: {name}")
    need(len(list((OUTPUT / "works").glob("*.json"))) == 894, "Work count mismatch")
    need(not list(OUTPUT.rglob("*.pdf")), "PDF found: stop")
    archive = Path("dg-public-v25.zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=8) as z:
        for p in sorted(files + [Path("MANIFEST.sha256")]):
            z.write(p, p.as_posix())
    with zipfile.ZipFile(archive) as z:
        need(z.testzip() is None and len(z.namelist()) == 900, "ZIP integrity/count mismatch")
    print("COMPLETE: public-only snapshot validated, 900 release files", flush=True)

if __name__ == "__main__":
    main()
