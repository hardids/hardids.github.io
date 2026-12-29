"""Check two XML feeds, their canonical URLs and the combined text sitemap."""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree

ROOT = "https://hardids.github.io/"
LAB = ROOT + "seoul-apt-lab/"
TEXT_URL = ROOT + "sitemap.txt"
NAMES = {
    "": "실거래 지도",
    "report.html": "자치구별 분석",
    "methods.html": "분석 방법",
    "privacy.html": "개인정보처리방침",
    "district/gangnam.html": "강남구",
    "district/gangdong.html": "강동구",
    "district/gangbuk.html": "강북구",
    "district/gangseo.html": "강서구",
    "district/gwanak.html": "관악구",
    "district/gwangjin.html": "광진구",
    "district/guro.html": "구로구",
    "district/geumcheon.html": "금천구",
    "district/nowon.html": "노원구",
    "district/dobong.html": "도봉구",
    "district/dongdaemun.html": "동대문구",
    "district/dongjak.html": "동작구",
    "district/mapo.html": "마포구",
    "district/seodaemun.html": "서대문구",
    "district/seocho.html": "서초구",
    "district/seongdong.html": "성동구",
    "district/seongbuk.html": "성북구",
    "district/songpa.html": "송파구",
    "district/yangcheon.html": "양천구",
    "district/yeongdeungpo.html": "영등포구",
    "district/yongsan.html": "용산구",
    "district/eunpyeong.html": "은평구",
    "district/jongno.html": "종로구",
    "district/jung.html": "중구",
    "district/jungnang.html": "중랑구"
}
SITES = {ROOT: "공용 소개", LAB: "서울아파트랩"}
KST = timezone(timedelta(hours=9))
FORMAT = "%Y-%m-%d %H:%M:%S"
NOT_BEFORE = datetime(2026, 12, 26, 23, 24, tzinfo=KST)
# A pending record by itself is not an error. Only consider a first download
# that has not happened across multiple daily checks, with a known submission.
FIRST_DOWNLOAD_GRACE = timedelta(hours=48)
SHEET_TITLE = "서울아파트랩 · Google 검색 일일 점검"
SHEET_PIN = "131fe965d2e7485a3b59c679a368f9349441d07896b654545e2182ccee0d9d03"
MAP_RANGE = "'Google 처리'!A1:Q3"
PAGE_RANGE = "'Google 색인'!A1:M501"
MAP_HEADER = ["범위","Google 처리 상태","발견 URL 수","XML URL 수","오류 수","경고 수","마지막 읽기 (KST)","조회 시각 (KST)","사이트맵 URL","이번 재제출","마지막 시도 (KST)","최근 접수 (KST)","Google 제출 (KST)","확인 사항","검사 대상 수","재제출 상태","실패 연속 횟수"]
PAGE_HEADER = ["페이지","색인 상태","지난 확인 대비","Google 판정 사유","최근 크롤링 (KST)","조회 시각 (KST)","페이지 URL","판정 코드","최근 확인 상태","최근 확인 (KST)","비교 기준","Google 대표 URL","가져오기 상태"]
WEB = "https://www.googleapis.com/webmasters/v3/sites/"
INSPECT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
FILES = "https://www.googleapis.com/drive/v3/files?"
BOOKS = "https://sheets.googleapis.com/v4/spreadsheets/"
XML_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
LIMIT = 500
MAX_SECONDS = 425
def quote(s):
    return urllib.parse.quote(s, safe="")


class CheckError(Exception):
    """Only constant labels and HTTP status numbers may leave the HTTP layer."""


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def send(url, method="GET", data=None, token=None):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "Seoul-Apt-Lab/Sitemap-Check"})
    if token:
        if not url.startswith((WEB, INSPECT, FILES, BOOKS)):
            raise CheckError("목적지 오류")
        req.add_header("Authorization", "Bearer " + token)
    elif method != "GET" or url not in (TEXT_URL, ROOT + "sitemap.xml", LAB + "sitemap.xml"):
        raise CheckError("공개 파일 범위 오류")
    if data is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(data).encode("utf-8")
    for attempt in range(2):
        try:
            with urllib.request.build_opener(Direct()).open(req, timeout=30 if url == INSPECT else 15) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise CheckError("응답 크기 초과")
                if not token:
                    if response.status != 200:
                        raise CheckError("사이트맵 응답 오류")
                    if url == TEXT_URL and response.headers.get_content_type() != "text/plain":
                        raise CheckError("텍스트 형식 오류")
                    return raw
                obj = json.loads(raw or b"{}")
                if not isinstance(obj, dict):
                    raise CheckError("응답 형식 오류")
                return obj
        except urllib.error.HTTPError as ex:
            reason = "HTTP " + str(ex.code)
            if ex.code not in (500, 502, 503, 504):
                raise CheckError(reason) from None
        except (ValueError, OSError):
            reason = "연결·응답 확인 불가"
        # Retry only reads. A timed-out submission may already have reached Google.
        if attempt or method != "GET":
            raise CheckError(reason)
        time.sleep(2)


def sheet_endpoint(api):
    query = f"trashed=false and name='{SHEET_TITLE}' and mimeType='application/vnd.google-apps.spreadsheet'"
    resp = api(FILES + urllib.parse.urlencode({"q": query, "fields": "nextPageToken,files(id)", "pageSize": 2}))
    files = resp.get("files", [])
    if len(files) != 1 or resp.get("nextPageToken"):
        raise CheckError("전용 시트 식별 실패")
    file_id = files[0]["id"]
    if hashlib.sha256(file_id.encode()).hexdigest() != SHEET_PIN:
        raise CheckError("전용 시트 불일치")
    return BOOKS + quote(file_id) + "/values"


def snapshot(api, endpoint):
    q = urllib.parse.urlencode({"ranges": [MAP_RANGE, PAGE_RANGE], "valueRenderOption": "FORMATTED_VALUE"}, doseq=True)
    blocks = api(endpoint + ":batchGet?" + q)["valueRanges"]
    tables = []
    for block, header in zip(blocks, (MAP_HEADER, PAGE_HEADER)):
        data = block.get("values", [])
        if not data or data[0] != header:
            raise CheckError("시트 열 확인 필요")
        tables.append([row + [""] * (len(header) - len(row)) for row in data[1:]])
    return tables


def save(api, endpoint, ranges):
    return api(endpoint + ":batchUpdate", "POST", {"valueInputOption": "RAW", "data": [
        {"range": area, "values": values, "majorDimension": "ROWS"} for area, values in ranges
    ]})


def baseline(site):
    return [ROOT] if site == ROOT else [LAB + part for part in NAMES]


def allowed(site, url):
    if site == ROOT:
        return url == ROOT
    return site == LAB and url.startswith(LAB) and len(url) <= 400 and bool(
        re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*(?:[A-Za-z0-9_-]+\.html)?", url[len(LAB):])
    )


def read_xml(site, fetch=send):
    try:
        raw = fetch(site + "sitemap.xml")
        text = raw.decode("utf-8-sig")
        if re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
            raise CheckError("XML 선언 오류")
        root = ElementTree.fromstring(text)
        if root.tag != XML_NS + "urlset":
            raise CheckError("XML 형식 오류")
        items = list(root)
        urls = []
        for item in items:
            loc = item.findall(XML_NS + "loc")
            if item.tag != XML_NS + "url" or len(loc) != 1:
                raise CheckError("XML 주소 형식 오류")
            page = (loc[0].text or "").strip()
            if not allowed(site, page):
                raise CheckError("XML 범위 확인 필요")
            urls.append(page)
        if len(urls) != len(set(urls)):
            raise CheckError("중복 URL")
        if not set(baseline(site)).issubset(urls) or len(urls) > LIMIT - 1:
            raise CheckError("기준 URL 누락·개수 확인 필요")
        return urls, ""
    except CheckError as ex:
        return baseline(site), str(ex)
    except (UnicodeError, ElementTree.ParseError, ValueError):
        return baseline(site), "XML 해석 실패"


def kst(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(KST).strftime(FORMAT)
    except (AttributeError, ValueError, TypeError):
        return ""


def number(value):
    return int(value) if re.fullmatch(r"\d{1,12}", str(value)) else ""


def maps_url(site):
    if site not in SITES:
        raise CheckError("속성 불일치")
    return WEB + quote(site) + "/sitemaps/" + quote(site + "sitemap.xml")


def classify(site, response, count):
    return classify_feed(site + "sitemap.xml", response, count, "sitemap")


def classify_feed(path, response, count, expected_type):
    if response.get("path") != path:
        raise CheckError("잘못된 사이트맵 응답")
    web = next((part for part in response.get("contents", []) if part.get("type") == "web"), {})
    size, errors, warnings = map(number, (web.get("submitted"), response.get("errors"), response.get("warnings")))
    last, submitted = kst(response.get("lastDownloaded")), kst(response.get("lastSubmitted"))
    kind, pending = response.get("type"), response.get("isPending")
    label = str(kind or "유형 미제공")[:32] + (" · 처리 전" if pending else "")
    if pending is True:
        state = "처리 대기"
        if not last:
            label += " · Google 다운로드 기록 없음"
    elif (errors or 0) > 0 or kind == "notSitemap":
        state = "처리 오류"
    elif (warnings or 0) > 0:
        state = "경고"
    elif not last or not size:
        state = "처리 성공 미확인"
    elif pending is False and kind == expected_type and errors == 0 and warnings == 0:
        state = "정상 처리" if count == size else "URL 수 불일치" if count != "" else "공개 XML 확인 필요"
    else:
        state = "확인 불가"
    return state, size, errors, warnings, last, submitted, label


def text_status(api, fetch, pages):
    """Only compare the fixed alternate feed. Never submit it or inspect URLs from it."""
    try:
        body = fetch(TEXT_URL).decode("utf-8")
        lines = body.splitlines()
        if not lines or len(lines) != len(pages) or set(lines) != set(pages):
            raise CheckError("공개 TXT와 검사 대상 URL 불일치")
        reply = api(WEB + quote(ROOT) + "/sitemaps/" + quote(TEXT_URL))
        state, size, errors, warnings, last, submitted, label = classify_feed(
            TEXT_URL, reply, len(lines), "urlList")
        found = str(size) if size != "" else "미제공"
        return (f"통합 sitemap.txt · {state} · Google 발견 {found} / 파일 {len(lines)}"
                f" · 제출 {submitted or '미확인'} · 다운로드 {last or '기록 없음'}"
                f" · 오류 {errors} · 경고 {warnings} · {label}", state == "확인 불가")
    except (CheckError, UnicodeError) as exc:
        detail = str(exc) if isinstance(exc, CheckError) else "UTF-8 확인 필요"
        return "통합 sitemap.txt · 확인 불가 · " + detail, True


def inspect_page(api, site, url, old, stamp, disabled):
    if not allowed(site, url):
        raise CheckError("범위 밖 URL")
    fields = {}
    reason = ""
    if disabled:
        reason = "조회 보류 · " + disabled
    else:
        try:
            reply = api(INSPECT, "POST", {"siteUrl": site, "inspectionUrl": url, "languageCode": "ko-KR"})
            fields = reply.get("inspectionResult", {}).get("indexStatusResult", {})
        except CheckError as exc:
            reason = str(exc)
            if reason in ("HTTP 401", "HTTP 403", "HTTP 429"):
                disabled = reason
    code = fields.get("verdict", "")
    result = {"PASS": "색인됨", "FAIL": "미색인", "NEUTRAL": "미색인"}.get(code, "확인 불가")
    known = result != "확인 불가"
    last, when, prior = old[8:11] if old else ("", "", "")
    base = prior if when[:10] == stamp[:10] else last
    if not known:
        change = "비교 보류"
    elif base not in ("색인됨", "미색인"):
        change = "첫 확인"
    elif base == result:
        change = "유지"
    else:
        change = "새로 색인됨" if result == "색인됨" else "색인에서 제외"
    part = url[len(LAB):]
    label = "공용 소개" if site == ROOT else NAMES.get(part, part)
    reason = reason or fields.get("coverageState") or code or "판정 없음"
    canonical = fields.get("googleCanonical") or ""
    if canonical and canonical != url:
        reason += " · Google 대표 URL 다름"
    row = [label, result, change, reason[:400], kst(fields.get("lastCrawlTime")), stamp, url, code,
           result if known else last, stamp if known else when, base, canonical[:500], fields.get("pageFetchState", "")]
    return row, disabled


def get_map(api, site, urls, xml_problem, old, stamp):
    count = "" if xml_problem else len(urls)
    try:
        data = api(maps_url(site))
        state, size, errors, warnings, last, submitted, note = classify(site, data, count)
    except CheckError as exc:
        state, size, errors, warnings, last, submitted, note = "확인 불가", "", "", "", "", "", str(exc)
    prior = old or [""] * len(MAP_HEADER)
    if (state == "처리 대기" and submitted and errors == warnings == 0
            and not data.get("lastDownloaded") and not data.get("contents")
            and not data.get("type")):
        age = datetime.strptime(stamp, FORMAT) - datetime.strptime(submitted, FORMAT)
        if age >= FIRST_DOWNLOAD_GRACE:
            state = "첫 다운로드 지연"
            note += f" · 제출 후 {age // timedelta(hours=1)}시간"
    if xml_problem:
        note += " · 공개 XML " + xml_problem
    latch = prior[15] or "대기"
    streak = number(prior[16]) or 0
    accepted = prior[11]
    # A resubmission through Search Console also counts as the one retry.
    # Never treat it as proof that the XML was read or its pages were indexed.
    if (prior[12] and submitted > prior[12] and prior[1] in ("처리 대기", "첫 다운로드 지연", "처리 오류")
            and submitted <= stamp and submitted >= max(accepted, prior[10])):
        accepted, latch = submitted, "접수됨"
        note += " · Google 재제출 시각 갱신 확인"
    if state == "정상 처리":
        latch, streak = "대기", 0
    elif state in ("처리 오류", "첫 다운로드 지연"):
        if prior[1] != state or prior[12] != submitted:
            streak = 1
        elif stamp[:10] != prior[7][:10]:
            streak += 1
    else:
        streak = 0
    return [SITES[site], state, size, count, errors, warnings, last, stamp, site+"sitemap.xml", "대상 아님",
            prior[10], accepted, submitted, note, len(urls), latch, streak]


def eligible(row, now, scheduled):
    if row[1] not in ("처리 오류", "첫 다운로드 지연"):
        return "대상 아님"
    if not row[3] or row[3] != row[14]:
        return "공개 XML 확인 필요"
    if not scheduled:
        return "조회 전용"
    if now < NOT_BEFORE:
        return "재점검 예정"
    if row[15] != "대기":
        return "중복 방지"
    if row[1] == "첫 다운로드 지연" and (row[16] < 2 or not row[12] or row[6]):
        return "지연 재확인 예정"
    latest = max(row[10], row[12])
    if latest:
        try:
            since = now - datetime.strptime(latest, FORMAT).replace(tzinfo=KST)
        except ValueError:
            return "시각 확인 필요"
        minimum = FIRST_DOWNLOAD_GRACE if row[1] == "첫 다운로드 지연" else timedelta(hours=24)
        if since < minimum:
            return "처리 대기"
    return "재제출 대상"


def submit_once(api, endpoint, row, sheet_row, site):
    # Persist the intent before PUT. An interrupted write never triggers a blind retry.
    if site not in SITES or row[8] != site + "sitemap.xml" or row[9] != "재제출 대상":
        raise CheckError("재제출 대상 불일치")
    attempt = row[7]
    row[9], row[10], row[15] = "접수 미확인", attempt, "접수 미확인"
    area = f"'Google 처리'!J{sheet_row}:Q{sheet_row}"
    save(api, endpoint, [(area, [row[9:]])])
    try:
        api(maps_url(site), "PUT")
    except CheckError as exc:
        if str(exc) in ("HTTP 400", "HTTP 401", "HTTP 403", "HTTP 404", "HTTP 429"):
            row[9], row[15] = "재제출 거절", "대기"
        row[13] += " · 제출 " + str(exc)
    else:
        row[9], row[11], row[15] = "재제출 접수", attempt, "접수됨"
    save(api, endpoint, [(area, [row[9:]])])


def run(api, fetch, now, scheduled):
    started = time.monotonic()
    endpoint = sheet_endpoint(api)
    maps, pages = snapshot(api, endpoint)
    by_path = {row[8]: row for row in maps}
    previous = {row[6]: row for row in pages}
    if maps and (len(maps) != 2 or [r[8] for r in maps] != [s+"sitemap.xml" for s in SITES]):
        raise CheckError("사이트맵 순서 확인 필요")
    stamp = now.strftime(FORMAT)
    summary, results = [], []
    for site in SITES:
        urls, xml_error = read_xml(site, fetch)
        row = get_map(api, site, urls, xml_error, by_path.get(site+"sitemap.xml"), stamp)
        summary.append(row)
        disabled = ""
        # A bounded batch preserves sitemap order and stops new API calls after a quota error.
        with ThreadPoolExecutor(max_workers=3) as pool:
            for start in range(0, len(urls), 3):
                if time.monotonic()-started > MAX_SECONDS:
                    disabled = "시간 한도"
                futures = [pool.submit(inspect_page, api, site, url, previous.get(url), stamp, disabled)
                           for url in urls[start:start+3]]
                for future in futures:
                    detail, blocked = future.result()
                    disabled = disabled or blocked
                    results.append(detail)
        row[9] = eligible(row, now, scheduled)
    # Google can finish processing during URL inspection. Recheck both sources just before a PUT.
    for i, site in enumerate(SITES):
        if summary[i][9] == "재제출 대상":
            fresh, error = read_xml(site, fetch)
            old_urls = [r[6] for r in results if allowed(site, r[6])]
            if fresh != old_urls:
                error = "검사 중 XML 변경"
            current = get_map(api, site, old_urls, error, by_path.get(site+"sitemap.xml"), stamp)
            current[9] = eligible(current, now, scheduled)
            summary[i] = current
    if len(results) > LIMIT or len({r[6] for r in results}) != len(results):
        raise CheckError("페이지 수 확인 필요")
    text_note, text_unknown = text_status(api, fetch, [r[6] for r in results])
    # Keep the existing two XML records and the 30-page count independent.
    summary[0][13] += " | " + text_note
    cleared = [[""] * len(PAGE_HEADER) for _ in range(max(0, len(pages)-len(results)))]
    body = results + cleared
    save(api, endpoint, [("'Google 처리'!A2:Q3", summary), (f"'Google 색인'!A2:M{1+len(body)}", body)])
    for i, site in enumerate(SITES):
        if summary[i][9] == "재제출 대상":
            submit_once(api, endpoint, summary[i], i+2, site)
    incomplete = text_unknown or any(r[1] == "확인 불가" for r in results + summary)
    incomplete |= any(r[15] == "접수 미확인" or r[9] == "재제출 거절" or r[3] == "" for r in summary)
    return 1 if incomplete else 0


def submission_window(env):
    # The 09:50 KST refresh and manual runs may only inspect Search Console.
    return env.get("GITHUB_EVENT_NAME") == "schedule" and env.get("SEARCH_CRON") == "13 23 * * *"


def main():
    token = os.environ.pop("ACCESS_TOKEN")
    def api(path, method="GET", data=None):
        return send(path, method, data, token)
    try:
        code = run(api, send, datetime.now(KST), submission_window(os.environ))
    except Exception as exc:
        # HTTP exceptions can contain the private spreadsheet URL or data.
        print("Search check unavailable:", str(exc) if isinstance(exc, CheckError) else type(exc).__name__)
        return 1
    print("Search check saved in the dedicated sheet.")
    return code


if __name__ == "__main__":
    sys.exit(main())
