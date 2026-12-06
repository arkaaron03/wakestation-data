import json
import os
import shutil
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

import admdongkor as adk
import requests
from shapely.geometry import Point, shape
from shapely.strtree import STRtree

API_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()

rows = []
seen_coord = set()        # (name, stype, round_lat, round_lng)
seen_tago_id = set()      # ("TAGO", city_code, nodeno)
seen_seoul_nodeno = set() # 서울 버스 정류장 번호 중복 방지
lock = threading.Lock()

quota_or_key_error = False
alert_reason = ""
tago_failed_cities = 0
tago_added_count = 0

SIDO_SHORT_MAP = {
    "서울특별시": "서울",
    "부산광역시": "부산",
    "대구광역시": "대구",
    "인천광역시": "인천",
    "광주광역시": "광주",
    "대전광역시": "대전",
    "울산광역시": "울산",
    "세종특별자치시": "세종",
    "경기도": "경기",
    "강원특별자치도": "강원",
    "강원도": "강원",
    "충청북도": "충북",
    "충청남도": "충남",
    "전북특별자치도": "전북",
    "전라북도": "전북",
    "전라남도": "전남",
    "경상북도": "경북",
    "경상남도": "경남",
    "제주특별자치도": "제주",
    "전남광주통합특별시": "전남광주",
}

geom_list = []
region_labels = []
region_tree = None


def set_github_output(name, value):
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        clean_val = str(value).replace("\r", " ").replace("\n", " ").strip()
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"{name}={clean_val}\n")


def fail_with_alert(reason):
    print(f"[치명적 오류] {reason}", flush=True)
    set_github_output("alert_reason", reason)
    sys.exit(1)


def clean_text(s):
    return (
        str(s or "")
        .replace(",", " ")
        .replace('"', "")
        .replace("\r", " ")
        .replace("\n", " ")
        .strip()
    )


def shorten_sido(sidonm):
    s = clean_text(sidonm)
    if s in SIDO_SHORT_MAP:
        return SIDO_SHORT_MAP[s]
    for suffix in ("특별자치도", "특별자치시", "통합특별시", "특별시", "광역시", "도"):
        if s.endswith(suffix):
            return s[: -len(suffix)]
    return s[:2]


def format_region_label(prov_short, muni):
    muni = clean_text(muni)
    if prov_short == "세종":
        return "세종"
    if prov_short in ("서울", "부산", "대구", "인천", "광주", "대전", "울산"):
        return f"{prov_short} {muni}"
    si_idx = muni.find("시")
    if si_idx > 0 and muni.endswith("구"):
        muni = muni[: si_idx + 1]
    return f"{prov_short} {muni}"


def load_korea_regions():
    """최신 대한민국 시군구 경계(admdongkor) 로드 (2026년 개편 포함)"""
    global region_tree
    try:
        latest_ver = adk.versions()[-1]
        gdf = adk.get(latest_ver, "sgg", crs="EPSG:4326")
        print(f"admdongkor 버전 로드: {latest_ver}", flush=True)

        for _, row in gdf.iterrows():
            g = row.geometry
            if g is None or g.is_empty:
                continue
            if not g.is_valid:
                g = g.buffer(0)
            prov_short = shorten_sido(row.get("sidonm", ""))
            muni = clean_text(row.get("sggnm", ""))
            if not prov_short or not muni:
                continue
            label = format_region_label(prov_short, muni)
            geom_list.append(g)
            region_labels.append((label, prov_short))

        if geom_list:
            region_tree = STRtree(geom_list)
            print("행정구역 경계 로드 완료:", len(geom_list), "개 시군구", flush=True)
    except Exception as e:
        print("행정구역 지도 로드 오류:", e, flush=True)

    if region_tree is None:
        fail_with_alert("행정구역 경계(admdongkor) 로드 실패 - 수도권 데이터 오염 방지를 위해 중단")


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


def add_row(name, stype, sub, lat, lng, nodeno="", source="OSM", city_code=""):
    global tago_added_count
    name = clean_text(name)
    sub = clean_text(sub)
    nodeno = clean_text(nodeno)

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
            # 지하철역은 같은 역의 Node/Polygon 중복 방지를 위해 소수점 3자리(~100m) 사용
            key = (name, stype, round(f_lat, 3), round(f_lng, 3))
            if key in seen_coord:
                return
            seen_coord.add(key)

        elif stype == "BUS":
            is_seoul = prov_short == "서울"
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

            # 상·하행(건너편) 정류장 보존을 위해 소수점 4자리(~10m) 기준 사용
            coord_key = (name, stype, round(f_lat, 4), round(f_lng, 4))

            if source == "TAGO":
                if nodeno:
                    id_key = ("TAGO", str(city_code), nodeno)
                    if id_key in seen_tago_id:
                        return
                    seen_tago_id.add(id_key)
                else:
                    if coord_key in seen_coord:
                        return
                seen_coord.add(coord_key)
                tago_added_count += 1
            else:
                # OSM 보강: TAGO에서 이미 넣은 정류장(좌표 ~10m 이내)이면 중복 스킵
                if coord_key in seen_coord:
                    return
                seen_coord.add(coord_key)

        rows.append(f"{name},{stype},{sub},{f_lat:.6f},{f_lng:.6f}")


def request_with_retry(url, timeout=(5, 10), retries=3):
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, timeout=timeout)
            if r.status_code == 200:
                return r
            last_err = f"HTTP {r.status_code}"
        except Exception as e:
            last_err = str(e)
        if attempt < retries:
            time.sleep(1.5 * attempt)
    raise RuntimeError(last_err or "요청 실패")


def check_tago_error_text(text):
    """공공데이터포털 인증키 만료 / 트래픽 한도 초과 감지"""
    upper = text.upper()
    if "LIMITED_NUMBER" in upper:
        return "TAGO 일일 트래픽 한도 초과 (LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR)"
    if any(
        k in upper
        for k in (
            "SERVICE_KEY",
            "DEADLINE_HAS_EXPIRED",
            "UNREGISTERED",
            "INVALID_REQUEST_PARAMETER_ERROR",
            "SERVICE_ACCESS_DENIED",
        )
    ):
        return f"TAGO 인증키 만료 또는 오류: {text[:150]}"
    return ""


def fetch_city_stops(city_item):
    global quota_or_key_error, alert_reason, tago_failed_cities
    with lock:
        if quota_or_key_error:
            return

    city_code = city_item.get("citycode")
    city_name = clean_text(city_item.get("cityname"))
    if not city_code:
        return

    encoded_key = urllib.parse.quote(API_KEY, safe="") if "%" not in API_KEY else API_KEY
    for page in range(1, 50):
        with lock:
            if quota_or_key_error:
                return
        try:
            b_url = (
                "https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getSttnNoList"
                f"?serviceKey={encoded_key}&cityCode={city_code}&numOfRows=1000&pageNo={page}&_type=json"
            )
            br = request_with_retry(b_url, timeout=(5, 10), retries=3)
            err_msg = check_tago_error_text(br.text)
            if err_msg:
                with lock:
                    quota_or_key_error = True
                    alert_reason = err_msg
                return

            data = br.json()
            header = data.get("response", {}).get("header", {})
            if header.get("resultCode") and header.get("resultCode") != "00":
                msg = f"TAGO 응답 오류 ({header.get('resultCode')}): {header.get('resultMsg')}"
                with lock:
                    quota_or_key_error = True
                    alert_reason = msg
                return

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
                add_row(
                    it.get("nodenm"),
                    "BUS",
                    sub,
                    it.get("gpslati"),
                    it.get("gpslong"),
                    nodeno=nodeno,
                    source="TAGO",
                    city_code=city_code,
                )
            if len(items) < 1000:
                break
        except Exception as e:
            print(f"[경고] TAGO 도시 {city_name}({city_code}) 페이지 {page} 실패: {e}", flush=True)
            with lock:
                tago_failed_cities += 1
            break


def fetch_tago():
    global quota_or_key_error, alert_reason
    if not API_KEY:
        fail_with_alert("DATA_GO_KR_KEY 환경변수가 비어 있습니다.")

    encoded_key = urllib.parse.quote(API_KEY, safe="") if "%" not in API_KEY else API_KEY
    c_url = (
        "https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getCtyCodeList"
        f"?serviceKey={encoded_key}&numOfRows=500&_type=json"
    )
    try:
        cr = request_with_retry(c_url, timeout=(5, 10), retries=3)
        err_msg = check_tago_error_text(cr.text)
        if err_msg:
            fail_with_alert(err_msg)

        c_data = cr.json()
        header = c_data.get("response", {}).get("header", {})
        if header.get("resultCode") and header.get("resultCode") != "00":
            fail_with_alert(f"TAGO 도시코드 조회 오류 ({header.get('resultCode')}): {header.get('resultMsg')}")

        c_items = c_data.get("response", {}).get("body", {}).get("items", {}).get("item", [])
        if isinstance(c_items, dict):
            c_items = [c_items]
        if not c_items:
            fail_with_alert("TAGO 도시 목록이 비어 있습니다.")

        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = [ex.submit(fetch_city_stops, c) for c in c_items]
            for f in as_completed(futures):
                f.result()

        if quota_or_key_error:
            fail_with_alert(alert_reason or "TAGO 인증키 또는 한도 오류")

        if tago_failed_cities > max(5, len(c_items) * 0.1):
            fail_with_alert(f"TAGO 수집 실패 도시가 너무 많습니다 ({tago_failed_cities}/{len(c_items)}개)")

        if tago_added_count < 10000:
            fail_with_alert(f"TAGO 수집 건수가 비정상적으로 적습니다 ({tago_added_count}건)")

    except SystemExit:
        raise
    except Exception as e:
        fail_with_alert(f"TAGO API 연결/파싱 실패: {e}")


def parse_osm():
    if not os.path.exists("transit.geojson"):
        fail_with_alert("transit.geojson 파일이 존재하지 않습니다.")

    try:
        with open("transit.geojson", "r", encoding="utf-8") as f:
            geo = json.load(f)

        point_features = []
        poly_features = []
        for feat in geo.get("features", []):
            gtype = (feat.get("geometry") or {}).get("type")
            if gtype == "Point":
                point_features.append(feat)
            elif gtype in ("Polygon", "MultiPolygon"):
                poly_features.append(feat)

        # Point를 먼저 처리해 역(Station) Point와 건물 Polygon 중복 시 Point를 우선 채택
        for feat in point_features + poly_features:
            geom = feat.get("geometry") or {}
            gtype = geom.get("type")
            coords = geom.get("coordinates") or []
            if gtype == "Point" and len(coords) >= 2:
                lng, lat = coords[0], coords[1]
            else:
                try:
                    c = shape(geom).centroid
                    lng, lat = c.x, c.y
                except Exception:
                    continue

            props = feat.get("properties") or {}
            name = props.get("name:ko") or props.get("name") or ""
            if not name or props.get("disused") == "yes":
                continue

            if props.get("railway") in ("station", "halt"):
                if any(k in name for k in ("신호", "폐역", "차량기지", "차량사업소", "조차장")):
                    continue
                if props.get("usage") == "freight":
                    continue
                if not name.endswith("역") and "역(" not in name:
                    name += "역"
                line_info = props.get("line") or props.get("network") or props.get("operator") or "지하철·전철"
                add_row(name, "SUBWAY", line_info, lat, lng, source="OSM")

            elif props.get("highway") == "bus_stop":
                ref = clean_text(props.get("ref") or props.get("local_ref") or "").replace("-", "")
                city = clean_text(props.get("addr:city") or "")
                sub = f"{city} · {ref}" if (city and ref) else (city or (f"정류장 · {ref}" if ref else "버스 정류장"))
                add_row(name, "BUS", sub, lat, lng, nodeno=ref, source="OSM")

    except Exception as e:
        fail_with_alert(f"OSM GeoJSON 파싱 오류: {e}")


def save_with_backups(new_csv):
    os.makedirs("backups", exist_ok=True)
    prev1_path = os.path.join("backups", "stations_prev1.csv")
    prev2_path = os.path.join("backups", "stations_prev2.csv")

    if os.path.exists(prev1_path):
        shutil.copy2(prev1_path, prev2_path)
    if os.path.exists("stations.csv"):
        shutil.copy2("stations.csv", prev1_path)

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


def main():
    load_korea_regions()

    # TAGO를 먼저 수집하고 OSM으로 서울 및 누락 정류장 보강
    fetch_tago()
    print("1) TAGO 버스정류장:", tago_added_count, flush=True)

    parse_osm()
    print("2) OSM 지하철역:", sum(1 for r in rows if ",SUBWAY," in r), flush=True)
    print("3) 최종 총 수집 건수:", len(rows), flush=True)

    if len(rows) < 10000:
        fail_with_alert(f"최종 수집 건수 부족으로 저장 중단 ({len(rows)}건)")

    # 정렬하여 의미 없는 diff 및 Git 용량 폭증 방지
    rows.sort()
    new_csv = "\n".join(rows) + "\n"

    old_csv = ""
    if os.path.exists("stations.csv"):
        with open("stations.csv", "r", encoding="utf-8") as f:
            old_csv = f.read()

    if new_csv != old_csv:
        save_with_backups(new_csv)
    else:
        print("변경 사항 없음", flush=True)


if __name__ == "__main__":
    main()
