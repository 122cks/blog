"""리뷰노트 후보 수집 범위 회귀 방지 테스트.

네트워크 접속 없이 합성 목록 응답만 사용한다. 핵심은 limit/channel/sort가
빠져 페이지당 16건만 스캔하는 상태가 다시 정상으로 기록되지 않는 것이다.
"""

import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]

# CI에 requests가 없어도 파서를 import할 수 있게 최소 스텁을 둔다.
if "requests" not in sys.modules:
    requests_stub = types.ModuleType("requests")

    class _Timeout(Exception):
        pass

    class _Session:
        pass

    requests_stub.Timeout = _Timeout
    requests_stub.Session = _Session
    sys.modules["requests"] = requests_stub

spec = importlib.util.spec_from_file_location(
    "reviewnote_to_sheet", ROOT / "reviewnote_to_sheet.py")
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)


def card(cid, city="부산", sido="해운대구", applicants=10, recruit=1,
         channel="BLOG", sort="VISIT", title=None):
    return {
        "id": cid,
        "title": title or f"캠페인 {cid}",
        "city": city,
        "sido": {"name": sido},
        "applicantCount": applicants,
        "infNum": recruit,
        "channel": channel,
        "sort": sort,
        "offer": "테스트 제공",
        "applyEndAt": "2026-12-31",
        "reviewEndAt": "2027-01-15",
    }


def fillers(start, count):
    return [card(start + i) for i in range(count)]


class ReviewnoteCoverageGuardTest(unittest.TestCase):
    def setUp(self):
        parser.STOP_REQUESTS = False
        parser.STOP_KIND = ""
        parser.STOP_REASON = ""

    def run_fetch(self, pages, applied_ids=(), second_page=6):
        # 서버 page 값(0/6/7/8)이 아니라 요청 순서로 합성 응답을 준다.
        urls = []

        def fake_fetch_json(_session, url):
            urls.append(url)
            index = len(urls) - 1
            return pages[index] if index < len(pages) else []

        with mock.patch.object(parser, "fetch_json", fake_fetch_json), \
                mock.patch.object(parser.time, "sleep", lambda _seconds: None):
            result = parser.fetch_candidates(
                object(), set(applied_ids), second_page=second_page)
        return result, urls

    def test_candidate_url_invariants(self):
        # 첫 요청 page=0(limit=96으로 0~95건), 두 번째 요청은 회전
        # 탐색 page=6/7/8만 허용한다(서버 페이지 단위 16건).
        for page, second_page, expected in (
                (0, 6, "0"), (1, 6, "6"), (1, 7, "7"), (1, 8, "8")):
            url = parser.build_candidate_list_url(page, second_page)
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params["page"], [expected])
            self.assertEqual(params["channel"], ["BLOG"])
            self.assertEqual(params["sort"], ["VISIT"])
            self.assertEqual(params["limit"], ["96"])
            self.assertTrue(parser.validate_candidate_list_url(url)[0])

        bad_urls = [
            "https://www.reviewnote.co.kr/api/v2/campaigns?page=0",
            "https://www.reviewnote.co.kr/api/v2/campaigns"
            "?page=0&channel=BLOG&sort=VISIT",
            "https://www.reviewnote.co.kr/api/v2/campaigns"
            "?page=0&channel=BLOG&sort=VISIT&limit=16",
            "https://www.reviewnote.co.kr/api/v2/campaigns"
            "?page=0&channel=INSTAGRAM&sort=VISIT&limit=96",
            "https://www.reviewnote.co.kr/api/v2/campaigns"
            "?page=0&channel=BLOG&sort=DELIVERY&limit=96",
            # 회전 탐색 범위 밖 page는 중복 구간(page=1)이나
            # 검증 안 된 깊은 구간(page=9)이라 허용하지 않는다.
            "https://www.reviewnote.co.kr/api/v2/campaigns"
            "?page=1&channel=BLOG&sort=VISIT&limit=96",
            "https://www.reviewnote.co.kr/api/v2/campaigns"
            "?page=9&channel=BLOG&sort=VISIT&limit=96",
        ]
        for url in bad_urls:
            self.assertFalse(parser.validate_candidate_list_url(url)[0], url)

    def test_full_page_collects_main_and_recommendations(self):
        special = [
            card(1, "서울", "강서구", 100, 10, title="강서 본후보"),
            card(2, "서울", "영등포구", 40, 10, title="포함지역 4대1"),
            card(3, "서울", "마포구", 400, 100, title="수도권 신청400"),
            card(4, "서울", "강남구", 500, 10, title="제외지역 신청500"),
            card(5, "부산", "해운대구", 500, 10, title="수도권밖 신청500"),
            card(6, "인천", "계양구", 100, 10, title="이미 신청"),
            card(7, "서울", "강서구", 100, 10, channel="INSTAGRAM"),
            card(8, "서울", "강서구", 100, 10, sort="DELIVERY"),
        ]
        page0 = special + fillers(1000, 96 - len(special))
        result, urls = self.run_fetch([page0, []], applied_ids={"6"})

        by_id = {item["campaignId"]: item for item in result}
        self.assertEqual(by_id["1"]["status"], "후보")
        self.assertEqual(by_id["2"]["status"], "추천(포함지역 3:1~5:1)")
        self.assertEqual(by_id["3"]["status"], "추천(신청 400명 이상)")
        self.assertNotIn("4", by_id)
        self.assertNotIn("5", by_id)
        self.assertNotIn("6", by_id)
        self.assertEqual(len(urls), 2)
        stats = parser.CANDIDATE_COVERAGE
        self.assertEqual(stats["candidateScanned"], 96)
        self.assertEqual(stats["candidatePage0Size"], 96)
        self.assertEqual(stats["candidateMain"], 1)
        self.assertEqual(stats["candidateRecommendation"], 2)
        self.assertEqual(stats["candidateApplicants400"], 1)
        self.assertEqual(stats["candidateCoverageWarning"], 0)
        self.assertEqual(stats["candidateCoverageComplete"], 1)

    def test_default_page_size_regression_is_warning_not_ok(self):
        page0 = [card(1, "서울", "강서구", 100, 10)] + fillers(100, 15)
        page1 = fillers(200, 16)
        result, _urls = self.run_fetch([page0, page1])

        self.assertEqual(len(result), 1)
        stats = parser.CANDIDATE_COVERAGE
        self.assertEqual(stats["candidateScanned"], 32)
        self.assertEqual(stats["candidateCoverageWarning"], 1)
        self.assertEqual(stats["candidateCoverageComplete"], 0)
        self.assertIn("16건", parser.CANDIDATE_COVERAGE_REASON)
        self.assertIn("수집 범위", parser.CANDIDATE_COVERAGE_REASON)

    def test_channel_filter_regression_is_warning(self):
        page0 = [
            card(1000 + i, "서울", "강서구", 100, 10,
                 channel="INSTAGRAM")
            for i in range(96)
        ]
        result, _urls = self.run_fetch([page0, []])

        self.assertEqual(result, [])
        self.assertEqual(
            parser.CANDIDATE_COVERAGE["candidateChannelExcluded"], 96)
        self.assertEqual(
            parser.CANDIDATE_COVERAGE["candidateCoverageWarning"], 1)
        self.assertIn("필터 미적용", parser.CANDIDATE_COVERAGE_REASON)

    def test_duplicate_second_page_is_warning(self):
        page0 = [card(1, "서울", "강서구", 100, 10)] + fillers(1000, 95)
        _result, _urls = self.run_fetch([page0, list(page0)])

        stats = parser.CANDIDATE_COVERAGE
        self.assertEqual(stats["candidatePage1DuplicateScanned"], 96)
        self.assertEqual(stats["candidateCoverageWarning"], 1)
        self.assertIn("전부 중복", parser.CANDIDATE_COVERAGE_REASON)

    def test_second_page_rotation_by_slot(self):
        kst = timezone(timedelta(hours=9))
        # 2026-12-24는 목요일(평일), 2026-12-26은 토요일(주말).
        cases = [
            (datetime(2026, 12, 24, 5, 46, tzinfo=kst), 6),
            (datetime(2026, 12, 24, 10, 46, tzinfo=kst), 7),
            (datetime(2026, 12, 24, 14, 46, tzinfo=kst), 6),
            (datetime(2026, 12, 24, 20, 46, tzinfo=kst), 8),
            (datetime(2026, 12, 26, 8, 46, tzinfo=kst), 6),
            (datetime(2026, 12, 26, 11, 46, tzinfo=kst), 7),
            (datetime(2026, 12, 26, 15, 46, tzinfo=kst), 6),
            (datetime(2026, 12, 26, 20, 46, tzinfo=kst), 8),
            # 실행 창 밖(강제 실행 등)은 기존 page=6으로 돌아간다.
            (datetime(2026, 12, 24, 3, 0, tzinfo=kst), 6),
        ]
        for now, expected in cases:
            self.assertEqual(parser.candidate_second_page(now), expected, now)

    def test_exploration_page_collects_beyond_112(self):
        # page=7 구간(112~127건)에 포함지역 본후보가 있으면 같은
        # 요청 횟수(2회)로 수집되고 page 표기가 기록에 남는다.
        page0 = fillers(1000, 96)
        page1 = [card(1, "서울", "강서구", 100, 10,
                      title="112건 밖 강서 본후보")] + fillers(2000, 15)
        result, urls = self.run_fetch([page0, page1], second_page=7)

        self.assertEqual([item["campaignId"] for item in result], ["1"])
        self.assertEqual(
            [parse_qs(urlsplit(u).query)["page"][0] for u in urls],
            ["0", "7"])
        stats = parser.CANDIDATE_COVERAGE
        self.assertEqual(stats["candidateScanned"], 112)
        self.assertEqual(stats["candidateSecondPage"], 7)
        self.assertEqual(stats["candidateIncludedRegionScanned"], 1)
        self.assertEqual(stats["candidateMain"], 1)
        self.assertEqual(stats["candidateCoverageWarning"], 0)

    def test_empty_exploration_page_is_evidence_not_warning(self):
        # 탐색 페이지 0건은 전체 112건 이하라는 근거이지 수집
        # 축소가 아니다. page 표기로 조회 기록에서 구분된다.
        page0 = [card(1, "서울", "강서구", 100, 10)] + fillers(1000, 95)
        result, urls = self.run_fetch([page0, []], second_page=8)

        self.assertEqual(len(result), 1)
        self.assertEqual(len(urls), 2)
        stats = parser.CANDIDATE_COVERAGE
        self.assertEqual(stats["candidateScanned"], 96)
        self.assertEqual(stats["candidateSecondPage"], 8)
        self.assertEqual(stats["candidateCoverageWarning"], 0)
        self.assertEqual(stats["candidateCoverageComplete"], 1)

    def test_platform_minimum_fallback_is_kept_separate(self):
        page0 = [card(1, "서울", "강서구", 20, 10)] + fillers(1000, 95)
        result, _urls = self.run_fetch([page0, []])

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["status"], "추천(플랫폼별 최소 1건)")
        self.assertEqual(parser.CANDIDATE_COVERAGE["candidateMain"], 0)
        self.assertEqual(
            parser.CANDIDATE_COVERAGE["candidateRecommendation"], 1)

    def test_apps_script_keeps_coverage_and_400_rules(self):
        text = (ROOT / "apps_script_parser_webhook.gs").read_text(
            encoding="utf-8")
        for required in (
            "coverage_warning",
            "candidateScanned",
            "candidatePage0Size",
            "candidateMain",
            "신청 400명 이상",
            "후보 스캔 건수 미기록",
        ):
            self.assertIn(required, text)


if __name__ == "__main__":
    unittest.main()


class ReviewnoteSelectedSyncTest(unittest.TestCase):
    def setUp(self):
        parser.STOP_REQUESTS = False
        parser.STOP_KIND = ""
        parser.STOP_REASON = ""

    def test_selected_status_variants_are_not_dropped(self):
        for status in ("APPROVED", "approved", "SELECTED", "selected",
                       "REVIEW", "선정", "당첨"):
            campaign = {"id": 1, "title": "인라이크",
                        "applies": [{"status": status}]}
            self.assertTrue(parser.is_selected_campaign(campaign), status)
            self.assertTrue(
                parser.map_status_label(campaign).startswith("선정"), status)
        self.assertFalse(parser.is_selected_campaign(
            {"id": 2, "applies": [{"status": "PENDING"}]}))
        self.assertFalse(parser.is_selected_campaign(
            {"id": 3, "applies": [{"status": "REJECTED"}]}))

    def test_nested_apply_status_is_preserved(self):
        raw = {"status": "approved", "applies": [{"status": "approved"}],
               "campaign": {"id": 10, "title": "인라이크"}}
        normalized = parser.normalize_campaign_record(raw)
        self.assertEqual(parser.map_status_label(normalized), "선정(체험중)")
        self.assertTrue(parser.is_selected_campaign(normalized))

    def test_selected_record_wins_over_old_applied_record(self):
        applied = [{"id": 10, "title": "인라이크", "status": "REJECTED",
                    "offer": "홀체험 4만원권"}]
        selected = [{"id": 10, "title": "인라이크",
                     "applies": [{"status": "approved"}]}]
        merged = parser.merge_applied_and_selected(applied, selected)
        self.assertEqual(len(merged), 1)
        self.assertEqual(parser.map_status_label(merged[0]), "선정(체험중)")
        self.assertEqual(merged[0]["offer"], "홀체험 4만원권")

    def test_applied_pagination_adds_limit_and_records_truncation(self):
        urls = []
        pages = {
            1: [{"id": i, "title": f"캠페인 {i}"} for i in range(50)],
            2: [{"id": 100 + i, "title": f"캠페인 {100+i}"}
                for i in range(50)],
        }

        def fake_fetch_json(_session, url):
            urls.append(url)
            page = int(parse_qs(urlsplit(url).query)["page"][0])
            return pages[page]

        stats = {}
        with mock.patch.object(parser, "fetch_json", fake_fetch_json), \
                mock.patch.object(parser.time, "sleep", lambda _s: None):
            result = parser.fetch_campaigns_paginated(
                object(),
                "https://www.reviewnote.co.kr/api/v2/applies/"
                "myCampaigns?tab=all&page=1",
                target_count=100, stats=stats)
        self.assertEqual(len(result), 100)
        self.assertEqual(len(urls), 2)
        for url in urls:
            self.assertEqual(parse_qs(urlsplit(url).query)["limit"], ["100"])
        self.assertEqual(stats["pageSizes"], [50, 50])
        self.assertEqual(stats["scanned"], 100)
        self.assertEqual(stats["truncated"], 1)

    def test_apps_script_records_selected_scan_coverage(self):
        text = (ROOT / "apps_script_parser_webhook.gs").read_text(
            encoding="utf-8")
        for required in ("selectedScanned", "appliedScanned",
                         "selectedTruncated", "appliedTruncated",
                         "선정 스캔"):
            self.assertIn(required, text)
