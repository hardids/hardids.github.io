"""Offline tests. All network calls, including submissions, are replaced by fakes."""
import copy
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

import monitor as m

STAMP = "2026-12-26 23:24:00"
NOW = datetime.strptime(STAMP, m.FORMAT).replace(tzinfo=m.KST)


def xml(site, pages=None):
    urls = pages if pages is not None else m.baseline(site)
    body = "".join("<url><loc>" + url + "</loc></url>" for url in urls)
    return ('<urlset xmlns="' + m.XML_NS[1:-1] + '">' + body + '</urlset>').encode()


def listing(site, **overrides):
    return dict({
        "path": site + "sitemap.xml", "type": "sitemap", "isPending": False,
        "errors": "0", "warnings": "0", "lastSubmitted": "2026-12-25T13:42:00Z",
        "lastDownloaded": "2026-12-25T13:43:00Z",
        "contents": [{"type": "web", "submitted": str(len(m.baseline(site))), "indexed": "0"}]
    }, **overrides)


class MonitorTests(unittest.TestCase):
    def test_exact_url_set(self):
        self.assertEqual(len(set(m.baseline(m.ROOT) + m.baseline(m.LAB))), 30)
        for site in m.SITES:
            self.assertEqual(m.read_xml(site, lambda _: xml(site)), (m.baseline(site), ""))

    def test_foreign_or_dangerous_paths(self):
        for url in [m.ROOT, m.ROOT+"other/", m.LAB+"../", m.LAB+"%2f", m.LAB+"p.html?x=1",
                    m.LAB+"#x", "https://example.org/"]:
            self.assertFalse(m.allowed(m.LAB, url))
        self.assertFalse(m.allowed(m.ROOT, m.LAB))
        with self.assertRaises(m.CheckError):
            m.maps_url(m.ROOT+"other/")

    def test_bad_xml_falls_back_but_never_submits(self):
        for raw in [b"", b"<!DOCTYPE urlset>", xml(m.LAB, []),
                    xml(m.LAB, m.baseline(m.LAB)+[m.ROOT]), xml(m.LAB, m.baseline(m.LAB)+[m.LAB])]:
            urls, problem = m.read_xml(m.LAB, lambda _: raw)
            self.assertEqual(urls, m.baseline(m.LAB))
            self.assertTrue(problem)
            row = m.get_map(lambda _: listing(m.LAB, errors="1"), m.LAB, urls, problem, None, STAMP)
            self.assertNotEqual(m.eligible(row, NOW, True), "재제출 대상")

    def test_status_and_safety(self):
        for item, label in [
            ({}, "정상 처리"), ({"warnings": "1"}, "경고"), ({"contents": []}, "처리 성공 미확인"),
            ({"lastDownloaded": ""}, "처리 성공 미확인"), ({"errors": None}, "확인 불가"),
            ({"isPending": True, "errors": "2"}, "처리 대기"),
            ({"errors":"2"}, "처리 오류"), ({"type": "notSitemap"}, "처리 오류")
        ]:
            row = m.get_map(lambda _: listing(m.ROOT, **item), m.ROOT, [m.ROOT], "", None, STAMP)
            self.assertEqual(row[1], label)
            self.assertEqual(m.eligible(row, NOW, True) == "재제출 대상", label == "처리 오류")
            self.assertNotEqual(m.eligible(row, NOW, False), "재제출 대상")
            self.assertNotEqual(m.eligible(row, NOW-timedelta(minutes=1), True), "재제출 대상")
        self.assertEqual(m.classify(m.LAB, listing(m.LAB), 30)[0], "URL 수 불일치")

    def test_access_and_quota_failures(self):
        for code in ("401", "403", "404", "429", "503"):
            def error(*args):
                raise m.CheckError("HTTP "+code)
            row = m.get_map(error, m.ROOT, [m.ROOT], "", None, STAMP)
            self.assertEqual(row[1], "확인 불가")
            self.assertNotEqual(m.eligible(row, NOW, True), "재제출 대상")
            page, _ = m.inspect_page(error, m.ROOT, m.ROOT, None, STAMP, "")
            self.assertEqual(page[1], "확인 불가")

    def test_index_changes_survive_retries_and_failures(self):
        def page(verdict, old, day=26):
            def api(path, method, payload):
                self.assertEqual(path, m.INSPECT)
                self.assertEqual(payload["inspectionUrl"], m.LAB)
                return {"inspectionResult": {"indexStatusResult": {"verdict": verdict}}}
            return m.inspect_page(api, m.LAB, m.LAB, old, f"2026-12-{day} 08:30:00", "")[0]
        a = page("NEUTRAL", None, 25)
        b = page("PASS", a)
        self.assertEqual(b[1:3], ["색인됨","새로 색인됨"])
        self.assertEqual(page("PASS", b)[2], "새로 색인됨")
        c = page("VERDICT_UNSPECIFIED", b, 27)
        self.assertEqual(c[1], "확인 불가")
        self.assertEqual(page("FAIL", c, 28)[2], "색인에서 제외")
        self.assertEqual(page("PARTIAL", None)[1], "확인 불가")

    def test_destination_pinned(self):
        for r in [[], [{"id": "wrong"}], [{"id":"a"},{"id":"b"}]]:
            with self.assertRaises(m.CheckError):
                m.sheet_endpoint(lambda _: {"files":r})

    def test_full_run_once_then_repeat(self):
        attempts, writes, inspected = [], [], []
        def fake(url, method="GET", body=None):
            if method == "PUT":
                self.assertTrue(writes and writes[-1][0][1][0][6] == "접수 미확인")
                self.assertEqual(url, m.maps_url(m.LAB))
                attempts.append(url)
                return {}
            if url == m.INSPECT:
                inspected.append(body["inspectionUrl"])
                return {"inspectionResult":{"indexStatusResult":{"verdict":"NEUTRAL"}}}
            if url == m.maps_url(m.ROOT):
                return listing(m.ROOT)
            if url == m.maps_url(m.LAB):
                return listing(m.LAB, errors="1")
            raise AssertionError("Unexpected call")
        def remember(_api, endpoint, blocks):
            writes.append(copy.deepcopy(blocks))
        with patch.object(m, "sheet_endpoint", return_value="sheet"), patch.object(m, "snapshot",return_value=([],[])), patch.object(m, "save",side_effect=remember):
            code=m.run(fake, lambda u: xml(u[:-11]), NOW, True)
        self.assertEqual(code,0)
        self.assertEqual(len(set(inspected)),30)
        self.assertEqual(len(attempts),1)
        prev = writes[0][0][1][1]
        prev[9:] = writes[-1][0][1][0]
        self.assertEqual(prev[9],"재제출 접수")
        self.assertNotEqual(m.eligible(prev, NOW+timedelta(days=5), True),"재제출 대상")
        reset = m.get_map(lambda _: listing(m.LAB),m.LAB, m.baseline(m.LAB),"",prev, STAMP)
        self.assertEqual(reset[15],"대기")

    def test_rejected_pending_and_uncertain_writes(self):
        for reason, latch in [("HTTP 403","대기"),("HTTP 503","접수 미확인"),("연결·응답 확인 불가","접수 미확인")]:
            row=m.get_map(lambda _:listing(m.LAB, errors="1"),m.LAB,m.baseline(m.LAB),"",None,STAMP)
            row[9] = m.eligible(row,NOW,True)
            def put(*args):
                raise m.CheckError(reason)
            with patch.object(m,"save"):
                m.submit_once(put,"sheet",row,3,m.LAB)
            self.assertEqual(row[15],latch)
            self.assertNotEqual(m.eligible(row,NOW+timedelta(hours=3),True),"재제출 대상")
        row[9] = "재제출 대상"
        with patch.object(m,"save",side_effect=m.CheckError("no sheet")), self.assertRaises(m.CheckError):
            m.submit_once(lambda *args: self.fail("PUT before write"),"sheet",row,3,m.LAB)


    def test_error_cleared_before_put(self):
        reads = []
        def fake(url, method="GET", body=None):
            self.assertNotEqual(method, "PUT")
            if url == m.INSPECT:
                return {"inspectionResult":{"indexStatusResult":{"verdict":"PASS"}}}
            if url == m.maps_url(m.LAB):
                return listing(m.LAB)
            reads.append(url)
            return listing(m.ROOT, errors="1" if len(reads) == 1 else "0")
        with patch.object(m,"sheet_endpoint",return_value="sheet"), patch.object(m,"snapshot",return_value=([],[])), patch.object(m,"save") as target:
            self.assertEqual(m.run(fake, lambda u: xml(u[:-11]), NOW, True), 0)
        self.assertEqual(len(reads),2)
        self.assertEqual(target.call_count,1)
        self.assertEqual(target.call_args.args[2][0][1][0][1], "정상 처리")

    def test_pending_without_contents(self):
        data = {"path":m.ROOT+"sitemap.xml", "lastSubmitted":"2026-12-25T13:31:58Z",
                "isPending":True,"warnings":"0","errors":"0"}
        r = m.get_map(lambda _:data, m.ROOT, [m.ROOT],"",None, STAMP)
        self.assertEqual(r[1:4], ["처리 대기","",1])
        self.assertEqual(m.eligible(r,NOW,True),"대상 아님")

    def test_first_download_requires_repeated_delay_and_guards(self):
        data = dict(path=m.ROOT+"sitemap.xml", lastSubmitted="2026-12-25T13:31:58Z",
                    isPending=True, warnings="0", errors="0")
        def read(when, old=None, xml_issue="", **changes):
            return m.get_map(lambda _:dict(data, **changes), m.ROOT, [m.ROOT], xml_issue, old,
                             when.strftime(m.FORMAT))
        day = NOW + timedelta(days=1)
        first = read(day)
        self.assertEqual(first[1], "첫 다운로드 지연")
        self.assertIn("Google 다운로드 기록 없음", first[13])
        self.assertNotEqual(m.eligible(first, day, True), "재제출 대상")
        self.assertEqual(read(day, first)[16], 1)
        next_day = day + timedelta(days=1)
        second = read(next_day, first)
        self.assertEqual(m.eligible(second, next_day, True), "재제출 대상")
        self.assertEqual(m.eligible(second, next_day, False), "조회 전용")
        for change in [dict(xml_issue="XML 오류"), dict(lastSubmitted="invalid"), dict(warnings="1"),
                       dict(type="sitemap"), dict(errors=None), dict(lastDownloaded="2026-12-28T12:00:00Z"),
                       dict(contents=[{"type":"web","submitted":"1"}])]:
            self.assertNotEqual(m.eligible(read(next_day, first, **change), next_day, True), "재제출 대상")
        with patch.object(m, "save"):
            second[9] = m.eligible(second, next_day, True)
            m.submit_once(lambda *args: {}, "sheet", second, 2, m.ROOT)
        later = next_day + timedelta(days=5)
        self.assertEqual(m.eligible(read(later, second), later, True), "중복 방지")

    def test_external_retry_is_seen_but_not_counted_as_processed(self):
        data = dict(path=m.LAB+"sitemap.xml", lastSubmitted="2026-12-25T13:42:25Z",
                    isPending=True, warnings="0", errors="0")
        def read(stamp, old):
            return m.get_map(lambda _:data, m.LAB, m.baseline(m.LAB), "", old, stamp)
        prior = read(STAMP, None)
        data['lastSubmitted'] = "2026-12-28T04:17:07Z"
        current = read("2026-12-28 13:25:00", prior)
        self.assertEqual(current[1], "처리 대기")
        self.assertEqual(current[11], "2026-12-28 13:17:07")
        self.assertEqual(current[15], "접수됨")
        late = read("2026-12-31 08:15:00", current)
        later = read("2027-01-01 08:15:00", late)
        self.assertEqual(m.eligible(later, NOW+timedelta(days=7), True), "중복 방지")
        data = listing(m.LAB, lastSubmitted=data['lastSubmitted'], lastDownloaded="2027-01-01T02:00:00Z")
        self.assertEqual(read("2027-01-01 13:00:00", later)[15], "대기")


if __name__ == "__main__":
    unittest.main()
