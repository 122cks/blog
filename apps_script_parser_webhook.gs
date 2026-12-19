/**
 * 체험단 파서 candidateItems / parseStatus 처리 (2026-12-20 추가)
 *
 * 붙이는 방법:
 * 1) 이 파일 전체를 앱스크립트 프로젝트에 새 파일(parserWebhook.gs)로 붙여넣는다.
 * 2) 기존 doPost 안에서 payload를 객체(data 등)로 파싱한 뒤,
 *    응답을 return 하기 직전에 아래 한 줄을 넣는다.
 *
 *      var parserResult = handleParserPayload_(data);
 *
 *    변수명이 data가 아니면 실제 payload 객체 변수명으로 바꾼다.
 * 3) 기존 응답 객체(result 등)에 반영 건수를 합친다.
 *
 *      result.candidateAdded = parserResult.candidateAdded;
 *      result.candidateUpdated = parserResult.candidateUpdated;
 *      result.candidateSkipped = parserResult.candidateSkipped;
 *      result.parseStatusAppended = parserResult.parseStatusAppended;
 *      result.metricAdded = parserResult.metricAdded;
 *      result.metricUpdated = parserResult.metricUpdated;
 *      result.metricUnchanged = parserResult.metricUnchanged;
 *      result.metricChanges = parserResult.metricChanges;
 *      result.metricIgnored = parserResult.metricIgnored;
 *      result.metricIgnoredCount = parserResult.metricIgnoredCount;
 *      result.detailAdded = parserResult.detailAdded;
 *      result.detailUpdated = parserResult.detailUpdated;
 *      result.detailUnchanged = parserResult.detailUnchanged;
 *      result.detailChanges = parserResult.detailChanges;
 *      result.detailIgnored = parserResult.detailIgnored;
 *      if (parserResult.parserError) result.parserError = parserResult.parserError;
 *
 * candidateItems/parseStatus가 없는 기존 payload(메일 파서 등)는
 * 시트에 접근하지 않고 0건 결과만 돌려주므로 기존 동작이 바뀌지 않는다.
 * 이 함수 안에서 오류가 나도 예외를 밖으로 던지지 않으므로
 * 기존 items/appliedItems 처리와 응답은 그대로 유지된다.
 */

var PARSER_SPREADSHEET_ID_ = '1Vm03UmrWKYahP4a6pQ1CXRUTgogfr4TTJMC-d1ZJnC0';
var PARSER_CANDIDATE_SHEET_ = '후보 상태';
var PARSER_LOG_SHEET_ = '조회 기록';
var PARSER_METRIC_SHEET_ = '블로그 지표';
// 기존 15열 뒤에 새 열을 append한다(기존 열 순서·데이터는 건드리지 않음).
var PARSER_METRIC_HEADERS_ = ['날짜','플랫폼','등급','로컬 상위%','전체 상위%','노출점수','방문자','이웃수','총점','블지수','일방문자','변동','비고','확인 일시','출처 링크',
  '지수','상위%','멤버십점수','총방문자','포스팅수','순위','지표기준'];
var PARSER_METRIC_DETAIL_SHEET_ = '블로그 지표 상세';
var PARSER_METRIC_DETAIL_HEADERS_ = ['날짜','플랫폼','항목명','값','단위','변동','비고','확인 일시','출처 링크'];
var PARSER_TZ_ = 'Asia/Seoul';

// 지표 필드: [시트 열 이름, payload 키, 낮을수록 좋아지는 지표인지]
// 지수·멤버십점수·총방문자·포스팅수는 높을수록, 상위%·순위는 낮을수록 좋아진 것이다.
// 지표기준(periodLabel)은 문자열이라 변동 판정에서 제외하고 따로 다룬다.
var PARSER_METRIC_FIELDS_ = [
  ['등급', 'grade', false], ['로컬 상위%', 'localPercentile', true],
  ['전체 상위%', 'overallPercentile', true], ['노출점수', 'exposureScore', false],
  ['방문자', 'visitors', false], ['이웃수', 'neighbors', false],
  ['총점', 'totalScore', false], ['블지수', 'blogIndex', false],
  ['일방문자', 'dailyVisitors', false],
  ['지수', 'indexScore', false], ['상위%', 'percentile', true],
  ['멤버십점수', 'membershipScore', false], ['총방문자', 'totalVisitors', false],
  ['포스팅수', 'postCount', false], ['순위', 'rank', true]
];

// 블로그 지표를 기록하는 플랫폼 표준명 화이트리스트와 별칭.
// 목록 밖 플랫폼은 거부하고 metricIgnored에 사유를 남긴다.
var PARSER_METRIC_PLATFORMS_ = [
  '디너의여왕', '리뷰노트', '포포몬', '포블로그', '체험인', '오마이블로그',
  '파블로체험단', '티블', '뷰티의여왕', '레뷰', '리뷰플레이스', '슈퍼멤버스'
];
var PARSER_METRIC_PLATFORM_ALIASES_ = {
  '디너의여왕': '디너의여왕', '디너퀸': '디너의여왕', 'dinnerqueen': '디너의여왕',
  '리뷰노트': '리뷰노트', 'reviewnote': '리뷰노트',
  '포포몬': '포포몬', 'popomon': '포포몬',
  '포블로그': '포블로그', 'fourblog': '포블로그', '4blog': '포블로그',
  '체험인': '체험인', 'cheheomin': '체험인',
  '오마이블로그': '오마이블로그', 'ohmyblog': '오마이블로그',
  '파블로체험단': '파블로체험단', '파블로': '파블로체험단', 'pablo': '파블로체험단',
  '티블': '티블', 'tble': '티블',
  '뷰티의여왕': '뷰티의여왕',
  '레뷰': '레뷰', 'revu': '레뷰',
  '리뷰플레이스': '리뷰플레이스', 'reviewplace': '리뷰플레이스',
  '슈퍼멤버스': '슈퍼멤버스', 'supermembers': '슈퍼멤버스'
};

// 공백 제거·소문자화한 이름으로 표준명을 찾는다. 목록 밖이면 ''.
function parserMetricPlatform_(v) {
  var key = parserText_(v).replace(/\s+/g, '').toLowerCase();
  return PARSER_METRIC_PLATFORM_ALIASES_[key] || '';
}

// '후보 상태'에 없으면 뒤쪽에 자동 추가하는 열 (기존 A~O 열은 건드리지 않음)
var PARSER_CANDIDATE_EXTRA_HEADERS_ = [
  '캠페인ID', '가능 요일', '불가 요일', '연락처', '체험 가이드',
  '키워드', '신청목록 대조', '출처', '확인 일시'
];

function handleParserPayload_(data) {
  var result = {
    candidateAdded: 0,
    candidateUpdated: 0,
    candidateSkipped: 0,
    parseStatusAppended: 0,
    parseStatusDuplicate: 0,
    metricAdded: 0,
    metricUpdated: 0,
    metricUnchanged: 0,
    metricChanges: [],
    metricIgnored: [],
    metricIgnoredCount: 0,
    detailAdded: 0,
    detailUpdated: 0,
    detailUnchanged: 0,
    detailChanges: [],
    detailIgnored: [],
    parserError: ''
  };
  if (!data || typeof data !== 'object') return result;

  var hasCandidates = Array.isArray(data.candidateItems);
  var hasStatus = !!(data.parseStatus && typeof data.parseStatus === 'object');
  var hasMetrics = Array.isArray(data.metricItems) && data.metricItems.length > 0;
  var hasDetails = Array.isArray(data.detailItems) && data.detailItems.length > 0;
  if (!hasCandidates && !hasStatus && !hasMetrics && !hasDetails) return result;

  var lock = null;
  try {
    lock = LockService.getScriptLock();
    if (!lock.tryLock(10000)) lock = null; // 못 잡아도 처리는 계속한다
  } catch (e) {
    lock = null;
  }

  try {
    var ss = SpreadsheetApp.openById(PARSER_SPREADSHEET_ID_);
    if (hasCandidates && data.candidateItems.length) {
      var c = upsertParserCandidates_(ss, data.candidateItems);
      result.candidateAdded = c.added;
      result.candidateUpdated = c.updated;
      result.candidateSkipped = c.skipped;
    }
    if (hasMetrics || hasDetails) {
      var m = upsertParserMetrics_(ss,
        hasMetrics ? data.metricItems : [],
        hasDetails ? data.detailItems : []);
      result.metricAdded = m.added;
      result.metricUpdated = m.updated;
      result.metricUnchanged = m.unchanged;
      result.metricChanges = m.changes;
      result.metricIgnored = m.ignored;
      result.metricIgnoredCount = m.ignored.length;
      result.detailAdded = m.detailAdded;
      result.detailUpdated = m.detailUpdated;
      result.detailUnchanged = m.detailUnchanged;
      result.detailChanges = m.detailChanges;
      result.detailIgnored = m.detailIgnored;
    }
    if (hasStatus) {
      var p = appendParserStatus_(ss, data.parseStatus, result);
      result.parseStatusAppended = p.appended;
      result.parseStatusDuplicate = p.duplicate;
    }
  } catch (err) {
    // 기존 웹훅 응답을 깨지 않도록 오류는 응답 필드로만 알린다.
    result.parserError = String(err && err.message ? err.message : err).slice(0, 300);
  } finally {
    if (lock) {
      try { lock.releaseLock(); } catch (e) {}
    }
  }
  return result;
}

/* ---------------- candidateItems -> '후보 상태' upsert ---------------- */

function upsertParserCandidates_(ss, items) {
  var sheet = ss.getSheetByName(PARSER_CANDIDATE_SHEET_);
  if (!sheet) throw new Error("'후보 상태' 탭이 없습니다.");

  var headers = parserEnsureHeaders_(sheet, PARSER_CANDIDATE_EXTRA_HEADERS_);
  var col = parserHeaderMap_(headers);
  var width = headers.length;

  var lastRow = sheet.getLastRow();
  var rows = lastRow >= 2
    ? sheet.getRange(2, 1, lastRow - 1, width).getValues()
    : [];

  // 기존 행 인덱스: 플랫폼+캠페인ID, 플랫폼+링크(정규화), 링크 속 숫자 ID
  var index = {};
  rows.forEach(function (row, i) {
    parserRowKeys_(row, col).forEach(function (key) {
      if (!(key in index)) index[key] = i;
    });
  });

  var added = 0, updated = 0, skipped = 0;
  var appends = [];
  var seenInPayload = {};

  items.forEach(function (item) {
    if (!item || typeof item !== 'object') { skipped++; return; }
    var platform = parserText_(item.platform);
    var campaignId = parserText_(item.campaignId);
    var link = parserText_(item.link);
    if (!platform || (!campaignId && !link)) { skipped++; return; }

    var keys = parserItemKeys_(platform, campaignId, link);
    // 같은 payload 안 중복은 첫 건만 반영한다.
    if (keys.some(function (key) { return key in seenInPayload; })) {
      skipped++;
      return;
    }
    keys.forEach(function (key) { seenInPayload[key] = true; });

    var rowIdx = -1;
    for (var k = 0; k < keys.length; k++) {
      if (keys[k] in index) { rowIdx = index[keys[k]]; break; }
    }

    if (rowIdx >= 0) {
      var changed = parserMergeCandidateRow_(rows[rowIdx], col, item);
      if (changed.length) {
        // 바뀐 셀만 써서 기존 수식·서식을 최대한 보존한다.
        changed.forEach(function (cIdx) {
          sheet.getRange(rowIdx + 2, cIdx + 1).setValue(rows[rowIdx][cIdx]);
        });
      }
      updated++;
    } else {
      var newRow = new Array(width).fill('');
      parserMergeCandidateRow_(newRow, col, item);
      appends.push(newRow);
      // 같은 payload 안 중복도 한 행으로 합친다.
      var virtualIdx = rows.length + appends.length - 1;
      rows.push(newRow);
      keys.forEach(function (key) { index[key] = virtualIdx; });
      added++;
    }
  });

  if (appends.length) {
    sheet.getRange(lastRow + 1, 1, appends.length, width).setValues(appends);
  }
  return { added: added, updated: updated, skipped: skipped };
}

// item 값을 row에 병합하고 바뀐 열 인덱스 목록을 돌려준다.
// 빈 값으로는 기존 값을 지우지 않는다(한 번 가져온 정보는 유지).
function parserMergeCandidateRow_(row, col, item) {
  var changed = [];
  function set(header, value) {
    if (!(header in col)) return;
    if (value === '' || value === null || value === undefined) return;
    var i = col[header];
    if (String(row[i]) !== String(value)) {
      row[i] = value;
      if (changed.indexOf(i) < 0) changed.push(i);
    }
  }

  var applicants = parserNumber_(item.applicants);
  var recruit = parserNumber_(item.recruit);
  var ratio = parserNumber_(item.competitionRatio);
  if (ratio === '' && applicants !== '' && recruit) {
    ratio = Math.round((applicants / recruit) * 10) / 10;
  }

  set('플랫폼', parserText_(item.platform));
  set('업체명', parserText_(item.storeName));
  set('지역', parserText_(item.region));
  set('제공', parserText_(item.benefit));
  set('신청자수', applicants);
  set('모집인원', recruit);
  set('경쟁률', ratio === '' ? '' : Number(ratio).toFixed(1) + ':1');
  set('체험시간', parserText_(item.possibleTime));
  set('신청 마감', parserDateOnly_(item.applyEndAt));
  set('리뷰 마감', parserDateOnly_(item.reviewEndAt));
  set('링크', parserText_(item.link));
  set('캠페인ID', parserText_(item.campaignId));
  set('가능 요일', parserText_(item.possibleDays));
  set('불가 요일', parserText_(item.impossibleDays));
  set('연락처', parserText_(item.contact));
  set('체험 가이드', parserText_(item.businessGuide));
  set('키워드', parserText_(item.keywords));
  set('출처', parserText_(item.source) || 'parser');
  set('확인 일시', parserText_(item.checkedAt));

  // 신청 상태: 파서 status '후보' + 대조 완료 = 미신청
  var status = parserText_(item.status);
  var appliedChecked = item.appliedChecked !== false;
  set('신청목록 대조', appliedChecked ? '대조 완료' : '확인 불가');
  if (status && status !== '후보') {
    set('신청 상태', status);
  } else if (!appliedChecked) {
    set('신청 상태', '신청목록 확인불가');
  } else {
    set('신청 상태', '미신청');
  }

  // 링크·시간 확보 여부와 실패 원인은 병합된 최종 행 기준으로 다시 계산
  var finalLink = '링크' in col ? parserText_(row[col['링크']]) : '';
  var finalTime = '체험시간' in col ? parserText_(row[col['체험시간']]) : '';
  var hasLink = !!finalLink && finalLink.indexOf('http') === 0;
  var hasTime = !!finalTime && finalTime !== '확인 불가' && finalTime !== '미확인';
  set('링크·시간 확보 여부',
    (hasLink ? '링크 확보' : '링크 미확보') + ', ' +
    (hasTime ? '시간 확보' : '시간 미확보'));
  var failures = [];
  if (!hasLink) failures.push('링크 미확보');
  if (!hasTime) failures.push('시간 미확인');
  // 실패 원인은 비워야 할 때도 있어 set()을 거치지 않고 직접 반영한다.
  if ('실패 원인' in col) {
    var fi = col['실패 원인'];
    var failureText = failures.join(', ');
    if (String(row[fi]) !== failureText) {
      row[fi] = failureText;
      if (changed.indexOf(fi) < 0) changed.push(fi);
    }
  }

  set('마지막 확인 회차', parserRoundLabel_(item.checkedAt));
  return changed;
}

function parserItemKeys_(platform, campaignId, link) {
  var keys = [];
  if (campaignId) keys.push(platform + '|id:' + campaignId);
  if (link) {
    keys.push(platform + '|link:' + parserNormalizeLink_(link));
    var idFromLink = parserIdFromLink_(link);
    if (idFromLink) keys.push(platform + '|id:' + idFromLink);
  }
  return keys;
}

function parserRowKeys_(row, col) {
  var platform = '플랫폼' in col ? parserText_(row[col['플랫폼']]) : '';
  if (!platform) return [];
  var campaignId = '캠페인ID' in col ? parserText_(row[col['캠페인ID']]) : '';
  var link = '링크' in col ? parserText_(row[col['링크']]) : '';
  return parserItemKeys_(platform, campaignId, link);
}

function parserNormalizeLink_(link) {
  var s = String(link).trim().toLowerCase();
  s = s.split('#')[0];
  // 추적용 쿼리(wtu_from 등)만 제거하고 의미 있는 쿼리는 남긴다.
  s = s.replace(/([?&])(wtu_from|utm_[^=&]+)=[^&]*/g, '$1')
       .replace(/\?&/, '?').replace(/[?&]$/, '');
  return s.replace(/\/$/, '');
}

function parserIdFromLink_(link) {
  var path = String(link).split('?')[0].replace(/\/$/, '');
  var m = path.match(/(\d{3,})$/);
  return m ? m[1] : '';
}


/* ---------------- metricItems -> '블로그 지표' 플랫폼별 기록 ----------------
 * 같은 플랫폼의 날짜 최대 행과 비교해 값이 바뀐 경우에만 새 행을 추가한다.
 * 같은 날짜 행(날짜 최대 행)이 있으면 그 행을 갱신한다. 변동 열에 이전 값 대비 변화를 적는다.
 *
 * metricItem 예:
 *   { platform: '파블로', date: '2026-12-20', indexScore: 82.5, percentile: 6,
 *     periodLabel: '최근 30일', note: '', checkedAt: '...', sourceUrl: '...',
 *     detailItems: [{ itemName: '채널 지수', value: 90, unit: '점' },
 *                   { itemName: '매너 지수', value: 88, unit: '점' }] }
 * detailItems는 metricItem 안(플랫폼·날짜·확인 일시·출처 링크 상속)이나
 * payload 최상위 detailItems([{ platform, itemName, value, unit, ... }])로 보낼 수 있고,
 * '블로그 지표 상세' 탭에 플랫폼+항목명 날짜 최대 행과 비교해 기록한다.
 * 상세 항목 방향을 알면 lowerIsBetter: true 또는 direction: 'lower'|'higher'를 함께 보낸다.
 *
 * 플랫폼은 표준명 화이트리스트(PARSER_METRIC_PLATFORMS_)만 받고 별칭은 표준명으로 바꾼다.
 * 목록 밖 플랫폼·미등록 지표 키·날짜 형식 오류는 버리되 metricIgnored에 사유를 남긴다.
 */
function upsertParserMetrics_(ss, items, topDetailItems) {
  var sheet = ss.getSheetByName(PARSER_METRIC_SHEET_);
  if (!sheet) {
    sheet = ss.insertSheet(PARSER_METRIC_SHEET_);
    sheet.getRange(1, 1, 1, PARSER_METRIC_HEADERS_.length)
      .setValues([PARSER_METRIC_HEADERS_]);
  }
  var headers = parserEnsureHeaders_(sheet, PARSER_METRIC_HEADERS_);
  var col = parserHeaderMap_(headers);
  var width = headers.length;
  var lastRow = sheet.getLastRow();
  var rows = lastRow >= 2 ? sheet.getRange(2, 1, lastRow - 1, width).getValues() : [];
  var fields = PARSER_METRIC_FIELDS_;
  var knownKeys = {
    platform: true, date: true, note: true, checkedAt: true,
    sourceUrl: true, detailItems: true, periodLabel: true
  };
  fields.forEach(function (f) { knownKeys[f[1]] = true; });

  var added = 0, updated = 0, unchanged = 0, changes = [], ignored = [];
  var detailQueue = [];   // { platform, date, parent, detail }
  var detailIgnored = [];

  function queueDetails(platform, date, parent, list) {
    if (!Array.isArray(list)) return;
    list.forEach(function (d) {
      detailQueue.push({ platform: platform, date: date, parent: parent, detail: d });
    });
  }

  (items || []).forEach(function (item) {
    if (!item || typeof item !== 'object') {
      ignored.push('metricItem 형식 오류(객체 아님) 거부');
      return;
    }
    var rawPlatform = parserText_(item.platform);
    var platform = parserMetricPlatform_(rawPlatform);
    if (!platform) {
      ignored.push('미등록 플랫폼 "' + (rawPlatform || '(없음)') + '" 거부');
      if (Array.isArray(item.detailItems)) {
        item.detailItems.forEach(function () {
          detailIgnored.push('미등록 플랫폼 "' + (rawPlatform || '(없음)') + '" 상세 거부');
        });
      }
      return;
    }

    // 미등록 지표 키는 조용히 버리지 않고 사유를 남긴다.
    var ignoredBefore = ignored.length;
    Object.keys(item).forEach(function (key) {
      var v = item[key];
      if (!(key in knownKeys) && v !== '' && v !== null && v !== undefined) {
        ignored.push(platform + ': 미등록 지표 키 "' + key + '" 무시');
      }
    });

    var date = '';
    if (item.date === '' || item.date === null || item.date === undefined) {
      date = Utilities.formatDate(new Date(), PARSER_TZ_, 'yyyy-MM-dd');
    } else {
      date = parserMetricDate_(item.date);
      if (!date) {
        ignored.push(platform + ': 날짜 형식 오류 "' + parserText_(item.date) + '" 거부');
        // 상세 항목은 자체 날짜가 있으면 살릴 수 있어 날짜 없이 큐에 넣는다.
        queueDetails(platform, '', item, item.detailItems);
        return;
      }
    }
    queueDetails(platform, date, item, item.detailItems);

    // 비교 기준: 같은 플랫폼 행 중 날짜가 가장 큰 행(동률이면 뒤쪽 행).
    var prevIdx = -1, prevDate = '';
    rows.forEach(function (row, i) {
      if (parserMetricPlatform_(row[col['플랫폼']]) !== platform) return;
      var rowDate = parserMetricDate_(row[col['날짜']]);
      if (prevIdx < 0 || rowDate >= prevDate) { prevIdx = i; prevDate = rowDate; }
    });
    var prev = prevIdx >= 0 ? rows[prevIdx] : null;

    var diffs = [];
    var values = {};   // 열 이름 -> 정규화된 새 값
    fields.forEach(function (f) {
      var v = item[f[1]];
      if (v === '' || v === null || v === undefined) return;
      var newVal = f[1] === 'grade' ? parserText_(v) : parserMetricNormalized_(v);
      values[f[0]] = newVal;
      if (!prev) return;
      var oldRaw = prev[col[f[0]]];
      if (oldRaw === '' || oldRaw === null || oldRaw === undefined) {
        diffs.push(f[0] + ' ' + newVal + ' (신규)');
        return;
      }
      var oldVal = f[1] === 'grade' ? parserText_(oldRaw) : parserMetricNormalized_(oldRaw);
      if (String(oldVal) !== String(newVal)) {
        var arrow = '';
        if (typeof oldVal === 'number' && typeof newVal === 'number') {
          // 상위%·순위는 낮아지는 게 좋아진 것, 나머지는 높아지는 게 좋아진 것
          var better = f[2] ? newVal < oldVal : newVal > oldVal;
          arrow = better ? ' ↑좋아짐' : ' ↓나빠짐';
        }
        diffs.push(f[0] + ' ' + oldVal + '→' + newVal + arrow);
      }
    });

    if (Object.keys(values).length === 0) {
      var hasDetails = Array.isArray(item.detailItems) && item.detailItems.length > 0;
      if (!hasDetails && ignored.length === ignoredBefore) {
        ignored.push(platform + ': 지표 값 없음');
      }
      return;
    }
    // 지표기준(periodLabel)만 바뀐 경우는 변동으로 치지 않는다.
    if (prev && diffs.length === 0) { unchanged++; return; }

    var changeText = !prev ? '첫 기록' : diffs.join(', ');
    var sameDate = !!(prev && prevDate === date);
    var row = new Array(width).fill('');
    function set(h, v) { if (h in col && v !== '' && v !== null && v !== undefined) row[col[h]] = v; }
    set('날짜', date);
    set('플랫폼', platform);
    fields.forEach(function (f) {
      var v = f[0] in values ? values[f[0]] : (prev ? prev[col[f[0]]] : '');
      set(f[0], v);
    });
    set('변동', changeText);
    // 같은 날짜 갱신 때는 빈 비고·확인 일시·출처 링크로 기존 값을 지우지 않는다.
    set('비고', parserText_(item.note) || (sameDate ? parserText_(prev[col['비고']]) : ''));
    set('확인 일시', parserText_(item.checkedAt) || (sameDate ? parserText_(prev[col['확인 일시']]) : ''));
    set('출처 링크', parserText_(item.sourceUrl) || (sameDate ? parserText_(prev[col['출처 링크']]) : ''));
    set('지표기준', parserText_(item.periodLabel) ||
      (prev ? parserText_(prev[col['지표기준']]) : ''));

    if (sameDate) {
      sheet.getRange(prevIdx + 2, 1, 1, width).setValues([row]);
      rows[prevIdx] = row;
      updated++;
    } else {
      sheet.appendRow(row);
      rows.push(row);
      added++;
    }
    changes.push(platform + ': ' + changeText);
  });

  // payload 최상위 detailItems
  (topDetailItems || []).forEach(function (d) {
    if (!d || typeof d !== 'object') {
      detailIgnored.push('detailItem 형식 오류(객체 아님) 거부');
      return;
    }
    var rawPlatform = parserText_(d.platform);
    var platform = parserMetricPlatform_(rawPlatform);
    if (!platform) {
      detailIgnored.push('미등록 플랫폼 "' + (rawPlatform || '(없음)') + '" 상세 거부');
      return;
    }
    detailQueue.push({ platform: platform, date: '', parent: null, detail: d });
  });

  var detail = upsertParserMetricDetails_(ss, detailQueue, detailIgnored);
  return {
    added: added, updated: updated, unchanged: unchanged,
    changes: changes, ignored: ignored,
    detailAdded: detail.added, detailUpdated: detail.updated,
    detailUnchanged: detail.unchanged, detailChanges: detail.changes,
    detailIgnored: detail.ignored
  };
}

/* detailItems -> '블로그 지표 상세' 플랫폼+항목명별 기록.
 * 비교 기준은 같은 플랫폼+항목명의 날짜 최대 행이고, 같은 날짜면 그 행을 갱신한다.
 * 값이 같으면(숫자 정규화 후) unchanged로 두고 행을 늘리지 않는다.
 */
function upsertParserMetricDetails_(ss, queue, ignored) {
  var result = { added: 0, updated: 0, unchanged: 0, changes: [], ignored: ignored };
  var entries = [];
  queue.forEach(function (q) {
    var d = q.detail;
    if (!d || typeof d !== 'object') {
      result.ignored.push(q.platform + ': 상세 항목 형식 오류(객체 아님) 거부');
      return;
    }
    var name = parserText_(d.itemName || d.name || d.label || d.title);
    if (!name || d.value === '' || d.value === null || d.value === undefined) {
      result.ignored.push(q.platform + ': 상세 항목명/값 없음 거부');
      return;
    }
    var parent = q.parent || {};
    var rawDate = (d.date === '' || d.date === null || d.date === undefined)
      ? q.date : d.date;
    var date = '';
    if (rawDate === '' || rawDate === null || rawDate === undefined) {
      date = Utilities.formatDate(new Date(), PARSER_TZ_, 'yyyy-MM-dd');
    } else {
      date = parserMetricDate_(rawDate);
      if (!date) {
        result.ignored.push(q.platform + ' ' + name +
          ': 날짜 형식 오류 "' + parserText_(rawDate) + '" 거부');
        return;
      }
    }
    entries.push({
      platform: q.platform,
      date: date,
      name: name,
      value: parserMetricNormalized_(d.value),
      unit: parserText_(d.unit),
      note: parserText_(d.note),
      checkedAt: parserText_(d.checkedAt) || parserText_(parent.checkedAt),
      sourceUrl: parserText_(d.sourceUrl) || parserText_(parent.sourceUrl),
      lowerIsBetter: d.lowerIsBetter === true || d.direction === 'lower'
        ? true
        : (d.lowerIsBetter === false || d.direction === 'higher' ? false : null)
    });
  });
  if (!entries.length) return result;

  var sheet = ss.getSheetByName(PARSER_METRIC_DETAIL_SHEET_);
  if (!sheet) {
    sheet = ss.insertSheet(PARSER_METRIC_DETAIL_SHEET_);
    sheet.getRange(1, 1, 1, PARSER_METRIC_DETAIL_HEADERS_.length)
      .setValues([PARSER_METRIC_DETAIL_HEADERS_]);
  }
  var headers = parserEnsureHeaders_(sheet, PARSER_METRIC_DETAIL_HEADERS_);
  var col = parserHeaderMap_(headers);
  var width = headers.length;
  var lastRow = sheet.getLastRow();
  var rows = lastRow >= 2 ? sheet.getRange(2, 1, lastRow - 1, width).getValues() : [];

  entries.forEach(function (e) {
    var prevIdx = -1, prevDate = '';
    rows.forEach(function (row, i) {
      if (parserMetricPlatform_(row[col['플랫폼']]) !== e.platform) return;
      if (parserText_(row[col['항목명']]) !== e.name) return;
      var rowDate = parserMetricDate_(row[col['날짜']]);
      if (prevIdx < 0 || rowDate >= prevDate) { prevIdx = i; prevDate = rowDate; }
    });
    var prev = prevIdx >= 0 ? rows[prevIdx] : null;
    var changeText = '';
    if (!prev) {
      changeText = '첫 기록';
    } else {
      var oldRaw = prev[col['값']];
      if (oldRaw === '' || oldRaw === null || oldRaw === undefined) {
        changeText = '값 ' + e.value + ' (신규)';
      } else {
        var oldVal = parserMetricNormalized_(oldRaw);
        if (String(oldVal) === String(e.value)) { result.unchanged++; return; }
        var arrow = '';
        if (e.lowerIsBetter !== null &&
            typeof oldVal === 'number' && typeof e.value === 'number') {
          var better = e.lowerIsBetter ? e.value < oldVal : e.value > oldVal;
          arrow = better ? ' ↑좋아짐' : ' ↓나빠짐';
        }
        changeText = '값 ' + oldVal + '→' + e.value + arrow;
      }
    }

    var sameDate = !!(prev && prevDate === e.date);
    var row = new Array(width).fill('');
    function set(h, v) { if (h in col && v !== '' && v !== null && v !== undefined) row[col[h]] = v; }
    set('날짜', e.date);
    set('플랫폼', e.platform);
    set('항목명', e.name);
    set('값', e.value);
    // 같은 날짜 갱신 때는 빈 단위·비고·확인 일시·출처 링크로 기존 값을 지우지 않는다.
    set('단위', e.unit || (sameDate ? parserText_(prev[col['단위']]) : ''));
    set('변동', changeText);
    set('비고', e.note || (sameDate ? parserText_(prev[col['비고']]) : ''));
    set('확인 일시', e.checkedAt || (sameDate ? parserText_(prev[col['확인 일시']]) : ''));
    set('출처 링크', e.sourceUrl || (sameDate ? parserText_(prev[col['출처 링크']]) : ''));

    if (sameDate) {
      sheet.getRange(prevIdx + 2, 1, 1, width).setValues([row]);
      rows[prevIdx] = row;
      result.updated++;
    } else {
      sheet.appendRow(row);
      rows.push(row);
      result.added++;
    }
    result.changes.push(e.platform + ' ' + e.name + ': ' + changeText);
  });
  return result;
}

// 숫자 정규화: 쉼표·%·점(점수 단위) 등을 떼고 숫자로 바꾼다.
// '1.073%', '551,310', '98.5점', '상위 6%', '907명' 같은 표기를 같은 숫자로 비교하기 위함.
// 숫자로 못 바꾸면 ''를 돌려준다.
function parserMetricNumber_(v) {
  if (typeof v === 'number') return isNaN(v) ? '' : v;
  var s = parserText_(v).replace(/,/g, '').replace(/\s+/g, '');
  if (!s) return '';
  s = s.replace(/^상위/, '')
       .replace(/%$/, '').replace(/점$/, '')
       .replace(/위$/, '').replace(/명$/, '').replace(/개$/, '');
  if (!/^-?\d+(\.\d+)?$/.test(s)) return '';
  var n = Number(s);
  return isNaN(n) ? '' : n;
}

// 비교·저장용 정규화: 숫자면 숫자, 아니면 다듬은 문자열 그대로.
function parserMetricNormalized_(v) {
  var n = parserMetricNumber_(v);
  return n !== '' ? n : parserText_(v);
}

// yyyy-MM-dd(뒤에 시각이 붙어도 됨)만 받고 실제 달력 날짜인지 검증한다.
// 시트 셀의 Date 값도 받는다. 형식이 틀리면 ''.
function parserMetricDate_(v) {
  if (v instanceof Date) {
    return isNaN(v.getTime())
      ? '' : Utilities.formatDate(v, PARSER_TZ_, 'yyyy-MM-dd');
  }
  var m = parserText_(v).match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$/);
  if (!m) return '';
  var year = Number(m[1]), month = Number(m[2]), day = Number(m[3]);
  if (month < 1 || month > 12 || day < 1) return '';
  var leap = (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
  var daysInMonth = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (day > daysInMonth[month - 1]) return '';
  return m[1] + '-' + m[2] + '-' + m[3];
}


/* ---------------- parseStatus -> '조회 기록' 1행 append ---------------- */

function appendParserStatus_(ss, st, candidateResult) {
  var sheet = ss.getSheetByName(PARSER_LOG_SHEET_);
  if (!sheet) throw new Error("'조회 기록' 탭이 없습니다.");

  var headers = parserReadHeaders_(sheet);
  var col = parserHeaderMap_(headers);
  var width = Math.max(headers.length, 9);

  var platform = parserText_(st.platform);
  var status = parserText_(st.status) || 'ok';
  var reason = parserText_(st.reason).slice(0, 300);
  var counts = (st.counts && typeof st.counts === 'object') ? st.counts : {};
  var finishedAt = parserText_(st.finishedAt);
  var startedAt = parserText_(st.startedAt);

  // 같은 실행(finishedAt)이 이미 기록됐으면 중복 append하지 않는다.
  var dedupeMark = 'finishedAt=' + finishedAt;
  var lastRow = sheet.getLastRow();
  if (finishedAt && lastRow >= 2) {
    var from = Math.max(2, lastRow - 49); // 최근 50행만 확인
    var recent = sheet.getRange(from, 1, lastRow - from + 1, width).getValues();
    for (var i = 0; i < recent.length; i++) {
      var rowPlatform = '플랫폼' in col ? parserText_(recent[i][col['플랫폼']]) : '';
      var rowNote = '비고' in col ? parserText_(recent[i][col['비고']]) : '';
      if (rowPlatform === platform && rowNote.indexOf(dedupeMark) >= 0) {
        return { appended: 0, duplicate: 1 };
      }
    }
  }

  var anomalyLabels = {
    ok: '없음',
    timeout: '연결 타임아웃',
    auth_expired: '인증 만료 추정',
    restricted: '제한·캡차 신호',
    not_found: '신청 목록 주소 확인 불가',
    config_missing: '설정 누락(비밀값 없음)',
    stopped: '중단',
    error: '오류'
  };
  var anomaly = anomalyLabels[status] || status;
  if (status !== 'ok' && reason) anomaly += ': ' + reason;

  var loginResult;
  if (status === 'ok') {
    loginResult = '신청 ' + (counts.applied != null ? counts.applied : '?') + '건 대조';
    if (counts.authState) loginResult += ' (인증 ' + counts.authState + ')';
  } else if (status === 'auth_expired') {
    loginResult = '대조 불가(인증 만료 추정)';
  } else if (status === 'config_missing') {
    loginResult = '대조 불가(설정 누락)';
  } else {
    loginResult = '대조 불가(중단)';
  }

  var noteParts = ['파싱 status=' + status];
  if (reason) noteParts.push(reason);
  if (counts.detailCalls != null) noteParts.push('상세 ' + counts.detailCalls + '회');
  if (counts.searchCalls != null) noteParts.push('검색 ' + counts.searchCalls + '회');
  if (counts.selected != null) noteParts.push('선정 ' + counts.selected + '건');
  if (counts.removed != null) noteParts.push('삭제 ' + counts.removed + '건');
  noteParts.push('후보 반영 추가 ' + candidateResult.candidateAdded +
                 '·갱신 ' + candidateResult.candidateUpdated +
                 '·건너뜀 ' + candidateResult.candidateSkipped);
  if (st.forced) noteParts.push('수동 강제 실행');
  if (finishedAt) noteParts.push(dedupeMark);

  var urlMatch = reason.match(/https?:\/\/[^\s)]+/);

  var values = {
    '조회 일시': parserPeriodLabel_(startedAt, finishedAt),
    '회차': parserParseRoundLabel_(finishedAt || startedAt),
    '플랫폼': platform,
    '접속 방법': 'GitHub Actions 파싱',
    '로그인 대조 결과': loginResult,
    '후보 수': counts.candidates != null ? counts.candidates : '',
    '이상 징조': anomaly,
    '시도 주소(실패 시)': status === 'ok' ? '' : (urlMatch ? urlMatch[0] : ''),
    '비고': noteParts.join(' / ')
  };

  var row = new Array(width).fill('');
  Object.keys(values).forEach(function (header) {
    if (header in col) row[col[header]] = values[header];
  });
  sheet.appendRow(row);
  return { appended: 1, duplicate: 0 };
}

/* ---------------- 공통 도우미 ---------------- */

function parserReadHeaders_(sheet) {
  var lastCol = Math.max(sheet.getLastColumn(), 1);
  return sheet.getRange(1, 1, 1, lastCol).getValues()[0]
    .map(function (h) { return parserText_(h); });
}

function parserEnsureHeaders_(sheet, extraHeaders) {
  var headers = parserReadHeaders_(sheet);
  var missing = extraHeaders.filter(function (h) { return headers.indexOf(h) < 0; });
  if (missing.length) {
    sheet.getRange(1, headers.length + 1, 1, missing.length).setValues([missing]);
    headers = headers.concat(missing);
  }
  return headers;
}

function parserHeaderMap_(headers) {
  var map = {};
  headers.forEach(function (h, i) { if (h && !(h in map)) map[h] = i; });
  return map;
}

function parserText_(v) {
  return v === null || v === undefined ? '' : String(v).trim();
}

function parserNumber_(v) {
  if (v === null || v === undefined || v === '') return '';
  var n = Number(v);
  return isNaN(n) ? '' : n;
}

function parserDateOnly_(v) {
  var s = parserText_(v);
  var m = s.match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : s;
}

function parserRoundLabel_(iso) {
  var d = iso ? new Date(iso) : new Date();
  if (isNaN(d.getTime())) d = new Date();
  return Utilities.formatDate(d, PARSER_TZ_, 'yyyy-MM-dd') + ' 파싱';
}

function parserPeriodLabel_(startedAt, finishedAt) {
  var end = finishedAt ? new Date(finishedAt) : new Date();
  if (isNaN(end.getTime())) end = new Date();
  var endLabel = Utilities.formatDate(end, PARSER_TZ_, 'yyyy-MM-dd HH:mm');
  if (!startedAt) return endLabel;
  var start = new Date(startedAt);
  if (isNaN(start.getTime())) return endLabel;
  var sameDay = Utilities.formatDate(start, PARSER_TZ_, 'yyyy-MM-dd') ===
                Utilities.formatDate(end, PARSER_TZ_, 'yyyy-MM-dd');
  return sameDay
    ? Utilities.formatDate(start, PARSER_TZ_, 'yyyy-MM-dd HH:mm') + '~' +
      Utilities.formatDate(end, PARSER_TZ_, 'HH:mm')
    : Utilities.formatDate(start, PARSER_TZ_, 'yyyy-MM-dd HH:mm') + '~' + endLabel;
}

function parserParseRoundLabel_(iso) {
  var d = iso ? new Date(iso) : new Date();
  if (isNaN(d.getTime())) d = new Date();
  var day = Number(Utilities.formatDate(d, PARSER_TZ_, 'u')); // 1=월 ... 7=일
  var hour = Number(Utilities.formatDate(d, PARSER_TZ_, 'H'));
  return '파싱 ' + (day >= 6 ? '주말' : '평일') + (hour < 12 ? '아침' : '저녁');
}
