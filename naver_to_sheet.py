import email
import html
import imaplib
import os
import re
from datetime import datetime, timedelta
from email.header import decode_header

import requests

NAVER_ID = os.environ["NAVER_ID"]
NAVER_PW = os.environ["NAVER_PW"]
WEBHOOK_URL = os.environ["APPS_SCRIPT_WEBHOOK_URL"]

# (검색 키워드, 시트에 기록할 플랫폼명) - 플랫폼_마스터 전체 반영 (100+ 플랫폼)
PLATFORM_RULES = [
    ("리뷰노트", "리뷰노트"),
    ("강남맛집", "강남맛집"),
    ("디너의여왕", "디너의여왕"),
    ("포블로그", "포블로그"),
    ("레뷰", "레뷰"),
    ("가보자체험단", "가보자체험단"),
    ("가보자", "가보자체험단"),
    ("포포몬", "포포몬"),
    ("놀러와체험단", "놀러와체험단"),
    ("놀러와", "놀러와체험단"),
    ("미블", "미블"),
    ("슈퍼멤버스", "슈퍼멤버스"),
    ("체허미", "체허미"),
    ("구구다스", "구구다스"),
    ("캐시노트", "캐시노트"),
    ("우리가게체험단", "우리가게체험단"),
    ("데일리뷰", "데일리뷰"),
    ("체험뷰", "체험뷰"),
    ("체험인", "체험인"),
    ("리뷰플레이스", "리뷰플레이스"),
    ("서울오빠", "서울오빠"),
    ("오마이블로그", "오마이블로그"),
    ("핫블", "핫블"),
    ("어디야", "어디야"),
    ("블덱스체험단", "블덱스체험단"),
    ("블덱스", "블덱스체험단"),
    ("리뷰조아", "리뷰조아"),
    ("모블", "모블"),
    ("찐리뷰체험단", "찐리뷰체험단"),
    ("찐리뷰", "찐리뷰체험단"),
    ("플레이체험단", "플레이체험단"),
    ("글로우픽", "글로우픽"),
    ("파블로체험단", "파블로체험단"),
    ("파블로", "파블로체험단"),
    ("츄블", "츄블"),
    ("대한민국어디", "대한민국어디"),
    ("마케팅셰프", "마케팅셰프"),
    ("셀러뷰", "셀러뷰"),
    ("픽미체험단", "픽미체험단"),
    ("클라우드리뷰", "클라우드리뷰"),
    ("크넥", "크넥"),
    ("오블리뷰", "오블리뷰"),
    ("글소문체험단", "글소문체험단"),
    ("글소문", "글소문체험단"),
    ("원블", "원블"),
    ("클립뷰", "클립뷰"),
    ("모두모여체험단", "모두모여체험단"),
    ("리뷰메이커", "리뷰메이커"),
    ("리얼리뷰", "리얼리뷰"),
    ("이음체험단", "이음체험단"),
    ("디노단체험단", "디노단체험단"),
    ("디노단", "디노단체험단"),
    ("르뷰", "르뷰"),
    ("찐체험단 블로그", "찐체험단 블로그"),
    ("찐체험단", "찐체험단 블로그"),
    ("후키", "후키"),
    ("리뷰웨이브", "리뷰웨이브"),
    ("엄마품체험단", "엄마품체험단"),
    ("펍스테이션", "펍스테이션"),
    ("아싸뷰", "아싸뷰"),
    ("트윙클체험단", "트윙클체험단"),
    ("스토리앤미디어", "스토리앤미디어"),
    ("리뷰통", "리뷰통"),
    ("라이프체험단", "라이프체험단"),
    ("리뷰어스", "리뷰어스"),
    ("리뷰의민족", "리뷰의민족"),
    ("감귤체험단", "감귤체험단"),
    ("체험단닷컴", "체험단닷컴"),
    ("인품사", "인품사"),
    ("마블체험단", "마블체험단"),
    ("한달살러", "한달살러"),
    ("웨이워즈", "웨이워즈"),
    ("리뷰천국", "리뷰천국"),
    ("잠자리체험단", "잠자리체험단"),
    ("파우더룸 체험단", "파우더룸 체험단"),
    ("파우더룸", "파우더룸 체험단"),
    ("여기앤다있어", "여기앤다있어"),
    ("크리플래닛", "크리플래닛"),
    ("투잡커넥트", "투잡커넥트"),
    ("꾸러기체험단", "꾸러기체험단"),
    ("메타체험단", "메타체험단"),
    ("리우체험단", "리우체험단"),
    ("블로그주민센터", "블로그주민센터"),
    ("블로그119", "블로그119"),
    ("와이리", "와이리"),
    ("마녀체험단", "마녀체험단"),
    ("리뷰365", "리뷰365"),
    ("다나와 이벤트", "다나와 이벤트"),
    ("공팔리터", "공팔리터"),
    ("리뷰진", "리뷰진"),
    ("소셜라우더", "소셜라우더"),
    ("원스타체험단", "원스타체험단"),
    ("시원뷰", "시원뷰"),
    ("파인앳플", "파인앳플"),
    ("레용블로그", "레용블로그"),
    ("위리뷰", "위리뷰"),
    ("로그통", "로그통"),
    ("스타일씨", "스타일씨"),
    ("리뷰쉐어", "리뷰쉐어"),
    ("블로그랩", "블로그랩"),
    ("리워딩스", "리워딩스"),
    ("리뷰에이블", "리뷰에이블"),
    ("똑똑체험단", "똑똑체험단"),
    ("크랜베리 마케팅 카페", "크랜베리 마케팅 카페"),
    ("택배의여왕", "택배의여왕"),
    ("링블", "링블"),
    ("모두의체험단", "모두의체험단"),
    ("태그바이", "태그바이"),
    ("리뷰원정대", "리뷰원정대"),
    ("브랜드커넥트", "브랜드커넥트"),
    ("티블", "티블"),
    ("라미라미", "라미라미"),
    ("리뷰돌격대", "리뷰돌격대"),
    ("체리뷰", "체리뷰"),
]

PHONE_REGEX = re.compile(
    r"(?:010|011|016|017|018|019|02|031|032|033|041|042|043|044|051|052|053|054|055|061|062|063|064|070|050\d)[-\s.)]?\d{3,4}[-\s.]?\d{4}"
)


def decode_mime(value):
    if not value:
        return ""
    parts = decode_header(value)
    result = []
    for text, enc in parts:
        if isinstance(text, bytes):
            result.append(text.decode(enc or "utf-8", errors="ignore"))
        else:
            result.append(text)
    return "".join(result)


def strip_html(raw_html):
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p>|</div>|</tr>|</li>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]+", " ", text).strip()


def get_body(msg):
    plain_parts = []
    html_parts = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if "attachment" in disp.lower():
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="ignore")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="ignore")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        return "\n".join(plain_parts)
    if html_parts:
        return strip_html("\n".join(html_parts))
    return ""


def detect_platform(text):
    for keyword, canonical_name in PLATFORM_RULES:
        if keyword in text:
            return canonical_name
    return None


def extract_store_name(subject, body):
    cleaned = re.sub(r"\[.*?\]", "", subject)
    cleaned = re.sub(
        r"(체험단|캠페인|선정|당첨|안내|축하합니다|축하드립니다|되셨습니다|되었습니다|알림)",
        "",
        cleaned,
    ).strip(" -:|!~")
    if len(cleaned) >= 2:
        return cleaned

    m = re.search(r"(?:캠페인명|업체명|체험단명|매장명)\s*[:：]\s*(.+)", body)
    return m.group(1).strip() if m else ""


def extract_contact(body):
    labeled = re.search(r"(?:연락처|전화번호|예약번호|문의처|핸드폰)\s*[:：]?\s*([0-9\-().\s]{9,18})", body)
    if labeled:
        m = PHONE_REGEX.search(labeled.group(1))
        if m:
            return re.sub(r"\s+", "", m.group(0))
    m = PHONE_REGEX.search(body)
    return re.sub(r"\s+", "", m.group(0)) if m else ""


def send_tick():
    """새 선정 메일이 없어도 시트를 깨워 '알짜 자동'을 다시 계산하게 한다.

    30분마다 도는 이 파서가 시계 역할을 한다. 조회 회차가 못 돌았으면 시트가
    보고 초안을 대신 쓴다. 실패해도 메일 확인 자체는 성공으로 끝낸다.
    """
    try:
        res = requests.post(WEBHOOK_URL, json={"gemTick": True}, timeout=120)
        res.raise_for_status()
        print("알짜 자동 다시 계산:", res.text[:300])
    except (requests.RequestException, ValueError) as e:
        print("알짜 자동 신호 실패:", type(e).__name__)


def main():
    try:
        collect_mail()
    finally:
        # 메일 로그인이 실패한 날에도 시트 신호는 보낸다.
        send_tick()


def collect_mail():
    mail = imaplib.IMAP4_SSL("imap.naver.com", 993)
    mail.login(NAVER_ID, NAVER_PW)
    mail.select("INBOX")

    since_date = (datetime.now() - timedelta(days=3)).strftime("%d-%b-%Y")
    _, data = mail.search(None, f'(SINCE "{since_date}")')
    mail_ids = data[0].split()

    items = []
    for mid in mail_ids:
        _, msg_data = mail.fetch(mid, "(RFC822)")
        raw_email = msg_data[0][1]
        msg = email.message_from_bytes(raw_email)

        subject = decode_mime(msg.get("Subject"))
        sender = decode_mime(msg.get("From"))
        body = get_body(msg)
        full_text = f"{sender}\n{subject}\n{body}"

        if any(k in subject for k in ("비밀번호 재설정", "비밀번호 찾기", "인증번호", "회원가입", "가입을 환영")):
            continue

        if "선정" not in full_text and "당첨" not in full_text:
            continue

        platform = detect_platform(full_text)
        if not platform:
            continue

        store_name = extract_store_name(subject, body)
        deadline_m = re.search(
            r"(?:마감|등록기간|리뷰기간|작성기간)[^\d]*(\d{1,2}[./-]\d{1,2})", body
        )
        link_m = re.search(r'https?://[^\s"<>]+', body)
        contact = extract_contact(body)
        if store_name:
            items.append({
                "targetSheet": "릴스 체험단" if "릴스" in full_text else "블로그 체험단",
                "platform": platform,
                "region": "",
                "storeName": store_name,
                "deadline": deadline_m.group(1) if deadline_m else "",
                "availableTime": "",
                "benefit": "",
                "note": "체험중",
                "link": link_m.group(0) if link_m else "",
                "contact": contact,
            })

    mail.logout()

    if not items:
        print("신규 선정 메일 없음")
        return

    print(f"총 {len(items)}건 추출됨. 시트 웹훅 전송 중...")
    res = requests.post(WEBHOOK_URL, json={"items": items}, timeout=60)
    res.raise_for_status()
    print("시트 반영 결과:", res.text)


if __name__ == "__main__":
    main()
