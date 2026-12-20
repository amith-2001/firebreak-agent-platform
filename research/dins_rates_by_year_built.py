import json, urllib.parse, urllib.request
S = "https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/POSTFIRE_MASTER_DATA_SHARE/FeatureServer/0"
f = {x["name"]: x["type"] for x in json.load(urllib.request.urlopen(S + "?f=json"))["fields"]}
print("YEARBUILT type:", f.get("YEARBUILT"))
def q(where, groups):
    p = {"where": where, "groupByFieldsForStatistics": ",".join(groups),
         "outStatistics": json.dumps([{"statisticType": "count", "onStatisticField": "OBJECTID", "outStatisticFieldName": "n"}]), "f": "json"}
    d = json.load(urllib.request.urlopen(S + "/query?" + urllib.parse.urlencode(p), timeout=60))
    if "error" in d: raise SystemExit(d["error"])
    return [x["attributes"] for x in d["features"]]
base = ("STRUCTURETYPE IN ('Single Family Residence Single Story','Single Family Residence Multi Story') AND DAMAGE <> 'Inaccessible' "
        "AND (INCIDENTNAME = 'Eaton' OR INCIDENTNAME = 'Palisades')")
for field, vals in [("VENTSCREEN", ["Mesh Screen <= 1/8\"", "Mesh Screen > 1/8\""]), ("EAVES", ["Enclosed", "Unenclosed"])]:
    for fire in ["Eaton", "Palisades"]:
        for era, cond in [("built <2008", "YEARBUILT < 2008"), ("built >=2008", "YEARBUILT >= 2008")]:
            where = base.replace("(INCIDENTNAME = 'Eaton' OR INCIDENTNAME = 'Palisades')", f"INCIDENTNAME = '{fire}'") + f" AND {cond}"
            rows = q(where, [field, "DAMAGE"])
            out = []
            for v in vals:
                n = sum(r["n"] for r in rows if r[field] == v)
                d = sum(r["n"] for r in rows if r[field] == v and r["DAMAGE"] == "Destroyed (>50%)")
                out.append(f"{v}: {d}/{n} = {100*d/n:.1f}%" if n else f"{v}: n=0")
            print(f"{field:10} {fire:9} {era:13} | " + " | ".join(out))
