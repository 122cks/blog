/* 합성 테스트: 웹훅 포블로그 403 쿨다운 판정 + cooldown_skip 기록.
 * 실행: node tests/test_fourblog_cooldown.js (시트 접속 없음, 스텁 사용)
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(
  path.join(__dirname, '..', 'apps_script_parser_webhook.gs'), 'utf8');
const ctx = vm.createContext({ console });
vm.runInContext(code, ctx);

const diag = { status: 'restricted',
  text: '제한·캡차 신호: 지역 목록 HTTP 403 본문분류=일반오류페이지' };
const old = { status: 'restricted', text: '지역 목록 HTTP 403' };
const ok = { status: 'ok', text: '없음' };
const skip = { status: 'cooldown_skip', text: '403 쿨다운 스킵(접속 없음)' };
const decide = (entries) => ctx.parserCooldownDecision_(entries);

// 기록 없음·정상 -> 실행, 쿨다운 해제
assert.strictEqual(decide([]).action, 'run');
assert.strictEqual(decide([ok, diag, skip, diag]).streak, 0);
// 본문분류 진단 전 403만 -> 진단 1회 확인 허용
let d = decide([old, old, old]);
assert.strictEqual(d.action, 'run'); assert.strictEqual(d.streak, 0);
// 진단 후 첫 403 -> 다음 1회차 스킵
d = decide([diag, old, old]);
assert.deepStrictEqual([d.action, d.streak, d.skipIndex, d.skipTotal],
  ['skip', 1, 1, 1]);
// 1회차 스킵 뒤 -> 1회 확인
d = decide([skip, diag, old]);
assert.deepStrictEqual([d.action, d.streak], ['run', 1]);
// 확인에서도 403(연속 2회) -> 3회차 스킵
d = decide([diag, skip, diag, old]);
assert.deepStrictEqual([d.action, d.streak, d.skipIndex, d.skipTotal],
  ['skip', 2, 1, 3]);
d = decide([skip, diag, skip, diag]);
assert.deepStrictEqual([d.action, d.skipIndex, d.skipTotal], ['skip', 2, 3]);
d = decide([skip, skip, diag, skip, diag]);
assert.deepStrictEqual([d.action, d.skipIndex, d.skipTotal], ['skip', 3, 3]);
// 3회차 스킵 뒤 -> 1회 확인
d = decide([skip, skip, skip, diag, skip, diag]);
assert.deepStrictEqual([d.action, d.streak], ['run', 2]);
// 그래도 403(연속 3회) -> 7회차 스킵
d = decide([diag, skip, skip, skip, diag, skip, diag]);
assert.deepStrictEqual([d.action, d.streak, d.skipIndex, d.skipTotal],
  ['skip', 3, 1, 7]);
// 스킵 회차·실행 창 스킵 등 무관 행은 판정에서 제외
d = decide([{ status: 'skipped_window', text: '' }, diag]);
assert.strictEqual(d.action, 'skip');
// 마커 형식
assert.strictEqual(
  ctx.parserCooldownMarker_({ action: 'skip', streak: 2, skipIndex: 1, skipTotal: 3 }),
  'FOURBLOG_COOLDOWN:skip:streak=2:skip=1/3');
assert.strictEqual(
  ctx.parserCooldownMarker_({ action: 'run', streak: 1 }),
  'FOURBLOG_COOLDOWN:run:streak=1');

// --- 시트 스텁으로 stateQuery + cooldown_skip 기록 검증 ---
const HEADERS = ['조회 일시', '회차', '플랫폼', '접속 방법',
  '로그인 대조 결과', '후보 수', '이상 징조', '시도 주소(실패 시)', '비고'];
function stubSheet(rows) {
  return {
    rows, appended: [],
    getLastRow() { return this.rows.length; },
    getLastColumn() { return HEADERS.length; },
    getRange(r, c, nr, nc) {
      const self = this;
      return { getValues() {
        const out = [];
        for (let i = 0; i < (nr || 1); i++) {
          out.push((self.rows[r - 1 + i] || []).slice(c - 1, c - 1 + (nc || 1)));
        }
        return out;
      } };
    },
    appendRow(row) { this.appended.push(row); this.rows.push(row); },
  };
}
const logRows = [HEADERS,
  ['2026-12-24 06:30', '아침', '포블로그', 'GitHub Actions 파싱',
   '대조 불가(제한·캡차 신호로 중단)', 0,
   '제한·캡차 신호: 지역 목록 HTTP 403 본문분류=일반오류페이지',
   '', '파싱 status=restricted / 지역 목록 HTTP 403 본문분류=일반오류페이지']];
const sheet = stubSheet(logRows);
ctx.LockService = { getScriptLock: () => ({
  hasLock: () => false, tryLock: () => true, releaseLock: () => {} }) };
ctx.Utilities = { sleep: () => {},
  formatDate: (d, tz, fmt) => {
    const k = new Date(d.getTime() + 9 * 3600 * 1000); // KST
    const pad = (n) => String(n).padStart(2, '0');
    return fmt.replace('yyyy', k.getUTCFullYear())
      .replace('MM', pad(k.getUTCMonth() + 1))
      .replace('dd', pad(k.getUTCDate()))
      .replace('HH', pad(k.getUTCHours()))
      .replace('mm', pad(k.getUTCMinutes()))
      .replace('u', ((k.getUTCDay() + 6) % 7) + 1)
      .replace('H', k.getUTCHours());
  } };
ctx.SpreadsheetApp = { openById: () => ({
  getSheetByName: (name) => (name === '조회 기록' ? sheet : null) }) };

const res = ctx.handleParserPayload_(
  { stateQuery: { platform: '포블로그', kind: 'cooldown403' } });
assert.strictEqual(res.cooldownDecision.action, 'skip');
assert.strictEqual(res.cooldownDecision.streak, 1);
assert.ok(res.metricChanges.includes('FOURBLOG_COOLDOWN:skip:streak=1:skip=1/1'),
  JSON.stringify(res.metricChanges));
assert.strictEqual(sheet.appended.length, 0, 'stateQuery는 행을 만들지 않음');

// cooldown_skip parseStatus 기록
const res2 = ctx.handleParserPayload_({
  parseStatus: { platform: '포블로그', status: 'cooldown_skip',
    reason: '포블로그 403 쿨다운 스킵 1/1회차(연속 403 1회, 포블로그 접속 없음)',
    startedAt: '2026-12-24T15:30:00+09:00',
    finishedAt: '2026-12-24T15:30:05+09:00',
    counts: { detailCalls: 0, cooldownStreak: 1, cooldownSkipIndex: 1,
              cooldownSkipTotal: 1, appliedChecked: 0 } } });
assert.strictEqual(res2.parseStatusAppended, 1, JSON.stringify(res2));
const row = sheet.appended[0];
assert.ok(String(row[4]).includes('쿨다운 스킵'), row[4]);
assert.ok(String(row[6]).includes('쿨다운 스킵'), row[6]);
assert.ok(String(row[8]).includes('status=cooldown_skip'), row[8]);
assert.ok(String(row[8]).includes('쿨다운 연속403 1회 스킵 1/1회차'), row[8]);

// 스킵 기록 뒤 다음 판정은 1회 확인(run)
const res3 = ctx.handleParserPayload_(
  { stateQuery: { platform: '포블로그', kind: 'cooldown403' } });
assert.strictEqual(res3.cooldownDecision.action, 'run');
assert.strictEqual(res3.cooldownDecision.streak, 1);

console.log('all cooldown JS tests passed');
