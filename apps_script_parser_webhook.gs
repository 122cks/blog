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
var PARSER_METRIC_HEADERS_ = ['날짜','플랫폼','등급','로컬 상위%','전체 상위%','노출점수','방문자','이웃수','총점','블지수','일방문자','변동','비고','확인 일시','출처 링크'];
var PARSER_TZ_ = 'Asia/Seoul';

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
    parserError: ''
  };
  if (!data || typeof data !== 'object') return result;

  var hasCandidates = Array.isArray(data.candidateItems);
  var hasStatus = !!(data.parseStatus && typeof data.parseStatus === 'object');
  var hasMetrics = Array.isArray(data.metricItems) && data.metricItems.length > 0;
  if (!hasCandidates && !hasStatus && !hasMetrics) return result;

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
    if (hasMetrics) {
      var m = upsertParserMetrics_(ss, data.metricItems);
      result.metricAdded = m.added;
      result.metricUpdated = m.updated;
      result.metricUnchanged = m.unchanged;
      result.metricChanges = m.changes;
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
 * 같은 플랫폼 마지막 행과 비교해 값이 바뀐 경우에만 새 행을 추가한다.
 * 같은 날짜 행이 있으면 그 행을 갱신한다. 변동 열에 이전 값 대비 변화를 적는다.
 */
function upsertParserMetrics_(ss, items) {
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
  var fields = [
    ['등급', 'grade', false], ['로컬 상위%', 'localPercentile', true],
    ['전체 상위%', 'overallPercentile', true], ['노출점수', 'exposureScore', false],
    ['방문자', 'visitors', false], ['이웃수', 'neighbors', false],
    ['총점', 'totalScore', false], ['블지수', 'blogIndex', false],
    ['일방문자', 'dailyVisitors', false]
  ];
  var added = 0, updated = 0, unchanged = 0, changes = [];
  items.forEach(function (item) {
    if (!item || typeof item !== 'object') return;
    var platform = parserText_(item.platform);
    if (!platform) return;
    var date = parserDateOnly_(item.date) ||
      Utilities.formatDate(new Date(), PARSER_TZ_, 'yyyy-MM-dd');
    // 마지막 행(같은 플랫폼) 찾기
    var prevIdx = -1;
    for (var i = rows.length - 1; i >= 0; i--) {
      if (parserText_(rows[i][col['플랫폼']]) === platform) { prevIdx = i; break; }
    }
    var prev = prevIdx >= 0 ? rows[prevIdx] : null;
    var diffs = [];
    var hasValue = false;
    fields.forEach(function (f) {
      var v = item[f[1]];
      if (v === '' || v === null || v === undefined) return;
      hasValue = true;
      if (!prev) return;
      var old = prev[col[f[0]]];
      if (old === '' || old === null || old === undefined) {
        diffs.push(f[0] + ' ' + v + ' (신규)');
      } else if (String(old) !== String(v)) {
        var arrow = '';
        var on = Number(old), nn = Number(v);
        if (!isNaN(on) && !isNaN(nn)) {
          // 상위%는 낮아지는 게 좋아진 것, 나머지는 높아지는 게 좋아진 것
          var better = f[2] ? nn < on : nn > on;
          arrow = better ? ' ↑좋아짐' : ' ↓나빠짐';
        }
        diffs.push(f[0] + ' ' + old + '→' + v + arrow);
      }
    });
    if (!hasValue) return;
    if (prev && diffs.length === 0) { unchanged++; return; }
    var changeText = !prev ? '첫 기록' : diffs.join(', ');
    var row = new Array(width).fill('');
    function set(h, v) { if (h in col && v !== '' && v != null) row[col[h]] = v; }
    set('날짜', date);
    set('플랫폼', platform);
    fields.forEach(function (f) {
      var v = item[f[1]];
      if ((v === '' || v == null) && prev) v = prev[col[f[0]]];
      set(f[0], v);
    });
    set('변동', changeText);
    set('비고', parserText_(item.note));
    set('확인 일시', parserText_(item.checkedAt));
    set('출처 링크', parserText_(item.sourceUrl));
    var prevDate = prev ? parserDateOnly_(prev[col['날짜']]) : '';
    if (prev && prevDate === date) {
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
  return { added: added, updated: updated, unchanged: unchanged, changes: changes };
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
