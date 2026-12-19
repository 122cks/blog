#!/usr/bin/env python3
"""티블 블로그 지표 수집 -> 체험단 시트 웹훅 전송.

마이데이터 존재는 2차 출처로만 확인돼 경로를 추측하지 않는다. TBLE_METRIC_URL 환경변수로 지표 페이지 주소를 받아야 하며 미설정 시 config_missing만 남긴다. Nuxt·토큰 인증 가능성이 있어 TBLE_AUTH가 토큰 형태면 Authorization, 쿠키 형태면 Cookie로 보낸다.
공통 규칙(주 1회 1회 조회, 타임아웃 연결15/응답90+30초 대기 1회 재시도,
403/429/406·제한·캡차 즉시 중단, 간격 8초, metricItems/detailItems/
parseStatus 전송)은 blog_metric_common.py 참고. 수동 검증은 TBLE_FORCE_RUN=1.
비밀값: TBLE_AUTH (값은 코드·로그에 남기지 않음)
"""
from blog_metric_common import run_metric

CONFIG = {
    "key": "tble",
    "platform": "티블",
    "auth_env": "TBLE_AUTH",
    "force_env": "TBLE_FORCE_RUN",
    "url_env": "TBLE_METRIC_URL",
    "default_url": "",
    "hosts": ['tble.kr', 'www.tble.kr'],
    "schedule_kst": (0, 6, 40),  # (요일 월=0, 시, 분) KST 주 1회
    "home_redirect_means_logout": False,
}

if __name__ == "__main__":
    run_metric(CONFIG)
