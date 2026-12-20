import json, sys, urllib.parse, urllib.request
S = "https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/POSTFIRE_MASTER_DATA_SHARE/FeatureServer/0/query"
def q(where, groups):
    params = {"where": where, "groupByFieldsForStatistics": ",".join(groups),
              "outStatistics": json.dumps([{"statisticType": "count", "onStatisticField": "OBJECTID", "outStatisticFieldName": "n"}]),
              "f": "json"}
    url = S + "?" + urllib.parse.urlencode(params)
    d = json.load(urllib.request.urlopen(url, timeout=60))
    if "error" in d: raise SystemExit(d["error"])
    return [f["attributes"] for f in d["features"]]

# top incidents
inc = q("1=1", ["INCIDENTNAME"])
inc.sort(key=lambda a: -a["n"])
print("Top incidents:", [(a["INCIDENTNAME"], a["n"]) for a in inc[:12]])

SFR = "STRUCTURETYPE IN ('Single Family Residence Single Story','Single Family Residence Multi Story')"
def table(field, extra=""):
    where = SFR + (" AND " + extra if extra else "") + " AND DAMAGE <> 'Inaccessible'"
    rows = q(where, [field, "DAMAGE"])
    agg = {}
    for r in rows:
        k = r[field]; a = agg.setdefault(k, {"n": 0, "destroyed": 0})
        a["n"] += r["n"]
        if r["DAMAGE"] == "Destroyed (>50%)": a["destroyed"] += r["n"]
    out = []
    for k, a in sorted(agg.items(), key=lambda kv: -kv[1]["n"]):
        out.append((k, a["n"], a["destroyed"], round(100 * a["destroyed"] / a["n"], 1)))
    return out

scopes = {"All DINS": "", "Eaton+Palisades 2025": "(UPPER(INCIDENTNAME) LIKE '%EATON%' OR UPPER(INCIDENTNAME) LIKE '%PALISADES%')"}
for name, extra in scopes.items():
    for field in ["VENTSCREEN", "EAVES", "WINDOWPANE", "FENCEATTACHEDTOSTRUCTURE"]:
        print(f"\n== {name} | single-family | {field} (value, n, destroyed, % destroyed)")
        for row in table(field, extra): print("  ", row)
