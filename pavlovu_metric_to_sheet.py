#!/usr/bin/env python3
"""파블로체험단 블로그 지표 수집 -> 체험단 시트 웹훅 전송.

채널·매너(500점 만점)·활동·콘텐츠 지수를 detailItems 항목명 채널지수/매너지수/활동지수/콘텐츠지수로 보낸다. 지표 페이지 주소가 확인되지 않아 PAVLOVU_METRIC_URL 환경변수로 받아야 하며 미설정 시 config_missing만 남기고 접속하지 않는다. PHP SSR 페이지 전제.
공통 규칙(주 1회 1회 조회, 타임아웃 연결15/응답90+30초 대기 1회 재시도,
403/429/406·제한·캡차 즉시 중단, 간격 8초, metricItems/detailItems/
parseStatus 전송)은 blog_metric_common.py 참고. 수동 검증은 PAVLOVU_FORCE_RUN=1.
비밀값: PAVLOVU_AUTH (값은 코드·로그에 남기지 않음)
"""
from blog_metric_common import run_metric

CONFIG = {
    "key": "pavlovu",
    "platform": "파블로체험단",
    "auth_env": "PAVLOVU_AUTH",
    "force_env": "PAVLOVU_FORCE_RUN",
    "url_env": "PAVLOVU_METRIC_URL",
    "default_url": "",
    "hosts": ['pavlovu.com', 'www.pavlovu.com'],
    "schedule_kst": (0, 6, 25),  # (요일 월=0, 시, 분) KST 주 1회
    "home_redirect_means_logout": False,
}

if __name__ == "__main__":
    run_metric(CONFIG)
