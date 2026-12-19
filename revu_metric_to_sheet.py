#!/usr/bin/env python3
"""레뷰 블로그 지표 수집 -> 체험단 시트 웹훅 전송.

등급(SILVER, 2026-12-12 확인) 등을 수집한다. 직접 요청 406 차단 이력이 1회 있고 JS 렌더링이라 직접 요청이 부적합할 수 있어, 406이면 즉시 중단·재시도 없이 restricted로 기록한다.
공통 규칙(주 1회 1회 조회, 타임아웃 연결15/응답90+30초 대기 1회 재시도,
403/429/406·제한·캡차 즉시 중단, 간격 8초, metricItems/detailItems/
parseStatus 전송)은 blog_metric_common.py 참고. 수동 검증은 REVU_FORCE_RUN=1.
비밀값: REVU_AUTH (값은 코드·로그에 남기지 않음)
"""
from blog_metric_common import run_metric

CONFIG = {
    "key": "revu",
    "platform": "레뷰",
    "auth_env": "REVU_AUTH",
    "force_env": "REVU_FORCE_RUN",
    "url_env": "REVU_METRIC_URL",
    "default_url": "https://www.revu.net/mypage/dashboard",
    "hosts": ['www.revu.net', 'revu.net'],
    "schedule_kst": (0, 7, 10),  # (요일 월=0, 시, 분) KST 주 1회
    "home_redirect_means_logout": False,
}

if __name__ == "__main__":
    run_metric(CONFIG)
