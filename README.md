# OpenFacility shared source: organizations

The organizations of a [OpenFacility](https://github.com/openfacility/openfacility-core/blob/HEAD/README.md) store: one full ROR record per organization that the records of a facility reference (affiliations, funders, publishers, facilities), kept once by the store operator and pushed as the source `organizations`, graph `https://w3id.org/fifi/organizations`. The model and the harvest mapping are in openfacility-core [mapping/organization.md](https://github.com/openfacility/openfacility-core/blob/HEAD/mapping/organization.md).

License: [CC0 1.0](LICENSE). The records come from ROR (CC0).

| Path | What |
|---|---|
| [data/](data/) | one ROR record per organization, file `<Country>/<State>/<Region>_<Name>_<rorId>.json` (`<Name>`: the CamelCase of the ROR display name); its City is only referenced (`@id`), the City node is in openfacility-core-data-places |
| [data/organizations-catalog.json](data/organizations-catalog.json), [data/organizations-records.json](data/organizations-records.json) | the catalogue `https://w3id.org/fifi/ORGANIZATIONS-CATALOG` (`additionalType` `http://www.wikidata.org/entity/Q43229`), and the record of each organization of `data/` (each `Organization` with a ROR IRI), through which it belongs to the catalogue (openfacility-core [mapping/record.md](https://github.com/openfacility/openfacility-core/blob/HEAD/mapping/record.md)): its catalogue-local node `ORGANIZATIONS-ORG-<rorId>` (`sameAs` the ROR IRI) and `…/record` (the day its ROR record last changed; dates in `data/.records/state.json`) |
| [scripts/build_organization_catalog.py](scripts/build_organization_catalog.py) | writes those two files, publisher the store operator (`store.json` of openfacility-core-data-places); `--check` (CI) fails when they are not up to date |
| [scripts/harvest_organizations.py](scripts/harvest_organizations.py) | writes a full ROR record into `data/` for each ROR organization referenced by the records of `--from` (recursively, e.g. every facility data folder, metric catalogues included) or by the works of `--works` (N-Quads such as the output of the openlib fetcher, or JSON-LD); it then writes the catalogue; ROR responses are cached in `<cache>/harvest/ror`; existing records are kept (`--force` rewrites them) |

The harvester finds openfacility-core (lib) and openfacility-core-data-places (`affiliation_place.py`) next to this project, or through `$OPENFACILITY_CORE` and `$OPENFACILITY_PLACES`. From this project's root:

```bash
python scripts/harvest_organizations.py --from <facility data folders> --works <works folders> --dry-run   # fetches the ROR records into the cache, writes no record
python scripts/harvest_organizations.py --from <facility data folders> --works <works folders>
```

Then run `harvest_places.py` (openfacility-core-data-places) for their cities. Build the source with openfacility-core (from the workspace folder):

```bash
python openfacility-core/scripts/build/build_nquads.py --source organizations --input openfacility-core-data-organizations/data --recursive --shacl-context openfacility-core-data-places/data/administrative-areas openfacility-core-data-places/data/cities --out dist/organizations.nq.gz
```
