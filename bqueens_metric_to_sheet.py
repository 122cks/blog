#!/usr/bin/env python3
"""뷰티의여왕 블로그 지표 수집 -> 체험단 시트 웹훅 전송.

디너의여왕 통합 계정, 멤버십 등급을 수집한다. 비로그인 시 /mypage가 홈으로 리다이렉트되는 것이 확인돼 그 경우 인증 만료로 중단한다. 세션 쿠키 dq_sessions는 도메인이 달라 BQUEENS_AUTH에 bqueens.net 도메인 쿠키를 따로 넣어야 한다.
공통 규칙(주 1회 1회 조회, 타임아웃 연결15/응답90+30초 대기 1회 재시도,
403/429/406·제한·캡차 즉시 중단, 간격 8초, metricItems/detailItems/
parseStatus 전송)은 blog_metric_common.py 참고. 수동 검증은 BQUEENS_FORCE_RUN=1.
비밀값: BQUEENS_AUTH (값은 코드·로그에 남기지 않음)
"""
from blog_metric_common import run_metric

CONFIG = {
    "key": "bqueens",
    "platform": "뷰티의여왕",
    "auth_env": "BQUEENS_AUTH",
    "force_env": "BQUEENS_FORCE_RUN",
    "url_env": "BQUEENS_METRIC_URL",
    "default_url": "https://bqueens.net/mypage",
    "hosts": ['bqueens.net', 'www.bqueens.net'],
    "schedule_kst": (0, 6, 55),  # (요일 월=0, 시, 분) KST 주 1회
    "home_redirect_means_logout": True,
}

if __name__ == "__main__":
    run_metric(CONFIG)
