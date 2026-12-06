import json
import os
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from shapely.geometry import Point, shape
from shapely.strtree import STRtree

API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
rows = []
seen_coord = set()
seen_seoul_nodeno = set()
lock = threading.Lock()
quota_exceeded = False

PROVINCE_SHORT = {
    "11": "서울",
    "21": "부산",
    "22": "대구",
    "23": "인천",
    "24": "광주",
    "25": "대전",
    "26": "울산",
    "29": "세종",
    "31": "경기",
    "32": "강원",
    "33": "충북",
    "34": "충남",
    "35": "전북",
    "36": "전남",
    "37": "경북",
    "38": "경남",
    "39": "제주",
}

geom_list = []
region_labels = []
region_tree = None


def clean_text(s):
    return str(s or "").replace(",", " ").replace("\r", " ").replace("\n", " ").strip()


def format_region_label(prov_code, prov_short, muni):
    if prov_code == "29":
        return "세종"
    if prov_code in ("11", "21", "22", "23", "24", "25", "26"):
        return f"{prov_short} {muni}"
    si_idx = muni.find("시")
    if si_idx > 0 and muni.endswith("구"):
        muni = muni[: si_idx + 1]
    return f"{prov_short} {muni}"


def load_korea_regions():
    global region_tree
    url = "https://raw.githubusercontent.com/southkorea/southkorea-maps/master/kostat/2018/json/skorea-municipalities-2018-geo.json"
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            print("행정구역 지도 다운로드 실패:", r.status_code, flush=True)
            return
        geo = r.json()
        for feat in geo.get("features", []):
            props = feat.get("properties") or {}
            code = str(props.get("code") or "")
            muni = clean_text(props.get("name") or "")
            geom_dict = feat.get("geometry")
            if not code or not muni or not geom_dict:
                continue
            g = shape(geom_dict)
            if g.is_empty:
                continue
            prov_code = code[:2]
            prov_short = PROVINCE_SHORT.get(prov_code, "")
            if not prov_short:
                continue
            if muni == "군위군":
                prov_code = "22"
                prov_short = "대구"
            label = format_region_label(prov_code, prov_short, muni)
            geom_list.append(g)
            region_labels.append((label, prov_short))
        if geom_list:
            region_tree = STRtree(geom_list)
            print("행정구역 경계 로드 완료:", len(geom_list), "개 시군구", flush=True)
    except Exception as e:
        print("행정구역 지도 로드 오류:", e, flush=True)


def lookup_region(lat, lng):
    if region_tree is None:
        return "", ""
    pt = Point(lng, lat)
    try:
        hits = region_tree.query(pt)
        for idx in hits:
            i = int(idx) if not hasattr(idx, "geom_type") else geom_list.index(idx)
            if geom_list[i].contains(pt) or geom_list[i].covers(pt):
                return region_labels[i]
        nearest_idx = region_tree.nearest(pt)
        if nearest_idx is not None:
            ni = int(nearest_idx) if not hasattr(nearest_idx, "geom_type") else geom_list.index(nearest_idx)
            if geom_list[ni].distance(pt) <= 0.015:
                return region_labels[ni]
    except Exception:
        pass
    return "", ""


def is_inside_seoul_fallback(lat, lng):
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
        region_label, prov_short = lookup_region(f_lat, f_lng)

        if stype == "SUBWAY":
            if region_label:
                if not sub:
                    sub = region_label
                elif region_label not in sub and prov_short not in sub:
                    sub = f"{region_label} · {sub}"
        elif stype == "BUS":
            is_seoul = (prov_short == "서울") if prov_short else is_inside_seoul_fallback(f_lat, f_lng)
            if is_seoul:
                if nodeno and nodeno in seen_seoul_nodeno:
                    return
                if nodeno:
                    seen_seoul_nodeno.add(nodeno)
                sub = f"서울특별시 · {nodeno}" if nodeno else "서울특별시"
            elif region_label:
                if not (prov_short and prov_short in sub):
                    if nodeno:
                        sub = f"{region_label} · {nodeno}"
                    elif sub in ("", "버스 정류장") or sub.startswith("정류장 ·"):
                        sub = region_label
                    elif any(part in region_label for part in sub.split()):
                        sub = region_label
                    else:
                        sub = f"{region_label} · {sub}"

        key = (name, stype, round(f_lat, 3), round(f_lng, 3))
        if key not in seen_coord:
            seen_coord.add(key)
            rows.append(f"{name},{stype},{sub},{f_lat:.6f},{f_lng:.6f}")


load_korea_regions()

# 1. 대한민국 전체 OSM 파일(transit.geojson)에서 지하철역 + 버스정류장 추출
if os.path.exists("transit.geojson"):
    try:
        with open("transit.geojson", "r", encoding="utf-8") as f:
            geo = json.load(f)
        for feat in geo.get("features", []):
            geom = feat.get("geometry") or {}
            gtype = geom.get("type")
            coords = geom.get("coordinates") or []
            if gtype == "Point" and len(coords) >= 2:
                lng, lat = coords[0], coords[1]
            elif gtype == "Polygon" and coords and coords[0]:
                pts = coords[0]
                lng = sum(p[0] for p in pts) / len(pts)
                lat = sum(p[1] for p in pts) / len(pts)
            elif gtype == "MultiPolygon" and coords and coords[0] and coords[0][0]:
                pts = coords[0][0]
                lng = sum(p[0] for p in pts) / len(pts)
                lat = sum(p[1] for p in pts) / len(pts)
            else:
                continue

            props = feat.get("properties") or {}
            name = props.get("name:ko") or props.get("name") or ""
            if not name or props.get("disused") == "yes":
                continue

            if props.get("railway") in ("station", "halt"):
                if "신호" in name or "폐역" in name:
                    continue
                if not name.endswith("역"):
                    name += "역"
                line_info = props.get("line") or props.get("network") or props.get("operator") or "지하철·전철"
                add_row(name, "SUBWAY", line_info, lat, lng)
            elif props.get("highway") == "bus_stop":
                ref = clean_text(props.get("ref") or props.get("local_ref") or "").replace("-", "")
                city = clean_text(props.get("addr:city") or "")
                sub = f"{city} · {ref}" if (city and ref) else (city or (f"정류장 · {ref}" if ref else "버스 정류장"))
                add_row(name, "BUS", sub, lat, lng, ref)
    except Exception as e:
        print("GeoJSON 파싱 오류:", e, flush=True)

print("1) OSM 지하철역:", sum(1 for r in rows if ",SUBWAY," in r), flush=True)
print("2) OSM 포함 합계:", len(rows), flush=True)

# 2. 공공데이터포털 TAGO로 전국 지방 정류장 보강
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
            br = requests.get(b_url, timeout=(4, 6))
            if br.status_code != 200:
                break
            if "LIMITED_NUMBER" in br.text or "SERVICE_KEY" in br.text:
                quota_exceeded = True
                print("TAGO 한도/키 제한:", br.text[:100], flush=True)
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
        cr = requests.get(c_url, timeout=8)
        c_items = cr.json().get("response", {}).get("body", {}).get("items", {}).get("item", [])
        if isinstance(c_items, dict):
            c_items = [c_items]
        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = [ex.submit(fetch_city_stops, c) for c in c_items]
            for f in as_completed(futures):
                f.result()
    except Exception as e:
        print("TAGO 오류:", e, flush=True)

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
