import os
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
rows = []
seen_coord = set()
seen_seoul_nodeno = set()
lock = threading.Lock()
quota_exceeded = False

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

    with lock:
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
            r = requests.post(url, data={"data": query}, headers=headers, timeout=25)
            if r.status_code == 200:
                return r.json().get("elements", [])
        except Exception as e:
            print("Overpass 재시도:", url, e, flush=True)
    return []

# 1. 전국 지하철역 수집
subway_q = """
[out:json][timeout:25];
(
  node["railway"="station"]["station"="subway"](33.1,124.6,38.6,131.0);
  node["railway"="station"]["subway"="yes"](33.1,124.6,38.6,131.0);
  node["railway"="halt"]["station"="subway"](33.1,124.6,38.6,131.0);
);
out body;
"""
for el in fetch_overpass(subway_q):
    tags = el.get("tags", {})
    name = tags.get("name:ko") or tags.get("name") or ""
    if not name:
        continue
    if not name.endswith("역"):
        name += "역"
    line_info = tags.get("line") or tags.get("network") or tags.get("operator") or "지하철"
    add_row(name, "SUBWAY", line_info, el.get("lat"), el.get("lon"))
print("1) 지하철역 수집 완료:", sum(1 for r in rows if ",SUBWAY," in r), flush=True)

# 2. 서울특별시 버스정류장 수집
seoul_bus_q = """
[out:json][timeout:25];
node["highway"="bus_stop"](37.428,126.764,37.701,127.184);
out body;
"""
for el in fetch_overpass(seoul_bus_q):
    tags = el.get("tags", {})
    name = tags.get("name:ko") or tags.get("name") or ""
    if not name:
        continue
    ref = clean_text(tags.get("ref") or tags.get("local_ref") or "").replace("-", "")
    add_row(name, "BUS", "서울특별시", el.get("lat"), el.get("lon"), ref)
print("2) 서울 버스 포함 합계:", len(rows), flush=True)

# 3. 전국 기타 지역 버스정류장 병렬 수집 (8개 도시 동시 처리 → 1분 컷)
def fetch_city_stops(city_item):
    global quota_exceeded
    if quota_exceeded:
        return
    city_code = city_item.get("citycode")
    city_name = clean_text(city_item.get("cityname"))
    if not city_code:
        return

    encoded_key = urllib.parse.quote(API_KEY, safe="") if "%" not in API_KEY else API_KEY
    for page in range(1, 30):
        if quota_exceeded:
            break
        try:
            b_url = f"https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getSttnNoList?serviceKey={encoded_key}&cityCode={city_code}&numOfRows=1000&pageNo={page}&_type=json"
            br = requests.get(b_url, timeout=(5, 8))
            if br.status_code != 200:
                break
            if "LIMITED_NUMBER" in br.text or "SERVICE_KEY" in br.text:
                quota_exceeded = True
                print("TAGO 한도/키 제한 감지:", br.text[:120], flush=True)
                break
            data = br.json()
            items = data.get("response", {}).get("body", {}).get("items", {})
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
        except Exception:
            break

if API_KEY:
    try:
        encoded_key = urllib.parse.quote(API_KEY, safe="") if "%" not in API_KEY else API_KEY
        c_url = f"https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getCtyCodeList?serviceKey={encoded_key}&numOfRows=500&_type=json"
        cr = requests.get(c_url, timeout=10)
        c_items = cr.json().get("response", {}).get("body", {}).get("items", {}).get("item", [])
        if isinstance(c_items, dict):
            c_items = [c_items]
        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = [ex.submit(fetch_city_stops, c) for c in c_items]
            for f in as_completed(futures):
                f.result()
    except Exception as e:
        print("TAGO 목록 오류:", e, flush=True)

print("3) 최종 총 수집 건수:", len(rows), flush=True)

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
        print("업데이트 성공. 새 버전:", cur_ver + 1, flush=True)
    else:
        print("변경 사항 없음", flush=True)
