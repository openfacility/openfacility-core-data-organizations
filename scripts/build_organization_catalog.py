#!/usr/bin/env python3
"""Write the catalogue of the shared organizations and the records of its items.

The organizations of the store (<organizations>/data/<country>/<state>/*.json, full ROR records written by harvest_organizations.py) are a
source catalogue (openfacility-core mapping/catalogue.md), https://w3id.org/fifi/ORGANIZATIONS-CATALOG, additionalType
http://www.wikidata.org/entity/Q43229. The catalogue lists nothing: every organization (the top node of a file
of data/, a ROR IRI; members(): one exact IRI rule per file, since the related organizations nested in a record are
typed too) belongs to it through its record (openfacility-core mapping/record.md), about its
catalogue-local node ORGANIZATIONS-ORG-<ROR id> (schema:sameAs the ROR IRI), dateModified the day its record last
changed (dates kept in data/.records/state.json, committed). The publisher of the catalogue is the store operator, from
store.json of the places project. Both files are in data/, so the source organizations loads them with the records:
    data/organizations-catalog.json   data/organizations-records.json
--check exits 1 when a file is not up to date. Run it after harvest_organizations.py.

Usage:
    python build_organization_catalog.py [--check]
"""
import argparse
import json
import os
import re
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, os.path.join(os.environ.get("OPENFACILITY_CORE") or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "openfacility-core"), "scripts", "lib"))
from openfacility_workspace import repo  # noqa: E402

sys.path.insert(0, os.path.join(str(repo("core")), "scripts", "build"))
from build_records import records, write  # noqa: E402
from openfacility_load import jsonld_files, parse_jsonld  # noqa: E402
from openfacility_records import Ledger, store_publisher  # noqa: E402

OPENFACILITY = "https://w3id.org/fifi/"
CATALOG = OPENFACILITY + "ORGANIZATIONS-CATALOG"
KIND = "http://www.wikidata.org/entity/Q43229"
DATA = Path(repo("organizations")) / "data"
OUT = DATA / "organizations-catalog.json"
RECORDS = DATA / "organizations-records.json"
STATE = DATA / ".records" / "state.json"


def members():
    """(IRI regex, catalogue) rules of build_records.records(): the ROR IRI of each full organization record of data/
    (the top node of its file), exactly."""
    ids = set()
    for f in jsonld_files([DATA], recursive=True):
        if f in (OUT, RECORDS):
            continue
        doc = json.loads(f.read_text(encoding="utf-8"))
        for n in doc.get("@graph", [doc]):
            if n.get("@type") == "Organization" and str(n.get("@id", "")).startswith("https://ror.org/"):
                ids.add(n["@id"])
    return [("^" + re.escape(i) + "$", CATALOG) for i in sorted(ids)]


def catalog():
    return OrderedDict([
        ("@context", "https://schema.org"), ("@id", CATALOG), ("@type", "DataCatalog"),
        ("additionalType", [{"@id": KIND}]),
        ("name", "OpenFacility organizations"),
        ("description", "The organizations that the records of the store reference, kept once for every facility "
                        "(source organizations): full ROR records. Each one belongs to the catalogue through the record of its "
                        "catalogue-local node ORGANIZATIONS-ORG-<ROR id> (schema:sameAs the ROR IRI)."),
        ("isBasedOn", [{"@id": "https://ror.org/"}]),
        ("publisher", store_publisher())])


def local_of(item, catalogue):
    """The catalogue-local node of an organization: ORGANIZATIONS-ORG-<ROR id>."""
    return OPENFACILITY + "ORGANIZATIONS-ORG-" + item.rstrip("/").rsplit("/", 1)[-1]


def main(check=False):
    text = json.dumps(catalog(), indent=2, ensure_ascii=False) + "\n"
    if check and (not OUT.exists() or OUT.read_text(encoding="utf-8") != text):
        sys.exit(f"{OUT} is not up to date: run build_organization_catalog.py")
    if not check:
        OUT.write_text(text, encoding="utf-8")
    graph = parse_jsonld([f for f in jsonld_files([DATA], recursive=True) if f.resolve() != RECORDS.resolve()])
    ledger = Ledger(STATE)
    nodes = records(graph, [CATALOG], local_of, ledger, (OPENFACILITY,), members())
    if check:
        if not write(RECORDS, nodes, check=True):
            sys.exit(f"{RECORDS} is not up to date: run build_organization_catalog.py")
        print(f"{OUT.name}, {RECORDS.name} are up to date")
        return
    write(RECORDS, nodes)
    ledger.save()
    print(f"write {OUT.name} and {RECORDS.name} ({sum(1 for e in ledger.new.values() if not e.get('dateDeleted'))} organizations)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if a file is not up to date")
    main(ap.parse_args().check)
