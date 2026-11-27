#!/usr/bin/env python3
"""Write a full ROR record into <organizations>/data/ for each ROR organization referenced by the records of --from
or by the works of --works.

1. Collect: every `Organization` with a `https://ror.org/` @id in the JSON-LD records of --from
   (recursively, e.g. every facility data folder, its metric catalogues included), and every ROR IRI of the works of
   --works (recursively: N-Quads `*.nq`, `*.nq.gz` such as the output of the openlib fetcher, or JSON-LD).
2. Skip the ids that already have a record (unless --force), so curated records (the Louvre site Place) are kept.
   The ids of the existing records come from their file names, so the check does not read the records.
3. Fetch the ROR API v2 record (cached in <cache>/harvest/ror) and map it as in openfacility-core mapping/organization.md.
4. The City is only referenced (@id): run openfacility-core-data-places scripts/harvest_places.py next to write the places.
5. File: data/<Country>/<State>/<Region>_<Name>_<rorId>.json (data/<Country>/ when the region is the country alone,
   data/_unlocated/ when ROR has no location). Region: ISO 3166-2 code of the ROR location (FR-ARA), else its country (TW).
   Name: the CamelCase of the ROR display name (ASCII words, each capitalised, at most MAX_NAME characters),
   the same rule for every organization; the ROR id makes the file name unique.
6. Write the catalogue (build_organization_catalog.py: ORGANIZATIONS-CATALOG and the records of its organizations),
   unless --no-catalog.

Publishers of works and affiliations without a ROR id are left out.
--relayout moves the records into their <Country>/<State>/ folder; with --rename also under the current file name rule.

Usage:
    python harvest_organizations.py [--from DIR ...] [--works DIR ...] [--dry-run] [--force] [--out DIR] [--no-catalog]
    python harvest_organizations.py --relayout [--rename] [--dry-run]
Paths: <organizations> is this project (openfacility-core-data-organizations), <cache> the workspace's .cache; affiliation_place
comes from the sibling openfacility-core-data-places. See openfacility-core scripts/lib/openfacility_workspace.py.
"""
import argparse, glob, gzip, json, os, re, shutil, subprocess, sys, time, unicodedata
from collections import OrderedDict
import requests
sys.path.insert(0, os.path.join(os.environ.get("OPENFACILITY_CORE") or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "openfacility-core"), "scripts", "lib"))
from openfacility_workspace import CACHE as WORK_CACHE, add_scripts, repo
add_scripts("places")
from affiliation_place import ror_iso_3166_2, city as geonames_city

ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
ap.add_argument("--dry-run", action="store_true", help="list the files that would be written")
ap.add_argument("--force", action="store_true", help="rewrite the records that already exist")
ap.add_argument("--out", help="output directory (default <organizations>/data)")
ap.add_argument("--from", dest="sources", nargs="+", default=[], help="directories of JSON-LD records to scan, recursively (e.g. the facility folders)")
ap.add_argument("--works", nargs="+", default=[], help="directories of works to scan, recursively (N-Quads .nq/.nq.gz or JSON-LD)")
ap.add_argument("--relayout", action="store_true", help="move the records of data/ into their <Country>/<State>/ folder")
ap.add_argument("--rename", action="store_true", help="with --relayout: also give each record the name of the current rule")
ap.add_argument("--no-catalog", action="store_true", help="do not run build_organization_catalog.py afterwards")
args = ap.parse_args()
if not (args.sources or args.works or args.relayout):
    ap.error("give --from, --works or --relayout")

SOURCES = args.sources
ORGS = os.path.join(repo("organizations"), "data")
OUT = args.out or ORGS
CACHE = os.path.join(WORK_CACHE, "harvest", "ror")
ACRONYM = "https://www.wikidata.org/wiki/Q101244"  # propertyID of an acronym identifier
HEADQUARTERS = "http://www.wikidata.org/entity/Q7540126"  # additionalType of the headquarters Place
WD_CACHE = os.path.join(WORK_CACHE, "harvest", "wikidata", "P159.json")  # {Wikidata id: GeoNames id of its headquarters, or ""}
WD_BATCH = 100
S = requests.Session(); S.headers.update({"User-Agent": "openfacility-harvest/0.1"})
os.makedirs(CACHE, exist_ok=True)
HQ_HOW = {}  # {ROR IRI: "wikidata" | "ror-first"}: how the headquarters of the records written was chosen

MAX_NAME = 60  # longest CamelCase name in a file name, cut at a word boundary (Windows paths)


def ror_refs(o, out):
    if isinstance(o, dict):
        t = o.get("@type")
        if "Organization" in (t if isinstance(t, list) else [t]) and str(o.get("@id", "")).startswith("https://ror.org/"):
            out.add(o["@id"])
        for v in o.values():
            ror_refs(v, out)
    elif isinstance(o, list):
        for v in o:
            ror_refs(v, out)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def fetch(rid):
    path = os.path.join(CACHE, rid + ".json")
    if os.path.exists(path):
        return load(path)
    r = S.get(f"https://api.ror.org/v2/organizations/{rid}", timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    rec = r.json()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    time.sleep(0.3)
    return rec


def pv(registry, value, url):
    return OrderedDict([("@type", "PropertyValue"), ("propertyID", f"https://registry.identifiers.org/registry/{registry}"),
                        ("value", f"{registry}:{value}"), ("url", url)])


def wikidata_id(rec):
    for e in rec.get("external_ids", []):
        if e["type"] == "wikidata":
            return e.get("preferred") or (e["all"][0] if e.get("all") else None)
    return None


WD_HQ = load(WD_CACHE) if os.path.exists(WD_CACHE) else {}


def prefetch_headquarters(recs):
    """Fill WD_HQ for the Wikidata ids of recs: the GeoNames id of the city of the headquarters location (P159, best rank),
    "" when Wikidata has none, several different ones or a city without GeoNames id (P1566). One SPARQL query per WD_BATCH ids."""
    todo = sorted({w for w in map(wikidata_id, recs) if w and w not in WD_HQ})
    for i in range(0, len(todo), WD_BATCH):
        batch = todo[i:i + WD_BATCH]
        q = ("SELECT ?o ?g WHERE { VALUES ?o { " + " ".join("wd:" + w for w in batch) + " } "
             "?o wdt:P159 ?hq . ?hq wdt:P1566 ?g }")
        for attempt in range(6):  # the endpoint answers 429/502/503/504 under load: wait and retry
            r = S.post("https://query.wikidata.org/sparql", data={"query": q}, headers={"Accept": "application/sparql-results+json"}, timeout=120)
            if r.status_code not in (429, 502, 503, 504):
                break
            time.sleep(10 * (attempt + 1))
        r.raise_for_status()
        found = {}
        for b in r.json()["results"]["bindings"]:
            found.setdefault(b["o"]["value"].rsplit("/", 1)[1], set()).add(b["g"]["value"])
        for w in batch:
            WD_HQ[w] = next(iter(found[w])) if len(found.get(w, ())) == 1 else ""
        print(f"Wikidata P159: {min(i + WD_BATCH, len(todo))}/{len(todo)}")
        os.makedirs(os.path.dirname(WD_CACHE), exist_ok=True)
        with open(WD_CACHE, "w", encoding="utf-8") as f:  # after every batch, so a failed run keeps its progress
            json.dump(WD_HQ, f, ensure_ascii=False, indent=0, sort_keys=True)
        time.sleep(1)


def display_name(iri, label):
    """The ror_display name of a related organization when its ROR record is cached, else the relationship label: ROR's label
    can be another name ('Grenoble Alpes University'), which would give the same ROR two schema:name values."""
    path = os.path.join(CACHE, iri.rsplit("/", 1)[1] + ".json")
    if os.path.exists(path):
        for n in load(path).get("names", []):
            if "ror_display" in n["types"]:
                return n["value"]
    return label


def headquarters(rec, cities):
    """(GeoNames id of the headquarters City, how): the Wikidata headquarters location (P159) when it has one specific city,
    else the first ROR location; (None, None) when ROR has no location and Wikidata no headquarters."""
    wd = WD_HQ.get(wikidata_id(rec) or "")
    # P1566 of a headquarters item may be a GeoNames feature that is not a city (a district, a county): only a ROR location
    # or a city of GeoNames cities1000 can be the headquarters City.
    if wd and (wd in cities or geonames_city(wd)):
        return wd, "wikidata"
    return (cities[0], "ror-first") if cities else (None, None)


def to_schema(rec):
    names = rec.get("names", [])
    o = OrderedDict([("@context", "https://schema.org"), ("@type", "Organization"), ("@id", rec["id"]),
                     ("name", next(n["value"] for n in names if "ror_display" in n["types"]))])
    alt = [n["value"] for kind in ("acronym", "alias", "label") for n in names
           if kind in n["types"] and "ror_display" not in n["types"]]
    if alt:
        o["alternateName"] = alt
    web = [l["value"] for l in rec.get("links", []) if l["type"] == "website"]
    if web:
        o["url"] = web[0]
    cities = [str(l["geonames_id"]) for l in rec.get("locations", [])]
    hq, how = headquarters(rec, cities)
    if hq and hq not in cities:
        cities.append(hq)
    if cities:
        # The Cities themselves (name, coordinates, ids, area, country) are in openfacility-core-data-places data/cities, see harvest_places.py.
        # ROR has no street address: no site Place (a curated record may add one, see ../../mapping/organization.md).
        o["location"] = [OrderedDict([("@type", "City"), ("@id", f"https://sws.geonames.org/{c}/")]) for c in cities]
        # The headquarters: one nameless Place of the HQ type in the HQ City (mapping/organization.md, one HQ per organization).
        o["location"].append(OrderedDict([("@type", "Place"), ("additionalType", {"@id": HEADQUARTERS}),
                                          ("containedInPlace", OrderedDict([("@type", "City"), ("@id", f"https://sws.geonames.org/{hq}/")]))]))
        HQ_HOW[rec["id"]] = how
    if rec.get("established"):
        o["foundingDate"] = str(rec["established"])
    ext = {e["type"]: e.get("preferred") or (e["all"][0] if e.get("all") else None) for e in rec.get("external_ids", [])}
    ids = []
    if ext.get("grid"):
        ids.append(pv("grid", ext["grid"], f"https://identifiers.org/grid:{ext['grid']}"))
    if ext.get("isni"):
        isni = ext["isni"].replace(" ", "")
        ids.append(pv("isni", isni, f"https://isni.org/isni/{isni}"))
    if ext.get("wikidata"):
        ids.append(pv("wikidata", ext["wikidata"], f"https://www.wikidata.org/wiki/{ext['wikidata']}"))
    if ext.get("fundref"):
        ids.append(pv("funderregistry", ext["fundref"], f"https://doi.org/10.13039/{ext['fundref']}"))
    # Acronyms are also identifiers, so they can be told apart from the other alternateName strings.
    ids += [OrderedDict([("@type", "PropertyValue"), ("propertyID", ACRONYM), ("value", n["value"])])
            for n in names if "acronym" in n["types"] and "ror_display" not in n["types"]]
    if ids:
        o["identifier"] = ids
    for kind, prop in (("parent", "parentOrganization"), ("child", "subOrganization")):
        rel = [OrderedDict([("@type", "Organization"), ("@id", r["id"]), ("name", display_name(r["id"], r["label"]))])
               for r in rec.get("relationships", []) if r["type"] == kind]
        if rel:
            o[prop] = rel
    return o


def region(rec):
    """File-name prefix: ISO 3166-2 code of the ROR location, else its country code, else nothing."""
    if not rec.get("locations"):
        return ""
    g = rec["locations"][0]["geonames_details"]
    return (ror_iso_3166_2(g) or g["country_code"]) + "_"


def folder(code):
    """Folder of a region code under data/: DE-BY -> DE/BY, TW -> TW, none -> _unlocated."""
    if not code:
        return "_unlocated"
    return code.replace("-", "/", 1)


# <Region>_<Name>_<rorId>.json; the region (ISO 3166-2 or country code) is missing when ROR has no location.
NAME = re.compile(r"^(?:(?P<region>[A-Z]{2}(?:-[0-9A-Z]+)?)_)?(?P<name>[^_]+)_(?P<rid>[0-9a-z]{9})\.json$")
NOT_RECORDS = {"organizations-catalog.json", "organizations-records.json"}
ROR_IRI = re.compile(rb"<https://ror\.org/([0-9a-z]+)>")


LATIN_LETTER = re.compile(r"LATIN (?:SMALL|CAPITAL) LETTER ([A-Z]+)(?: WITH .*)?$")


def latin(s):
    """The Latin letters of s: the accents are removed (é -> e), the letters that do not decompose are read from their
    Unicode name (ł -> l, ø -> o, æ -> ae, ß -> ss); the letters of other scripts (Cyrillic, Greek, CJK ...) are dropped."""
    out = []
    for c in s:
        if c.isascii():
            out.append(c)
            continue
        base = unicodedata.normalize("NFKD", c).encode("ascii", "ignore").decode()
        if not base:
            m = LATIN_LETTER.match(unicodedata.name(c, ""))
            base = (m[1] if len(m[1]) <= 2 else m[1].lower()) if m else c.casefold().encode("ascii", "ignore").decode()
            base = base.lower() if c.islower() else base
        out.append(base)
    return "".join(out)


def ascii_words(s):
    return re.findall(r"[A-Za-z0-9]+", latin(s))


def prefix(rec):
    """CamelCase of the ROR display name: its Latin words, each capitalised, as many as fit in MAX_NAME characters.
    When the display name has no Latin letter (another script), the first other name of the record that has some."""
    names = sorted(rec["names"], key=lambda n: "ror_display" not in n["types"])  # the display name first (stable)
    words = next((w for w in (ascii_words(n["value"]) for n in names) if w), [])
    out = ""
    for w in words:
        w = w[:1].upper() + w[1:]
        if out and len(out) + len(w) > MAX_NAME:
            break
        out += w
    return out[:MAX_NAME] or "Org"


def records_on_disk(root):
    """{ROR IRI: path} of the records under root (not the dot-folders), from the file names;
    only a file whose name has no <Region>_<Name>_<rorId> shape is read."""
    have = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(filenames):
            if not fn.endswith(".json") or fn in NOT_RECORDS:
                continue
            path = os.path.join(dirpath, fn)
            m = NAME.match(fn)
            if m:
                have["https://ror.org/" + m["rid"]] = path
            else:
                have[load(path)["@id"]] = path
    return have


def inside(path, root):
    return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)


def works_refs(directory, out):
    """The ROR IRIs of the works of directory: every <https://ror.org/<id>> of its N-Quads, the Organizations of its JSON-LD."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(directory):
        for fn in sorted(filenames):
            path = os.path.join(dirpath, fn)
            if fn.endswith((".nq", ".nq.gz")):
                n += 1
                with (gzip.open(path, "rb") if fn.endswith(".gz") else open(path, "rb")) as f:
                    for line in f:
                        if b"https://ror.org/" in line:
                            out.update("https://ror.org/" + m.decode() for m in ROR_IRI.findall(line))
            elif fn.endswith((".json", ".jsonld")) and not inside(path, ORGS):
                n += 1
                ror_refs(load(path), out)
    return n


def relayout(have):
    """Move each record into data/<Country>/<State>/, as the harvester writes them; with --rename, under the file name of the
    current rule (<Region>_<Name>_<rorId>.json of its ROR record)."""
    moved = 0
    for iri, path in sorted(have.items()):
        m = NAME.match(os.path.basename(path))
        if not m:
            continue
        fn, code = os.path.basename(path), m["region"] or ""
        if args.rename:
            rec = fetch(m["rid"])
            if rec is not None:
                code = region(rec)[:-1]
                fn = f"{code + '_' if code else ''}{prefix(rec)}_{m['rid']}.json"
        target = os.path.join(ORGS, folder(code), fn)
        if os.path.abspath(target) == os.path.abspath(path):
            continue
        print(("would move " if args.dry_run else "move ") + os.path.relpath(path, ORGS) + " -> " + os.path.relpath(target, ORGS))
        if not args.dry_run:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(path, target)
        moved += 1
    print(f"{moved} records moved" if not args.dry_run else f"{moved} records would move")
    return moved


def build_catalog():
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build_organization_catalog.py")
    subprocess.run([sys.executable, script], check=True)


have = records_on_disk(ORGS)
if args.relayout:
    if relayout(have) and not args.dry_run and not args.no_catalog:
        build_catalog()
    if not (args.sources or args.works):
        sys.exit(0)
    have = records_on_disk(ORGS)

refs = set()
for d in args.works:
    print(f"{works_refs(d, refs)} works files read in {d}")
for f in [f for d in SOURCES for f in glob.glob(os.path.join(d, "**", "*.json"), recursive=True)]:
    if not inside(f, ORGS):
        ror_refs(load(f), refs)
todo = sorted(refs | have.keys()) if args.force else sorted(r for r in refs if r not in have)  # --force: every record on disk too
print(f"{len(refs)} ROR organizations referenced, {len(refs & have.keys())} with a record, {len(todo)} to write")

os.makedirs(OUT, exist_ok=True)
written = 0
fetched = {}
for iri in todo:
    fetched[iri] = fetch(iri.rsplit("/", 1)[1])
prefetch_headquarters([r for r in fetched.values() if r])
for iri in todo:
    rid = iri.rsplit("/", 1)[1]
    rec = fetched[iri]
    if rec is None:
        print(f"WARNING {iri} is not in ROR (404): fix the @id in the examples")
        continue
    if iri in have and args.force:
        dest = have[iri]
    else:
        p = prefix(rec)
        code = region(rec)
        dest = os.path.join(OUT, folder(code[:-1]), f"{code}{p}_{rid}.json")
    print(("would write " if args.dry_run else "write ") + os.path.relpath(dest, OUT))
    if not args.dry_run:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        o = to_schema(rec)
        if iri in have and args.force:
            # Keep the curated site Places of the record (the headquarters Place is rebuilt).
            keep = [l for l in load(dest).get("location", [])
                    if l.get("@type") == "Place" and (l.get("additionalType") or {}).get("@id") != HEADQUARTERS]
            if keep:
                o["location"] = o.get("location", []) + keep
        with open(dest, "w", encoding="utf-8", newline="\n") as f:
            json.dump(o, f, ensure_ascii=False, indent=2)
            f.write("\n")
        written += 1
unlocated = [i for i in todo if fetched[i] and not fetched[i].get("locations") and i not in HQ_HOW]
for i in unlocated:
    print(f"WARNING {i} has no ROR location and no Wikidata headquarters: no headquarters (the build will fail)")
print(f"headquarters: {sum(h == 'wikidata' for h in HQ_HOW.values())} from Wikidata, {sum(h == 'ror-first' for h in HQ_HOW.values())} first ROR location")
if written and not args.no_catalog and os.path.abspath(OUT) == os.path.abspath(ORGS):
    build_catalog()
