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
 *      result.appliedMarked = parserResult.appliedMarked;
 *      result.appliedBlanksFilled = parserResult.appliedBlanksFilled;
 *      result.blogBlanksFilled = parserResult.blogBlanksFilled;
 *      result.garbageCleaned = parserResult.garbageCleaned;
 *      result.datesNormalized = parserResult.datesNormalized;
 *      result.parseStatusAppended = parserResult.parseStatusAppended;
 *      result.parseStatusDuplicate = parserResult.parseStatusDuplicate;
 *      result.candidateDerivedUpdated = parserResult.candidateDerivedUpdated;
 *      result.lockAcquired = parserResult.lockAcquired;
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
 * 2026-12-20 개선: 후보 병합·신청 표시 뒤 '후보 상태' 전체 행의
 * 추천 여부/추천 사유/보완 필요/만료 여부/날짜 확인/링크·시간 확보 여부/
 * 실패 원인/신청목록 대조를 최종 행 값으로 재계산한다. 기존 '신청함'
 * 표시는 candidateItems만 온 payload로 절대 덮지 않는다. 날짜는
 * yyyy-MM-dd로 정규화한다(12월 기준 1월 마감은 다음 해). 스크립트 락을
 * 제한 시간 안에 못 잡으면 락 없이 쓰지 않고 parserError로 알린다.
 *
 * 2026-12-20 밤 추가: 자리표시·오래된 payload가 실제 값을 덮지 않고,
 * ID·링크 없는 후보도 업체명 키로 반영하며, 단계별 오류를 격리해
 * 조회 기록까지 남긴다. 지표 미래 날짜·범위 밖 값을 거부하고,
 * 같은 날짜 갱신 때 알 수 없는 열을 보존한다.
 *
 * 2026-12-24 추가: 포블로그 403 쿨다운 stateQuery. 파서가 접속 전에
 * {stateQuery:{platform:'포블로그',kind:'cooldown403'}}를 보내면
 * '조회 기록' 최근 행으로 판정한 결정을 result.cooldownDecision과
 * metricChanges 마커(FOURBLOG_COOLDOWN:run|skip:streak=N:skip=i/n)로
 * 돌려준다. doPost가 필드를 골라 복사해도 마커가 닿게 하기 위함이다.
 * 규칙: 본문분류 진단 이후 403 1회 -> 다음 1회차 스킵 후 1회 확인,
 * 연속 2회 -> 제외 검토 대상·3회차 스킵 후 1회 확인, 연속 3회
 * 이상 -> 제외 검토 대상·7회차 스킵 후 1회 확인 반복. 정상(ok)
 * 응답이 기록되면 쿨다운 해제. 스킵 회차는 파서가 parseStatus
 * status=cooldown_skip으로 남긴다.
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
  '지수','상위%','멤버십점수','총방문자','포스팅수','순위','지표기준','세부 항목'];
// 2026-12-28: '블로그 지표 상세' 탭을 없애고 세부 항목을 이 열에 합쳤다. 형식: 항목명: 값단위 / 항목명: 값단위
var PARSER_METRIC_DETAIL_COL_ = '세부 항목';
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
  '키워드', '신청목록 대조', '출처', '확인 일시',
  // 블로그 체험단 N~U열 채움용(없을 때만 뒤에 append).
  '전체 주소', '가까운 역', '예약 조건', '포스팅 가이드', '티맵 링크',
  // 아래 4열은 현 시트에 이미 있고, 없을 때만 뒤에 append한다.
  '추천 여부', '보완 필요', '만료 여부', '날짜 확인',
  // 추천 사유 전용 열이 없어 새로 append한다(기존 열 순서는 그대로).
  '추천 사유'
];

// 락 대기 총예산(ms). 파서 웹훅 HTTP 타임아웃(30초) 안에
// 실패 응답이라도 돌려줄 수 있게 무한·과다 대기를 막는다.
var PARSER_LOCK_WAIT_BUDGET_MS_ = 15000;

function handleParserPayload_(data) {
  var result = {
    candidateAdded: 0,
    candidateUpdated: 0,
    candidateSkipped: 0,
    appliedMarked: 0,
    appliedBlanksFilled: 0,
    blogBlanksFilled: 0,
    garbageCleaned: 0,
    datesNormalized: 0,
    parseStatusAppended: 0,
    parseStatusDuplicate: 0,
    candidateDerivedUpdated: 0,
    lockAcquired: false,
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
    cooldownDecision: null,
    parserError: ''
  };
  if (!data || typeof data !== 'object' || Array.isArray(data)) return result;

  // 형식이 틀린 배열 필드는 조용히 무시하지 않고 parserError로 알린다.
  var typeErrors = [];
  ['candidateItems', 'appliedItems', 'removedAppliedIds', 'metricItems',
   'detailItems'].forEach(function (key) {
    if (data[key] !== undefined && data[key] !== null &&
        !Array.isArray(data[key])) {
      typeErrors.push(key + ' 형식 오류(배열 아님)');
      data = Object.assign({}, data);
      data[key] = [];
    }
  });
  // 비정상적으로 큰 payload가 실행 시간·시트를 폭주시키지 않게 상한을 둔다.
  var PAYLOAD_CAP_ = 2000;
  ['candidateItems', 'appliedItems', 'metricItems', 'detailItems']
    .forEach(function (key) {
      if (Array.isArray(data[key]) && data[key].length > PAYLOAD_CAP_) {
        typeErrors.push(key + ' ' + data[key].length + '건 중 ' +
          PAYLOAD_CAP_ + '건만 반영(상한)');
        data = Object.assign({}, data);
        data[key] = data[key].slice(0, PAYLOAD_CAP_);
      }
    });
  if (typeErrors.length) result.parserError = typeErrors.join('; ');

  // 쿨다운 상태 조회는 읽기 전용이다. 조회 기록 행을 만들지 않고
  // 결정만 돌려준다(스킵 기록은 파서가 cooldown_skip으로 남긴다).
  if (data.stateQuery && typeof data.stateQuery === 'object' &&
      !Array.isArray(data.stateQuery)) {
    try {
      var ssq = SpreadsheetApp.openById(PARSER_SPREADSHEET_ID_);
      // 상세를 이미 확보한 캠페인 목록(파서가 다시 열지 않게 한다).
      if (parserText_(data.stateQuery.kind) === 'knownDetails') {
        result.metricChanges.push(
          parserKnownDetails_(ssq, parserText_(data.stateQuery.platform)));
        return result;
      }
      var decision = parserCooldownDecisionFor_(ssq, data.stateQuery);
      result.cooldownDecision = decision;
      result.metricChanges.push(parserCooldownMarker_(decision));
    } catch (e) {
      result.parserError = '쿨다운 상태 조회 실패: ' +
        String(e && e.message ? e.message : e).slice(0, 200);
    }
    return result;
  }

  var hasCandidates = Array.isArray(data.candidateItems);
  var hasApplied = (Array.isArray(data.appliedItems) && data.appliedItems.length > 0) ||
    (Array.isArray(data.removedAppliedIds) && data.removedAppliedIds.length > 0);
  var hasStatus = !!(data.parseStatus && typeof data.parseStatus === 'object');
  var hasMetrics = Array.isArray(data.metricItems) && data.metricItems.length > 0;
  var hasDetails = Array.isArray(data.detailItems) && data.detailItems.length > 0;
  // 메일 확인(30분마다)이 보내는 신호. 새 자료가 없어도 '알짜 자동'을 다시 계산한다.
  var hasTick = data.gemTick === true;
  if (!hasCandidates && !hasStatus && !hasMetrics && !hasDetails && !hasApplied && !hasTick) return result;

  var lock = null;
  var lockError = '';
  try {
    lock = LockService.getScriptLock();
    if (lock.hasLock && lock.hasLock()) {
      // doPost 등 호출 쪽이 이미 잡은 락: 쓰기는 안전하고, 해제는 호출 쪽 몫이다.
      result.lockAcquired = true;
      lock = null;
    } else {
      var lockDeadline = Date.now() + PARSER_LOCK_WAIT_BUDGET_MS_;
      var lockAttempt = 0;
      while (!result.lockAcquired) {
        var lockRemaining = lockDeadline - Date.now();
        if (lockRemaining <= 0) break;
        lockAttempt++;
        if (lock.tryLock(Math.min(5000, lockRemaining))) {
          result.lockAcquired = true;
          break;
        }
        lockRemaining = lockDeadline - Date.now();
        if (lockRemaining <= 0) break;
        // 경합 상대가 끝낼 틈을 주는 짧은 간격(시도마다 조금씩 늘림).
        Utilities.sleep(Math.min(400 * lockAttempt, lockRemaining));
      }
      if (!result.lockAcquired) lock = null;
    }
  } catch (e) {
    lock = null;
    lockError = String(e && e.message ? e.message : e).slice(0, 200);
  }
  if (!result.lockAcquired) {
    // 락 없이 쓰면 동시 payload끼리 행을 중복 추가하거나 서로 덮을 수 있어
    // 이번 payload는 반영하지 않고 오류로 명시한다(재전송 필요).
    result.parserError = '락 획득 실패(경합, ' +
      Math.round(PARSER_LOCK_WAIT_BUDGET_MS_ / 1000) +
      '초 대기) — 이번 payload 미반영, 재전송 필요' +
      (lockError ? ': ' + lockError : '');
    return result;
  }

  var stageErrors = typeErrors.slice();
  function runStage_(label, fn) {
    // 한 단계가 실패해도 나머지 단계(특히 조회 기록)는 계속 반영한다.
    try { fn(); } catch (e) {
      stageErrors.push(label + ': ' +
        String(e && e.message ? e.message : e).slice(0, 200));
    }
  }
  try {
    var ss = SpreadsheetApp.openById(PARSER_SPREADSHEET_ID_);
    if (hasCandidates && data.candidateItems.length) {
      runStage_('후보 병합', function () {
        var c = upsertParserCandidates_(ss, data.candidateItems);
        result.candidateAdded = c.added;
        result.candidateUpdated = c.updated;
        result.candidateSkipped = c.skipped;
      });
    }
    if (hasApplied) {
      // 신청 목록에 있는 캠페인은 후보 행을 '신청함'으로 표시해
      // 다음 보고 리스트에 신청분이 남지 않게 한다.
      runStage_('신청 표시', function () {
        result.appliedMarked = markParserApplied_(ss, data);
      });
    }
    if (hasApplied || (hasCandidates && data.candidateItems.length)) {
      // 신청 목록 대조가 불가한 회차(appliedItems 빈 배열)에도 후보
      // 상세에서 뽑은 발표일·마감일 등은 기존 신청내역 행의 빈칸을
      // 채워야 한다(2026-12-24 체험인 크림빔·디너의여왕 잉디저트
      // 신청중 발표일 사흘째 빈칸). fillParserAppliedBlanks_는
      // ID·링크 키로 같은 캠페인 행만 찾아 빈칸·자리표시만 채우고
      // 기존 값을 덮지 않으며, '신청함' 표시는 위 hasApplied
      // 게이트 그대로라 후보만으로 신청 상태를 만들지 않는다.
      runStage_('신청내역 빈칸 채움', function () {
        result.appliedBlanksFilled = fillParserAppliedBlanks_(ss, data);
      });
    }
    if (hasCandidates || hasApplied) {
      // 블로그 체험단 N~U열 빈칸을 payload·신청내역·후보 상태 값으로 채운다.
      runStage_('블로그 체험단 빈칸 채움', function () {
        result.blogBlanksFilled = fillParserBlogBlanks_(ss, data);
      });
    }
    // 지표·상태 전용 payload에서는 후보/신청내역 전체 스캔을 하지 않는다.
    if (hasCandidates || hasApplied) {
      runStage_('쓰레기 정리', function () {
        result.garbageCleaned = cleanParserGarbage_(ss);
      });
    }
    if (hasCandidates || hasApplied || hasStatus) {
      // 병합된 행뿐 아니라 기존 행의 빈칸·낡은 파생 열(추천/보완/만료/
      // 날짜 확인/링크·시간/신청목록 대조)과 M/D 날짜까지 한 번에 고친다.
      // 신청 표시(markParserApplied_) 뒤에 돌아 신청함이 추천에서 빠진다.
      runStage_('파생 열 재계산', function () {
        var derived = refreshParserCandidateDerived_(ss);
        result.candidateDerivedUpdated = derived.rowsChanged;
        result.datesNormalized = derived.dateCellsChanged;
      });
    }
    if (hasMetrics || hasDetails) {
      runStage_('블로그 지표', function () {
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
      });
    }
    if (hasStatus) {
      runStage_('조회 기록', function () {
        var p = appendParserStatus_(ss, data.parseStatus, result);
        result.parseStatusAppended = p.appended;
        result.parseStatusDuplicate = p.duplicate;
      });
    }
    if (hasCandidates || hasApplied || hasStatus || hasTick) {
      // 후보가 바뀔 때마다 알짜를 다시 고르고, 보고가 비어 있으면 초안을 쓴다.
      runStage_('알짜 자동', function () { gemTick_(ss); });
    }
    runStage_('오래된 행 보관', function () { parserArchiveDaily_(ss, false); });
  } catch (err) {
    // 기존 웹훅 응답을 깨지 않도록 오류는 응답 필드로만 알린다.
    stageErrors.push(String(err && err.message ? err.message : err).slice(0, 200));
  } finally {
    if (stageErrors.length) {
      result.parserError = stageErrors.join('; ').slice(0, 500);
    }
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
    var link = parserCleanLink_(item.link);
    var storeName = parserCleanName_(item.storeName);
    // ID·링크가 없어도 플랫폼+업체명(+지역)이 있으면 링크 미확보 후보로
    // 반영한다(운영 규칙: 링크 확인불가도 리스트에서 빼지 않음).
    if (!platform || (!campaignId && !parserIsHttpLink_(link) && !storeName)) {
      skipped++;
      return;
    }

    var keys = parserItemKeys_(platform, campaignId, link, storeName,
      parserText_(item.region));
    var rowIdx = -1;
    for (var k = 0; k < keys.length; k++) {
      if (keys[k] in index) { rowIdx = index[keys[k]]; break; }
    }
    var isPayloadDuplicate = keys.some(function (key) {
      return key in seenInPayload;
    });
    keys.forEach(function (key) { seenInPayload[key] = true; });

    if (rowIdx >= 0) {
      // 같은 payload 안 중복도 버리지 않고 같은 행에 병합해
      // 뒤 건에만 있는 제공·시간·링크 정보를 살린다.
      var changed = parserMergeCandidateRow_(rows[rowIdx], col, item);
      if (changed.length && rowIdx < lastRow - 1) {
        // 바뀐 셀만 써서 기존 수식·서식을 최대한 보존한다.
        parserWriteChangedCells_(sheet, rowIdx + 2, rows[rowIdx], changed);
      }
      if (isPayloadDuplicate) skipped++; else updated++;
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
// 단, 파생 열(추천 여부·추천 사유·보완 필요·만료 여부·날짜 확인·
// 링크·시간 확보 여부·실패 원인·신청목록 대조)은 병합된 최종 행 기준으로
// 매번 재계산해 빈칸·낡은 값을 남기지 않는다.
function parserMergeCandidateRow_(row, col, item) {
  var changed = [];
  function set(header, value) {
    if (!(header in col)) return;
    if (value === '' || value === null || value === undefined) return;
    var i = col[header];
    // '확인 불가' 같은 자리표시 값이 이미 확보된 실제 값을 덮지 않게 한다.
    if (parserIsPlaceholder_(value) && !parserIsPlaceholder_(row[i]) &&
        parserText_(row[i])) return;
    if (String(row[i]) !== String(value)) {
      row[i] = value;
      if (changed.indexOf(i) < 0) changed.push(i);
    }
  }
  // 오래된 payload(확인 일시가 기존보다 과거)가 최신 값을 되돌리지 않게
  // 필드 병합을 건너뛰고 파생 열 재계산만 한다.
  var incomingCheckedAt = parserText_(item.checkedAt);
  var existingCheckedAt = parserRowText_(row, col, '확인 일시');
  var incomingCheckedMs = incomingCheckedAt
    ? new Date(incomingCheckedAt).getTime() : NaN;
  var existingCheckedMs = existingCheckedAt
    ? new Date(existingCheckedAt).getTime() : NaN;
  if (!isNaN(incomingCheckedMs) && !isNaN(existingCheckedMs) &&
      incomingCheckedMs < existingCheckedMs) {
    return parserRecomputeCandidateDerived_(row, col, '');
  }

  var prevStatus = '신청 상태' in col ? parserText_(row[col['신청 상태']]) : '';
  var prevCheck = '신청목록 대조' in col ? parserText_(row[col['신청목록 대조']]) : '';

  var applicants = parserCount_(item.applicants);
  var recruit = parserCount_(item.recruit);
  var ratio = parserCount_(item.competitionRatio);
  if (ratio === '' && applicants !== '' && recruit) {
    ratio = Math.round((applicants / recruit) * 10) / 10;
  }

  set('플랫폼', parserText_(item.platform));
  // 쓰레기 업체명은 기존 실제 이름을 덮지 않는다(기존도 쓰레기/
  // 자리표시면 그대로 두고 실제 이름이 올 때 교체된다).
  var incomingName = parserCleanName_(item.storeName);
  if (!parserIsGarbageName_(incomingName)) {
    set('업체명', incomingName);
  }
  set('지역', parserText_(item.region));
  set('제공', parserCleanOffer_(item.benefit));
  // 기존 제공 셀이 CSS 클래스 토큰 등 명백한 쓰레기면 비운다
  // (빈 값 병합으로는 기존 오염이 지워지지 않음, 폴트버거 사례).
  if ('제공' in col && parserIsOfferGarbage_(parserText_(row[col['제공']]))) {
    if (row[col['제공']] !== '') { row[col['제공']] = ''; changed.push(col['제공']); }
  }
  set('신청자수', applicants);
  set('모집인원', recruit);
  set('경쟁률', ratio === '' ? '' : Number(ratio).toFixed(1) + ':1');
  set('체험시간', parserText_(item.possibleTime));
  var pair = parserNormalizeDatePair_(item.applyEndAt, item.reviewEndAt);
  set('신청 마감', pair[0]);
  set('리뷰 마감', pair[1]);
  set('링크', parserCleanLink_(item.link));
  set('캠페인ID', parserText_(item.campaignId));
  set('가능 요일', parserText_(item.possibleDays));
  set('불가 요일', parserText_(item.impossibleDays));
  set('연락처', parserText_(item.contact));
  set('체험 가이드', parserText_(item.businessGuide));
  set('키워드', parserText_(item.keywords));
  set('전체 주소', parserText_(item.address));
  set('가까운 역', parserText_(item.nearestStation));
  set('예약 조건', parserText_(item.reservationCondition ||
    item.reservationGuide || item.reservation));
  set('포스팅 가이드', parserText_(item.postingGuide));
  set('티맵 링크', parserTmapUrl_(item));
  // 출처를 안 보낸 payload가 수동 기록 등 기존 출처를 'parser'로 덮지 않는다.
  if (parserText_(item.source)) set('출처', parserText_(item.source));
  else if (!parserRowText_(row, col, '출처')) set('출처', 'parser');
  // 해석할 수 없는 확인 일시는 저장하지 않는다(회차 라벨도 지어내지 않음).
  if (incomingCheckedAt && !isNaN(incomingCheckedMs)) {
    set('확인 일시', incomingCheckedAt);
  }

  // 신청 상태·대조: appliedChecked는 3상태로 본다.
  //   true  = 이번 실행에서 신청 목록과 대조함
  //   false = 대조 못 함
  //   없음  = 대조 여부를 알 수 없음(기존 값을 지우거나 완료로 단정하지 않음)
  // 파서 status의 '추천(...)'은 신청 상태가 아니라 추천 힌트이므로 분리한다.
  var status = parserText_(item.status);
  var parserHint = '';
  var incomingApplied = false;
  var incomingClosed = '';
  if (status.indexOf('추천') === 0) {
    parserHint = status;
  } else if (parserIsAppliedStatus_(status)) {
    incomingApplied = true;
  } else if (status === '종료' || status === '미선정' || status === '만료') {
    incomingClosed = status;
  } else if (status === '후보') {
    parserHint = '후보';
  } else if (status.replace(/\s+/g, '') === '미신청') {
    parserHint = '미신청';
  }
  var checked = parserTriState_(item.appliedChecked);

  var finalStatus;
  if (parserIsAppliedStatus_(prevStatus)) {
    // 기존 신청함·선정 표시는 candidateItems만 온 payload로 절대 덮지 않는다.
    // (신청 목록에서 빠졌다는 명시 신호가 와도 이 경로에서는 지우지 않는다.)
    finalStatus = prevStatus;
  } else if (incomingApplied) {
    finalStatus = status;
  } else if (incomingClosed) {
    finalStatus = incomingClosed;
  } else if (checked === false) {
    // 이번 회차 신청 목록 대조를 못 했으면 과거 '미신청' 기록을
    // 현재 상태로 유지하지 않는다(그 사이 신청했을 수 있음).
    // 후보 수집 정상과 대조 확인불가를 분리하고 사유를 구분해
    // 표시한다(2026-12-22 강남맛집 구조문제추정 사례).
    finalStatus = parserAppliedUncheckedLabel_(
      item.platform, item.appliedCheckReason, prevCheck);
  } else if (checked === true || parserHint === '미신청') {
    finalStatus = '미신청';
  } else if (prevStatus === '미신청' || prevStatus === '종료' ||
             prevStatus === '미선정' || prevStatus === '만료') {
    finalStatus = prevStatus;
  } else if (prevStatus.indexOf('신청목록 대조 불가') === 0) {
    finalStatus = prevStatus; // 기존 사유 표기를 뭉개지 않는다.
  } else {
    finalStatus = parserAppliedUncheckedLabel_(
      item.platform, item.appliedCheckReason, prevCheck);
  }
  // 상태·대조는 자리표시 보호(set)를 거치지 않고 강제 반영한다.
  // '확인 불가(...)'가 자리표시로 분류돼 과거 '대조 완료'를 못 덮는
  // 일을 막는다.
  parserForceSet_(row, col, changed, '신청 상태', finalStatus);

  var finalCheck;
  if (parserIsAppliedStatus_(finalStatus) || checked === true) {
    finalCheck = '대조 완료';
  } else if (checked === false) {
    finalCheck = parserAppliedUncheckedLabel_(
      item.platform, item.appliedCheckReason, prevCheck);
  } else if (prevCheck.indexOf('대조 완료') === 0) {
    finalCheck = prevCheck; // 과거 대조 완료 기록을 확인 불가로 되돌리지 않는다.
  } else if (prevCheck.indexOf('신청목록 대조 불가') === 0) {
    finalCheck = prevCheck;
  } else {
    finalCheck = parserAppliedUncheckedLabel_(
      item.platform, item.appliedCheckReason, prevCheck);
  }
  parserForceSet_(row, col, changed, '신청목록 대조', finalCheck);

  if (!incomingCheckedAt || !isNaN(incomingCheckedMs)) {
    set('마지막 확인 회차', parserRoundLabel_(item.checkedAt));
  }

  // 파생 열 재계산(날짜 정규화 포함). 바뀐 열을 합친다.
  // 제공·신청마감·리뷰마감 빈칸 사유(상세 미조회/빈 응답/추출 실패/
  // 미표시)를 함께 넘겨 보완 필요·실패 원인에 사유까지 표시한다.
  parserRecomputeCandidateDerived_(row, col, parserHint, {
    benefit: parserText_(item.benefitMissingReason),
    applyEnd: parserText_(item.applyEndMissingReason),
    reviewEnd: parserText_(item.reviewEndMissingReason)
  }).forEach(function (i) {
    if (changed.indexOf(i) < 0) changed.push(i);
  });
  return changed;
}

// 신청함·선정 등 '이미 신청한' 상태인지. 이 상태는 후보 payload로 덮지 않는다.
function parserIsAppliedStatus_(status) {
  var s = parserText_(status).replace(/\s+/g, '');
  if (s.indexOf('미선정') === 0 || s.indexOf('선정되지') === 0) return false;
  return s === '신청함' || s === '신청완료' || s === '신청중' ||
    s.indexOf('선정') === 0 || s === '체험중' || s === '리뷰완료' ||
    s === '방문완료';
}

// 자리표시(미확인) 값인지. 실제 값을 덮거나 '채워진 값'으로 세지 않는다.
function parserIsPlaceholder_(v) {
  var s = parserText_(v).replace(/\s+/g, '');
  if (!s || s === '-' || s === '#' || s === '확인불가' || s === '미확인' ||
      s === '링크확인불가' || s === '시간확인불가' || s === '없음(미확인)' ||
      s === 'null' || s === 'undefined' || s === 'NaN') return true;
  // '포스팅 가이드 미확인(캠페인 원본 확인 필요)'·'경쟁률 미확인(...)'
  // ·'티맵 링크 미생성(좌표 확인 불가)' 같은 사유 문장도 자리표시다.
  // 실제 값이 오면 덮어야 하는데, 자리표시로 안 보면 영원히 남는다
  // (2026-12-22 블로그 체험단 S/T 0/8·U 5/8 사례).
  // '확인 필요(리뷰노트 제한 해제 후 캠페인 원본 확인)'·
  // '체험 가이드 미표시·미확인(상세에 없음)'도 같은 자리표시다
  // (2026-12-23 삼정집 하단 가이드가 이 셀에 막힘).
  if (s === '확인필요' || /^확인필요\(/.test(s)) return true;
  // '리뷰 마감 확인 불가'처럼 괄호 없는 사유 문장도 자리표시다.
  // 상대 표기(상시등록·선정 후 N일 이내)에는 아래 단어가 없어 영향 없다.
  return s.length <= 60 && /(미확인|미생성|확인불가|미표시|확인필요)/.test(s);
}

// 캠페인 하단 체험 가이드 블록 표식(필수 가이드 라인·업체 특징·운영 정보)
function parserHasBottomGuide_(v) {
  return /필수['‘’"“”]?\s*가이드\s*라인|업체\s*특징|운영\s*정보/
    .test(parserText_(v));
}

// 들어온 가이드에 하단 블록이 있고 기존 셀에 없으면, 기존 부분
// 가이드를 버리지 않고 하단 블록을 앞에 붙인 값을 돌려준다.
// 그 외에는 빈 문자열(기존 값 유지).
function parserGuideUpgrade_(cur, val) {
  var c = parserText_(cur);
  var v = parserText_(val);
  if (!v || parserIsPlaceholder_(v)) return '';
  if (!parserHasBottomGuide_(v) || parserHasBottomGuide_(c)) return '';
  if (!c || parserIsPlaceholder_(c)) return v;
  var norm = function (s) { return s.replace(/\s+/g, ''); };
  if (norm(v).indexOf(norm(c)) >= 0) return v;
  return (v + '\n\n' + c).slice(0, 2000);
}

function parserIsHttpLink_(v) {
  return /^https?:\/\/[^\s]+$/i.test(parserText_(v));
}

// 신청목록 대조 불가 사유 구분(2026-12-22 사용자 지시): '확인 불가'로
// 뭉개지 않고 인증 만료/경로 확인 불가/JS 렌더링/추출 실패/계정 없음
// 등으로 구분한다. 파서가 appliedCheckReason을 보내면 그 값을 쓰고,
// 없으면 플랫폼별 알려진 사유(2026-12-22 조회 기록 근거)로 채운다.
function parserAppliedCheckReason_(platform, itemReason, prevCheck) {
  var r = parserText_(itemReason);
  if (r) return r;
  var prev = parserText_(prevCheck);
  var m = prev.match(/대조 불가\(([^)]+)\)/) ||
          prev.match(/확인 불가\(([^)]+)\)/);
  if (m && m[1] && m[1].indexOf('이번 회차') < 0 &&
      m[1].indexOf('시트 대조') < 0) return m[1];
  var known = {
    '강남맛집': '구조 문제 추정(신청 목록 추출 실패)',
    '리뷰플레이스': '경로 확인 불가',
    '디너의여왕': '경로 확인 불가',
    '체험인': '상태 표식 확인 불가(applied_unverified)',
    '츄블': '경로 확인 불가',
    '어디야체험단': '경로 확인 불가',
    '스토리앤미디어': '경로 확인 불가',
    '리뷰어스': '경로 확인 불가',
    '아싸뷰': '인증 미인식 추정',
    '모두모여체험단': '인증 미인식 추정',
    '오마이블로그': '경로 확인 불가',
    '헬로우리뷰': '계정 없음',
    '리얼리뷰': '로그인벽(신청 목록 접근 불가)',
    '포포몬': '추출 실패 의심(후보 스캔 0건)',
    '뷰티의여왕': '인증 만료 추정',
    '놀러와체험단': '접속 실패(타임아웃)',
    '미블': '네이버 로그인 전용(대조 수단 없음)'
  };
  var plat = parserText_(platform);
  if (known[plat]) return known[plat];
  return '계정 미확인(신청 목록 대조 수단 없음)';
}
function parserAppliedUncheckedLabel_(platform, itemReason, prevCheck) {
  return '신청목록 대조 불가(' +
    parserAppliedCheckReason_(platform, itemReason, prevCheck) + ')';
}

// appliedChecked 3상태: true/false/알 수 없음(null)
function parserTriState_(v) {
  if (v === true || v === 1) return true;
  if (v === false || v === 0) return false;
  var s = parserText_(v).toLowerCase();
  if (s === 'true' || s === '1' || s === '예' || s === 'y' || s === 'yes') {
    return true;
  }
  if (s === 'false' || s === '0' || s === '아니오' || s === 'n' || s === 'no') {
    return false;
  }
  return null;
}

// 신청자수·모집인원·경쟁률: 쉼표·단위 표기를 받고 음수는 버린다.
function parserCount_(v) {
  var n = parserNumber_(v);
  return n === '' || n < 0 ? '' : n;
}

// 파생 열처럼 빈 값으로 비워야 할 때도 있는 열을 강제로 반영한다.
function parserForceSet_(row, col, changed, header, value) {
  if (!(header in col)) return;
  var i = col[header];
  if (String(row[i] === null || row[i] === undefined ? '' : row[i]) !== String(value)) {
    row[i] = value;
    if (changed.indexOf(i) < 0) changed.push(i);
  }
}

function parserRowText_(row, col, header) {
  return header in col ? parserText_(row[col[header]]) : '';
}

// 지역 분류: 제외 / 포함 / 수도권 / 지역밖 / 미확인.
// 토큰은 파서(region_kind)와 같은 기준을 쓰되, 시트에서는 지역 열을 우선하고
// 지역만으로 포함이 안 잡힐 때 업체명의 지점 표기(김포장기점 등)로 보완한다.
function parserRegionKind_(region, storeName) {
  var excludeTokens = ['연수', '송도', '강화', '미추홀', '남동', '영종', '검단',
    '원미', '종로', '용산', '천호', '광진', '성북', '동작', '서초', '강남', '은평',
    // 제외 구 안 동네만 적힌 표기(파서 EXCLUDE_TOKENS와 동기화).
    // 부천 상동·중동·춘의·심곡·도당·약대는 원미구다.
    '주안', '용현', '학익', '구월', '간석', '만수', '동춘', '옥련', '운서',
    '당하', '논현', '상동', '중동', '춘의', '심곡', '도당', '약대',
    '재택'];
  // 김포는 본 리스트 포함이 아니라 '조건은 안 맞지만 추천' 2순위다
  // (2026-12-22 사용자 지시). 김포·장기·구래·운양·풍무는 포함 토큰에서
  // 빼고 별도 '김포' 종류로 분류해 경쟁률만으로 본리스트에 넣지 않는다.
  var gimpoTokens = ['김포', '장기', '구래', '운양', '풍무'];
  var includeTokens = ['인천', '부천', '고양', '일산', '강서', '마곡',
    '화곡', '발산', '영등포', '여의도', '문래',
    // 구·동 이름만 적힌 지역 표기 보완(포함 지역 안의 지명만)
    '부평', '계양', '청라', '소사', '오정', '역곡', '송내', '등촌', '염창',
    '방화', '우장산', '까치산', '당산', '선유도',
    '대화', '주엽', '정발산', '화정', '행신',
    // 파서 INCLUDE_TOKENS와 동기화(동네만 적힌 지역 표기)
    '가양', '신길', '양평동', '검암', '가정동', '석남', '범박', '옥길',
    '원종', '고강', '마두', '덕양', '삼송', '원흥'];
  var capitalTokens = ['서울', '경기', '인천', '수원', '성남', '용인', '화성',
    '안양', '안산', '평택', '의정부', '파주', '시흥', '광명', '군포', '하남',
    '오산', '양주', '구리', '안성', '포천', '의왕', '양평', '여주', '동두천',
    '과천', '가평', '연천', '마포', '홍대', '관악', '송파', '강동', '노원',
    '도봉', '강북', '중랑', '동대문', '성동', '구로', '양천', '금천', '서대문',
    '중구', '시청', '신림', '건대', '잠실'];
  function findToken(text, tokens) {
    for (var i = 0; i < tokens.length; i++) {
      if (text.indexOf(tokens[i]) >= 0) return tokens[i];
    }
    return '';
  }
  var r = parserText_(region).replace(/\s+/g, '');
  if (!r) {
    var nameGimpo = findToken(parserText_(storeName), gimpoTokens);
    if (nameGimpo) return { kind: '김포', token: nameGimpo + '(업체명)' };
    var nameToken = findToken(parserText_(storeName), includeTokens);
    return nameToken
      ? { kind: '포함', token: nameToken + '(업체명)' }
      : { kind: '미확인', token: '' };
  }
  // 부산 강서구처럼 비수도권 동명 지역을 서울 강서로 오인하지 않는다.
  if (/부산|대구|광주|대전|울산|세종|제주|강원|충북|충남|전북|전남|경북|경남/.test(r) &&
      !/서울|인천|경기|부천|김포|고양/.test(r)) {
    return { kind: '지역밖', token: r };
  }
  var ex = findToken(r, excludeTokens);
  if (ex) return { kind: '제외', token: ex };
  var gim = findToken(r, gimpoTokens);
  if (gim) return { kind: '김포', token: gim };
  var inc = findToken(r, includeTokens);
  if (inc) return { kind: '포함', token: inc };
  // 지역이 '서울'처럼 넓게만 적힌 경우 업체명 지점으로 포함 여부를 보완한다.
  var nameGim2 = findToken(parserText_(storeName), gimpoTokens);
  if (nameGim2) return { kind: '김포', token: nameGim2 + '(업체명)' };
  var nameInc = findToken(parserText_(storeName), includeTokens);
  if (nameInc) return { kind: '포함', token: nameInc + '(업체명)' };
  var cap = findToken(r, capitalTokens);
  if (cap) return { kind: '수도권', token: cap };
  return { kind: '지역밖', token: r };
}

// 제공 내역 금액(원). '3만원 체험권'·'69000원상당'·'15~20만원'에서
// 가장 큰 금액을 읽는다. 금액 표기가 없으면 ''.
function parserOfferAmount_(offer) {
  // '6만 8천', '5만 상당', '4만6천원', '4만 5000원', '69,000원'까지 읽는다.
  // candidate_filter_common.py의 offer_amount와 같은 규칙이다.
  var t = parserText_(offer), best = '', m, v;
  var re = /(\d+(?:\.\d+)?)\s*만(?:\s*(\d)\s*천|\s*(\d,?\d{3})(?=\s*원))?/g;
  while ((m = re.exec(t)) !== null) {
    v = Math.round(Number(m[1]) * 10000) + Number(m[2] || 0) * 1000 +
      Number((m[3] || '0').replace(',', ''));
    if (best === '' || v > best) best = v;
  }
  re = /(?<![\d,.])(\d{1,3}(?:,\d{3})+|\d{4,7})\s*(?:원|상당)/g;
  while ((m = re.exec(t)) !== null) {
    v = Number(m[1].replace(/,/g, ''));
    if (best === '' || v > best) best = v;
  }
  re = /(?<![\d만])\s(\d)\s*천\s*원/g;
  while ((m = re.exec(' ' + t)) !== null) {
    v = Number(m[1]) * 1000;
    if (best === '' || v > best) best = v;
  }
  return best;
}
// 지역별 알짜 최소 제공 금액(원).
function parserGemNeed_(kind, place) {
  if (kind === '김포' || /고양|일산|덕양/.test(place)) return 70000;
  return /부평|청라|서해|서구|계양|부천|소사|오정|송내|강서|마곡|화곡|발산|등촌|가양|방화|염창/
    .test(place) ? 40000 : 50000;
}
// 김포 2순위 추천 기준: 제공이 괜찮은 것만(금액 3만원 이상 또는
// 2인 식사·코스·세트 표기). 제공 미확인·금액 미표시는 추천하지 않는다.
function parserGimpoOfferOk_(offer) {
  var t = parserText_(offer);
  if (!t || parserIsPlaceholder_(t)) return false;
  var amount = parserOfferAmount_(t);
  if (amount !== '' && amount >= 30000) return true;
  if (/2인|코스|세트|뷔페|무한리필/.test(t)) return true;
  // 금액 표기 없는 구체적 메뉴 제공(보쌈+쟁반막국수 등)은 괜찮은
  // 제공으로 본다. 단 1인·음료/디저트 단품은 제외한다.
  if (amount !== '') return false; // 3만원 미만 금액 표기
  if (/1인|음료\s*1|디저트만|커피\s*1/.test(t)) return false;
  return t.replace(/\s+/g, '').length >= 4;
}

// 행의 경쟁률·신청자수를 숫자로 읽는다. 경쟁률 열이 비면 신청/모집으로 계산.
function parserCandidateRatio_(row, col) {
  var applicants = parserCount_(parserRowText_(row, col, '신청자수'));
  var recruit = parserCount_(parserRowText_(row, col, '모집인원'));
  var ratioText = parserRowText_(row, col, '경쟁률');
  // '340/10 34대1'은 34가 경쟁률이다(/10의 /1을 잡으면 340 오판).
  var m = ratioText.match(/([\d,]+(?:\.\d+)?)\s*(?:[:대]\s*1|대1)/) ||
    ratioText.match(/([\d,]+(?:\.\d+)?)\s*\/\s*1(?!\d)/) ||
    ratioText.match(/^([\d,]+(?:\.\d+)?)$/);
  var ratio = m ? Number(m[1].replace(/,/g, '')) : '';
  if ((ratio === '' || isNaN(ratio)) && applicants !== '' && recruit) {
    ratio = Math.round((applicants / recruit) * 10) / 10;
  }
  return {
    ratio: ratio === '' || isNaN(ratio) || ratio < 0 ? '' : ratio,
    applicants: applicants, recruit: recruit
  };
}

// '14:00~15:00', '오후 5시 ~ 오후 8시', '11:30~13:30' 등 시간 구간을 분 단위로.
function parserParseTimeRanges_(text) {
  var ranges = [];
  // '17:00~21:00', '오후 5시~8시', '오후5~8시', '5pm~8pm', '17시부터 21시까지'
  var re = /(오전|오후)?\s*(\d{1,2})(?::(\d{2})|시\s*(\d{1,2})?\s*분?)?\s*(am|pm)?\s*(?:~|-|–|부터)\s*(오전|오후)?\s*(\d{1,2})(?::(\d{2})|시\s*(\d{1,2})?\s*분?)?\s*(am|pm)?/gi;
  var m;
  while ((m = re.exec(text)) !== null) {
    function toMin(ampm, h, min) {
      h = Number(h); min = Number(min || 0);
      if (h > 24 || min > 59 || (h === 24 && min > 0)) return -1;
      if ((ampm === '오후' || ampm === 'pm') && h < 12) h += 12;
      if ((ampm === '오전' || ampm === 'am') && h === 12) h = 0;
      return h * 60 + min;
    }
    var startAmpm = m[1] || (m[5] ? m[5].toLowerCase() : '');
    var endAmpm = m[6] || (m[10] ? m[10].toLowerCase() : '');
    // '오후 5~8시'처럼 뒤에만 시가 붙은 경우 앞쪽 오전/오후를 뒤에도 적용
    if (!endAmpm && startAmpm && Number(m[7]) <= 12) endAmpm = startAmpm;
    var start = toMin(startAmpm, m[2], m[3] || m[4]);
    var end = toMin(endAmpm, m[7], m[8] || m[9]);
    if (start < 0 || end < 0) continue;
    if (end <= start) {
      // '오후 5시~8시'는 20시, '17:00~2:00'은 새벽 2시로 본다.
      end += (end < 12 * 60 && end + 12 * 60 > start) ? 12 * 60 : 24 * 60;
    }
    ranges.push([start, end]);
  }
  return ranges;
}

// 체험 가능 시간이 평일 18시 이후 또는 주말에 닿는지 판정한다.
//   적합   : 주말 가능하거나 평일 18시 이후 구간이 있음
//   부적합 : 주말이 막혀 있고 평일 구간이 전부 18시 이전에 끝남
//   미확인 : 시간·요일 정보가 부족해 단정할 수 없음(제외로 처리하지 않음)
// '평일 11:30~12:30 예약 불가'처럼 안 되는 시간만 적은 구간. '12:00~19:30 이 외 불가', '14:00~17:00 (주말 불가)'는 되는 시간이라 걸리지 않는다.
var PARSER_BLOCKED_TIME_RE_ = /(?:(?:매일|평일|주말|[월화수목금토일](?:\s*[~\-–·,\/]\s*[월화수목금토일])*)\s*)?(?:오전|오후)?\s*\d{1,2}(?::\d{2}|시(?:\s*\d{1,2}\s*분)?)\s*[~\-–]\s*(?:오전|오후)?\s*\d{1,2}(?::\d{2}|시(?:\s*\d{1,2}\s*분)?)\s*(?:에는|에|은|는)?\s*(?:예약|체험|방문|이용)?\s*(?:불가|제외)(?:\s*합니다)?\.?/g;

function parserTimeClass_(timeText, possibleDays, impossibleDays) {
  var days = ['월', '화', '수', '목', '금', '토', '일'];
  var possible = {};
  var impossible = {};
  function addDays(set, text) {
    // 다른 낱말에 붙은 글자(화로, 일정)는 세지 않고 따로 선 요일만 센다.
    var re = /(?<![가-힣])([월화수목금토일]+)(?=$|[^가-힣]|은|는|만|에|오전|오후|저녁|점심|휴무|불가|제외|정기)/g, m;
    while ((m = re.exec(text)) !== null) m[1].split('').forEach(function (d) { set[d] = true; });
  }
  // '월요일'의 일, '3일 전', '당일', '공휴일'을 일요일로 읽지 않게 먼저 지운다.
  function cleanDays(text) {
    return parserText_(text).replace(/([월화수목금토일])요일/g, '$1')
      .replace(/당일|공휴일|휴일|\d+[월일](?!\s*[~\-–])/g, ' ').replace(/\s*부터\s*/g, '~').replace(/까지/g, ' ');
  }
  addDays(impossible, cleanDays(impossibleDays).replace(/매일|평일|주말/g, ' '));
  timeText = cleanDays(timeText).replace(PARSER_BLOCKED_TIME_RE_, ' ').trim();

  var text = (cleanDays(possibleDays) + ' ' + timeText).trim();
  var daily = /매일|연중|상시/.test(text);
  var weekdayFlag = false;
  var weekendFlag = false;
  var weekendBlocked = false;
  var weekdayBlocked = false;

  // '금·토 불가', '일 휴무', '주말 불가', '평일만' 절을 분리한다.
  // 브레이크타임 구간은 체험 가능 시간이 아니므로 시간 판정에서 뺀다.
  var rest = [];
  var timeForRanges = parserText_(timeText);
  text.split(/[,;]/).forEach(function (clause) {
    if (/브레이크|휴게|준비시간/.test(clause)) {
      timeForRanges = timeForRanges.replace(clause.trim(), ' ');
      return;
    }
    if (/불가|휴무|제외/.test(clause)) {
      if (clause.indexOf('주말') >= 0) weekendBlocked = true;
      if (clause.indexOf('평일') >= 0) weekdayBlocked = true;
      addDays(impossible, clause.replace(/매일|평일|주말/g, ' '));
    } else {
      if (clause.indexOf('평일') >= 0) weekdayFlag = true;
      if (clause.indexOf('주말') >= 0) weekendFlag = true;
      rest.push(clause);
    }
  });
  if (/주말\s*만/.test(text)) weekdayBlocked = true;
  if (/평일\s*만/.test(text)) weekendBlocked = true;
  var restText = rest.join(' ').replace(/매일|평일|주말/g, ' ');
  // 요일 구간(월~수, 화~일, 월-토) 전개
  var rangeRe = /([월화수목금토일])\s*[~\-–]\s*([월화수목금토일])/g;
  var rm;
  while ((rm = rangeRe.exec(restText)) !== null) {
    var a = days.indexOf(rm[1]), b = days.indexOf(rm[2]);
    if (a < 0 || b < 0) continue;
    for (var i = a; ; i = (i + 1) % 7) {
      possible[days[i]] = true;
      if (i === b) break;
    }
  }
  addDays(possible, restText);

  var hasPossible = Object.keys(possible).length > 0;
  var weekendPossible = weekendFlag || possible['토'] || possible['일'] ||
    daily || (!hasPossible && !weekdayFlag);
  if (weekendBlocked || (impossible['토'] && impossible['일'])) {
    weekendPossible = false;
  }
  if (weekdayFlag && !weekendFlag && !possible['토'] && !possible['일']) {
    weekendPossible = false;
  }
  var weekdayPossible = weekdayFlag || daily || !hasPossible ||
    ['월', '화', '수', '목', '금'].some(function (d) { return possible[d]; });
  if (weekdayBlocked ||
      ['월', '화', '수', '목', '금'].every(function (d) { return impossible[d]; })) {
    weekdayPossible = false;
  }

  var ranges = parserParseTimeRanges_(timeForRanges);
  if (!ranges.length) {
    // '평일 18시 이후'처럼 시작만 있는 표기는 그 시각부터로 본다.
    var sm = timeForRanges.match(/(오전|오후)?\s*(\d{1,2})(?::(\d{2})|시\s*(\d{1,2})?\s*분?)\s*이후/);
    if (sm) {
      var sh = Number(sm[2]), smin = Number(sm[3] || sm[4] || 0);
      if (sm[1] === '오후' && sh < 12) sh += 12;
      if (sh <= 24 && smin < 60) ranges.push([sh * 60 + smin, 24 * 60]);
    }
  }
  if (ranges.length) {
    if (weekendPossible) return { kind: '적합', reason: '주말 가능' };
    var evening = ranges.some(function (r) { return r[1] > 18 * 60; });
    if (weekdayPossible && evening) {
      return { kind: '적합', reason: '평일 18시 이후 가능' };
    }
    if (weekdayPossible && !evening) {
      return { kind: '부적합', reason: '평일 18시 전만 가능' };
    }
    return { kind: '미확인', reason: '요일 확인 불가' };
  }
  if (weekendFlag || possible['토'] || possible['일']) {
    return { kind: '적합', reason: '주말 요일 확인(시간 미확인)' };
  }
  return { kind: '미확인', reason: '체험시간 미확인' };
}

// 최종 행 값으로 파생 열을 재계산한다. parserHint는 파서가 보낸
// '추천(...)'/'후보' 표시(없으면 기존 행의 추천 표시에서 복원).
// 추천 기준: 포함지역 경쟁률 5:1 이상 또는 신청 300명 이상 = 본리스트,
// 포함지역 3:1~5:1 또는 수도권(제외지역 제외) 20:1 이상·신청 400명 이상
// = 조건밖 추천.
// 신청함·만료·제외지역·시간 부적합은 추천에서 분리해 제외로 표시한다.
// 마지막 확인('마지막 확인 회차'·'확인 일시' 중 늦은 날짜)이 3일 이상
// 지난 행도 만료로 처리한다(2026-12-24 사용자 승인, 옛 행 재고 정리).
// 파싱·조회에서 다시 확인되면 확인 일시가 갱신돼 자동으로 되살아난다.
function parserCandidateLastCheckedIso_(row, col) {
  var best = '';
  ['마지막 확인 회차', '확인 일시'].forEach(function (header) {
    // 날짜형 셀(Date)도 읽도록 문자열화하지 않은 원본 값을 넘긴다.
    var v = header in col ? parserDateOnly_(row[col[header]]) : '';
    if (/^\d{4}-\d{2}-\d{2}$/.test(v) && v > best) best = v;
  });
  return best;
}

// 알짜 조건(지역·제공·경쟁률·시간)에 맞아 만료를 미룰 행인지 본다.
// 부평·서구/서해구·청라·계양·부천·강서 4만원, 고양·김포 7만원, 그 밖의 포함
// 지역 5만원 이상. 금액이 없으면 2인·세트처럼 메뉴가 구체적일 때만 남긴다.
function parserStaleHold_(row, col, applyIso, todayIso, status) {
  if (!applyIso || applyIso < todayIso) return false;
  if (/^(미선정|종료|만료|취소)/.test(status)) return false;
  var regionText = parserRowText_(row, col, '지역');
  var name = parserRowText_(row, col, '업체명');
  var region = parserRegionKind_(regionText, name);
  if (region.kind !== '포함' && region.kind !== '김포') return false;
  var offer = parserRowText_(row, col, '제공');
  var amount = parserOfferAmount_(offer);
  var place = regionText + ' ' + name;
  var need = parserGemNeed_(region.kind, place);
  if (amount !== '' && amount < need) return false;
  if (amount === '' && !/2인|세트|코스|뷔페|무한리필|모둠|모듬|숙박/.test(offer)) return false;
  var ratio = parserCandidateRatio_(row, col).ratio;
  var limit = /리뷰노트/.test(parserRowText_(row, col, '플랫폼')) ? 40 : 20;
  if (ratio !== '' && ratio > limit && !(amount !== '' && amount >= 80000)) return false;
  var time = parserTimeClass_(parserRowText_(row, col, '체험시간'),
    parserRowText_(row, col, '가능 요일'), parserRowText_(row, col, '불가 요일'));
  if (time.kind === '부적합' && !(amount !== '' && amount >= 150000)) return false;
  return true;
}

// 음식점·카페가 아닌 캠페인(미용·안경·세차·강습 등)인지 본다(2026-12-29).
// 저장소 candidate_filter_common.py의 is_non_food와 같은 기준이다.
// 추천 여부는 실행 때마다 새로 계산되므로 여기서 걸러야 되돌아가지 않는다.
var PARSER_NON_FOOD_RE_ = /헤어(?!질)|브로우|눈썹|반영구|필라테스|(?<!필)요가(?!든)|골프|왁싱|마사지|테라피|에스테틱|네일|학원|레슨|\bpt\b|안경|콘택트\s*렌즈|수강|강습|뷰티(?!풀)|(?<![가-힣])신점|보살|타로|(?<!회)사주|상담|테일러|셔츠|세차|문신|타투|염색|(?<!요거)커트(?!러리)|컷트|바버|미용|두피|각질|산소케어|웰니스|헬스|피트니스|점핑|스터디|스튜디오|사진관|액자|한의원|의원|치과|병원|클리닉|힐링센터|태닝|스파(?!게티|이시|이스|클|크)|(?<![가-힣])펌(?!킨|프)|수영장|스윔|클라이밍|볼링|방탈출|꽃집|플라워|꽃다발|세탁|인테리어|반려견\s*미용|스킨(?!십)|에스떼|메이크업|윤곽|체형|재활|바디\s*(?:관리|케어)|셀룰라이트|아크네|리프팅|매트리스|카페트|리셋\s*케어|속\s*눈썹|안마|도수|LDM|탈모|관리\s*1\s*회|1\s*회\s*관리|발레|복싱|주짓수|태권도|향수|조향|원데이\s*클래스|(?<!무)한복(?!어|집)|가발|가르마/i;
var PARSER_FOOD_RE_ = /식사|국밥|고기|한우|갈비|삼겹|곱창|족발|보쌈|치킨|피자|파스타|초밥|(?<!\d)(?<!\d )회\b|횟집|짬뽕|탕수육|국수|냉면|찌개|전골|샤브|커피|음료|디저트|케이크|베이커리|브런치|돈까스|덮밥|김밥|떡볶이|메뉴|식당|오마카세|코스\s*요리/;
var PARSER_SKIN_RE_ = /피부\s*(?:관리|과|샵|케어)/;
var PARSER_STRONG_NON_FOOD_RE_ = /소개팅|웨딩\s*(?:홀|상담)|코어\s*체험|결혼\s*상담/;
var PARSER_BODY_NAME_RE_ = /[가-힣]바디(?![가-힣])/;
function parserIsNonFood_(name, offer) {
  name = String(name || '');
  offer = String(offer || '').slice(0, 200);
  if (PARSER_NON_FOOD_RE_.test(name) || PARSER_SKIN_RE_.test(name) ||
      PARSER_BODY_NAME_RE_.test(name) ||
      PARSER_STRONG_NON_FOOD_RE_.test(name + '\n' + offer)) return true;
  if (!PARSER_NON_FOOD_RE_.test(offer) && !PARSER_SKIN_RE_.test(offer)) return false;
  return !PARSER_FOOD_RE_.test(name + '\n' + offer);
}

function parserRecomputeCandidateDerived_(row, col, parserHint,
    missingReasons) {
  var changed = [];
  var today = parserTodayKst_();
  var todayIso = parserIsoDate_(today.getFullYear(), today.getMonth() + 1,
    today.getDate());

  // 빈칸 사유: payload로 온 사유를 우선하고, 사유가 안 온 전체 행
  // 재계산에서는 기존 '보완 필요' 셀의 '제공: 사유' 표기를 이어받아
  // 사유가 사라지지 않게 한다(값이 채워지면 항목 자체가 빠진다).
  missingReasons = missingReasons || {};
  function missingReasonFor_(label, incoming) {
    if (incoming) return incoming;
    var parts = parserRowText_(row, col, '보완 필요').split(', ');
    for (var i = 0; i < parts.length; i++) {
      if (parts[i].indexOf(label + ': ') === 0) {
        return parts[i].slice(label.length + 2);
      }
    }
    return '';
  }
  var benefitReason = missingReasonFor_('제공', missingReasons.benefit);
  var applyReason = missingReasonFor_('신청 마감', missingReasons.applyEnd);
  var reviewReason = missingReasonFor_('리뷰 마감',
    missingReasons.reviewEnd);

  // 날짜 정규화: 기존 행의 M/D 표기도 ISO로 바꾼다.
  // 진짜 만료 행(신청 마감이 30일 넘게 지남)은 연도를 올려 되살리지 않는다.
  var rawApply = '신청 마감' in col ? row[col['신청 마감']] : '';
  var rawReview = '리뷰 마감' in col ? row[col['리뷰 마감']] : '';
  var pair = parserNormalizeDatePair_(rawApply, rawReview, true);
  if (pair[0]) parserForceSet_(row, col, changed, '신청 마감', pair[0]);
  if (pair[1]) parserForceSet_(row, col, changed, '리뷰 마감', pair[1]);
  var applyDate = pair[0] || parserDateOnly_(rawApply);
  var reviewDate = pair[1] || parserDateOnly_(rawReview);
  var applyIso = /^\d{4}-\d{2}-\d{2}$/.test(applyDate) ? applyDate : '';
  var reviewIso = /^\d{4}-\d{2}-\d{2}$/.test(reviewDate) ? reviewDate : '';
  var alwaysOpen = /상시/.test(applyDate);

  // 신청 상태·대조 빈칸/레거시 '추천(...)' 정리
  var status = parserRowText_(row, col, '신청 상태');
  var check = parserRowText_(row, col, '신청목록 대조');
  if (!parserHint) {
    var legacy = parserRowText_(row, col, '추천 여부');
    var legacyReason = parserRowText_(row, col, '추천 사유');
    if (legacy.indexOf('추천(플랫폼별 최소 1건)') === 0 ||
        legacyReason.indexOf('플랫폼별 최소 1건') >= 0) {
      parserHint = '추천(플랫폼별 최소 1건)';
    } else if (status.indexOf('추천') === 0) {
      parserHint = status;
    }
  }
  if (status.indexOf('추천') === 0 || !status ||
      status === '신청목록 확인불가') {
    status = check.indexOf('대조 완료') === 0 ? '미신청'
      : parserAppliedUncheckedLabel_(
          parserRowText_(row, col, '플랫폼'), '', check);
    parserForceSet_(row, col, changed, '신청 상태', status);
  }
  if (parserIsAppliedStatus_(status)) {
    if (check.indexOf('대조 완료') !== 0) {
      check = '대조 완료';
      parserForceSet_(row, col, changed, '신청목록 대조', check);
    }
  } else if (!check || check === '확인 불가' ||
             check.indexOf('확인 불가(시트 대조') === 0 ||
             check.indexOf('확인 불가(이번 회차') === 0) {
    check = parserAppliedUncheckedLabel_(
      parserRowText_(row, col, '플랫폼'), '', check);
    parserForceSet_(row, col, changed, '신청목록 대조', check);
  }

  // 만료 여부·날짜 확인
  // 마지막 확인이 3일 이상 지났으면 신청 마감이 남아 있어도 만료 처리한다.
  // 신청함·선정 행은 신청내역이 기준이라 이 규칙으로 만료시키지 않는다.
  // 확인 날짜를 읽을 수 없는 행은 판단하지 않는다(기존 판정 유지).
  var lastCheckedIso = parserCandidateLastCheckedIso_(row, col);
  var staleChecked = !!lastCheckedIso &&
    !parserIsAppliedStatus_(status) &&
    Math.round((today - new Date(lastCheckedIso + 'T00:00:00')) / 86400000) >= 3;
  // 알짜 조건에 맞고 신청 마감이 남은 행은 3일이 지나도 만료시키지 않고
  // '마감 전 재확인'으로 남긴다(2026-12-28 사용자 승인).
  var staleHold = staleChecked && parserStaleHold_(row, col, applyIso,
    todayIso, status);
  if (staleHold) staleChecked = false;
  var expiry;
  if (staleChecked) expiry = '만료';
  else if (status === '만료' || status === '종료') expiry = '만료';
  else if (applyIso && applyIso < todayIso) expiry = '만료';
  else if (!applyIso && !alwaysOpen && reviewIso && reviewIso < todayIso) {
    expiry = '만료';
  } else if (alwaysOpen || (applyIso && applyIso >= todayIso)) expiry = '유효';
  else expiry = '확인 불가';
  parserForceSet_(row, col, changed, '만료 여부', expiry);

  var reviewRelative = !reviewIso &&
    /(상시|선정|발표|체험|방문).{0,12}(이내|등록)|일주일|\d+\s*주일?\s*(이내|내)/.test(reviewDate);
  var dateMissing = [];
  if (!applyIso && !alwaysOpen) {
    dateMissing.push('신청 마감 확인 불가' +
      (applyReason ? '(' + applyReason + ')' : ''));
  }
  if (!reviewIso && !reviewRelative) {
    dateMissing.push('리뷰 마감 확인 불가' +
      (reviewReason ? '(' + reviewReason + ')' : ''));
  }
  if (applyIso && reviewIso && reviewIso < applyIso) {
    dateMissing.push('리뷰 마감이 신청 마감보다 빠름(확인 필요)');
  }
  parserForceSet_(row, col, changed, '날짜 확인',
    dateMissing.length ? dateMissing.join(', ')
      : (alwaysOpen ? '확인 완료(상시모집)' : '확인 완료'));

  // 링크·시간 확보 여부·실패 원인: 실제 셀 값 기준으로 다시 계산
  var link = parserCleanLink_(parserRowText_(row, col, '링크'));
  if (link && link !== parserRowText_(row, col, '링크')) {
    parserForceSet_(row, col, changed, '링크', link);
  }
  var timeText = parserRowText_(row, col, '체험시간');
  var hasLink = parserIsHttpLink_(link);
  var hasTime = !parserIsPlaceholder_(timeText);
  parserForceSet_(row, col, changed, '링크·시간 확보 여부',
    (hasLink ? '링크 확보' : '링크 미확보') + ', ' +
    (hasTime ? '시간 확보' : '시간 미확보'));
  var failures = [];
  if (!hasLink) failures.push('링크 미확보');
  if (!hasTime) failures.push('시간 미확인');
  if (parserIsPlaceholder_(parserRowText_(row, col, '제공')) &&
      benefitReason) {
    failures.push('제공: ' + benefitReason);
  }
  if (!applyIso && !alwaysOpen && applyReason) {
    failures.push('신청 마감: ' + applyReason);
  }
  parserForceSet_(row, col, changed, '실패 원인', failures.join(', '));

  // 지역·경쟁률·시간 판정
  var region = parserRegionKind_(parserRowText_(row, col, '지역'),
    parserRowText_(row, col, '업체명'));
  var cr = parserCandidateRatio_(row, col);
  // 신청자수·모집인원이 둘 다 있으면 경쟁률 셀을 그 값으로 동기화하고
  // 쉼표·단위가 붙은 숫자 셀을 숫자로 통일한다(낡은 경쟁률 방지).
  if (cr.applicants !== '' && cr.recruit) {
    var syncedRatio = Math.round((cr.applicants / cr.recruit) * 10) / 10;
    parserForceSet_(row, col, changed, '경쟁률', syncedRatio.toFixed(1) + ':1');
    parserForceSet_(row, col, changed, '신청자수', cr.applicants);
    parserForceSet_(row, col, changed, '모집인원', cr.recruit);
    cr.ratio = syncedRatio;
  }
  var timeClass = parserTimeClass_(timeText,
    parserRowText_(row, col, '가능 요일'),
    parserRowText_(row, col, '불가 요일'));

  // 보완 필요: 비어 있거나 확인이 안 된 항목을 명시한다(없으면 '없음').
  var needs = [];
  if (parserIsPlaceholder_(parserRowText_(row, col, '업체명'))) needs.push('업체명');
  if (parserIsPlaceholder_(parserRowText_(row, col, '지역'))) needs.push('지역');
  // '확인 불가'로 적힌 제공도 보완 필요로 센다(채워진 값으로 보지 않음).
  // 빈칸 사유가 오면 '제공: 상세 미조회(상한)'처럼 사유까지 표시한다.
  if (parserIsPlaceholder_(parserRowText_(row, col, '제공'))) {
    needs.push(benefitReason ? '제공: ' + benefitReason : '제공');
  }
  if (!hasTime) needs.push('체험시간');
  if (!applyIso && !alwaysOpen) {
    needs.push(applyReason ? '신청 마감: ' + applyReason : '신청 마감');
  }
  if (!reviewIso && !reviewRelative) {
    needs.push(reviewReason ? '리뷰 마감: ' + reviewReason : '리뷰 마감');
  }
  if (!hasLink) needs.push('링크');
  if (cr.ratio === '' && cr.applicants === '') needs.push('경쟁률');
  if (check.indexOf('대조 완료') !== 0) needs.push('신청목록 대조');
  if (staleHold) needs.push('마감 전 재확인');
  parserForceSet_(row, col, changed, '보완 필요',
    needs.length ? needs.join(', ') : '없음');

  // 추천 여부·사유
  var ratioText = cr.ratio === '' ? '경쟁률 미확인'
    : '경쟁률 ' + Number(cr.ratio).toFixed(1) + ':1';
  var applicantsText = cr.applicants === '' ? ''
    : '신청 ' + cr.applicants + '명';
  var caveats = [];
  if (timeClass.kind === '미확인') caveats.push('시간 확인불가');
  if (check.indexOf('대조 완료') !== 0) caveats.push(
    check.indexOf('신청목록 대조 불가') === 0 ? check
      : '신청목록 대조 불가');
  if (!hasLink) caveats.push('링크 미확보');
  if (expiry === '확인 불가') caveats.push('만료 여부 확인 불가');
  if (staleHold) caveats.push('마감 전 재확인(마지막 확인 ' + lastCheckedIso + ')');

  var recommend, reason;
  if (parserIsAppliedStatus_(status)) {
    recommend = '제외(신청함)';
    reason = '신청 상태 ' + status;
  } else if (status === '미선정') {
    recommend = '제외(미선정)';
    reason = '신청 상태 미선정';
  } else if (expiry === '만료') {
    recommend = '제외(만료)';
    reason = staleChecked
      ? '마지막 확인 ' + lastCheckedIso + ', 3일 이상 미확인이라 만료 처리' +
        (applyIso ? ' (신청 마감 ' + applyIso + ')' : '')
      : (applyIso ? '신청 마감 ' + applyIso + ' 경과' : '마감 경과/종료');
  } else if (parserIsNonFood_(parserRowText_(row, col, '업체명'),
             parserRowText_(row, col, '제공'))) {
    recommend = '제외(비음식)';
    reason = '음식점·카페가 아닌 캠페인';
  } else if (region.kind === '제외') {
    recommend = '제외(제외지역)';
    reason = '제외지역(' + region.token + ')';
  } else if (timeClass.kind === '부적합') {
    recommend = '제외(시간 부적합)';
    reason = timeClass.reason + ' (평일 18시 이후·주말 불가)';
  } else if (region.kind === '미확인') {
    recommend = '판단불가(지역 미확인)';
    reason = '지역 미확인, ' + ratioText;
  } else if (region.kind === '김포' &&
             parserGimpoOfferOk_(parserRowText_(row, col, '제공'))) {
    recommend = '조건밖 추천';
    reason = '김포 2순위(본리스트 제외, 제공 괜찮음), ' + ratioText +
      (applicantsText ? ', ' + applicantsText : '') + ', ' +
      timeClass.reason;
  } else if (region.kind === '김포') {
    recommend = '비추천(김포·제공 미달)';
    reason = '김포 2순위이나 제공 미확인/미달이라 추천 제외, ' + ratioText;
  } else if (region.kind === '포함' &&
             ((cr.ratio !== '' && cr.ratio >= 5) ||
              (cr.applicants !== '' && cr.applicants >= 300))) {
    recommend = '본리스트 추천';
    reason = '포함지역(' + region.token + '), ' + ratioText +
      (applicantsText ? ', ' + applicantsText : '') + ', ' + timeClass.reason;
  } else if (region.kind === '포함' && cr.ratio !== '' && cr.ratio >= 3) {
    recommend = '조건밖 추천';
    reason = '포함지역(' + region.token + ') 3:1~5:1, ' + ratioText +
      ', ' + timeClass.reason;
  } else if (region.kind === '수도권' &&
             ((cr.ratio !== '' && cr.ratio >= 20) ||
              (cr.applicants !== '' && cr.applicants >= 400))) {
    recommend = '조건밖 추천';
    reason = '수도권(' + region.token + ') ' +
      (cr.applicants !== '' && cr.applicants >= 400
        ? '신청 400명 이상' : '20:1 이상') + ', ' + ratioText +
      (applicantsText ? ', ' + applicantsText : '') + ', ' +
      timeClass.reason;
  } else if (parserHint === '추천(플랫폼별 최소 1건)' &&
             (region.kind === '포함' || region.kind === '수도권')) {
    recommend = '조건밖 추천';
    reason = '플랫폼별 최소 1건(파서 표시), ' + region.kind + '(' +
      region.token + '), ' + ratioText + ', ' + timeClass.reason;
  } else if (cr.ratio === '' && cr.applicants === '') {
    recommend = '판단불가(경쟁률 미확인)';
    reason = region.kind + '(' + region.token + '), 경쟁률 미확인';
  } else if (region.kind === '포함' && cr.ratio !== '' &&
             Number(parserOfferAmount_(parserRowText_(row, col, '제공')) || 0) >=
             parserGemNeed_(region.kind, parserRowText_(row, col, '지역') + ' ' +
               parserRowText_(row, col, '업체명'))) {
    // 경쟁률이 낮아도 제공이 좋으면 당첨이 쉬운 후보다(2026-12-29).
    recommend = '조건밖 추천';
    reason = '당첨 쉬움·제공 좋음, 포함지역(' + region.token + '), ' + ratioText +
      (applicantsText ? ', ' + applicantsText : '') + ', ' + timeClass.reason;
  } else if (region.kind === '포함') {
    recommend = '비추천';
    reason = '포함지역(' + region.token + ') 경쟁률 미달, ' + ratioText +
      (applicantsText ? ', ' + applicantsText : '');
  } else {
    recommend = '비추천(지역 밖)';
    reason = region.kind + '(' + region.token + '), ' + ratioText +
      (applicantsText ? ', ' + applicantsText : '');
  }
  // 신청 마감 임박도(D-day)를 사유에 붙여 보고에서 바로 보이게 한다.
  if (applyIso && expiry !== '만료') {
    var dday = Math.round(
      (new Date(applyIso + 'T00:00:00') - today) / 86400000);
    if (dday >= 0 && dday <= 14) {
      reason += ' / 신청 마감 ' + applyIso + ' (D-' + dday + ')';
    }
  }
  if (((parserHint === '후보' || parserHint.indexOf('추천') === 0) &&
       recommend.indexOf('추천') < 0 &&
       recommend.indexOf('제외') !== 0)) {
    reason += ' / 파서 후보 표시와 시트 기준 불일치';
  }
  if (caveats.length && recommend.indexOf('제외') !== 0) {
    reason += ' / ' + caveats.join(', ');
  }
  parserForceSet_(row, col, changed, '추천 여부', recommend);
  parserForceSet_(row, col, changed, '추천 사유', reason);
  return changed;
}

// '후보 상태' 전체 행의 파생 열을 재계산해 바뀐 셀만 쓴다.
// 기존 행의 빈칸(만료 여부·신청목록 대조 등)과 낡은 값, M/D 날짜,
// 링크 확보 표시 불일치를 payload와 무관하게 바로잡기 위함이다.
function refreshParserCandidateDerived_(ss) {
  var sheet = ss.getSheetByName(PARSER_CANDIDATE_SHEET_);
  if (!sheet || sheet.getLastRow() < 2) {
    return { rowsChanged: 0, dateCellsChanged: 0 };
  }
  var headers = parserEnsureHeaders_(sheet, PARSER_CANDIDATE_EXTRA_HEADERS_);
  var col = parserHeaderMap_(headers);
  var width = headers.length;
  var rows = sheet.getRange(2, 1, sheet.getLastRow() - 1, width).getValues();
  var rowsChanged = 0, dateCellsChanged = 0;
  rows.forEach(function (row, i) {
    if (!parserRowText_(row, col, '플랫폼') &&
        !parserRowText_(row, col, '업체명')) return;
    var changed = parserRecomputeCandidateDerived_(row, col, '');
    if (!changed.length) return;
    rowsChanged++;
    changed.forEach(function (cIdx) {
      if (cIdx === col['신청 마감'] || cIdx === col['리뷰 마감']) {
        dateCellsChanged++;
      }
    });
    parserWriteChangedCells_(sheet, i + 2, row, changed);
  });
  return { rowsChanged: rowsChanged, dateCellsChanged: dateCellsChanged };
}

function parserNameKey_(platform, storeName, region) {
  var name = parserCleanName_(storeName).replace(/\s+/g, '').toLowerCase();
  if (!name) return '';
  var reg = parserText_(region).replace(/\s+/g, '');
  return platform + '|name:' + name + (reg ? '|' + reg : '');
}

function parserItemKeys_(platform, campaignId, link, storeName, region) {
  var keys = [];
  if (campaignId) keys.push(platform + '|id:' + campaignId);
  if (parserIsHttpLink_(link)) {
    keys.push(platform + '|link:' + parserNormalizeLink_(link));
    var idFromLink = parserIdFromLink_(link);
    if (idFromLink) keys.push(platform + '|id:' + idFromLink);
  }
  // 업체명 키는 ID·링크가 없는 item에서만 쓴다. ID가 있는 새 캠페인이
  // 같은 업체의 옛 행에 잘못 합쳐지는 것을 막기 위함이다.
  if (!keys.length && storeName) {
    var nk = parserNameKey_(platform, storeName, region);
    if (nk) keys.push(nk);
    var nkNoRegion = parserNameKey_(platform, storeName, '');
    if (nkNoRegion && nkNoRegion !== nk) keys.push(nkNoRegion);
  }
  return keys;
}

function parserRowKeys_(row, col) {
  var platform = '플랫폼' in col ? parserText_(row[col['플랫폼']]) : '';
  if (!platform) return [];
  var campaignId = '캠페인ID' in col ? parserText_(row[col['캠페인ID']]) : '';
  var link = '링크' in col ? parserText_(row[col['링크']]) : '';
  var keys = parserItemKeys_(platform, campaignId, link);
  // 기존 행은 업체명 키도 등록해 ID·링크 없는 item이 찾아올 수 있게 한다.
  var storeName = '업체명' in col ? parserText_(row[col['업체명']]) : '';
  var region = '지역' in col ? parserText_(row[col['지역']]) : '';
  [parserNameKey_(platform, storeName, region),
   parserNameKey_(platform, storeName, '')].forEach(function (k) {
    if (k && keys.indexOf(k) < 0) keys.push(k);
  });
  return keys;
}

function parserNormalizeLink_(link) {
  var s = parserCleanLink_(link).toLowerCase();
  s = s.split('#')[0];
  // http/https·www 차이는 같은 캠페인으로 본다.
  s = s.replace(/^http:\/\//, 'https://').replace(/^(https:\/\/)www\./, '$1');
  var qIdx = s.indexOf('?');
  var base = qIdx >= 0 ? s.slice(0, qIdx) : s;
  var query = qIdx >= 0 ? s.slice(qIdx + 1) : '';
  base = base.replace(/\/+$/, '');
  if (!query) return base;
  // 추적용 쿼리만 제거하고 의미 있는 쿼리는 순서와 무관하게 비교한다.
  var kept = query.split('&').filter(function (pair) {
    var key = pair.split('=')[0];
    return pair && !/^(?:wtu_from|utm_.*|fbclid|gclid|igshid|_gl|spm|mc_cid|mc_eid|yclid|msclkid|ref|referer|source)$/.test(key);
  }).sort();
  return kept.length ? base + '?' + kept.join('&') : base;
}

function parserIdFromLink_(link) {
  var s = String(link);
  var q = s.match(
    /[?&](?:cp_id|campaign_id|campaignId|number|idx|seq|no|id|c)=(\d{3,})/i);
  if (q) return q[1];
  var path = s.split('?')[0].replace(/\/$/, '');
  var m = path.match(/\/(\d{3,})$/);
  if (!m) return '';
  // 연도(2026)나 날짜(20261220) 같은 경로 조각은 캠페인 ID로 보지 않는다.
  if (/^(19|20)\d{2}$/.test(m[1])) return '';
  if (/^(19|20)\d{6}$/.test(m[1])) return '';
  return m[1];
}

// HTML 엔티티·태그·제로폭 문자를 걷어낸다.
function parserStripHtml_(v) {
  return parserText_(v)
    .replace(/<[^>]*>/g, ' ')
    .replace(/&nbsp;/gi, ' ').replace(/&amp;/gi, '&')
    .replace(/&lt;/gi, '<').replace(/&gt;/gi, '>')
    .replace(/&quot;/gi, '"').replace(/&#39;|&apos;/gi, "'")
    .replace(/[\u200b-\u200d\ufeff]/g, '')
    .replace(/\s+/g, ' ').trim();
}

function parserCleanName_(v) {
  var s = parserText_(v).replace(/^href=(?:"[^"]*"|'[^']*')>\s*/, '');
  return parserStripHtml_(s);
}

// RSC/React 내부 토큰 업체명 판정(2026-12-24 위유 사례). 파서가
// 고쳐졌어도 옛 payload·다른 플랫폼 쓰레기가 복원된 실제 업체명을
// 다시 덮지 못하게 병합 단계에서 한 번 더 거부한다.
function parserIsGarbageName_(v) {
  var s = parserText_(v).replace(/\s+/g, ' ').trim();
  if (!s) return true;
  if (/LoadingBoundary|BoundaryProvider|Suspense|__next|next_f|webpack|turbopack|ReactDOM|hydrat|className|children|self\.__next|push\(\[/i.test(s)) {
    return true;
  }
  if (/["{}\[\]\\]|",|":/.test(s)) return true;
  // 공백 없는 CamelCase 3단어 이상은 컴포넌트 이름이다.
  if (/^[A-Z][a-z]+(?:[A-Z][a-z]+){2,}$/.test(s)) return true;
  if (/^[A-Za-z_$][\w$]*$/.test(s) && s.length >= 24) return true;
  return false;
}

function parserCleanLink_(v) {
  var s = parserText_(v);
  var m = s.match(/href=(?:"([^"]+)"|'([^']+)')/);
  if (m) s = m[1] || m[2];
  var md = s.match(/\]\((https?:\/\/[^)\s]+)\)/);
  if (md) s = md[1];
  s = s.replace(/&amp;/gi, '&').replace(/[),.;]+$/, '').trim();
  // javascript:/data: 등 링크가 아닌 값은 버린다.
  if (/^(javascript|data|vbscript):/i.test(s)) return '';
  return s;
}

function parserCleanOffer_(v) {
  var s = parserStripHtml_(v);
  if (!s || s.indexOf('href=') === 0 || parserIsPlaceholder_(s)) return '';
  if (parserIsOfferGarbage_(s)) return '';
  // CSS 클래스 토큰 잔재('qz-collapse' 등)는 제공이 아니다.
  if (/^[a-z][a-z0-9_-]*$/.test(s)) return '';
  var good = /\d[\d,]*\s*(원|만원)|식사권|이용권|체험권|세트|인분|코스|무료|제공|상품권|\d+인/.test(s);
  // 짧아도 '2인' 같은 실제 제공은 살리고, 안내문 패턴만 쓰레기로 본다.
  if (s.length < 3 && !good) return '';
  if (!good && (/확인하시어|환불해야|신청해주시기|유의사항/.test(s) ||
      s.length > 200 || (s.split(',').length - 1 >= 3))) return '';
  return s;
}

// 명백한 안내문 쓰레기인지(기존 셀을 지울 때 쓰는 엄격한 기준).
function parserIsOfferGarbage_(v) {
  var s = parserText_(v);
  return /^href=/.test(s) || /^[a-z][a-z0-9_-]*$/.test(s) ||
    /확인하시어|환불해야|신청해주시기|유의사항을 확인/.test(s) ||
    /^제공 ?내역$|type="?hidden|체험기간 연장이 불가능|^(서울|경기|인천)[^\[]{1,8}\]$/.test(s);
}

/* ---------------- '블로그 체험단' N~U열 빈칸 채움 ----------------
 * 전체 주소·가까운 역·예약 조건·체험 가이드·키워드·포스팅 가이드·
 * 경쟁률·티맵 링크를 payload(appliedItems/candidateItems)와
 * '신청내역'·'후보 상태' 기존 값으로 채운다. 빈칸·자리표시만 채우고
 * 기존 값은 절대 덮지 않는다. 후보 값은 신청/선정 상태이거나
 * 플랫폼+업체명이 후보 안에서 유일할 때만 써서 동명 타 캠페인을 막는다.
 */
var PARSER_BLOG_SHEET_ = '블로그 체험단';
var PARSER_BLOG_FILL_HEADERS_ = [
  '전체 주소', '가까운 역', '예약 조건', '체험 가이드', '키워드',
  '포스팅 가이드', '경쟁률', '티맵 링크'
];

// 업체명 정규화: 앞 번호('8. ')·공백 제거, 소문자화.
function parserBlogNameKey_(platform, storeName) {
  var name = parserCleanName_(storeName)
    .replace(/^\d+\s*[.)]\s*/, '')
    .replace(/\s+/g, '').toLowerCase();
  if (!name || !parserText_(platform)) return '';
  return parserText_(platform) + '|bname:' + name;
}

function parserBlogNameKeys_(platform, storeName) {
  var keys = [];
  var full = parserBlogNameKey_(platform, storeName);
  if (full) keys.push(full);
  // 괄호 지점 표기를 뗀 이름도 보조 키로 둔다(예: '업체명(부평점)').
  var stripped = parserCleanName_(storeName).replace(/\([^)]*\)\s*$/, '');
  var alt = parserBlogNameKey_(platform, stripped);
  if (alt && keys.indexOf(alt) < 0) keys.push(alt);
  return keys;
}

// 경쟁률 표기: 신청/모집이 있으면 '340/10 34.0:1', 없으면 '34.0:1'.
function parserCompetitionText_(applicants, recruit, ratio) {
  var a = parserCount_(applicants);
  var r = parserCount_(recruit);
  var ratioNum = parserCount_(ratio);
  if (ratioNum === '' && a !== '' && r) {
    ratioNum = Math.round((a / r) * 10) / 10;
  }
  var ratioText = ratioNum === '' ? '' : Number(ratioNum).toFixed(1) + ':1';
  if (a !== '' && r) {
    return a + '/' + r + (ratioText ? ' ' + ratioText : '');
  }
  return ratioText;
}

// 티맵 링크: payload 링크(tmap://·tmap.life)나 명시 좌표로만 만든다.
// 주소만 넣은 링크는 도착지가 빈칸으로 떠서 만들지 않는다.
function parserTmapUrl_(item) {
  var url = parserText_(item && item.tmapUrl);
  if (/^tmap:\/\/[^\s]+$/i.test(url) ||
      /^https:\/\/tmap\.life\/[^\s]+$/i.test(url)) return url;
  var lat = parserNumber_(item && (item.latitude !== undefined
    ? item.latitude : (item.lat !== undefined ? item.lat : item.goaly)));
  var lng = parserNumber_(item && (item.longitude !== undefined
    ? item.longitude : (item.lng !== undefined ? item.lng
      : (item.lon !== undefined ? item.lon : item.goalx))));
  if (lat === '' || lng === '' || lat < 33 || lat > 39.5 ||
      lng < 124 || lng > 132) return '';
  var goalName = parserCleanName_(item.storeName) ||
    parserText_(item.address);
  return 'tmap://route?referrer=com.skt.Tmap&goalx=' + lng +
    '&goaly=' + lat + '&goalname=' + encodeURIComponent(goalName);
}

// payload item -> 블로그 채움 값 묶음
function parserBlogValuesFromItem_(item) {
  return {
    '전체 주소': parserText_(item.address),
    '가까운 역': parserText_(item.nearestStation),
    '예약 조건': parserText_(item.reservationCondition ||
      item.reservationGuide || item.reservation),
    '체험 가이드': parserText_(item.businessGuide),
    '키워드': parserText_(item.keywords),
    '포스팅 가이드': parserText_(item.postingGuide),
    '경쟁률': parserCompetitionText_(item.applicants, item.recruit,
      item.competitionRatio),
    '티맵 링크': parserTmapUrl_(item)
  };
}

// 시트 행 -> 블로그 채움 값 묶음 (신청내역/후보 상태 헤더 기준)
function parserBlogValuesFromRow_(row, col) {
  function v(header) { return parserRowText_(row, col, header); }
  var applicants = v('신청자수');
  var recruit = v('모집인원');
  var ratio = v('경쟁률');
  var pair = v('신청자수/모집인원').match(/([\d,]+)\s*\/\s*([\d,]+)/);
  if (pair && !applicants) {
    applicants = pair[1].replace(/,/g, '');
    recruit = pair[2].replace(/,/g, '');
  }
  var ratioNum = ratio.match(/([\d.]+)\s*:\s*1/);
  return {
    '전체 주소': v('전체 주소'),
    '가까운 역': v('가까운 역'),
    '예약 조건': v('예약 조건'),
    '체험 가이드': v('체험 가이드'),
    '키워드': v('키워드'),
    '포스팅 가이드': v('포스팅 가이드'),
    '경쟁률': parserCompetitionText_(applicants, recruit,
      ratioNum ? ratioNum[1] : ''),
    '티맵 링크': v('티맵 링크')
  };
}

function fillParserBlogBlanks_(ss, data) {
  var sheet = ss.getSheetByName(PARSER_BLOG_SHEET_);
  if (!sheet || sheet.getLastRow() < 2) return 0;
  var headers = parserReadHeaders_(sheet);
  var col = parserHeaderMap_(headers);
  if (!('업체명' in col) || !('플랫폼' in col)) return 0;
  var fillCols = PARSER_BLOG_FILL_HEADERS_.filter(function (h) {
    return h in col;
  });
  if (!fillCols.length) return 0;
  var width = headers.length;
  var lastRow = sheet.getLastRow();
  var rows = sheet.getRange(2, 1, lastRow - 1, width).getValues();

  // 체험단 링크 열은 표시 텍스트('O')일 수 있어 수식의 HYPERLINK URL도 본다.
  var linkHeader = '체험단 링크' in col ? '체험단 링크'
    : ('링크' in col ? '링크' : '');
  var linkFormulas = [];
  if (linkHeader) {
    try {
      linkFormulas = sheet.getRange(2, col[linkHeader] + 1,
        lastRow - 1, 1).getFormulas();
    } catch (e) { linkFormulas = []; }
  }

  // 값 풀: 키 -> {헤더: 값}. 먼저 넣은 값 우선
  // (payload 신청 > 신청내역 > 후보 상태 > payload 후보 순으로 넣는다).
  var pool = {};
  function poolAdd(keys, values) {
    keys.forEach(function (key) {
      if (!key) return;
      if (!pool[key]) pool[key] = {};
      PARSER_BLOG_FILL_HEADERS_.forEach(function (h) {
        var val = parserText_(values[h]);
        if (val && !parserIsPlaceholder_(val) && !pool[key][h]) {
          pool[key][h] = val;
        }
      });
    });
  }
  function itemKeys(item) {
    var platform = parserText_(item.platform);
    return parserItemKeys_(platform, parserText_(item.campaignId),
      parserCleanLink_(item.link), '', '')
      .concat(parserBlogNameKeys_(platform, item.storeName));
  }
  function rowKeys(row, rowCol) {
    var platform = parserRowText_(row, rowCol, '플랫폼');
    return parserRowKeys_(row, rowCol)
      .concat(parserBlogNameKeys_(platform,
        parserRowText_(row, rowCol, '업체명')));
  }

  (data.appliedItems || []).forEach(function (item) {
    if (item && typeof item === 'object') {
      poolAdd(itemKeys(item), parserBlogValuesFromItem_(item));
    }
  });
  // 선정 items(items 배열, targetSheet 블로그 체험단)도 같은 값으로 본다.
  (data.items || []).forEach(function (item) {
    if (item && typeof item === 'object' &&
        (!item.targetSheet || item.targetSheet === PARSER_BLOG_SHEET_)) {
      poolAdd(itemKeys(item), parserBlogValuesFromItem_(item));
    }
  });

  [['신청내역', false], [PARSER_CANDIDATE_SHEET_, true]].forEach(
    function (spec) {
      var src = ss.getSheetByName(spec[0]);
      if (!src || src.getLastRow() < 2) return;
      var srcHeaders = parserReadHeaders_(src);
      var srcCol = parserHeaderMap_(srcHeaders);
      var srcRows = src.getRange(2, 1, src.getLastRow() - 1,
        srcHeaders.length).getValues();
      var nameCounts = {};
      if (spec[1]) {
        srcRows.forEach(function (row) {
          parserBlogNameKeys_(parserRowText_(row, srcCol, '플랫폼'),
            parserRowText_(row, srcCol, '업체명')).forEach(function (k) {
              nameCounts[k] = (nameCounts[k] || 0) + 1;
            });
        });
      }
      srcRows.forEach(function (row) {
        if (spec[1]) {
          var status = parserRowText_(row, srcCol, '신청 상태');
          var nameKeys = parserBlogNameKeys_(
            parserRowText_(row, srcCol, '플랫폼'),
            parserRowText_(row, srcCol, '업체명'));
          var unique = nameKeys.length &&
            nameKeys.every(function (k) { return nameCounts[k] === 1; });
          if (!parserIsAppliedStatus_(status) && !unique) return;
        }
        poolAdd(rowKeys(row, srcCol),
          parserBlogValuesFromRow_(row, srcCol));
      });
    });

  var candItems = (data.candidateItems || []).filter(function (item) {
    return item && typeof item === 'object';
  });
  var candNameCounts = {};
  candItems.forEach(function (item) {
    parserBlogNameKeys_(item.platform, item.storeName)
      .forEach(function (k) {
        candNameCounts[k] = (candNameCounts[k] || 0) + 1;
      });
  });
  candItems.forEach(function (item) {
    var nameKeys = parserBlogNameKeys_(item.platform, item.storeName);
    var unique = nameKeys.length &&
      nameKeys.every(function (k) { return candNameCounts[k] === 1; });
    if (!parserIsAppliedStatus_(parserText_(item.status)) && !unique) return;
    poolAdd(itemKeys(item), parserBlogValuesFromItem_(item));
  });

  var filled = 0;
  rows.forEach(function (row, i) {
    var platform = parserRowText_(row, col, '플랫폼');
    var storeName = parserRowText_(row, col, '업체명');
    if (!platform || !storeName) return;
    var link = linkHeader ? parserCleanLink_(row[col[linkHeader]]) : '';
    if (!parserIsHttpLink_(link) && linkFormulas[i]) {
      var fm = parserText_(linkFormulas[i][0])
        .match(/HYPERLINK\(\s*"([^"]+)"/i);
      if (fm) link = fm[1];
    }
    var keys = parserItemKeys_(platform, '', link, '', '')
      .concat(parserBlogNameKeys_(platform, storeName));
    // 키 우선순위대로 값을 합친다(ID/링크 키가 업체명 키보다 우선).
    var merged = {};
    keys.forEach(function (key) {
      var values = pool[key];
      if (!values) return;
      fillCols.forEach(function (h) {
        if (!merged[h] && values[h]) merged[h] = values[h];
      });
    });
    fillCols.forEach(function (h) {
      var cur = parserText_(row[col[h]]);
      var val = merged[h];
      // 체험 가이드는 빈칸이 아니어도 하단 블록이 새로 오면 붙인다.
      if (h === '체험 가이드') {
        var upgraded = parserGuideUpgrade_(cur, val);
        if (upgraded && upgraded !== cur) val = upgraded;
      }
      if (val && (parserIsPlaceholder_(cur) ||
          (h === '체험 가이드' && val !== cur &&
           parserHasBottomGuide_(val) && !parserHasBottomGuide_(cur)))) {
        sheet.getRange(i + 2, col[h] + 1).setValue(val);
        row[col[h]] = val;
        filled++;
      }
    });
  });
  return filled;
}

// 신청내역 빈칸을 appliedItems/candidateItems 상세 값으로 채운다(빈칸만).
function fillParserAppliedBlanks_(ss, data) {
  var sheet = ss.getSheetByName('신청내역');
  if (!sheet || sheet.getLastRow() < 2) return 0;
  var headers = parserReadHeaders_(sheet);
  var col = parserHeaderMap_(headers);
  var width = headers.length;
  var rows = sheet.getRange(2, 1, sheet.getLastRow() - 1, width).getValues();
  var index = {};
  rows.forEach(function (row, i) {
    parserRowKeys_(row, col).forEach(function (key) {
      if (!(key in index)) index[key] = i;
    });
  });
  var fieldMap = [
    ['지역', 'region'], ['제공 내역', 'benefit'], ['가능 요일', 'possibleDays'],
    ['가능 시간', 'possibleTime'], ['불가 요일', 'impossibleDays'],
    ['발표일', 'announceAt'], ['마감일', 'reviewEndAt'], ['연락처', 'contact'],
    ['체험 가이드', 'businessGuide'], ['키워드', 'keywords'],
    ['전체 주소', 'address'], ['가까운 역', 'nearestStation'],
    ['예약 조건', 'reservationCondition'],
    ['포스팅 가이드', 'postingGuide'], ['티맵 링크', 'tmapUrl']
  ];
  var filled = 0;
  var items = (data.appliedItems || []).concat(data.candidateItems || []);
  items.forEach(function (item) {
    if (!item || typeof item !== 'object') return;
    var keys = parserItemKeys_(parserText_(item.platform),
      parserText_(item.campaignId), parserCleanLink_(item.link),
      parserCleanName_(item.storeName), parserText_(item.region));
    var rowIdx = -1;
    for (var k = 0; k < keys.length; k++) {
      if (keys[k] in index) { rowIdx = index[keys[k]]; break; }
    }
    if (rowIdx < 0) return;
    fieldMap.forEach(function (pair) {
      if (!(pair[0] in col)) return;
      var cur = parserText_(rows[rowIdx][col[pair[0]]]);
      var val = pair[0] === '제공 내역'
        ? parserCleanOffer_(item[pair[1]])
        : (pair[0] === '티맵 링크' ? parserTmapUrl_(item)
          : parserText_(item[pair[1]]));
      if (pair[0] === '마감일') {
        // 마감일 의미 통일(2026-12-24): 선정·리뷰완료=리뷰 마감,
        // 신청중·만료=신청 마감. 상태에 맞는 날짜만 채우고, 선정
        // 전환으로 옛 신청 마감이 남아 있으면 리뷰 마감으로 교체해
        // 원래 값을 상태 메모에 보존한다.
        var statusText = '상태' in col
          ? parserText_(rows[rowIdx][col['상태']]) : '';
        var isReviewDeadline = /선정|리뷰완료/.test(statusText);
        var datePair = parserNormalizeDatePair_(
          item.applyEndAt, item.reviewEndAt);
        var wantDeadline = isReviewDeadline
          ? (datePair[1] || parserText_(item.reviewEndAt))
          : (datePair[0] || parserText_(item.applyEndAt));
        if (wantDeadline && !parserIsPlaceholder_(wantDeadline)) {
          // 날짜형 셀은 parserText_로 읽으면 JS 날짜 문자열이 되므로
          // 원본 값으로 ISO를 뽑는다.
          var curIso = parserDateOnly_(rows[rowIdx][col['마감일']]);
          var isStaleApplyDeadline = isReviewDeadline && datePair[0] &&
            curIso === datePair[0] && wantDeadline !== curIso;
          if (parserIsPlaceholder_(cur) || isStaleApplyDeadline) {
            if (isStaleApplyDeadline && '상태 메모' in col) {
              var memoCol = col['상태 메모'];
              var memo = parserText_(rows[rowIdx][memoCol]);
              var note = '마감일=리뷰 마감으로 교체(원래 신청 마감 ' +
                curIso + ' 보존)';
              if (memo.indexOf(note) < 0) {
                memo = memo ? memo + ' / ' + note : note;
                sheet.getRange(rowIdx + 2, memoCol + 1).setValue(memo);
                rows[rowIdx][memoCol] = memo;
              }
            }
            sheet.getRange(rowIdx + 2, col['마감일'] + 1)
              .setValue(wantDeadline);
            rows[rowIdx][col['마감일']] = wantDeadline;
            filled++;
          }
        }
        return;
      } else if (pair[0] === '발표일' && val) {
        // 발표일은 과거일 수 있다(선정 후). 마감일처럼 30일 넘게
        // 과거면 내년으로 미는 보정을 적용하지 않는다.
        val = parserNormalizeOneDate_(val, parserTodayKst_(), true) || val;
      }
      // 체험 가이드는 빈칸이 아니어도 하단 블록이 새로 오면 붙인다.
      if (pair[0] === '체험 가이드') {
        var upgradedGuide = parserGuideUpgrade_(cur, val);
        if (upgradedGuide) val = upgradedGuide;
      }
      // 빈칸뿐 아니라 '확인 불가' 자리표시도 실제 값으로 채운다.
      if (val && !parserIsPlaceholder_(val) &&
          (parserIsPlaceholder_(cur) ||
           (pair[0] === '체험 가이드' && val !== cur &&
            parserHasBottomGuide_(val) &&
            !parserHasBottomGuide_(cur)))) {
        sheet.getRange(rowIdx + 2, col[pair[0]] + 1).setValue(val);
        rows[rowIdx][col[pair[0]]] = val;
        filled++;
      }
    });
    // 신청자수/모집인원·경쟁률: 빈칸·자리표시는 채우고, 신청중
    // 행은 payload(신청/후보 상세) 최신값으로 갱신한다(stale 방지,
    // 2026-12-24 개선 5). 선정 이후 행은 선정 시점 값을 유지하고,
    // 빈값으로는 기존 실제값을 절대 덮지 않는다. 행 상태가 있으면
    // 행 상태를, 없으면 payload 상태를 기준으로 판단한다.
    var compText = parserCompetitionText_(item.applicants, item.recruit,
      item.competitionRatio);
    if (compText) {
      var rowStatus = '';
      ['상태', '신청 상태', '진행 상태', '구분'].forEach(function (h) {
        if (!rowStatus && h in col) {
          rowStatus = parserText_(rows[rowIdx][col[h]]);
        }
      });
      var itemStatus = parserText_(item.status);
      var isPendingRow = rowStatus
        ? rowStatus === '신청중'
        : itemStatus === '신청중';
      var pairText = compText.split(' ')[0];
      [['신청자수/모집인원', pairText.indexOf('/') >= 0 ? pairText : ''],
       ['경쟁률', compText]].forEach(function (pair) {
        if (!(pair[0] in col) || !pair[1]) return;
        var curC = parserText_(rows[rowIdx][col[pair[0]]]);
        if (parserIsPlaceholder_(curC) ||
            (isPendingRow && curC !== pair[1])) {
          sheet.getRange(rowIdx + 2, col[pair[0]] + 1).setValue(pair[1]);
          rows[rowIdx][col[pair[0]]] = pair[1];
          filled++;
        }
      });
    }
    // 업체명/링크: 빈칸·자리표시 채움 + 쓰레기 접두사 정리
    [['업체명', parserCleanName_(item.storeName)],
     ['링크', parserCleanLink_(item.link)]].forEach(function (pair) {
      if (!(pair[0] in col) || !pair[1]) return;
      if (pair[0] === '링크' && !parserIsHttpLink_(pair[1])) return;
      var cur = parserText_(rows[rowIdx][col[pair[0]]]);
      if (cur !== pair[1] &&
          (parserIsPlaceholder_(cur) || /^href=/.test(cur))) {
        sheet.getRange(rowIdx + 2, col[pair[0]] + 1).setValue(pair[1]);
        rows[rowIdx][col[pair[0]]] = pair[1];
        filled++;
      }
    });
  });
  return filled;
}

// 후보/신청내역에 이미 굳은 href 쓰레기·제공 안내문을 정리한다.
function cleanParserGarbage_(ss) {
  var changed = 0;
  [['후보 상태', '업체명', '제공', '링크'],
   ['신청내역', '업체명', '제공 내역', '링크']].forEach(function (spec) {
    var sheet = ss.getSheetByName(spec[0]);
    if (!sheet || sheet.getLastRow() < 2) return;
    var headers = parserReadHeaders_(sheet);
    var col = parserHeaderMap_(headers);
    var width = headers.length;
    var rows = sheet.getRange(2, 1, sheet.getLastRow() - 1, width).getValues();
    rows.forEach(function (row, i) {
      [[spec[1], parserCleanName_], [spec[3], parserCleanLink_]]
        .forEach(function (pair) {
          if (!(pair[0] in col)) return;
          var cur = parserText_(row[col[pair[0]]]);
          var val = pair[1](cur);
          if (cur && val && cur !== val && /^href=/.test(cur)) {
            sheet.getRange(i + 2, col[pair[0]] + 1).setValue(val);
            changed++;
          }
        });
      if (spec[2] in col) {
        var curOffer = parserText_(row[col[spec[2]]]);
        // 짧거나 긴 제공을 임의로 지우지 않는다. 명백한 안내문만 비운다.
        if (curOffer && parserIsOfferGarbage_(curOffer)) {
          sheet.getRange(i + 2, col[spec[2]] + 1).setValue('');
          changed++;
        }
      }
    });
  });
  return changed;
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
 * '블로그 지표' 탭의 같은 플랫폼·날짜 행 '세부 항목' 열에 직전 값과 비교해 기록한다.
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
      if (date && date > Utilities.formatDate(new Date(), PARSER_TZ_, 'yyyy-MM-dd')) {
        // 미래 날짜 행이 '최신 행' 비교 기준을 오염시키지 않게 거부한다.
        ignored.push(platform + ': 미래 날짜 "' + date + '" 거부');
        queueDetails(platform, '', item, item.detailItems);
        return;
      }
      if (!date) {
        ignored.push(platform + ': 날짜 형식 오류 "' + parserText_(item.date) + '" 거부');
        // 상세 항목은 자체 날짜가 있으면 살릴 수 있어 날짜 없이 큐에 넣는다.
        queueDetails(platform, '', item, item.detailItems);
        return;
      }
    }
    queueDetails(platform, date, item, item.detailItems);

    // 비교 기준: 같은 플랫폼에서 이번 날짜 이하 중 가장 최근 행.
    // 과거 날짜 보충(backfill)이 최신 행과 비교·덮어쓰지 않게 한다.
    var prevIdx = -1, prevDate = '';
    rows.forEach(function (row, i) {
      if (parserMetricPlatform_(row[col['플랫폼']]) !== platform) return;
      var rowDate = parserMetricDate_(row[col['날짜']]);
      if (!rowDate || rowDate > date) return;
      if (prevIdx < 0 || rowDate >= prevDate) { prevIdx = i; prevDate = rowDate; }
    });
    var prev = prevIdx >= 0 ? rows[prevIdx] : null;

    var diffs = [];
    var values = {};   // 열 이름 -> 정규화된 새 값
    fields.forEach(function (f) {
      var v = item[f[1]];
      if (v === '' || v === null || v === undefined) return;
      var newVal = f[1] === 'grade' ? parserText_(v) : parserMetricNormalized_(v);
      // 범위 밖 숫자(상위% 150, 순위 0, 음수 방문자 등)는 저장하지 않는다.
      if (typeof newVal === 'number') {
        var isPercentile = /상위%$/.test(f[0]);
        if ((isPercentile && (newVal < 0 || newVal > 100)) ||
            (f[0] === '순위' && newVal < 1) ||
            (!isPercentile && newVal < 0)) {
          ignored.push(platform + ': ' + f[0] + ' 범위 밖 값 ' + newVal + ' 무시');
          return;
        }
      }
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
      // 세부지수(detailItems)만 있는 플랫폼(예: 파블로체험단 매너·활동지수)은
      // 메인 지표 값이 없으면 행 기록을 세부 항목 단계에 맡긴다. detailItems는
      // item 안뿐 아니라 payload 최상위로도 오므로 양쪽을 확인한다.
      var hasDetails = (Array.isArray(item.detailItems) && item.detailItems.length > 0) ||
        (topDetailItems || []).some(function (d) {
          return d && parserMetricPlatform_(parserText_(d.platform)) === platform;
        });
      if (!hasDetails) {
        if (ignored.length === ignoredBefore) {
          ignored.push(platform + ': 지표 값 없음');
        }
      }
      return;
    }
    // 지표기준(periodLabel)만 바뀐 경우는 변동으로 치지 않는다.
    if (prev && diffs.length === 0) {
      // 값이 그대로여도 6일 넘게 기록이 없으면 '변동 없음' 행을 남긴다(주 1회 기록).
      if (Math.round((new Date(date + 'T00:00:00') -
          new Date(prevDate + 'T00:00:00')) / 86400000) < 6) { unchanged++; return; }
      diffs.push('변동 없음');
    }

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
      // 행 전체를 덮지 않고 아는 열의 셀만 써서 다른 열 수식·값을 보존한다.
      var metricChanged = [];
      row.forEach(function (v, i) {
        if (v !== '' && String(rows[prevIdx][i]) !== String(v)) {
          rows[prevIdx][i] = v;
          metricChanged.push(i);
        }
      });
      parserWriteChangedCells_(sheet, prevIdx + 2, rows[prevIdx], metricChanged);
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

/* detailItems -> '블로그 지표' 탭의 '세부 항목' 열 기록.
 * 비교 기준은 같은 플랫폼에서 그 항목이 적힌 가장 최근 행이다. 같은 날짜 행이 있으면 그 행에 쓰고,
 * 없으면 값이 바뀌었거나 6일 넘게 기록이 없을 때만 새 행을 추가한다(다른 지표 값은 직전 행을 잇는다).
 */
function parserDetailParse_(v) {
  var out = [];
  parserText_(v).split(' / ').forEach(function (p) {
    var k = p.indexOf(': ');
    if (k > 0) out.push([p.slice(0, k).trim(), p.slice(k + 2).trim()]);
  });
  return out;
}
function parserDetailGet_(list, name) {
  for (var i = 0; i < list.length; i++) if (list[i][0] === name) return list[i][1];
  return '';
}
function upsertParserMetricDetails_(ss, queue, ignored) {
  var result = { added: 0, updated: 0, unchanged: 0, changes: [], ignored: ignored };
  var entries = [];
  queue.forEach(function (q) {
    var d = q.detail;
    if (!d || typeof d !== 'object') {
      result.ignored.push(q.platform + ': 상세 항목 형식 오류(객체 아님) 거부');
      return;
    }
    var name = parserText_(d.itemName || d.name || d.label || d.title)
      .replace(/ \/ /g, '/').replace(/: /g, ' ');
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
    if (date > Utilities.formatDate(new Date(), PARSER_TZ_, 'yyyy-MM-dd')) {
      result.ignored.push(q.platform + ' ' + name +
        ': 미래 날짜 "' + date + '" 거부');
      return;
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

  var sheet = ss.getSheetByName(PARSER_METRIC_SHEET_);
  var headers = parserEnsureHeaders_(sheet, PARSER_METRIC_HEADERS_);
  var col = parserHeaderMap_(headers);
  var width = headers.length, dc = col[PARSER_METRIC_DETAIL_COL_];
  var lastRow = sheet.getLastRow();
  var rows = lastRow >= 2 ? sheet.getRange(2, 1, lastRow - 1, width).getValues() : [];

  var groups = {}, order = [];
  entries.forEach(function (e) {
    var key = e.platform + '|' + e.date;
    if (!groups[key]) { groups[key] = []; order.push(key); }
    groups[key].push(e);
  });

  order.forEach(function (key) {
    var list = groups[key], platform = list[0].platform, date = list[0].date;
    var mine = [];   // 이 날짜 이하의 같은 플랫폼 행: 오래된 순
    rows.forEach(function (row, i) {
      if (parserMetricPlatform_(row[col['플랫폼']]) !== platform) return;
      var rd = parserMetricDate_(row[col['날짜']]);
      if (rd && rd <= date) mine.push({ i: i, d: rd });
    });
    mine.sort(function (a, b) { return a.d < b.d ? -1 : a.d > b.d ? 1 : a.i - b.i; });
    var last = mine.length ? mine[mine.length - 1] : null;
    var same = last && last.d === date ? last : null;
    var cell = same ? parserDetailParse_(rows[same.i][dc]) : [];
    var diffs = [];
    list.forEach(function (e) {
      var text = String(e.value) + e.unit, old = '';
      for (var k = mine.length - 1; k >= 0 && !old; k--) {
        old = parserDetailGet_(parserDetailParse_(rows[mine[k].i][dc]), e.name);
      }
      if (!old) {
        diffs.push(e.name + ' ' + text + ' (신규)');
        result.added++;
      } else if (old.replace(/점$/, '') !== text.replace(/점$/, '')) {
        var a = parseFloat(old), b = parseFloat(text), arrow = '';
        if (e.lowerIsBetter !== null && typeof e.value === 'number' && !isNaN(a) && a !== b) {
          arrow = (e.lowerIsBetter ? b < a : b > a) ? ' ↑좋아짐' : ' ↓나빠짐';
        }
        diffs.push(e.name + ' ' + old + '→' + text + arrow);
        result.updated++;
      } else {
        result.unchanged++;
      }
      var hit = false;
      cell.forEach(function (c) { if (c[0] === e.name) { c[1] = text; hit = true; } });
      if (!hit) cell.push([e.name, text]);
    });
    var cellText = cell.map(function (c) { return c[0] + ': ' + c[1]; }).join(' / ');
    var gap = last ? Math.round((new Date(date + 'T00:00:00') -
      new Date(last.d + 'T00:00:00')) / 86400000) : 999;
    if (!same && last && !diffs.length && gap < 6) return;

    var pick = function (f) {
      for (var i = 0; i < list.length; i++) if (list[i][f]) return list[i][f];
      return '';
    };
    if (same) {
      var cur = rows[same.i], changed = [];
      var put = function (h, v) {
        if (!(h in col) || v === '' || String(cur[col[h]]) === String(v)) return;
        cur[col[h]] = v;
        changed.push(col[h]);
      };
      put(PARSER_METRIC_DETAIL_COL_, cellText);
      if (diffs.length) {
        var was = parserText_(cur[col['변동']]);
        if (was !== '첫 기록') {
          put('변동', (was && was !== '변동 없음' ? was + ', ' : '') + diffs.join(', '));
        }
      }
      parserWriteChangedCells_(sheet, same.i + 2, cur, changed);
    } else {
      var row = new Array(width).fill('');
      if (last) {
        PARSER_METRIC_FIELDS_.forEach(function (f) { row[col[f[0]]] = rows[last.i][col[f[0]]]; });
        row[col['지표기준']] = rows[last.i][col['지표기준']];
      }
      row[col['날짜']] = date;
      row[col['플랫폼']] = platform;
      row[dc] = cellText;
      row[col['변동']] = !last ? '첫 기록' : (diffs.length ? diffs.join(', ') : '변동 없음');
      row[col['비고']] = pick('note');
      row[col['확인 일시']] = pick('checkedAt');
      row[col['출처 링크']] = pick('sourceUrl');
      sheet.appendRow(row);
      rows.push(row);
    }
    if (diffs.length) result.changes.push(platform + ': ' + diffs.join(', '));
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
  s = s.replace(/^상위/, '').replace(/이내$/, '')
       .replace(/%$/, '').replace(/점$/, '')
       .replace(/위$/, '').replace(/명$/, '').replace(/개$/, '')
       .replace(/\/100$/, '').replace(/^\+/, '');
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


/* ---------------- 포블로그 403 쿨다운 판정 ---------------- */

// 연속 403 징조 횟수별 쿨다운 스킵 회차 수. 파서
// (fourblog_to_sheet.py cooldown_skip_rounds)와 같은 규칙이다.
function parserCooldownSkipRounds_(streak) {
  streak = Number(streak) || 0;
  if (streak <= 1) return 1;
  if (streak === 2) return 3;
  return 7;
}

function parserCooldownMarker_(decision) {
  var marker = 'FOURBLOG_COOLDOWN:' + decision.action +
    ':streak=' + (decision.streak || 0);
  if (decision.action === 'skip') {
    marker += ':skip=' + (decision.skipIndex || 1) + '/' +
      (decision.skipTotal || 1);
  }
  return marker;
}

// 조회 기록 행 1개를 쿨다운 판정용으로 분류한다.
// 반환: 'ok' | 'skip' | 'diag403' | 'old403' | 'fail' | ''(무시)
function parserCooldownClassify_(status, text) {
  status = parserText_(status);
  text = parserText_(text);
  if (status === 'ok' || status === 'coverage_warning') return 'ok';
  if (status === 'cooldown_skip') return 'skip';
  if (status === 'restricted' || status === 'timeout') {
    if (/HTTP\s*403/.test(text)) {
      // 본문분류 진단(34129f4) 이후 403만 쿨다운 카운트에 넣는다.
      // 진단 전 403만 있으면 다음 회차에 진단 1회 확인을 허용한다.
      return text.indexOf('본문분류=') >= 0 ? 'diag403' : 'old403';
    }
    return 'fail';
  }
  return '';
}

// entries: 최신순 [{status, text}] (해당 플랫폼 행만).
// 결정: {action:'run'|'skip', streak, skipIndex, skipTotal, reason}
function parserCooldownDecision_(entries) {
  var classified = [];
  (entries || []).forEach(function (e) {
    var kind = parserCooldownClassify_(e && e.status, e && e.text);
    if (kind) classified.push(kind);
  });
  if (!classified.length || classified[0] === 'ok') {
    return { action: 'run', streak: 0, skipIndex: 0, skipTotal: 0,
             reason: '쿨다운 아님(정상 또는 기록 없음)' };
  }
  // 현재 에피소드: 최신부터 첫 ok 직전까지.
  var episode = [];
  for (var i = 0; i < classified.length; i++) {
    if (classified[i] === 'ok') break;
    episode.push(classified[i]);
  }
  var streak = episode.filter(function (k) {
    return k === 'diag403' || k === 'fail';
  }).length;
  if (streak === 0) {
    // 본문분류 진단 전 403만 있음: 다음 회차 진단 1회 확인 허용.
    return { action: 'run', streak: 0, skipIndex: 0, skipTotal: 0,
             reason: '본문분류 진단 1회 확인' };
  }
  var skipsSince = 0;
  while (skipsSince < episode.length &&
         episode[skipsSince] === 'skip') skipsSince++;
  var skipTotal = parserCooldownSkipRounds_(streak);
  if (skipsSince < skipTotal) {
    return { action: 'skip', streak: streak,
             skipIndex: skipsSince + 1, skipTotal: skipTotal,
             reason: '연속 403 ' + streak + '회 쿨다운 스킵 ' +
               (skipsSince + 1) + '/' + skipTotal + '회차' +
               (streak >= 2 ? ' (제외 검토 대상)' : '') };
  }
  return { action: 'run', streak: streak, skipIndex: 0,
           skipTotal: skipTotal,
           reason: '쿨다운 ' + skipTotal + '회차 후 1회 확인' };
}

// 상세를 이미 확보한 캠페인 ID를 마커 문자열로 돌려준다(읽기 전용).
// cand: 후보 상태에서 리뷰 마감과 (체험시간 또는 가이드)가 있는 행
// applied: 신청내역에서 가능 시간·가이드가 있는 행
// selected: 위에 더해 연락처와 '블로그 체험단' 주소·체험 가이드·티맵까지 있는 행
function parserKnownDetails_(ss, platform) {
  function table(name) {
    var sheet = ss.getSheetByName(name);
    if (!sheet || sheet.getLastRow() < 2) return null;
    var headers = parserReadHeaders_(sheet);
    return { col: parserHeaderMap_(headers),
      rows: sheet.getRange(2, 1, sheet.getLastRow() - 1, headers.length)
        .getValues() };
  }
  function has(row, col, header) {
    return header in col && !parserIsPlaceholder_(row[col[header]]);
  }
  function idOf(row, col) {
    var id = parserRowText_(row, col, '캠페인ID');
    return /^\d+$/.test(id) ? id : '';
  }
  var cand = [], applied = [], selected = [], all = [];
  var t = table(PARSER_CANDIDATE_SHEET_);
  if (t) {
    t.rows.forEach(function (row) {
      if (parserRowText_(row, t.col, '플랫폼') !== platform) return;
      var id = idOf(row, t.col);
      if (id && has(row, t.col, '리뷰 마감') &&
          (has(row, t.col, '체험시간') || has(row, t.col, '체험 가이드'))) {
        cand.push(id);
      }
    });
  }
  var blogDone = {};
  var b = table(PARSER_BLOG_SHEET_);
  if (b) {
    b.rows.forEach(function (row) {
      if (parserRowText_(row, b.col, '플랫폼') !== platform) return;
      if (['전체 주소', '체험 가이드', '티맵 링크']
        .every(function (h) { return has(row, b.col, h); })) {
        blogDone[parserRowText_(row, b.col, '업체명').replace(/\s+/g, '')] = 1;
      }
    });
  }
  var a = table('신청내역');
  if (a) {
    a.rows.forEach(function (row) {
      if (parserRowText_(row, a.col, '플랫폼') !== platform) return;
      var id = idOf(row, a.col);
      if (!id) return;
      all.push(id); // 로그인 만료 회차에 신청한 곳을 후보에서 뺄 때 쓴다.
      // 리뷰까지 끝났거나 만료된 건은 더 열 이유가 없다.
      if (/^(리뷰완료|만료)/.test(parserRowText_(row, a.col, '상태'))) {
        applied.push(id);
        selected.push(id);
        return;
      }
      if (has(row, a.col, '가능 시간') && has(row, a.col, '체험 가이드')) {
        applied.push(id);
        if (has(row, a.col, '연락처') && blogDone[
            parserRowText_(row, a.col, '업체명').replace(/\s+/g, '')]) {
          selected.push(id);
        }
      }
    });
  }
  return 'KNOWN_DETAILS:cand=' + cand.join(',') + ':applied=' +
    applied.join(',') + ':selected=' + selected.join(',') +
    ':all=' + all.join(',') + ':end';
}

function parserCooldownDecisionFor_(ss, query) {
  var platform = parserText_(query.platform) || '포블로그';
  var sheet = ss.getSheetByName(PARSER_LOG_SHEET_);
  if (!sheet) throw new Error("'조회 기록' 탭이 없습니다.");
  var headers = parserReadHeaders_(sheet);
  var col = parserHeaderMap_(headers);
  var width = Math.max(headers.length, 9);
  var lastRow = sheet.getLastRow();
  var entries = [];
  if (lastRow >= 2) {
    var from = Math.max(2, lastRow - 299); // 최근 300행만 확인
    var rows = sheet.getRange(from, 1, lastRow - from + 1, width)
      .getValues();
    for (var i = rows.length - 1; i >= 0; i--) {
      var rowPlatform = '플랫폼' in col
        ? parserText_(rows[i][col['플랫폼']]) : '';
      if (rowPlatform !== platform) continue;
      var note = '비고' in col ? parserText_(rows[i][col['비고']]) : '';
      var anomaly = '이상 징조' in col
        ? parserText_(rows[i][col['이상 징조']]) : '';
      var m = note.match(/파싱 status=([a-z_]+)/);
      entries.push({ status: m ? m[1] : '', text: anomaly + ' ' + note });
    }
  }
  var decision = parserCooldownDecision_(entries);
  decision.platform = platform;
  return decision;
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
  var rawCounts = (st.counts && typeof st.counts === 'object') ? st.counts : {};
  var counts = {};
  Object.keys(rawCounts).forEach(function (key) {
    var v = rawCounts[key];
    // 건수는 음수 아닌 정수만, 인증 상태 같은 문자열은 그대로 둔다.
    counts[key] = (typeof v === 'number' || /^\d+$/.test(parserText_(v)))
      ? Math.max(0, Math.floor(Number(v))) : v;
  });
  var finishedAt = parserText_(st.finishedAt);
  var startedAt = parserText_(st.startedAt);

  // 같은 실행이 이미 기록됐으면 중복 append하지 않는다.
  // finishedAt이 없으면 startedAt+상태+후보 수 조합으로 대신 판정한다.
  var dedupeMark = finishedAt
    ? 'finishedAt=' + finishedAt
    : (startedAt ? 'startedAt=' + startedAt + '|status=' + status +
        '|candidates=' + (counts.candidates != null ? counts.candidates : '')
      : '');
  var lastRow = sheet.getLastRow();
  if (dedupeMark && lastRow >= 2) {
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
    config_missing: '설정 누락(비밀값 미설정/빈값)',
    skipped_window: '예약 실행 창 벗어나 스킵',
    cooldown_skip: '403 쿨다운 스킵(접속 없음)',
    coverage_warning: '수집 범위 경고',
    stopped: '중단',
    error: '오류'
  };
  // 2차 방어: 파서가 경고를 못 붙였어도 리뷰노트 스캔 범위가 줄었거나
  // 스캔 건수 자체가 기록되지 않았으면 정상 ok로 남기지 않는다.
  var coverageNotes = [];
  if (platform === '리뷰노트' && status === 'ok') {
    if (counts.candidateScanned == null) {
      coverageNotes.push('후보 스캔 건수 미기록(수집 범위 확인 불가)');
    } else if (counts.candidateScanned <= 32) {
      coverageNotes.push('후보 스캔 ' + counts.candidateScanned +
        '건으로 수집 범위 축소 의심');
    }
    if (counts.candidatePage0Size != null &&
        counts.candidatePage0Size > 0 &&
        counts.candidatePage0Size <= 16) {
      coverageNotes.push('후보 목록 페이지당 ' +
        counts.candidatePage0Size + '건만 반환(limit 미적용 의심)');
    }
    if (counts.candidateCoverageWarning) {
      coverageNotes.push('파서 수집 범위 경고 표시');
    }
    if (counts.selectedTruncated) {
      coverageNotes.push('선정 목록 수집 상한 도달(스캔 ' +
        (counts.selectedScanned != null ? counts.selectedScanned : '?') +
        '건)');
    }
    if (counts.appliedTruncated) {
      coverageNotes.push('신청 목록 수집 상한 도달(스캔 ' +
        (counts.appliedScanned != null ? counts.appliedScanned : '?') +
        '건)');
    }
    if (coverageNotes.length) {
      status = 'coverage_warning';
      if (!reason) reason = '수집 범위 경고: ' + coverageNotes.join('; ');
    }
  }
  var anomaly = anomalyLabels[status] || status;
  if (status !== 'ok' && reason) anomaly += ': ' + reason;
  // 후보 수집 정상(status=ok)과 신청 목록 대조를 분리한다.
  // appliedChecked=0/authState 실패인데 '신청 0건 대조·이상 없음'으로
  // 기록하면 대조 완료로 오인한다(2026-12-22 강남맛집 사례).
  var appliedUnchecked = (counts.appliedChecked != null &&
      Number(counts.appliedChecked) === 0) ||
    ['not_found', 'auth_failed', 'error', 'no_auth'].indexOf(
      parserText_(counts.authState)) >= 0;
  if ((status === 'ok' || status === 'coverage_warning') &&
      appliedUnchecked) {
    anomaly = '신청목록 대조 확인불가' +
      (counts.authState ? '(' + counts.authState + ')' : '') +
      (reason ? ': ' + reason : '');
  }

  var loginResult;
  if ((status === 'ok' || status === 'coverage_warning') &&
      appliedUnchecked) {
    loginResult = '후보 수집 정상·신청목록 대조 확인불가' +
      (counts.authState ? '(' + counts.authState + ')' : '');
    if (status === 'coverage_warning') loginResult += ' / 수집 범위 경고';
  } else if (status === 'ok' || status === 'coverage_warning') {
    loginResult = '신청 ' + (counts.applied != null ? counts.applied : '?') + '건 대조';
    if (counts.authState) loginResult += ' (인증 ' + counts.authState + ')';
    if (status === 'coverage_warning') loginResult += ' / 수집 범위 경고';
  } else if (status === 'auth_expired') {
    loginResult = '대조 불가(인증 만료 추정)';
  } else if (status === 'config_missing') {
    loginResult = '대조 불가(설정 누락)';
  } else if (status === 'skipped_window') {
    loginResult = '대조 불가(실행 창 스킵)';
  } else if (status === 'cooldown_skip') {
    loginResult = '대조 불가(403 쿨다운 스킵, 접속 없음)';
  } else if (status === 'restricted') {
    loginResult = '대조 불가(제한·캡차 신호로 중단)';
  } else if (status === 'timeout') {
    loginResult = '대조 불가(연결 타임아웃)';
  } else if (status === 'not_found') {
    loginResult = '대조 불가(신청 목록 주소 확인 불가)';
  } else {
    loginResult = '대조 불가(중단)';
  }

  var noteParts = ['파싱 status=' + status];
  // 예정 실행 슬롯(파서가 parseStatus.slot으로 보냄). 정기 회차와
  // 강제 실행·창 밖 스킵을 조회 기록만으로 구분한다(개선 6).
  var slotLabel = parserText_(st.slot).slice(0, 40);
  if (slotLabel) noteParts.push('예정 슬롯 ' + slotLabel);
  if (reason) noteParts.push(reason);
  if (counts.detailCalls != null) noteParts.push('상세 ' + counts.detailCalls + '회');
  if (counts.cooldownStreak != null) {
    noteParts.push('쿨다운 연속403 ' + counts.cooldownStreak + '회' +
      (counts.cooldownSkipIndex != null
        ? ' 스킵 ' + counts.cooldownSkipIndex + '/' +
          (counts.cooldownSkipTotal != null ? counts.cooldownSkipTotal : '?') + '회차'
        : ''));
  }
  if (counts.appliedDetailBudget != null) {
    noteParts.push('상세 배분 선정·신청 ' +
      (counts.appliedDetailCalls != null ? counts.appliedDetailCalls : '?') +
      '/' + counts.appliedDetailBudget + '·후보 ' +
      (counts.candidateDetailCalls != null ? counts.candidateDetailCalls : '?') +
      '건(예약 ' +
      (counts.candidateDetailReserved != null ? counts.candidateDetailReserved : '?') +
      '건)·선정·신청 보완 연기 ' +
      (counts.appliedDetailDeferred != null ? counts.appliedDetailDeferred : '?') + '건');
  }
  if (counts.searchCalls != null) noteParts.push('검색 ' + counts.searchCalls + '회');
  if (counts.selected != null) noteParts.push('선정 ' + counts.selected + '건');
  if (counts.selectedScanned != null || counts.appliedScanned != null) {
    noteParts.push('선정 스캔 ' +
      (counts.selectedScanned != null ? counts.selectedScanned : '?') +
      '건(페이지 ' +
      (counts.selectedPage0Size != null ? counts.selectedPage0Size : '?') +
      '+' +
      (counts.selectedPage1Size != null ? counts.selectedPage1Size : '?') +
      '), 신청 스캔 ' +
      (counts.appliedScanned != null ? counts.appliedScanned : '?') +
      '건(페이지 ' +
      (counts.appliedPage0Size != null ? counts.appliedPage0Size : '?') +
      '+' +
      (counts.appliedPage1Size != null ? counts.appliedPage1Size : '?') +
      ')');
  }
  if (counts.removed != null) noteParts.push('삭제 ' + counts.removed + '건');
  if (counts.candidateScanned != null) {
    var coverageText = '후보 스캔 ' + counts.candidateScanned + '건';
    if (counts.candidatePage0Size != null ||
        counts.candidatePage1Size != null) {
      coverageText += '(페이지 ' +
        (counts.candidatePage0Size != null ? counts.candidatePage0Size : '?') +
        '+' +
        (counts.candidatePage1Size != null ? counts.candidatePage1Size : '?') +
        ')';
    }
    if (counts.candidateIncludedRegionScanned != null) {
      coverageText += ', 포함지역 ' +
        counts.candidateIncludedRegionScanned + '건';
    }
    if (counts.candidateMain != null) {
      coverageText += ', 본후보 ' + counts.candidateMain + '건';
    }
    if (counts.candidateRecommendation != null) {
      coverageText += ', 추천 ' + counts.candidateRecommendation + '건';
    }
    if (counts.candidateApplicants400 != null) {
      coverageText += ', 신청400+ ' + counts.candidateApplicants400 + '건';
    }
    if (counts.candidateTotalAvailable) {
      coverageText += ', 전체 ' + counts.candidateTotalAvailable + '건';
    }
    noteParts.push(coverageText);
  } else if (platform === '리뷰노트') {
    noteParts.push('후보 스캔 건수 미기록');
  }
  noteParts.push('후보 반영 추가 ' + candidateResult.candidateAdded +
                 '·갱신 ' + candidateResult.candidateUpdated +
                 '·건너뜀 ' + candidateResult.candidateSkipped);
  if (st.forced) noteParts.push('수동 강제 실행');
  if (dedupeMark) noteParts.push(dedupeMark);

  var urlMatch = reason.match(/https?:\/\/[^\s)]+/);
  // 시도 주소의 쿼리(토큰 등이 섞일 수 있음)는 기록하지 않는다.
  var attemptUrl = urlMatch
    ? urlMatch[0].split('?')[0].replace(/[.,;]+$/, '') : '';

  var values = {
    '조회 일시': parserPeriodLabel_(startedAt, finishedAt),
    '회차': parserParseRoundLabel_(finishedAt || startedAt) +
      (slotLabel ? ' ' + slotLabel : ''),
    '플랫폼': platform,
    '접속 방법': 'GitHub Actions 파싱',
    '로그인 대조 결과': loginResult,
    // 후보 수 열은 본 리스트 수다. 추천까지 섞인 candidates를 쓰지 않는다.
    '후보 수': counts.candidateMain != null ? counts.candidateMain
      : (counts.candidates != null ? counts.candidates : ''),
    '이상 징조': anomaly,
    '시도 주소(실패 시)': (status === 'ok' ||
      status === 'coverage_warning') ? '' : attemptUrl,
    '비고': noteParts.join(' / ')
  };

  var row = new Array(width).fill('');
  Object.keys(values).forEach(function (header) {
    if (header in col) row[col[header]] = values[header];
  });
  sheet.appendRow(row);
  return { appended: 1, duplicate: 0 };
}

/* ---------------- 오래된 행 보관 (2026-12-28 사용자 승인) ----------------
 * 하루 한 번, '후보 상태'의 만료 행과 '조회 기록'의 14일 지난 행을 보관 탭으로 옮긴다.
 * 신청내역에서 아직 진행 중인 캠페인은 옮기지 않는다. 보관 탭에 다 들어간 것을
 * 확인한 뒤에만 원래 행을 지운다. 호출 쪽이 스크립트 락을 잡고 있어야 한다.
 */
var PARSER_CANDIDATE_ARCHIVE_ = '보관_후보 상태';
var PARSER_LOG_ARCHIVE_ = '보관_조회 기록';
var PARSER_LOG_KEEP_DAYS_ = 14;

function parserArchiveDaily_(ss, force) {
  var props = PropertiesService.getScriptProperties();
  var today = parserTodayKst_();
  var todayIso = parserIsoDate_(today.getFullYear(), today.getMonth() + 1, today.getDate());
  if (!force && props.getProperty('PARSER_ARCHIVE_DATE') === todayIso) return null;
  props.setProperty('PARSER_ARCHIVE_DATE', todayIso);

  var active = {};
  var applied = ss.getSheetByName('신청내역');
  if (applied && applied.getLastRow() > 1) {
    var av = applied.getDataRange().getValues();
    var ac = parserHeaderMap_(av[0]);
    av.slice(1).forEach(function (r) {
      var id = parserRowText_(r, ac, '캠페인ID');
      if (id && /^(신청중|선정)/.test(parserRowText_(r, ac, '신청 상태') ||
          parserRowText_(r, ac, '상태'))) active[id] = true;
    });
  }
  var cand = parserArchiveRows_(ss, PARSER_CANDIDATE_SHEET_, PARSER_CANDIDATE_ARCHIVE_,
    function (row, col) {
      return parserRowText_(row, col, '만료 여부') === '만료' &&
        !parserIsAppliedStatus_(parserRowText_(row, col, '신청 상태')) &&
        !active[parserRowText_(row, col, '캠페인ID')];
    });
  var cut = new Date(today.getTime() - PARSER_LOG_KEEP_DAYS_ * 86400000);
  var cutIso = parserIsoDate_(cut.getFullYear(), cut.getMonth() + 1, cut.getDate());
  var logs = parserArchiveRows_(ss, PARSER_LOG_SHEET_, PARSER_LOG_ARCHIVE_,
    function (row) {
      var v = row[0];
      var iso = v instanceof Date ? Utilities.formatDate(v, PARSER_TZ_, 'yyyy-MM-dd')
        : parserText_(v).slice(0, 10);
      return /^\d{4}-\d{2}-\d{2}$/.test(iso) && iso < cutIso;
    });
  return { candidates: cand, logs: logs };
}

function parserArchiveRows_(ss, srcName, arcName, shouldMove) {
  var src = ss.getSheetByName(srcName);
  if (!src || src.getLastRow() < 3) return 0;
  var width = src.getLastColumn();
  var last = src.getLastRow();
  var values = src.getRange(1, 1, last, width).getValues();
  var col = parserHeaderMap_(values[0]);
  var picks = [];
  for (var i = 1; i < values.length; i++) if (shouldMove(values[i], col)) picks.push(i + 1);
  // 데이터 행을 전부 지울 수는 없으므로 최소 한 행은 남긴다.
  if (picks.length >= last - 1) picks.pop();
  if (!picks.length) return 0;

  var arc = ss.getSheetByName(arcName);
  if (!arc) {
    arc = ss.insertSheet(arcName, ss.getNumSheets());
    src.getRange(1, 1, 1, width).copyTo(arc.getRange(1, 1));
    arc.setFrozenRows(1);
    arc.hideSheet();
  } else if (String(arc.getRange(1, 1, 1, width).getValues()[0]) !== String(values[0])) {
    throw new Error(arcName + ' 머리글이 달라 옮기지 않음');
  }
  if (arc.getMaxColumns() < width) {
    arc.insertColumnsAfter(arc.getMaxColumns(), width - arc.getMaxColumns());
  }
  var start = arc.getLastRow() + 1;
  var endRow = start + picks.length - 1;
  if (arc.getMaxRows() < endRow) arc.insertRowsAfter(arc.getMaxRows(), endRow - arc.getMaxRows());

  // 이어진 행끼리 묶어 서식까지 복사한다. 값만 복사하면 글자로 저장된
  // 숫자·날짜와 '20:1' 같은 경쟁률이 다른 형식으로 바뀐다.
  var groups = [];
  picks.forEach(function (r) {
    var g = groups[groups.length - 1];
    if (g && g.row + g.count === r) g.count++; else groups.push({ row: r, count: 1 });
  });
  var at = start;
  groups.forEach(function (g) {
    src.getRange(g.row, 1, g.count, width).copyTo(arc.getRange(at, 1));
    at += g.count;
  });
  arc.clearConditionalFormatRules();
  SpreadsheetApp.flush();
  var saved = arc.getRange(start, 1, picks.length, width).getValues();
  picks.forEach(function (r, k) {
    if (JSON.stringify(saved[k]) !== JSON.stringify(values[r - 1])) {
      arc.getRange(start, 1, picks.length, width).clear();
      throw new Error(arcName + ' 확인 실패(' + r + '행), 원래 행은 지우지 않음');
    }
  });
  for (var d = groups.length - 1; d >= 0; d--) src.deleteRows(groups[d].row, groups[d].count);
  src.insertRowsAfter(src.getMaxRows(), picks.length);
  return picks.length;
}

/* ---------------- 공통 도우미 ---------------- */

function parserReadHeaders_(sheet) {
  var lastCol = Math.max(sheet.getLastColumn(), 1);
  return sheet.getRange(1, 1, 1, lastCol).getValues()[0]
    .map(function (h) { return parserText_(h); });
}

function parserEnsureHeaders_(sheet, extraHeaders) {
  var headers = parserReadHeaders_(sheet);
  // 뒤쪽 빈 헤더 셀은 없는 것으로 보고 그 자리부터 채운다(빈 열 방지).
  var lastNamed = headers.length;
  while (lastNamed > 0 && !headers[lastNamed - 1]) lastNamed--;
  headers = headers.slice(0, lastNamed);
  var missing = extraHeaders.filter(function (h) { return headers.indexOf(h) < 0; });
  if (missing.length) {
    var needCols = headers.length + missing.length;
    if (sheet.getMaxColumns && sheet.getMaxColumns() < needCols &&
        sheet.insertColumnsAfter) {
      sheet.insertColumnsAfter(sheet.getMaxColumns(),
        needCols - sheet.getMaxColumns());
    }
    sheet.getRange(1, headers.length + 1, 1, missing.length).setValues([missing]);
    headers = headers.concat(missing);
  }
  return headers;
}

// 바뀐 셀만, 연속 구간은 한 번의 setValues로 쓴다.
// 셀 단위 API 호출을 줄이면서 안 바뀐 셀(수식 포함)은 건드리지 않는다.
function parserWriteChangedCells_(sheet, rowNumber, row, changedIdx) {
  if (!changedIdx || !changedIdx.length) return 0;
  var idx = changedIdx.slice().sort(function (a, b) { return a - b; });
  var calls = 0;
  var start = idx[0], prev = idx[0];
  function flush(end) {
    var values = [row.slice(start, end + 1)];
    sheet.getRange(rowNumber, start + 1, 1, end - start + 1)
      .setValues(values);
    calls++;
  }
  for (var i = 1; i < idx.length; i++) {
    if (idx[i] === prev + 1) { prev = idx[i]; continue; }
    flush(prev);
    start = prev = idx[i];
  }
  flush(prev);
  return calls;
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
  if (typeof v === 'number') return isNaN(v) ? '' : v;
  var s = parserText_(v).replace(/,/g, '').replace(/\s+/g, '')
    .replace(/(명|개|건|%)$/, '').replace(/^\+/, '');
  if (!/^-?\d+(\.\d+)?$/.test(s)) return '';
  var n = Number(s);
  return isNaN(n) ? '' : n;
}

function parserDateOnly_(v) {
  if (v instanceof Date) {
    return isNaN(v.getTime())
      ? '' : Utilities.formatDate(v, PARSER_TZ_, 'yyyy-MM-dd');
  }
  var s = parserText_(v);
  var m = s.match(/^(\d{4})[-.\/](\d{1,2})[-.\/](\d{1,2})/);
  if (m) {
    return m[1] + '-' + ('0' + m[2]).slice(-2) + '-' + ('0' + m[3]).slice(-2);
  }
  return s;
}

/* ---------------- 날짜 연도 보정 + 신청 반영 ----------------
 * 파서가 연도를 버리고 M/D만 보내거나, 12월 신청·1월 리뷰에서
 * 리뷰 마감이 올해 1월로 굳는 문제를 단일 관문에서 고친다.
 * - M/D: 올해로 놓고 30일 넘게 과거면 내년
 * - ISO인데 30일 넘게 과거이고 330일 이내면 연도 오류로 보고 +1년
 * - 리뷰 마감 < 신청 마감이면 리뷰 마감 +1년 (최대 1회)
 */
function parserTodayKst_() {
  var s = Utilities.formatDate(new Date(), PARSER_TZ_, 'yyyy-MM-dd');
  var p = s.split('-');
  return new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2]));
}

function parserIsoDate_(y, m, d) {
  if (m < 1 || m > 12 || d < 1 || d > 31) return '';
  var dt = new Date(y, m - 1, d);
  if (dt.getMonth() !== m - 1 || dt.getDate() !== d) return '';
  return y + '-' + ('0' + m).slice(-2) + '-' + ('0' + d).slice(-2);
}

function parserNormalizeOneDate_(v, today, preserveExpired) {
  var s = parserDateOnly_(v)
    .replace(/\s*\([월화수목금토일]\)\s*(까지)?$/, '')
    .replace(/\s*까지$/, '').trim();
  if (!s || parserIsPlaceholder_(s)) return '';
  var iso = s.match(/^(\d{4})[-.\/](\d{1,2})[-.\/](\d{1,2})$/) ||
    s.match(/^(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일$/);
  if (!iso) {
    var shortYear = s.match(/^(\d{2})-(\d{1,2})-(\d{1,2})$/);
    if (shortYear) {
      iso = [s, String(2000 + Number(shortYear[1])), shortYear[2], shortYear[3]];
    }
  }
  if (iso) {
    var y = Number(iso[1]), m = Number(iso[2]), d = Number(iso[3]);
    var dt = new Date(y, m - 1, d);
    var diffDays = Math.round((today - dt) / 86400000);
    // 새로 받은 날짜가 30일 넘게 과거면 연도 표기 오류로 보고 +1년.
    // 기존 행 재계산(preserveExpired)에서는 진짜 만료를 되살리지 않는다.
    if (!preserveExpired && diffDays > 30 && diffDays < 330) y += 1;
    // 2026-02-30 같은 달력에 없는 날짜는 그대로 저장하지 않는다.
    return parserIsoDate_(y, m, d);
  }
  var md = s.match(/^(\d{1,2})[.\/](\d{1,2})$/) ||
    s.match(/^(\d{1,2})월\s*(\d{1,2})일$/);
  if (md) {
    // 연도 없는 M/D: 올해로 놓고 30일 넘게 과거면 내년
    // (12월에 받은 1월 마감은 다음 해 1월이 된다).
    var yy = today.getFullYear();
    var mm = Number(md[1]), dd = Number(md[2]);
    var cand = new Date(yy, mm - 1, dd);
    // preserveExpired(발표일·기존 행)에서는 과거 M/D를 내년으로 밀지 않는다.
    if (!preserveExpired &&
        Math.round((today - cand) / 86400000) > 30) yy += 1;
    return parserIsoDate_(yy, mm, dd);
  }
  return s;
}

function parserNormalizeDatePair_(applyEnd, reviewEnd, preserveExpired) {
  var today = parserTodayKst_();
  var a = parserNormalizeOneDate_(applyEnd, today, preserveExpired);
  var r = parserNormalizeOneDate_(reviewEnd, today, preserveExpired);
  var am = a.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  var rm = r.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (am && rm && r < a) {
    var fixed = parserIsoDate_(Number(rm[1]) + 1, Number(rm[2]), Number(rm[3]));
    // 보정 후 간격이 180일을 넘으면 날짜 자체가 의심스러워 그대로 둔다.
    if (fixed && (new Date(fixed) - new Date(a)) / 86400000 <= 180) r = fixed;
  }
  return [a, r];
}

// appliedItems/removedAppliedIds에 있는 후보 행을 '신청함'으로 표시한다.
function markParserApplied_(ss, data) {
  var sheet = ss.getSheetByName(PARSER_CANDIDATE_SHEET_);
  if (!sheet || sheet.getLastRow() < 2) return 0;
  var headers = parserReadHeaders_(sheet);
  var col = parserHeaderMap_(headers);
  if (!('신청 상태' in col)) return 0;
  var width = headers.length;
  var rows = sheet.getRange(2, 1, sheet.getLastRow() - 1, width).getValues();
  var index = {};
  rows.forEach(function (row, i) {
    parserRowKeys_(row, col).forEach(function (key) {
      if (!(key in index)) index[key] = i;
    });
  });
  var platform = data.parseStatus ? parserText_(data.parseStatus.platform) : '';
  var keys = [];
  (data.appliedItems || []).forEach(function (item) {
    if (!item || typeof item !== 'object') return;
    parserItemKeys_(parserText_(item.platform) || platform,
      parserText_(item.campaignId), parserCleanLink_(item.link),
      parserCleanName_(item.storeName), parserText_(item.region))
      .forEach(function (k) { keys.push(k); });
  });
  // removedAppliedIds는 신청 목록 대조 성공 회차에서만 처리한다.
  var removedChecked = !!(data.parseStatus && data.parseStatus.counts &&
    Number(data.parseStatus.counts.appliedChecked) === 1);
  if (removedChecked) {
    (data.removedAppliedIds || []).forEach(function (id) {
      if (platform && id) keys.push(platform + '|id:' + id);
    });
  }
  var marked = 0;
  var done = {};
  keys.forEach(function (key) {
    if (!(key in index) || done[index[key]]) return;
    done[index[key]] = true;
    var i = index[key];
    var curStatus = parserText_(rows[i][col['신청 상태']]);
    // 선정·체험중·리뷰완료를 '신청함'으로 강등하지 않는다.
    if (!parserIsAppliedStatus_(curStatus)) {
      sheet.getRange(i + 2, col['신청 상태'] + 1).setValue('신청함');
      marked++;
    }
    if ('신청목록 대조' in col &&
        parserText_(rows[i][col['신청목록 대조']]) !== '대조 완료') {
      sheet.getRange(i + 2, col['신청목록 대조'] + 1).setValue('대조 완료');
    }
  });
  return marked;
}

function parserRoundLabel_(iso) {
  if (!iso) {
    return Utilities.formatDate(new Date(), PARSER_TZ_, 'yyyy-MM-dd') + ' 파싱';
  }
  var d = new Date(iso);
  if (isNaN(d.getTime())) return '';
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
