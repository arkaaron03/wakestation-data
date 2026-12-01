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

# 1. 전국 지하철역 데이터 (공공 검증 데이터셋에서 안정적으로 추출)
subway_sources = [
    "https://raw.githubusercontent.com/yookyungkho/Dacon2020_Guide-for-your-safe-homecoming/master/subway_info.csv",
    "https://raw.githubusercontent.com/parkjihyung/foundingmetro/master/%EC%A7%80%ED%95%98%EC%B2%A0%EC%97%AD%EC%A0%95%EB%B3%B4.csv"
]

for src in subway_sources:
    try:
        res = requests.get(src, timeout=15)
        if res.status_code == 200:
            lines = res.content.decode('utf-8', errors='ignore').splitlines()
            for line in lines[1:]:
                parts = [p.strip().replace('"', '') for p in line.split(",")]
                if len(parts) >= 4:
                    # 역명, 호선, 위도, 경도 추출
                    s_name = parts[1] if len(parts) > 1 else ""
                    s_line = parts[2] if len(parts) > 2 else "지하철"
                    s_lat = parts[-2]
                    s_lng = parts[-1]
                    if not s_name.endswith("역"):
                        s_name += "역"
                    add_row(s_name, "SUBWAY", s_line, s_lat, s_lng)
    except Exception as e:
        print("지하철 데이터 로드 오류:", e)

# 2. 공공데이터포털 TAGO 버스정류소 API (서울, 경기 및 주요 광역시 우선 순회)
major_cities = [
    ("11", "서울특별시"), ("31", "경기도"), ("21", "부산광역시"),
    ("22", "대구광역시"), ("23", "인천광역시"), ("24", "광주광역시"),
    ("25", "대전광역시"), ("26", "울산광역시"), ("38", "세종특별자치시")
]

encoded_key = urllib.parse.quote(API_KEY) if "%" not in API_KEY else API_KEY

for code, cname in major_cities:
    for page in range(1, 15): # 주요 정류장 페이지 수집
        try:
            url = f"https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getSttnNoList?serviceKey={encoded_key}&cityCode={code}&numOfRows=1000&pageNo={page}&_type=json"
            br = requests.get(url, timeout=15)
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
                sub = f"{cname} · {nodeno}" if nodeno else cname
                add_row(it.get("nodenm"), "BUS", sub, it.get("gpslati"), it.get("gpslong"))
            if len(items) < 1000:
                break
        except Exception:
            break

print(f"최종 수집 건수: {len(rows)}")

if len(rows) >= 50:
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
