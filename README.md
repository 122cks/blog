# 네이버 메일 → 체험단 구글 시트 자동 동기화

## 1. 업로드 방법
압축을 푼 뒤 `naver_to_sheet.py` 파일과 `.github` 폴더를 **Private(비공개)** GitHub 저장소 최상단에 올립니다.
*(주의: Windows 탐색기에서 `.github` 폴더가 안 보이면 보기 → 숨긴 항목 체크)*

## 2. GitHub Secrets 등록
저장소 **Settings → Secrets and variables → Actions → New repository secret**에서 아래 3개를 추가합니다.
- `NAVER_ID`: 네이버 아이디 (`@naver.com` 제외)
- `NAVER_PW`: 네이버 비밀번호 (2단계 인증 사용 시 애플리케이션 비밀번호)
- `APPS_SCRIPT_WEBHOOK_URL`: 체험단 시트 Apps Script 웹 앱 배포 URL

## 3. 수동 테스트
저장소 상단 **Actions → Sync Naver Mail to Sheet → Run workflow** 클릭 후 로그를 확인합니다.
