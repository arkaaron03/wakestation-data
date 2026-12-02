import os
import urllib.parse
import requests

API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
rows = []
seen = set()

def clean_text(s):
    return str(s or "").replace(",", " ").replace("\r", " ").replace("\n", " ").strip()

def add_row(name, stype, sub, lat, lng):
    name = clean_text(name)
    sub = clean_text(sub)
    try:
        f_lat = float(lat)
        f_lng = float(lng)
    except (TypeError, ValueError):
        return
    if not name or f_lat < 33 or f_lat > 39 or f_lng < 124 or f_lng > 132:
        return
    key = (name, stype, round(f_lat, 4), round(f_lng, 4))
    if key not in seen:
        seen.add(key)
        rows.append(f"{name},{stype},{sub},{f_lat:.6f},{f_lng:.6f}")

def fetch_overpass(query):
    urls = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter"
    ]
    for url in urls:
        try:
            r = requests.post(url, data={"data": query}, timeout=90)
            if r.status_code == 200:
                return r.json().get("elements", [])
        except Exception as e:
            print("Overpass 재시도:", url, e)
    return []

# 1. 전국 지하철역 수집 (Overpass API)
subway_q = """
[out:json][timeout:60];
area["ISO3166-1"="KR"][admin_level=2]->.kr;
(
  node["railway"="station"]["station"="subway"](area.kr);
  node["railway"="station"]["subway"="yes"](area.kr);
);
out body;
"""
sub_elems = fetch_overpass(subway_q)
for el in sub_elems:
    tags = el.get("tags", {})
    name = tags.get("name:ko") or tags.get("name") or ""
    if not name:
        continue
    if not name.endswith("역"):
        name = name + "역"
    line_info = tags.get("line") or tags.get("network") or tags.get("operator") or "지하철"
    add_row(name, "SUBWAY", line_info, el.get("lat"), el.get("lon"))
print("수집된 지하철역:", sum(1 for r in rows if ",SUBWAY," in r))

# 2. 서울 + 경기 버스정류장 수집 (TAGO에 누락된 수도권 보완)
for area_name in ["서울특별시", "경기도"]:
    bus_q = f"""
    [out:json][timeout:60];
    area["ISO3166-1"="KR"][admin_level=2]->.kr;
    area["name"="{area_name}"](area.kr)->.target;
    node["highway"="bus_stop"](area.target);
    out body;
    """
    b_elems = fetch_overpass(bus_q)
    for el in b_elems:
        tags = el.get("tags", {})
        name = tags.get("name:ko") or tags.get("name") or ""
        if not name:
            continue
        ref = clean_text(tags.get("ref") or tags.get("local_ref") or "")
        sub = f"{area_name} · {ref}" if ref else area_name
        add_row(name, "BUS", sub, el.get("lat"), el.get("lon"))
print("서울/경기 포함 중간 합계:", len(rows))

# 3. 전국 기타 지역 버스정류장 수집 (공공데이터포털 TAGO)
if API_KEY:
    encoded_key = urllib.parse.quote(API_KEY, safe="") if "%" not in API_KEY else API_KEY
    try:
        c_url = f"https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getCtyCodeList?serviceKey={encoded_key}&numOfRows=500&_type=json"
        cr = requests.get(c_url, timeout=20)
        c_items = cr.json().get("response", {}).get("body", {}).get("items", {}).get("item", [])
        if isinstance(c_items, dict):
            c_items = [c_items]

        for c in c_items:
            city_code = c.get("citycode")
            city_name = clean_text(c.get("cityname"))
            if not city_code:
                continue
            for page in range(1, 20):
                try:
                    b_url = f"https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getSttnNoList?serviceKey={encoded_key}&cityCode={city_code}&numOfRows=1000&pageNo={page}&_type=json"
                    br = requests.get(b_url, timeout=15)
                    if br.status_code != 200:
                        break
                    items = br.json().get("response", {}).get("body", {}).get("items", {})
                    if isinstance(items, dict):
                        items = items.get("item", [])
                    if not items:
                        break
                    if isinstance(items, dict):
                        items = [items]
                    for it in items:
                        nodeno = clean_text(it.get("nodeno"))
                        sub = f"{city_name} · {nodeno}" if nodeno else city_name
                        add_row(it.get("nodenm"), "BUS", sub, it.get("gpslati"), it.get("gpslong"))
                    if len(items) < 1000:
                        break
                except Exception:
                    break
    except Exception as e:
        print("TAGO 수집 오류:", e)

print("최종 총 수집 건수:", len(rows))

if len(rows) >= 500:
    new_csv = "\n".join(rows) + "\n"
    old_csv = ""
    if os.path.exists("stations.csv"):
        with open("stations.csv", "r", encoding="utf-8") as f:
            old_csv = f.read()

    if new_csv != old_csv:
        with open("stations.csv", "w", encoding="utf-8") as f:
            f.write(new_csv)

        cur_ver = 0
        if os.path.exists("version.txt"):
            try:
                with open("version.txt", "r", encoding="utf-8") as f:
                    cur_ver = int(f.read().strip())
            except ValueError:
                cur_ver = 0
        with open("version.txt", "w", encoding="utf-8") as f:
            f.write(str(cur_ver + 1))
        print("버전 업데이트 완료:", cur_ver + 1)
    else:
        print("변경 사항 없음")
