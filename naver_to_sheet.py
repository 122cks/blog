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

# (검색 키워드, 시트에 기록할 플랫폼명)
PLATFORM_RULES = [
    ("리뷰노트", "리뷰노트"),
    ("강남맛집", "강남맛집"),
    ("디너의여왕", "디너의여왕"),
    ("레뷰", "레뷰"),
    ("포블로그", "포블로그"),
    ("미블", "미블"),
    ("가보자체험단", "가보자체험단"),
    ("가보자", "가보자체험단"),
    ("체험인", "체험인"),
    ("포포몬", "포포몬"),
    ("슈퍼멤버스", "슈퍼멤버스"),
    ("놀러와체험단", "놀러와체험단"),
    ("놀러와", "놀러와체험단"),
    ("체허미", "체허미"),
    ("체험뷰", "체험뷰"),
    ("데일리뷰", "데일리뷰"),
    ("캐시노트", "캐시노트"),
    ("구구다스", "구구다스"),
]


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


def main():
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

        if "선정" not in full_text and "당첨" not in full_text:
            continue

        platform = detect_platform(full_text)
        if not platform:
            continue

        store_name = extract_store_name(subject, body)
        deadline_m = re.search(
            r"(?:마감|등록기간|리뷰기간|작성기간)[^\d]*(\d{1,2}[./-]\d{1,2})", body
        )
        link_m = re.search(r"https?://[^\s"'<>]+", body)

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
            })

    mail.logout()

    if not items:
        print("신규 선정 메일 없음")
        return

    print(f"총 {len(items)}건 추출됨. 시트 웹훅 전송 중...")
    res = requests.post(WEBHOOK_URL, json={"items": items}, timeout=30)
    res.raise_for_status()
    print("시트 반영 결과:", res.text)


if __name__ == "__main__":
    main()
