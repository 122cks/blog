'use strict';

// 앱스크립트 웹훅의 리뷰노트 수집 범위 2차 방어 테스트.
// 라이브 시트·플랫폼 접속 없이 합성 행만 사용한다.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function pad(n) { return String(n).padStart(2, '0'); }
const ctx = {
  console,
  Utilities: {
    formatDate(date, _tz, pattern) {
      if (pattern === 'yyyy-MM-dd') {
        return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
      }
      if (pattern === 'yyyy-MM-dd HH:mm') {
        return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
      }
      if (pattern === 'HH:mm') return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
      if (pattern === 'u') return String(((date.getDay() + 6) % 7) + 1);
      if (pattern === 'H') return String(date.getHours());
      throw new Error(`unsupported pattern ${pattern}`);
    },
    sleep() {}
  },
  SpreadsheetApp: {},
  LockService: {},
  Logger: { log() {} }
};
vm.createContext(ctx);
vm.runInContext(
  fs.readFileSync(path.join(__dirname, '..', 'apps_script_parser_webhook.gs'), 'utf8'),
  ctx
);

function makeLogSheet() {
  const headers = ['조회 일시', '회차', '플랫폼', '접속 방법',
    '로그인 대조 결과', '후보 수', '이상 징조', '시도 주소(실패 시)', '비고'];
  const data = [headers.slice()];
  return {
    data,
    headers,
    getLastRow() { return data.length; },
    getLastColumn() { return headers.length; },
    getRange(row, col, rows, cols) {
      return {
        getValues() {
          return Array.from({length: rows}, (_, i) =>
            Array.from({length: cols}, (_, j) =>
              (data[row - 1 + i] || [])[col - 1 + j] || ''));
        }
      };
    },
    appendRow(row) { data.push(row.slice()); }
  };
}

function appendStatus(status, counts, reason = '') {
  const sheet = makeLogSheet();
  const ss = { getSheetByName(name) {
    return name === '조회 기록' ? sheet : null;
  }};
  ctx.appendParserStatus_(ss, {
    platform: '리뷰노트',
    status,
    reason,
    startedAt: '2026-12-21T05:45:00+09:00',
    finishedAt: '2026-12-21T05:46:00+09:00',
    counts
  }, {candidateAdded: 0, candidateUpdated: 0, candidateSkipped: 0});
  const row = sheet.data[1];
  return Object.fromEntries(sheet.headers.map((h, i) => [h, row[i]]));
}

// 옛 파서처럼 스캔 건수를 안 보내면 ok로 남지 않는다.
let row = appendStatus('ok', {applied: 1, candidates: 0});
assert.match(row['이상 징조'], /수집 범위 경고/);
assert.match(row['비고'], /후보 스캔 건수 미기록/);
assert.match(row['로그인 대조 결과'], /신청 1건 대조/);

// limit 누락 회귀(16+16=32건)도 경고로 바뀐다.
row = appendStatus('ok', {
  applied: 1, candidates: 1, candidateMain: 1,
  candidateScanned: 32, candidatePage0Size: 16, candidatePage1Size: 16
});
assert.match(row['이상 징조'], /수집 범위 축소 의심/);
assert.match(row['비고'], /후보 스캔 32건\(페이지 16\+16\)/);
assert.strictEqual(row['후보 수'], 1);

// 정상 범위는 ok를 유지하고 스캔 범위를 기록한다.
row = appendStatus('ok', {
  applied: 1, candidates: 3, candidateMain: 1,
  candidateRecommendation: 2, candidateApplicants400: 1,
  candidateScanned: 96, candidatePage0Size: 96, candidatePage1Size: 0,
  candidateIncludedRegionScanned: 8
});
assert.strictEqual(row['이상 징조'], '없음');
assert.strictEqual(row['후보 수'], 1);
assert.match(row['비고'], /후보 스캔 96건\(페이지 96\+0\), 포함지역 8건/);
assert.match(row['비고'], /신청400\+ 1건/);

// 수도권 신청 400명 이상은 경쟁률이 낮아도 조건밖 추천이다.
const headers = ['플랫폼', '업체명', '지역', '제공', '신청자수', '모집인원',
  '경쟁률', '체험시간', '신청 마감', '리뷰 마감', '링크', '신청 상태',
  '링크·시간 확보 여부', '실패 원인', '마지막 확인 회차', '캠페인ID',
  '가능 요일', '불가 요일', '연락처', '체험 가이드', '키워드',
  '신청목록 대조', '출처', '확인 일시', '추천 여부', '보완 필요',
  '만료 여부', '날짜 확인', '추천 사유'];
const col = Object.fromEntries(headers.map((h, i) => [h, i]));
const candidateRow = new Array(headers.length).fill('');
candidateRow[col['플랫폼']] = '리뷰노트';
candidateRow[col['업체명']] = '수도권 신청400';
candidateRow[col['지역']] = '서울 마포구';
candidateRow[col['제공']] = '테스트 제공';
candidateRow[col['신청자수']] = 400;
candidateRow[col['모집인원']] = 100;
candidateRow[col['경쟁률']] = '4.0:1';
candidateRow[col['체험시간']] = '확인 불가';
candidateRow[col['신청 마감']] = '2099-12-31';
candidateRow[col['리뷰 마감']] = '2100-01-15';
candidateRow[col['링크']] = 'https://www.reviewnote.co.kr/campaigns/1';
candidateRow[col['신청 상태']] = '미신청';
candidateRow[col['신청목록 대조']] = '대조 완료';
ctx.parserRecomputeCandidateDerived_(
  candidateRow, col, '추천(신청 400명 이상)');
assert.strictEqual(candidateRow[col['추천 여부']], '조건밖 추천');
assert.match(candidateRow[col['추천 사유']], /신청 400명 이상/);

// 선정/신청 목록 상한 도달도 ok로 숨기지 않고 스캔 범위를 기록한다.
row = appendStatus('ok', {
  applied: 10, selected: 10, candidates: 3, candidateMain: 1,
  candidateScanned: 96, candidatePage0Size: 96, candidatePage1Size: 0,
  selectedScanned: 100, selectedPage0Size: 50, selectedPage1Size: 50,
  selectedTruncated: 1,
  appliedScanned: 100, appliedPage0Size: 50, appliedPage1Size: 50,
  appliedTruncated: 1
});
assert.match(row['이상 징조'], /선정 목록 수집 상한 도달/);
assert.match(row['이상 징조'], /신청 목록 수집 상한 도달/);
assert.match(row['비고'], /선정 스캔 100건\(페이지 50\+50\), 신청 스캔 100건\(페이지 50\+50\)/);

console.log('apps script coverage guard: 5 passed');
