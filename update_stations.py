import os
import requests

API_KEY = os.environ["DATA_GO_KR_KEY"]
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
    if not name or f_lat < 30 or f_lng < 120:
        return
    key = (name, stype, round(f_lat, 5), round(f_lng, 5))
    if key not in seen:
        seen.add(key)
        rows.append(f"{name},{stype},{sub},{f_lat},{f_lng}")

# 1. 전국 지하철역 수집
page = 1
while True:
    try:
        r = requests.get(
            "http://api.data.go.kr/openapi/tn_pubr_public_cty_rail_statn_api",
            params={"serviceKey": API_KEY, "pageNo": page, "numOfRows": 1000, "type": "json"},
            timeout=20
        )
        body = r.json().get("response", {}).get("body", {})
        items = body.get("items", [])
        if isinstance(items, dict):
            items = items.get("item", [])
        if not items:
            break
        if isinstance(items, dict):
            items = [items]
        for it in items:
            add_row(it.get("stationNm"), "SUBWAY", it.get("routeNm"), it.get("latitude"), it.get("longitude"))
        if len(items) < 1000:
            break
        page += 1
    except Exception as e:
        print("지하철 수집 오류:", e)
        break

# 2. 전국 버스정류장 수집 (도시코드 조회 -> 도시별 수집)
try:
    cr = requests.get(
        "https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getCtyCodeList",
        params={"serviceKey": API_KEY, "_type": "json"},
        timeout=20
    )
    c_items = cr.json().get("response", {}).get("body", {}).get("items", {}).get("item", [])
    if isinstance(c_items, dict):
        c_items = [c_items]

    for c in c_items:
        city_code = c.get("citycode")
        city_name = clean_text(c.get("cityname"))
        b_page = 1
        while True:
            br = requests.get(
                "https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getSttnNoList",
                params={"serviceKey": API_KEY, "cityCode": city_code, "numOfRows": 1000, "pageNo": b_page, "_type": "json"},
                timeout=20
            )
            b_items = br.json().get("response", {}).get("body", {}).get("items", {})
            if isinstance(b_items, dict):
                b_items = b_items.get("item", [])
            if not b_items:
                break
            if isinstance(b_items, dict):
                b_items = [b_items]
            for it in b_items:
                nodeno = clean_text(it.get("nodeno"))
                sub = f"{city_name} · {nodeno}" if nodeno else city_name
                add_row(it.get("nodenm"), "BUS", sub, it.get("gpslati"), it.get("gpslong"))
            if len(b_items) < 1000:
                break
            b_page += 1
except Exception as e:
    print("버스 수집 오류:", e)

print(f"총 수집 개수: {len(rows)}")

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
