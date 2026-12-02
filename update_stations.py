import os
import time
import urllib.parse
import requests

API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
rows = []
seen_coord = set()
seen_seoul_nodeno = set()

def clean_text(s):
    return str(s or "").replace(",", " ").replace("\r", " ").replace("\n", " ").strip()

def is_inside_seoul(lat, lng):
    return 37.428 <= lat <= 37.701 and 126.764 <= lng <= 127.184

def add_row(name, stype, sub, lat, lng, nodeno=""):
    name = clean_text(name)
    sub = clean_text(sub)
    try:
        f_lat = float(lat)
        f_lng = float(lng)
    except (TypeError, ValueError):
        return
    if not name or f_lat < 33.0 or f_lat > 38.7 or f_lng < 124.5 or f_lng > 131.5:
        return

    # 서울 좌표 범위 안에 있는 정류장인데 인천/경기 등으로 잘못 적힌 경우 서울특별시로 교정
    if stype == "BUS" and is_inside_seoul(f_lat, f_lng):
        if nodeno and nodeno in seen_seoul_nodeno:
            return
        if nodeno:
            seen_seoul_nodeno.add(nodeno)
        sub = f"서울특별시 · {nodeno}" if nodeno else "서울특별시"

    key = (name, stype, round(f_lat, 3), round(f_lng, 3))
    if key not in seen_coord:
        seen_coord.add(key)
        rows.append(f"{name},{stype},{sub},{f_lat:.6f},{f_lng:.6f}")

def fetch_overpass(query):
    urls = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter"
    ]
    headers = {"User-Agent": "WakeStation-DataBuilder/1.0"}
    for url in urls:
        try:
            r = requests.post(url, data={"data": query}, headers=headers, timeout=60)
            if r.status_code == 200:
                return r.json().get("elements", [])
        except Exception as e:
            print("Overpass 재시도:", url, e)
    return []

# 1. 전국 지하철역 수집 (사각형 범위 초고속 조회)
subway_q = """
[out:json][timeout:60];
(
  node["railway"="station"]["station"="subway"](33.1,124.6,38.6,131.0);
  node["railway"="station"]["subway"="yes"](33.1,124.6,38.6,131.0);
  node["railway"="halt"]["station"="subway"](33.1,124.6,38.6,131.0);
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
print("1) 수집된 지하철역:", sum(1 for r in rows if ",SUBWAY," in r))

# 2. 서울특별시 버스정류장 전체 수집 (Overpass)
seoul_bus_q = """
[out:json][timeout:60];
node["highway"="bus_stop"](37.428,126.764,37.701,127.184);
out body;
"""
seoul_elems = fetch_overpass(seoul_bus_q)
for el in seoul_elems:
    tags = el.get("tags", {})
    name = tags.get("name:ko") or tags.get("name") or ""
    if not name:
        continue
    ref = clean_text(tags.get("ref") or tags.get("local_ref") or "").replace("-", "")
    add_row(name, "BUS", "서울특별시", el.get("lat"), el.get("lon"), ref)
print("2) 서울 버스 포함 합계:", len(rows))

# 3. 전국 버스정류장 수집 (공공데이터포털 TAGO)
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
            for page in range(1, 50):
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
                        add_row(it.get("nodenm"), "BUS", sub, it.get("gpslati"), it.get("gpslong"), nodeno)
                    if len(items) < 1000:
                        break
                    time.sleep(0.05)
                except Exception:
                    break
    except Exception as e:
        print("TAGO 수집 오류:", e)

print("3) 최종 총 수집 건수:", len(rows))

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
        print("업데이트 성공. 새 버전:", cur_ver + 1)
    else:
        print("변경 사항 없음")
