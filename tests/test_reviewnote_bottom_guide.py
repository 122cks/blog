import importlib.util, os, sys, types
sys.modules.setdefault('requests', types.ModuleType('requests'))
spec = importlib.util.spec_from_file_location(
    'rn', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'reviewnote_to_sheet.py'))
r = importlib.util.module_from_spec(spec); spec.loader.exec_module(r)

bottom = """✓매장 방문 시 리뷰노트 체험단임을 사전 고지해 주세요!
1. '필수' 가이드 라인
- 제목에 '발산역고기집 + 삼정집 발산역 본점' 을 반드시 적어주세요!
- 움짤 및 음식 동영상 5초 이상 꼭 넣어주세요!
2. 업체 특징
- 취향대로 4부위씩 골라 먹는 한판
- 주차 가능
3. 운영 정보
- 영업시간은 상단에 작성 부탁드리며, 지도 태그 반드시 해주세요!"""

# 1) 중첩 객체 + 고정 키가 아닌 키에 HTML로 들어있는 경우
detail = {"campaign": {"store": {"introductionHtml":
    "<div>소개 문구</div><div>" + bottom.replace("\n", "<br>") +
    "</div><div>&lt;포스팅 가이드&gt;<br>- 사진 15장 이상</div>"}}}
g = r.extract_business_guide({}, detail)
assert r.has_bottom_guide(g), g
assert "업체 특징" in g and "운영 정보" in g and "사전 고지" in g, g
assert "사진 15장" not in g, g  # 포스팅 가이드와 섞지 않음
assert "소개 문구" not in g, g
print("nested html bottom ok")

# 2) 목록 응답에 시간 안내만 있고 하단 블록은 상세에만 있는 경우
c = {"scheduleInformation": "예약 필수, 방문 하루 전까지 전화 예약"}
assert not r.has_bottom_guide(r.extract_business_guide(c))
g2 = r.extract_business_guide(c, {"unknownKey": bottom})
assert g2.startswith("✓매장 방문"), g2
assert "예약 필수" in g2
print("detail-only bottom ok")

# 3) 하단 블록이 원래 없으면 빈 값(사유는 호출 쪽에서 구분)
assert r.extract_business_guide({"notice": "주차 가능"}, {"a": "소개"}) == "주차 가능"
assert r.extract_business_guide({}, {"a": "소개만 있음"}) == ""
assert r.GUIDE_ABSENT_REASON == "체험 가이드 미표시·미확인(상세에 없음)"
print("absent ok")

# 4) 후보 병합: 기존 부분 가이드 + 상세 하단 블록
merged = r.merge_guide_text("예약 필수", bottom)
assert merged.startswith("✓매장 방문") and "예약 필수" in merged
assert r.merge_guide_text(bottom, bottom) == bottom
print("merge ok")

# 5) 후보 상세 배분: 가이드 빈칸 후보가 같은 조건 풀 후보보다 앞
def cand(**kw):
    d = dict(status='후보', applicants=100, recruit=10,
             possibleTime='평일 18시', benefit='5만원',
             applyEndAt='2026-12-30', reviewEndAt='2027-01-05',
             businessGuide='가이드', text='')
    d.update(kw); return d
guide_blank, full = cand(businessGuide=''), cand()
order = sorted([full, guide_blank], key=r._main_detail_priority)
assert order[0] is guide_blank
print("priority ok")
print("ALL PASS")
