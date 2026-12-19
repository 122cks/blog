#!/usr/bin/env python3
"""오마이블로그 블로그 지표 수집 -> 체험단 시트 웹훅 전송.

지수 0~100+7단계 등급, 하루 3회 제한이라 주 1회(월요일 06:10 KST) 1회만 조회해 하루 1회 이하를 지킨다. 분석 API 주소는 확인 불가라 확인된 blog_score 페이지에서만 추출을 시도한다. PHPSESSID 쿠키를 OHMYBLOG_AUTH로 받는다.
공통 규칙(주 1회 1회 조회, 타임아웃 연결15/응답90+30초 대기 1회 재시도,
403/429/406·제한·캡차 즉시 중단, 간격 8초, metricItems/detailItems/
parseStatus 전송)은 blog_metric_common.py 참고. 수동 검증은 OHMYBLOG_FORCE_RUN=1.
비밀값: OHMYBLOG_AUTH (값은 코드·로그에 남기지 않음)
"""
from blog_metric_common import run_metric

CONFIG = {
    "key": "ohmyblog",
    "platform": "오마이블로그",
    "auth_env": "OHMYBLOG_AUTH",
    "force_env": "OHMYBLOG_FORCE_RUN",
    "url_env": "OHMYBLOG_METRIC_URL",
    "default_url": "https://www.ohmyblog.co.kr/user/blog_score",
    "hosts": ['www.ohmyblog.co.kr', 'ohmyblog.co.kr'],
    "schedule_kst": (0, 6, 10),  # (요일 월=0, 시, 분) KST 주 1회
    "home_redirect_means_logout": False,
}

if __name__ == "__main__":
    run_metric(CONFIG)
