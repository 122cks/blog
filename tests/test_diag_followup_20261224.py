#!/usr/bin/env python3
"""2026-12-24 진단 후속 합성 테스트.

- 츄블: js_login 신호가 어디야와 같은 auth_expired로 기록되는 코드 경로
  (mark_stop 호출) 존재, not_found로 남지 않음
- 오픈리뷰: _auth_diag가 최종 경로·HTTP 상태·로그인 신호 종류·
  쿠키 이름(값 제외)을 남기고, 분석쿠키만이면 표시
실행: python3 tests/test_diag_followup_20261224.py
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(cond, msg):
    if not cond:
        failures.append(msg)


def load(name):
    path = os.path.join(ROOT, f"{name}_to_sheet.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# 1) 츄블 status 표기 통일: 소스에 auth_expired 기록 경로 확인
src = open(os.path.join(ROOT, "chuble_to_sheet.py"), encoding="utf-8").read()
check('mark_stop("auth_expired",\n                      "신청 목록 후보가 로그인 화면'
      in src, "chuble js_login -> auth_expired mark_stop 없음")
check("로그인 요구 신호 -> 인증 만료로 보고 다른 경로를" not in src,
      "chuble 옛 not_found 경로 잔존")
chuble = load("chuble")
stub = "<script>alert('로그인 후 이용해 주세요');"
stub += "location.href='/member/login.php';</script>"
check(chuble._login_required_signal(stub) == "js_login",
      "chuble js_login 신호 판정 실패")

# 2) 오픈리뷰 진단 보강
openreview = load("openreview")


class FakeSession:
    headers = {"Cookie": "PHPSESSID=SECRETVALUE; _ga=GA1.1.123"}


openreview.LAST_FINAL_URL = "https://openreview.kr/main/m/page/mypage_member.php?token=SECRET"
openreview.LAST_HTTP_STATUS = 200
diag = openreview._auth_diag(FakeSession(), stub, [], ["/main/m/page/mypage_member.php"])
for token in ("최종=openreview.kr/main/m/page/mypage_member.php",
              "HTTP=200", "신호=js_login", "쿠키이름=PHPSESSID,_ga",
              "발견링크=/main/m/page/mypage_member.php"):
    check(token in diag, f"openreview diag에 {token} 없음: {diag}")
check("SECRET" not in diag, f"openreview diag에 비밀값 노출: {diag}")


class AnalyticsSession:
    headers = {"Cookie": "_fwb=SECRET; _ga=GA1.1.123"}


diag2 = openreview._auth_diag(AnalyticsSession(), "<html>로그인</html>", [])
check("(분석쿠키만)" in diag2, f"분석쿠키만 표시 없음: {diag2}")
check("SECRET" not in diag2, "분석쿠키 diag 비밀값 노출")

src2 = open(os.path.join(ROOT, "openreview_to_sheet.py"),
            encoding="utf-8").read()
check(src2.count("_auth_diag(session") >= 5,
      "openreview _auth_diag 연결 지점 부족")

if failures:
    print("FAIL")
    for f in failures:
        print("-", f)
    sys.exit(1)
print("OK diag followup tests passed")
