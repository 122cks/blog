/**
 * 알짜 자동 (2026-12-29). parserWebhook.gs의 판정 함수를 같이 쓴다.
 *
 * 시트가 후보를 거르고 점수를 매겨 '알짜 자동' 탭에 적고, 명령을 받으면
 * '아사이드 보고' 탭과 '조회 기록'까지 쓴다. 체험단 사이트에는 접속하지 않는다.
 *
 * 탭
 * - 알짜 자동: 계산 결과. F1에 '시작', '다시 계산', '보고', '점검' 중 하나를 쓰면 실행된다.
 *   B2 요약 추가, B3 확인 못 한 것, B4 개선점은 보고할 때 같이 실리고 비워진다.
 * - 알짜 장부: 캠페인마다 한 줄. 브라우저로 찾은 후보, 확인한 시간, 제외, 보고 횟수.
 * - 알짜 점검: 금액과 지역은 알짜 기준에 맞는데 보고에서 빠진 곳과 이유. 보고할 때마다 새로 쓴다.
 * - 조회 계획: 플랫폼별로 언제 볼지, 이번 회차 결과, 오른쪽에 기준 금액 설정.
 */

var GEM_AUTO_ = '알짜 자동';
var GEM_BOOK_ = '알짜 장부';
var GEM_PLAN_ = '조회 계획';
var GEM_REPORT_ = '아사이드 보고';
var GEM_AUDIT_ = '알짜 점검';
var GEM_AUDIT_HEADERS_ = ['플랫폼', '업체명', '지역', '제공', '신청/모집', '경쟁률', '체험 가능 시간',
  '신청 마감', '빠진 이유', '링크', '캠페인ID'];
var GEM_HEAD_ROW_ = 8;
var GEM_REPORT_HEADERS_ = ['순번', '구분', '업체명', '플랫폼', '지역/주소', '신청/모집',
  '경쟁률', '제공', '체험 가능 시간', '신청 마감', '리뷰 마감', '링크', '신청목록 대조',
  '근거/비고', '음식 종류'];
var GEM_AUTO_HEADERS_ = GEM_REPORT_HEADERS_.concat(['점수', '확인할 것', '캠페인ID', '보고 횟수']);
var GEM_BOOK_HEADERS_ = ['플랫폼', '캠페인ID', '업체명', '지역', '제공', '신청', '모집',
  '체험시간', '신청 마감', '리뷰 마감', '링크', '음식 종류', '결과', '메모', '확인 일시',
  '보고 횟수', '마지막 보고', '마지막 구분'];
var GEM_PLAN_HEADERS_ = ['플랫폼', '방식', '볼 때', '목록 주소', '오늘 볼지', '이번 후보 수',
  '이번 이상 징조', '이번 비고', '이번 로그인 대조', '마지막 조회', '연속 실패', '쉬는 기한', '마지막 출석',
  '설정', '값'];
var GEM_SETTINGS_ = [
  ['기본 최소 금액', 50000], ['가까운 지역 최소 금액', 40000], ['고양·김포 최소 금액', 70000],
  ['경쟁률 상한', 20], ['리뷰노트 경쟁률 상한', 40], ['도전 최소 금액', 80000],
  ['평일 낮 예외 금액', 150000], ['집 근처 최소 금액', 30000], ['집 근처 최소 경쟁률', 3],
  ['등급용 최소 금액', 30000], ['등급용 경쟁률 상한', 10], ['알짜 최대 건수', 8],
  ['같은 곳 보고 최대 횟수', 3], ['보고에서 뺄 경쟁률', 1]
];
// 신청이 모집보다 적은 곳은 인기가 없는 곳이라 보고하지 않는다(2026-12-31 사용자 지시). 후보와 장부에는 그대로 두고 회차마다 다시 판정한다.
var GEM_LOW_ = '경쟁률이 낮아 보고에서 뺌';
var GEM_NEAR_RE_ = /부평|계양|청라|서해구|인천\s*서구|소사|오정|송내|강서|마곡|화곡|발산|등촌|가양|방화|염창|까치산|부천/;
var GEM_HOME_RE_ = /부평|계양|청라|서해구|인천\s*서구|가정동|루원|화곡|까치산/;

/* ---------- 작은 도구 ---------- */

function gemNow_(fmt) {
  return Utilities.formatDate(new Date(), PARSER_TZ_, fmt || 'yyyy-MM-dd HH:mm');
}

function gemIso_(v) {
  var d = parserDateOnly_(v);
  return /^\d{4}-\d{2}-\d{2}$/.test(d) ? d : '';
}

function gemStamp_(v) {
  if (v instanceof Date) return Utilities.formatDate(v, PARSER_TZ_, 'yyyy-MM-dd HH:mm');
  return parserText_(v);
}

function gemNorm_(name) {
  return parserText_(name).replace(/^\s*\d+\.\s*/, '').replace(/\[[^\]]*\]/g, '')
    .replace(/[\s·&().,\-_]/g, '').toLowerCase();
}

// 지점 이름을 뗀 상호. '고현 63빌딩점'처럼 띄어쓴 지점만 떼어 낸다.
function gemBrand_(name) {
  var t = parserText_(name).replace(/^\s*\d+\.\s*/, '').replace(/\[[^\]]*\]/g, '').trim();
  var words = t.split(/\s+/);
  while (words.length > 1 && /(점|본점|지점|직영점)$/.test(words[words.length - 1])) words.pop();
  return gemNorm_(words.join(' '));
}

function gemArea_(text) {
  var m = parserText_(text).match(/부평|계양|청라|서해|서구|부천|강서|영등포|여의도|고양|일산|김포|마곡|화곡|발산|양천|목동/);
  if (!m) return '';
  var map = { '청라': '서해', '서구': '서해', '여의도': '영등포', '일산': '고양', '마곡': '강서',
    '화곡': '강서', '발산': '강서', '목동': '양천' };
  return map[m[0]] || m[0];
}

function gemWon_(n) {
  if (!n) return '금액 미표시';
  var man = Math.floor(n / 10000), rest = n % 10000;
  return (man ? man + '만' : '') + (rest ? (man ? ' ' : '') + rest : '') + '원';
}

function gemMD_(iso) {
  var m = parserText_(iso).match(/^\d{4}-(\d{2})-(\d{2})/);
  return m ? Number(m[1]) + '/' + Number(m[2]) : (parserText_(iso) || '확인 필요');
}

// 'WE:U 위유'처럼 앞에 영문이 붙은 이름을 한 가지로 맞춘다.
function gemPlat_(v) {
  return parserText_(v).replace(/^WE:U\s*/, '');
}

function gemRound_(now) {
  now = now || new Date();
  var d = Utilities.formatDate(now, PARSER_TZ_, 'yyyy-MM-dd');
  var u = Number(Utilities.formatDate(now, PARSER_TZ_, 'u'));
  var hm = Number(Utilities.formatDate(now, PARSER_TZ_, 'H')) * 60 +
    Number(Utilities.formatDate(now, PARSER_TZ_, 'm'));
  var weekend = u >= 6;
  // 저녁 회차 준비가 시작되는 시각(평일 15시, 주말 16시) 전은 아침 회차로 본다.
  var evening = hm >= (weekend ? 16 * 60 : 15 * 60);
  return {
    date: d, weekend: weekend, evening: evening, saturday: u === 6, minutes: hm,
    name: (weekend ? '주말' : '평일') + (evening ? '저녁' : '아침'),
    label: d + ' ' + (weekend ? '주말' : '평일') + (evening ? '저녁' : '아침')
  };
}

function gemFood_(name, offer, extra) {
  var rules = [
    [/솥밥|한정식/, '한식'], [/칵테일|위스키|혼술|\bBAR\b/i, '술집'], [/깐깐|쌀국수|베트남|분짜/, '베트남음식'], [/참치/, '참치회'], [/장어/, '장어구이'], [/오마카세|스시|초밥/, '초밥(일식)'],
    [/양꼬치|양갈비|양고기/, '양고기'], [/곱창|대창|막창/, '곱창'],
    [/족발|보쌈/, '족발·보쌈'], [/샤브/, '샤브샤브'], [/마라/, '마라탕(중식)'],
    [/오리(?!지널|온|엔|진)/, '오리고기'], [/닭갈비|닭볶음|닭도리|찜닭|닭한마리/, '닭요리'], [/치킨|통닭/, '치킨'],
    [/야키토리|이자카야|꼬치/, '이자카야(일식)'], [/돈까스|돈카츠|카츠/, '돈가스'],
    [/삼겹|목살|돼지|흑돼지|주먹고기|항정|돈마호크/, '돼지고기구이'],
    [/한우|소갈비|소고기|우대갈비|차돌|안심|등심|스테이크/, '소고기'],
    [/갈비/, '갈비구이'], [/연탄구이|고기|숯불|화로/, '고기구이'],
    [/파스타|피자|리조또|이탈리/, '파스타·피자(양식)'], [/짬뽕|짜장|탕수육|중식|딤섬|중화/, '중식'],
    [/조개|해물|아구|낙지|쭈꾸미|주꾸미|새우|굴|꼬막/, '해산물'], [/횟집|활어|숙성회|방어|모둠회|(?:^|\s)회(?:\s|$)/, '회'],
    [/국밥|순대|해장|곰탕|설렁탕|감자탕/, '국밥·탕'], [/라멘|우동|소바/, '일본면'],
    [/태국|팟타이/, '태국음식'], [/인도|커리|카레/, '커리'],
    [/칼국수|국수|냉면|막국수/, '면요리'], [/부대찌개|찌개|전골/, '찌개·전골'],
    [/떡볶이|김밥|분식/, '분식'], [/버거|햄버거/, '햄버거'], [/뷔페/, '뷔페'],
    [/케이크|베이커리|빵|도넛|디저트|마카롱/, '디저트·빵'], [/커피|카페|음료/, '카페'],
    [/술집|주점|포차|맥주|호프|펍|와인/, '술집'], [/한정식|백반|식당|한식|밥상/, '한식'],
    [/숙박|호텔|펜션|스테이/, '숙박']
  ];
  function pick(t) {
    for (var i = 0; i < rules.length; i++) if (rules[i][0].test(t)) return rules[i][1];
    return '';
  }
  var a = pick(parserText_(offer)) || pick(parserText_(extra));
  if (a && !/^(카페|뷔페|소고기|디저트·빵)$/.test(a)) return a;
  var b = pick(parserText_(name));
  if (b) return a === b ? b : b + (a ? '' : ' (업체명으로 추정)');
  return a || '확인 필요';
}

/** 편집기에서 직접 돌리는 함수. 탭이 없으면 만들고 알짜를 다시 계산한다. */
function gemInstall() {
  gemBuild_(SpreadsheetApp.openById(PARSER_SPREADSHEET_ID_));
}

/* ---------- 탭 준비와 읽기 ---------- */

function gemSheet_(ss, name, headers, headRow) {
  var sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name, ss.getNumSheets());
    if (sh.getMaxColumns() < headers.length) {
      sh.insertColumnsAfter(sh.getMaxColumns(), headers.length - sh.getMaxColumns());
    }
    sh.getRange(1, 1, sh.getMaxRows(), headers.length).setNumberFormat('@')
      .setVerticalAlignment('middle');
    sh.getRange(headRow, 1, 1, headers.length).setValues([headers])
      .setFontWeight('bold').setBackground('#e8f0fe');
    sh.setFrozenRows(headRow);
  }
  return sh;
}

function gemRows_(sh, headRow) {
  if (!sh || sh.getLastRow() <= headRow) return { col: sh ? parserHeaderMap_(
    sh.getRange(headRow, 1, 1, sh.getLastColumn()).getValues()[0].map(String)) : {}, rows: [] };
  var v = sh.getRange(headRow, 1, sh.getLastRow() - headRow + 1, sh.getLastColumn()).getValues();
  return { col: parserHeaderMap_(v[0].map(function (x) { return parserText_(x); })), rows: v.slice(1) };
}

function gemSetup_(ss) {
  var auto = ss.getSheetByName(GEM_AUTO_);
  if (!auto) {
    auto = gemSheet_(ss, GEM_AUTO_, GEM_AUTO_HEADERS_, GEM_HEAD_ROW_);
    auto.getRange(1, 1, 7, 1).setValues([['계산 시각'], ['요약 추가'], ['확인 못 한 것'],
      ['개선점'], ['먼저 확인할 것'], ['이번에 볼 곳'], ['자동 조회 문제']]).setFontWeight('bold');
    auto.getRange(1, 3, 1, 6).setValues([['회차', '', '명령', '', '명령 결과', '']]);
    auto.getRange('F1').setBackground('#fff2cc');
    auto.getRange('B2:B4').setBackground('#fff2cc');
  }
  var book = gemSheet_(ss, GEM_BOOK_, GEM_BOOK_HEADERS_, 1);
  var plan = ss.getSheetByName(GEM_PLAN_);
  if (!plan) {
    plan = gemSheet_(ss, GEM_PLAN_, GEM_PLAN_HEADERS_, 1);
    plan.getRange(2, 14, GEM_SETTINGS_.length, 2).setValues(GEM_SETTINGS_.map(function (r) {
      return [r[0], String(r[1])];
    }));
  }
  return { auto: auto, book: book, plan: plan };
}

function gemSettings_(plan) {
  var out = {};
  GEM_SETTINGS_.forEach(function (r) { out[r[0]] = r[1]; });
  if (plan.getLastRow() < 2) return out;
  plan.getRange(2, 14, plan.getLastRow() - 1, 2).getValues().forEach(function (r) {
    var n = Number(String(r[1]).replace(/[^\d.]/g, ''));
    if (r[0] in out && String(r[1]).trim() !== '' && !isNaN(n)) out[r[0]] = n;
  });
  return out;
}

function gemBook_(book) {
  var t = gemRows_(book, 1), map = {}, names = {};
  t.rows.forEach(function (r, i) {
    var p = gemPlat_(parserRowText_(r, t.col, '플랫폼')), id = parserRowText_(r, t.col, '캠페인ID');
    var name = parserRowText_(r, t.col, '업체명');
    var rec = { row: i + 2, raw: r, platform: p, id: id, name: name,
      result: parserRowText_(r, t.col, '결과'), memo: parserRowText_(r, t.col, '메모'),
      shown: Number(parserRowText_(r, t.col, '보고 횟수')) || 0,
      last: parserRowText_(r, t.col, '마지막 보고'), kind: parserRowText_(r, t.col, '마지막 구분') };
    if (p === '전체' && name) names[gemNorm_(name)] = rec.memo || rec.result || '제외 목록';
    else if (p && id) map[p + '|' + id] = rec;
  });
  return { col: t.col, map: map, names: names };
}

// 신청내역과 블로그 체험단의 이름·번호 색인
function gemHistory_(ss) {
  var out = { ids: {}, names: {}, visited: [], selected: [], waiting: [] };
  var ap = gemRows_(ss.getSheetByName('신청내역'), 1);
  ap.rows.forEach(function (r) {
    var st = parserRowText_(r, ap.col, '상태');
    if (!/^(신청중|선정|리뷰완료)/.test(st)) return;
    var id = parserRowText_(r, ap.col, '캠페인ID'), p = gemPlat_(parserRowText_(r, ap.col, '플랫폼'));
    var name = parserRowText_(r, ap.col, '업체명');
    if (id) out.ids[p + '|' + id] = st;
    if (name) out.names[gemNorm_(name)] = st;
    if (/^신청중/.test(st)) {
      out.waiting.push({ platform: p, name: name, day: gemIso_(r[ap.col['발표일']]), end: gemIso_(r[ap.col['마감일']]) });
    }
    if (/^선정/.test(st)) {
      out.selected.push({ platform: p, id: id, name: name, region: parserRowText_(r, ap.col, '지역'),
        offer: parserRowText_(r, ap.col, '제공 내역'), time: parserRowText_(r, ap.col, '가능 시간'),
        end: gemIso_(r[ap.col['마감일']]), link: parserRowText_(r, ap.col, '링크') });
    }
  });
  var b = gemRows_(ss.getSheetByName('블로그 체험단'), 1);
  b.rows.forEach(function (r) {
    var name = parserRowText_(r, b.col, '업체명');
    if (!name) return;
    var done = parserRowText_(r, b.col, '리뷰등록여부');
    if (done === '취소') return;
    out.visited.push({ norm: gemNorm_(name), brand: gemBrand_(name),
      area: gemArea_(parserRowText_(r, b.col, '지역') + ' ' + name), name: name,
      booked: gemStamp_(r[b.col['예약일']]), done: done });
  });
  return out;
}

function gemVisited_(hist, o) {
  var n = gemNorm_(o.name), br = gemBrand_(o.name), area = gemArea_(o.region + ' ' + o.addr + ' ' + o.name);
  var other = '';
  for (var i = 0; i < hist.visited.length; i++) {
    var v = hist.visited[i];
    if (v.norm.length < 2) continue;
    if (v.norm === n) return { same: true, name: v.name };
    var alike = (v.brand.length >= 3 && n.indexOf(v.brand) >= 0) ||
      (br.length >= 3 && v.norm.indexOf(br) >= 0);
    if (!alike) continue;
    if (v.area && area && v.area === area) return { same: true, name: v.name };
    other = v.name;
  }
  return { same: false, other: other };
}

/* ---------- 후보 모으기와 판정 ---------- */

function gemCandidates_(ss, book) {
  var t = gemRows_(ss.getSheetByName(PARSER_CANDIDATE_SHEET_), 1), c = t.col, list = [], seen = {};
  t.rows.forEach(function (r) {
    var p = gemPlat_(parserRowText_(r, c, '플랫폼')), id = parserRowText_(r, c, '캠페인ID');
    if (!p || !parserRowText_(r, c, '업체명')) return;
    var cr = parserCandidateRatio_(r, c);
    var time = parserRowText_(r, c, '체험시간');
    var o = { platform: p, id: id, name: parserRowText_(r, c, '업체명'),
      region: parserRowText_(r, c, '지역'), addr: parserRowText_(r, c, '전체 주소'),
      offer: parserRowText_(r, c, '제공'), a: cr.applicants, r: cr.recruit, ratio: cr.ratio,
      time: parserIsPlaceholder_(time) ? '' : time,
      days: parserRowText_(r, c, '가능 요일'), noDays: parserRowText_(r, c, '불가 요일'),
      end: gemIso_(r[c['신청 마감']]), review: gemIso_(r[c['리뷰 마감']]) || parserRowText_(r, c, '리뷰 마감'),
      link: parserRowText_(r, c, '링크'), check: parserRowText_(r, c, '신청목록 대조'),
      status: parserRowText_(r, c, '신청 상태'), extra: parserRowText_(r, c, '키워드'),
      guide: parserRowText_(r, c, '체험 가이드') + ' ' + parserRowText_(r, c, '예약 조건'),
      seenAt: parserCandidateLastCheckedIso_(r, c), expired: parserRowText_(r, c, '만료 여부') === '만료',
      source: '자동 조회' };
    var key = p + '|' + id;
    seen[key] = o;
    list.push(o);
  });
  // 장부에 적은 값이 자동 조회 값보다 우선한다. 없던 캠페인이면 새 후보가 된다.
  Object.keys(book.map).forEach(function (key) {
    var b = book.map[key], c2 = book.col, r = b.raw, o = seen[key];
    function g(h) { return parserRowText_(r, c2, h); }
    if (!o) {
      if (!g('제공') && !g('링크')) return;
      o = { platform: b.platform, id: b.id, name: b.name, region: '', addr: '', offer: '', a: '', r: '',
        ratio: '', time: '', days: '', noDays: '', end: '', review: '', link: '', check: '',
        status: '', extra: '', guide: '', seenAt: '', expired: false, source: '직접 조회' };
      list.push(o);
    }
    var at = gemIso_(r[c2['확인 일시']]);
    var newer = !o.seenAt || (at && at >= o.seenAt);
    [['업체명', 'name'], ['지역', 'region'], ['제공', 'offer'], ['체험시간', 'time'], ['링크', 'link'],
      ['음식 종류', 'food']].forEach(function (m) { if (g(m[0])) o[m[1]] = g(m[0]); });
    if (g('체험시간')) {
      o.days = ''; o.noDays = '';
      // 상세를 봤는데 시간이 없던 곳은 다시 열지 않게 표시해 둔다.
      if (/상세에 없음/.test(g('체험시간'))) { o.time = ''; o.timeNone = true; }
    }
    if (gemIso_(r[c2['신청 마감']])) o.end = gemIso_(r[c2['신청 마감']]);
    if (g('리뷰 마감')) o.review = gemIso_(r[c2['리뷰 마감']]) || g('리뷰 마감');
    var a = parserCount_(g('신청')), q = parserCount_(g('모집'));
    if (newer && a !== '' && q) { o.a = a; o.r = q; o.ratio = Math.round(a / q * 10) / 10; }
    if (at && at > (o.seenAt || '')) { o.seenAt = at; o.expired = false; }
    o.book = b;
  });
  return list;
}

function gemNeed_(where, regionKind, S) {
  return regionKind === '김포' || /고양|일산|덕양/.test(where) ? S['고양·김포 최소 금액']
    : (GEM_NEAR_RE_.test(where) ? S['가까운 지역 최소 금액'] : S['기본 최소 금액']);
}

function gemJudge_(o, ctx) {
  var S = ctx.S, b = o.book || {}, bad = function (why) { return { kind: '', why: why }; };
  var key = o.platform + '|' + o.id;
  if (/^(제외|관심없음|신청함|마감)/.test(b.result || '')) return bad(b.result + (b.memo ? '(' + b.memo + ')' : ''));
  if (ctx.book.names[gemNorm_(o.name)]) return bad('제외 목록');
  if (ctx.hist.ids[key]) return bad('신청 상태 ' + ctx.hist.ids[key]);
  if (ctx.hist.names[gemNorm_(o.name)]) return bad('같은 업체 ' + ctx.hist.names[gemNorm_(o.name)]);
  if (parserIsAppliedStatus_(o.status)) return bad('신청함');
  if (o.status === '미선정') return bad('미선정');
  if (o.end && o.end < ctx.today) return bad('신청 마감');
  if (o.expired) return bad('마감 또는 오래 확인 안 됨');
  if (parserIsNonFood_(o.name, o.offer) ||
      /펌(?:\s|\]|\)|$)|연장|(?<!해장)살롱|수업|레코딩|선물\s*세트|츄르|고양이|동물\s*카페|입장권|점사(?![장용은])|철학관|신당(?!동)/.test(o.name + ' ' + o.offer)) return bad('음식점 아님');
  var food = o.food || gemFood_(o.name, o.offer, o.extra);
  if (food === '확인 필요' && !/식사|체험권|이용권|코스|메뉴|인분|세트/.test(o.offer)) return bad('음식점인지 확인 안 됨');
  if (/배송|택배|기자단|구매평|재택/.test(o.name + ' ' + o.offer) ||
      /\[(?:릴스|클립|인스타[^\]]*|유튜브|쇼츠)\]/.test(o.name) ||
      /포장\s*(?:만|전용)/.test(o.offer)) return bad('방문형 아님');
  var place = o.region + ' ' + o.addr;
  if (/중산동|운남동|운북동|을왕|덕교/.test(place)) return bad('제외 지역');
  var region = parserRegionKind_(place, o.name);
  if (region.kind !== '포함' && region.kind !== '김포') return bad(region.kind === '제외' ? '제외 지역' : '지역 밖');
  var visit = gemVisited_(ctx.hist, o);
  if (visit.same) return bad('다녀온 곳(' + visit.name + ')');
  // 이번 회차에 이미 실은 것은 다시 계산해도 빠지지 않게 한 번 덜 센다.
  var shown = (b.shown || 0) - (b.last && b.last === ctx.label ? 1 : 0);
  if (shown >= S['같은 곳 보고 최대 횟수']) return bad(shown + '번 보고 완료');

  var where = place + ' ' + o.name;
  var amount = parserOfferAmount_(o.offer) || 0;
  var need = gemNeed_(where, region.kind, S);
  var limit = o.platform === '리뷰노트' ? S['리뷰노트 경쟁률 상한'] : S['경쟁률 상한'];
  var time = parserTimeClass_(o.time, o.days, o.noDays);
  if (!o.time && time.kind === '적합' && !o.days) time = { kind: '미확인', reason: '체험시간 미확인' };
  // 안 되는 시간만 적혀 있으면 상세를 다시 열어도 알 수 없다. 예약 때 확인할 것으로 둔다.
  var onlyBlocked = time.kind === '미확인' && !!o.time && o.time.search(PARSER_BLOCKED_TIME_RE_) >= 0;
  // 시각만 있고 요일이 없으면 주말이 된다고 적지 않는다.
  var noDay = o.time && !/[월화수목금토일](?![가-힣])|요일|평일|주말|매일|연중|상시|휴무|공휴일|\d+\/\d+/.test([o.days, o.noDays, o.time].join(' '));
  if (noDay && time.kind === '적합') {
    time = parserTimeClass_(o.time, '평일', '').kind === '적합' ?
      { kind: '적합', reason: '18시 이후 가능' } : { kind: '미확인', reason: '요일 확인 불가' };
  }
  if (time.kind === '부적합' && amount < S['평일 낮 예외 금액']) return bad('평일 18시 전만 가능');
  if (/1인/.test(o.offer) && !/2인|1인당|1인\s*[\d,]+/.test(o.offer) && amount < need * 1.5) return bad('1인 제공');

  var home = GEM_HOME_RE_.test(where), near = GEM_NEAR_RE_.test(where);
  var win = o.a !== '' && o.r ? o.r / Math.max(o.a + 1, o.r) : 0;
  // 제공 금액을 가장 크게 본다(12만원에서 만점 70). 당첨 가능성 15, 가까운 정도 15.
  var score = Math.round(70 * Math.min(amount, 120000) / 120000 + 15 * win +
    (home ? 15 : near ? 12 : /영등포|여의도|문래|당산/.test(where) ? 8 : 4));

  var todo = [];
  if (time.kind === '미확인' && !o.timeNone && !onlyBlocked) todo.push('체험 시간');
  if (noDay && time.kind === '미확인' && !onlyBlocked) todo.push('가능 요일');
  if (!amount) todo.push('제공 금액');
  if (o.ratio === '') todo.push('신청자수');
  if (!o.end) todo.push('신청 마감');
  if (o.seenAt && ctx.yesterday > o.seenAt) todo.push('모집 중인지(마지막 확인 ' + gemMD_(o.seenAt) + ')');

  // 리뷰노트는 상세를 열지 않는 곳이라 사람이 확인할 수 없다. 자동 조회가 다시 보면 살아난다.
  if (o.platform === '리뷰노트') todo = [];

  var kind = '', why = '';
  var good = amount >= need, okTime = time.kind !== '미확인';
  // 사흘 가까이 다시 못 본 후보는 모집 중인지 확인하기 전에는 추천하지 않는다.
  var stale = o.seenAt && o.seenAt < ctx.stale;
  if (good && o.ratio !== '' && o.ratio <= limit) kind = okTime ? '알짜' : '알짜(시간 확인 필요)';
  else if (amount >= S['도전 최소 금액'] && o.ratio !== '' && okTime) kind = '알짜(도전)';
  else if ((good && o.ratio === '') || (!amount && /2인|세트|코스|뷔페|숙박|모둠|모듬/.test(o.offer) &&
      o.ratio !== '' && o.ratio <= limit)) kind = '확인 후보';
  else if (home && amount >= S['집 근처 최소 금액'] && o.ratio !== '' &&
      o.ratio >= S['집 근처 최소 경쟁률'] && o.ratio <= 40) kind = '알짜(집 근처)';
  else if (/^(레뷰|디너의여왕)$/.test(o.platform) && amount >= S['등급용 최소 금액'] && o.ratio !== '' &&
      o.ratio <= S['등급용 경쟁률 상한'] && time.kind === '적합') kind = '알짜(등급용)';
  else why = !good ? '제공 ' + gemWon_(amount) + '(기준 ' + gemWon_(need) + ')' : '경쟁률 ' + o.ratio + '대1';

  if (kind && stale) kind = good && o.platform !== '리뷰노트' ? '확인 후보' : '';
  if (kind === '확인 후보' && o.end === ctx.today) kind = '';
  if (!kind && !why) why = '오래 확인 안 됨';
  if (kind && o.ratio !== '' && o.ratio <= S['보고에서 뺄 경쟁률']) { kind = ''; why = GEM_LOW_ + '(' + o.ratio + '대1)'; }

  var plus = [amount ? gemWon_(amount) + ' 제공' : '제공 금액 미표시'], minus = [];
  if (o.a !== '' && o.r) {
    if (o.a <= o.r) plus.push('모집보다 신청이 적어 당첨 쉬움');
    else if (o.ratio <= 5) plus.push('경쟁률 ' + o.ratio + '대1로 낮음');
  }
  if (time.kind === '적합') plus.push(/주말/.test(time.reason) ? '주말 가능' : time.reason);
  if (home) plus.push('집과 가까움');
  if (time.kind === '부적합') minus.push('평일 낮만 가능');
  if (noDay) minus.push('요일 표시 없음, 예약 때 확인');
  if (time.kind === '미확인' && !noDay) minus.push(onlyBlocked ? '되는 시간이 안 적혀 있어 예약 때 저녁·주말 되는지 확인' : o.timeNone ? '상세에 시간이 없어 예약 때 저녁·주말 되는지 확인' : '체험 시간 확인 필요');
  if (/추가\s*금|예약금|보증금|이상\s*(?:주문|결제)|초과\s*금/.test(o.offer + ' ' + o.guide)) minus.push('추가 결제 조건 있음');
  if (/등급\s*순/.test(o.guide)) minus.push('등급순 선정');
  if (visit.other) minus.push('다른 지점 방문 이력(' + visit.other + ')');
  if (o.end === ctx.today) minus.push('오늘 마감');
  if (o.check.indexOf('대조 완료') !== 0) minus.push('신청 여부는 시트로만 대조');
  if (kind === '알짜(도전)') minus.unshift('경쟁률 ' + o.ratio + '대1로 높음');
  return { kind: kind, why: why, score: score, amount: amount, todo: todo, home: home, onlyBlocked: onlyBlocked,
    note: (b.shown ? '' : '새로 뜸. ') + '신청할 이유: ' + plus.join(', ') + ' / 걸리는 점: ' +
      (minus.join(', ') || '없음') + (b.memo ? ' / ' + b.memo : '') + ' (' + o.source +
      (o.seenAt ? ' ' + gemMD_(o.seenAt) : '') + ')' };
}

function gemLine_(o, j) {
  return ['', j.kind, o.name, o.platform, [o.region, o.addr].filter(String).join(' / ') || '확인 필요',
    o.a !== '' && o.r ? '신청 ' + o.a + '명 / 모집 ' + o.r + '명' : '확인 필요',
    o.ratio !== '' ? o.ratio + '대1' : '확인 필요', o.offer || '확인 필요',
    (j.onlyBlocked ? '되는 시간 미표시(' + gemTime_(o.time) + ')' : gemTime_([o.days, o.time].filter(String).join(' '))) || (o.timeNone ? '미표시(상세에 없음)' : '확인 필요'), o.end || '확인 필요', o.review || '확인 필요',
    o.link, o.check.indexOf('대조 완료') === 0 ? '대조 완료' : '신청내역 탭 대조 완료', j.note,
    o.food || gemFood_(o.name, o.offer, o.extra), String(j.score), j.todo.join(', '), o.id,
    String((o.book && o.book.shown) || 0)];
}

function gemPick_(ss, sheets) {
  var today = gemNow_('yyyy-MM-dd');
  var y = Utilities.formatDate(new Date(Date.now() - 86400000), PARSER_TZ_, 'yyyy-MM-dd');
  var ctx = { S: gemSettings_(sheets.plan), book: gemBook_(sheets.book), hist: gemHistory_(ss),
    today: today, yesterday: y, label: gemRound_().label,
    stale: Utilities.formatDate(new Date(Date.now() - 2 * 86400000), PARSER_TZ_, 'yyyy-MM-dd') };
  var all = gemCandidates_(ss, ctx.book), judged = {}, byName = {};
  all.forEach(function (o) {
    var j = gemJudge_(o, ctx);
    judged[o.platform + '|' + o.id] = j;
    if (!j.kind) return;
    var k = o.platform + '|' + gemNorm_(o.name);
    if (!byName[k] || byName[k].j.score < j.score) byName[k] = { o: o, j: j };
  });
  var pool = Object.keys(byName).map(function (k) { return byName[k]; })
    .sort(function (a, b) { return b.j.score - a.j.score || (a.o.end < b.o.end ? -1 : 1); });
  var caps = [['알짜', ctx.S['알짜 최대 건수']], ['알짜(도전)', 2], ['알짜(시간 확인 필요)', 5],
    ['알짜(집 근처)', 5], ['알짜(등급용)', 5], ['확인 후보', 5]];
  var picks = [];
  caps.forEach(function (c) {
    picks = picks.concat(pool.filter(function (x) { return x.j.kind === c[0]; }).slice(0, c[1]));
  });
  // 직전 보고의 알짜 가운데 이번에 빠진 곳과 이유
  var chosen = {}, last = '', dropped = [], reasons = {};
  picks.forEach(function (x) { chosen[x.o.platform + '|' + x.o.id] = true; });
  Object.keys(ctx.book.map).forEach(function (k) {
    var l = ctx.book.map[k].last;
    if (l !== ctx.label && l > last) last = l;
  });
  var low = {};
  all.forEach(function (o) { if (o.ratio !== '' && o.ratio <= ctx.S['보고에서 뺄 경쟁률']) low[o.platform + '|' + o.id] = true; });
  Object.keys(ctx.book.map).forEach(function (k) {
    var b = ctx.book.map[k];
    if (low[k]) return;
    if (!last || b.last !== last || b.kind !== '알짜' || chosen[k]) return;
    var j = judged[k];
    var why = !j ? '목록에서 사라짐' : j.kind ? '더 좋은 곳에 밀림' : j.why;
    (reasons[why] = reasons[why] || []).push(b.name);
  });
  Object.keys(reasons).forEach(function (w) { dropped.push(reasons[w].join(', ') + '(' + w + ')'); });
  return { picks: picks, dropped: dropped, ctx: ctx, total: all.length, all: all, judged: judged };
}

// 선정됐는데 블로그 체험단에 예약일이 아직 없는 건
function gemSelected_(hist, today) {
  return hist.selected.filter(function (s) {
    if (!s.end || s.end < today) return false;
    var n = gemNorm_(s.name);
    return !hist.visited.some(function (v) {
      return (v.booked || v.done) && (v.norm === n ||
        (v.norm.length >= 3 && (n.indexOf(v.norm) >= 0 || v.norm.indexOf(n) >= 0)));
    });
  });
}

// 발표일이 됐는데 아직 신청중인 건 (발표일을 모르면 신청 마감 다음 날부터)
function gemWaiting_(hist, today) {
  return hist.waiting.filter(function (w) { return w.day ? w.day <= today : w.end && w.end < today; })
    .map(function (w) { return w.name + '(' + w.platform + ', 발표 ' + (w.day ? gemMD_(w.day) : '일 모름') + ')'; });
}

// 선정된 곳 가운데 리뷰 마감이 3일 안이고 블로그 체험단에 등록 표시가 없는 건
function gemReviewDue_(hist, today) {
  var edge = Utilities.formatDate(new Date(Date.now() + 3 * 86400000), PARSER_TZ_, 'yyyy-MM-dd');
  return hist.selected.filter(function (s) {
    if (!s.end || s.end < today || s.end > edge) return false;
    var n = gemNorm_(s.name);
    return !hist.visited.some(function (v) { return v.norm === n && v.done; });
  }).sort(function (a, b) { return a.end < b.end ? -1 : 1; })
    .map(function (s) { return s.name + '(' + gemMD_(s.end) + ')'; });
}

/* ---------- 조회 계획 ---------- */

function gemPlanUpdate_(plan, round) {
  var t = gemRows_(plan, 1), due = [];
  var attend = [];
  if (!t.rows.length) return { due: due, attend: attend, table: t };
  var now = gemNow_();
  var col = t.rows.map(function (r) {
    if (!parserRowText_(r, t.col, '플랫폼')) return [''];
    var how = parserRowText_(r, t.col, '방식'), when = parserRowText_(r, t.col, '볼 때');
    var rest = gemStamp_(r[t.col['쉬는 기한']]), v = '';
    if (how !== '브라우저') v = '시트가 봄';
    else if (/쉼|안 함/.test(when)) v = '쉼';
    else if (rest && rest > now) v = '쉼(' + rest + '까지)';
    else if (when === '토요일' && !(round.saturday && !round.evening)) v = '토요일에';
    else if (when === '아침' && round.evening) v = '아침에';
    else v = '봄';
    if (v === '봄') due.push(parserRowText_(r, t.col, '플랫폼'));
    var att = gemIso_(r[t.col['마지막 출석']]);
    if (att && att < round.date) attend.push(parserRowText_(r, t.col, '플랫폼'));
    return [v];
  });
  plan.getRange(2, t.col['오늘 볼지'] + 1, col.length, 1).setValues(col);
  return { due: due, attend: attend, table: t };
}

// 자동 조회 플랫폼 가운데 20시간 안에 성공 기록이 없는 곳
function gemParserProblems_(ss, planTable) {
  var log = ss.getSheetByName(PARSER_LOG_SHEET_);
  if (!log || log.getLastRow() < 2) return [];
  var n = Math.min(400, log.getLastRow() - 1);
  var v = log.getRange(log.getLastRow() - n + 1, 1, n, 7).getValues(), last = {};
  v.forEach(function (r) {
    if (!/깃허브|GitHub/i.test(String(r[3]))) return;
    var p = gemPlat_(r[2]);
    last[p] = { at: gemStamp_(r[0]).slice(0, 16), n: Number(r[5]) || 0, bad: parserText_(r[6]) };
  });
  var edge = Utilities.formatDate(new Date(Date.now() - 20 * 3600000), PARSER_TZ_, 'yyyy-MM-dd HH:mm');
  var out = [];
  planTable.rows.forEach(function (r) {
    if (parserRowText_(r, planTable.col, '방식') !== '시트 자동') return;
    var p = parserRowText_(r, planTable.col, '플랫폼'), x = last[gemPlat_(p)];
    if (!x) out.push(p + '(최근 기록 없음)');
    else if (x.at < edge) out.push(p + '(마지막 ' + x.at.slice(5) + ')');
    else if (!x.n && /403|429|타임아웃|시간 초과|제한|추출 실패|중단|오류/.test(x.bad)) {
      out.push(p + '(' + x.bad.slice(0, 30) + ')');
    }
  });
  return out;
}

/* ---------- 결과 쓰기 ---------- */

function gemBuild_(ss) {
  var sheets = gemSetup_(ss), round = gemRound_();
  var res = gemPick_(ss, sheets), plan = gemPlanUpdate_(sheets.plan, round);
  var lines = res.picks.map(function (x, i) { var l = gemLine_(x.o, x.j); l[0] = String(i + 1); return l; });
  var auto = sheets.auto, width = GEM_AUTO_HEADERS_.length;
  var oldRows = Math.max(auto.getLastRow() - GEM_HEAD_ROW_, 0);
  if (auto.getMaxRows() < GEM_HEAD_ROW_ + lines.length) {
    auto.insertRowsAfter(auto.getMaxRows(), GEM_HEAD_ROW_ + lines.length - auto.getMaxRows());
  }
  if (lines.length) {
    auto.getRange(GEM_HEAD_ROW_ + 1, 1, lines.length, width).setNumberFormat('@').setValues(lines);
  }
  if (oldRows > lines.length) {
    auto.getRange(GEM_HEAD_ROW_ + 1 + lines.length, 1, oldRows - lines.length, width).clearContent();
  }
  var todo = lines.filter(function (l) { return l[16]; })
    .map(function (l) { return l[2] + '(' + l[3] + ' ' + l[17] + '): ' + l[16]; });
  var problems = gemParserProblems_(ss, plan.table);
  auto.getRange('B1').setValue(gemNow_());
  auto.getRange('D1').setValue(round.label);
  auto.getRange(5, 2, 3, 1).setValues([[todo.join('\n') || '없음'],
    ['둘러볼 곳: ' + (plan.due.join(', ') || '없음') + ' / 출석 남음: ' +
      (plan.attend.join(', ') || '없음') + ' / 발표 확인: ' +
      (gemWaiting_(res.ctx.hist, round.date).join(', ') || '없음')], [problems.join(', ') || '없음']]);
  return { sheets: sheets, round: round, res: res, lines: lines, problems: problems, plan: plan };
}

/** '월 / 화 / 수 / 목 / 금 오후 1시 ~ 오후 5시 30분' -> '월~금 13:00~17:30' */
function gemTime_(text) {
  var t = parserText_(text);
  // '오전 12시'는 낮 12시를 잘못 고른 경우가 많아 단정하지 않고 그대로 둔다.
  t = t.replace(/(오전|오후)\s*(\d{1,2})\s*(?:시(?:\s*(\d{1,2})\s*분)?|:(\d{2}))/g, function (m, ap, h, m1, m2) {
    h = Number(h);
    if (h > 12 || (ap === '오전' && h === 12)) return m;
    if (ap === '오후' && h < 12) h += 12;
    return (h < 10 ? '0' : '') + h + ':' + ('0' + (m1 || m2 || '0')).slice(-2);
  });
  var D = '월화수목금토일';
  t = t.replace(/(?<![가-힣])[월화수목금토일](?:\s*[\/,·]\s*[월화수목금토일](?![가-힣]))+/g, function (m) {
    var a = m.replace(/[^월화수목금토일]/g, '').split(''), out = [], i = 0;
    if (a.length === 7) return '매일';
    while (i < a.length) {
      var j = i;
      while (j + 1 < a.length && D.indexOf(a[j + 1]) === D.indexOf(a[j]) + 1) j++;
      out.push(j - i >= 2 ? a[i] + '~' + a[j] : a.slice(i, j + 1).join('·'));
      i = j + 1;
    }
    return out.join('·');
  });
  // '14:00~8시까지'처럼 뒤쪽에 오후가 빠진 표기
  t = t.replace(/(\d{2}):(\d{2})\s*[~\-–]\s*(\d{1,2})시(?:\s*(\d{1,2})\s*분)?/g, function (m, h, mi, e, em) {
    var x = Number(e);
    if (x < 12 && x <= Number(h) && x + 12 > Number(h)) x += 12;
    return h + ':' + mi + '~' + ('0' + x).slice(-2) + ':' + ('0' + (em || '0')).slice(-2);
  });
  return t.replace(/(\d{1,2}:\d{2})\s*[~\-–]\s*(\d{1,2}:\d{2})/g, '$1~$2').replace(/\s+/g, ' ').trim();
}

// 우리 지역이고 금액이 알짜 기준 이상인데 이번 보고에 없는 곳과 이유
function gemMissed_(res, reported) {
  var S = res.ctx.S, today = res.ctx.today, links = {}, names = {}, out = [];
  reported.forEach(function (l) { links[l[11]] = true; names[gemNorm_(l[2])] = true; });
  res.all.forEach(function (o) {
    var j = res.judged[o.platform + '|' + o.id];
    if (!j || (o.link && links[o.link]) || (o.end && o.end < today)) return;
    var place = o.region + ' ' + o.addr, kind = parserRegionKind_(place, o.name).kind;
    if ((kind !== '포함' && kind !== '김포') || /제외 지역|지역 밖/.test(j.why)) return;
    var amount = parserOfferAmount_(o.offer) || 0;
    if (amount < gemNeed_(place + ' ' + o.name, kind, S)) return;
    var why = j.kind ? '점수 순서에서 밀림(' + j.score + '점, ' + j.kind + ')' : j.why, group = '점수 순서에서 밀림';
    if (names[gemNorm_(o.name)]) why = group = '이번 보고에 같은 업체가 있음';
    else if (j.kind === '확인 후보') { why = '확인 필요: ' + (j.todo.join(', ') || '모집 상태'); group = '확인 필요'; }
    else if (!j.kind) {
      group = /^(신청 상태|같은 업체|신청함)/.test(why) ? '이미 신청함' : /번 보고 완료$/.test(why) ? '이미 여러 번 보고함'
        : /^제외/.test(why) ? '직접 확인해 제외' : why.indexOf(GEM_LOW_) === 0 ? GEM_LOW_ : /^경쟁률/.test(why) ? '경쟁률이 높음' : why.replace(/\(.*$/, '');
    }
    out.push({ group: group, rank: group === '점수 순서에서 밀림' ? 1000 + j.score : 0, amount: amount,
      row: [o.platform, o.name, o.region || o.addr, o.offer,
        o.a !== '' && o.r ? '신청 ' + o.a + '명 / 모집 ' + o.r + '명' : '미표시',
        o.ratio !== '' ? o.ratio + '대1' : '미표시',
        gemTime_([o.days, o.time].filter(String).join(' ')) || '미표시', o.end || '미표시', why, o.link, o.id].map(String) });
  });
  return out.sort(function (a, b) {
    return b.rank - a.rank || (a.group < b.group ? -1 : a.group > b.group ? 1 : b.amount - a.amount);
  });
}

/** 뮤즈가 누락을 점검할 때 읽는 탭. '아사이드 보고'에 지금 적힌 내용과 비교하고, 보고 탭은 건드리지 않는다. */
function gemAudit_(ss, res) {
  var sh = gemSheet_(ss, GEM_AUDIT_, GEM_AUDIT_HEADERS_, 5), W = GEM_AUDIT_HEADERS_.length;
  var rep = ss.getSheetByName(GEM_REPORT_);
  var label = gemStamp_(rep.getRange(1, 2).getValue());
  var reported = rep.getRange(7, 1, Math.max(rep.getLastRow() - 6, 1), GEM_REPORT_HEADERS_.length).getValues()
    .map(function (r) { return r.map(gemStamp_); }).filter(function (r) { return r[2]; });
  var t = gemRows_(ss.getSheetByName(PARSER_CANDIDATE_SHEET_), 1), base = 0, rec = 0;
  t.rows.forEach(function (r) {
    var x = parserRowText_(r, t.col, '추천 여부');
    if (parserRowText_(r, t.col, '만료 여부') === '만료') return;
    if (x === '본리스트 추천') base++;
    else if (x === '조건밖 추천') rec++;
  });
  var miss = gemMissed_(res, reported), count = {}, order = [];
  miss.forEach(function (m) { if (!count[m.group]) { count[m.group] = 0; order.push(m.group); } count[m.group]++; });
  function pad(a) { while (a.length < W) a.push(''); return a; }
  var out = [pad(['회차', label, '작성 시각', gemNow_()]),
    pad(['건수', '자동 조회 본 리스트 ' + base + '건, 추천 ' + rec + '건. 이번 보고 ' + reported.length +
      '건. 지역·금액은 맞는데 보고에 없는 곳 ' + miss.length + '건']),
    pad(['빠진 이유', order.map(function (k) { return k + ' ' + count[k] + '건'; }).join(', ') || '없음']),
    pad(['용도', '누락 점검용. 사용자 보고에는 옮기지 않음']), GEM_AUDIT_HEADERS_.slice()]
    .concat(miss.map(function (m) { return m.row; }));
  if (sh.getMaxRows() < out.length) sh.insertRowsAfter(sh.getMaxRows(), out.length - sh.getMaxRows());
  var old = sh.getLastRow();
  sh.getRange(1, 1, out.length, W).setNumberFormat('@').setValues(out);
  if (old > out.length) sh.getRange(out.length + 1, 1, old - out.length, W).clearContent();
  return '점검함(빠진 곳 ' + miss.length + '건)';
}

function gemTell_(l) {
  return l[2] + '(' + l[14].replace(' (업체명으로 추정)', '') + ', ' + l[4].split(' / ')[0].split(' ').slice(0, 3).join(' ') + ', ' +
    l[7].slice(0, 40) + ', ' + l[6] + ', ' + l[8].slice(0, 30) + ', ' + gemMD_(l[9]) + ' 마감, ' + l[3] + ')';
}

/** 보고 탭을 쓴다. byAside=false면 시트가 혼자 만든 초안이다. */
function gemReport_(ss, byAside) {
  var b = gemBuild_(ss), auto = b.sheets.auto, round = b.round, today = round.date;
  var extra = auto.getRange('B2:B4').getValues().map(function (r) { return parserText_(r[0]); });
  var lines = b.lines.filter(function (l) { return l[1] !== '확인 후보'; });
  // 확인 필요는 3건까지만 보고한다.
  var unsure = 0;
  lines = lines.filter(function (l) { return l[1] !== '알짜(시간 확인 필요)' || ++unsure <= 3; });
  var sel = gemSelected_(b.res.ctx.hist, today);
  sel.forEach(function (s) {
    lines.push(['', '알짜(선정 소식)', s.name, s.platform, s.region || '확인 필요', '선정', '선정',
      s.offer || '확인 필요', gemTime_(s.time) || '확인 필요', '선정 완료', s.end, s.link, '선정',
      '할 일: 예약하기. 예약일이 블로그 체험단 탭에 아직 없음', gemFood_(s.name, s.offer, ''), '', '', s.id, '']);
  });
  lines.forEach(function (l, i) { l[0] = String(i + 1); });
  function of(k) { return lines.filter(function (l) { return l[1] === k; }); }
  var gems = of('알짜'), tries = of('알짜(도전)');
  var tomorrow = Utilities.formatDate(new Date(Date.now() + 86400000), PARSER_TZ_, 'yyyy-MM-dd');
  var todayEnd = lines.filter(function (l) { return l[9] === today; }).map(function (l) { return l[2]; });
  var soon = lines.filter(function (l) { return l[9] === today || l[9] === tomorrow; })
    .map(function (l) { return l[2]; });
  var due = gemReviewDue_(b.res.ctx.hist, today);
  var drop = b.res.dropped.length ? ' 빠진 알짜: ' + b.res.dropped.join(', ') + '.' : '';

  var plan = b.plan.table, blocked = [], byHand = {};
  plan.rows.forEach(function (r) {
    var p = parserRowText_(r, plan.col, '플랫폼'), bad = parserRowText_(r, plan.col, '이번 이상 징조');
    if (bad && bad !== '없음') blocked.push(p + '(' + bad + ')');
    if (bad || parserRowText_(r, plan.col, '이번 후보 수') || parserRowText_(r, plan.col, '이번 비고')) byHand[p] = true;
  });
  // Aside가 직접 본 곳은 자동 조회가 실패했어도 조회 불가로 적지 않는다.
  blocked = blocked.concat(b.problems.filter(function (x) { return !byHand[x.split('(')[0]]; }));
  var summary = (gems.length ? '알짜 ' + gems.length + '건' : '오늘은 알짜 없음') + ', 도전 ' + tries.length + '건.' +
    (todayEnd.length ? ' 오늘 마감: ' + todayEnd.join(', ') + '.' : '') +
    (due.length ? ' 리뷰 마감 임박: ' + due.join(', ') + '.' : '') + drop +
    (byAside ? '' : ' Aside 회차가 돌기 전에 시트가 자동 조회 값만으로 만든 초안이라, 레뷰처럼 직접 보는 곳은 빠져 있음.') +
    (extra[0] ? ' ' + extra[0] : '');
  function part(title, list) { return list.length ? title + ' ' + list.length + '곳: ' + list.map(gemTell_).join(' / ') + '. ' : ''; }
  var tell = (gems.length ? '' : '오늘은 새 알짜가 없습니다. ') + part('알짜', gems) + part('도전', tries) +
    part('시간 확인 필요', of('알짜(시간 확인 필요)')) + part('집 근처', of('알짜(집 근처)')) +
    part('등급용', of('알짜(등급용)')) +
    (sel.length ? '선정돼서 예약할 곳: ' + sel.map(function (s) {
      return s.name + '(' + s.platform + ', 리뷰 마감 ' + gemMD_(s.end) + ')'; }).join(', ') + '. ' : '') +
    (soon.length ? '내일까지 마감: ' + soon.join(', ') + '. ' : '') + (drop ? drop.trim() + ' ' : '') +
    "신청 문구는 '멘트' 탭의 '기본 짧게 (아이콘)'을 그대로 쓰면 됩니다.";

  var W = GEM_REPORT_HEADERS_.length;
  function pad(a) { a = a.slice(0, W); while (a.length < W) a.push(''); return a; }
  var out = [pad(['회차', round.label, '보고 상태', '완료', '작성 시각', gemNow_(), '작성자', byAside ? 'Aside' : '시트 자동', '누락 점검', "'" + GEM_AUDIT_ + "' 탭"]),
    pad(['요약', summary]),
    pad(['확인 못 한 것', '조회 불가 ' + blocked.length + '곳' + (blocked.length ? ': ' + blocked.join(', ') : '') +
      (extra[1] ? '. ' + extra[1] : '')]),
    pad(['개선점', extra[2] || '없음']), pad(['뮤즈 전달', tell]), GEM_REPORT_HEADERS_.slice()]
    .concat(lines.map(pad));
  var rep = ss.getSheetByName(GEM_REPORT_);
  if (!rep) throw new Error("'" + GEM_REPORT_ + "' 탭이 없습니다.");
  if (rep.getMaxRows() < out.length) rep.insertRowsAfter(rep.getMaxRows(), out.length - rep.getMaxRows());
  var old = rep.getLastRow();
  rep.getRange(1, 1, out.length, W).setNumberFormat('@').setValues(out);
  if (old > out.length) rep.getRange(out.length + 1, 1, old - out.length, W).clearContent();
  // 점검 탭이 잘못돼도 보고는 끝까지 쓴다.
  try { gemAudit_(ss, b.res); } catch (err) { console.error(err); }
  if (byAside) {
    gemCount_(b, lines);
    gemPlanCommit_(ss, b, lines);
    auto.getRange('B2:B4').clearContent();
  }
  SpreadsheetApp.flush();
  return lines.length + '건 보고(알짜 ' + gems.length + ', 도전 ' + tries.length + ')';
}

// 보고한 곳의 횟수를 장부에 1씩 올린다. 같은 회차에 다시 보고하면 올리지 않는다.
function gemCount_(b, lines) {
  var sh = b.sheets.book, book = b.res.ctx.book, c = book.col, label = b.round.label, add = [];
  lines.forEach(function (l) {
    if (l[1] === '알짜(선정 소식)') return;
    var rec = book.map[l[3] + '|' + l[17]];
    if (rec) {
      if (rec.last === label) return;
      sh.getRange(rec.row, c['보고 횟수'] + 1, 1, 3).setNumberFormat('@')
        .setValues([[String(rec.shown + 1), label, l[1]]]);
    } else {
      var row = GEM_BOOK_HEADERS_.map(function () { return ''; });
      row[0] = l[3]; row[1] = l[17]; row[2] = l[2]; row[15] = '1'; row[16] = label; row[17] = l[1];
      add.push(row);
    }
  });
  if (add.length) {
    var at = sh.getLastRow() + 1;
    if (sh.getMaxRows() < at + add.length) sh.insertRowsAfter(sh.getMaxRows(), add.length + 20);
    sh.getRange(at, 1, add.length, GEM_BOOK_HEADERS_.length).setNumberFormat('@').setValues(add);
  }
}

// '조회 계획'에 적은 이번 회차 결과를 조회 기록에 붙이고 칸을 비운다.
function gemPlanCommit_(ss, b, lines) {
  var plan = b.sheets.plan, t = gemRows_(plan, 1), c = t.col, rows = [], label = b.round.label;
  var log = ss.getSheetByName(PARSER_LOG_SHEET_), start = gemStamp_(plan.getRange('O20').getValue());
  var span = (start || gemNow_()) + '~' + gemNow_('HH:mm');
  t.rows.forEach(function (r, i) {
    var p = parserRowText_(r, c, '플랫폼'), n = parserRowText_(r, c, '이번 후보 수');
    var bad = parserRowText_(r, c, '이번 이상 징조'), memo = parserRowText_(r, c, '이번 비고');
    var login = parserRowText_(r, c, '이번 로그인 대조');
    if (!p || (!n && !bad && !memo && !login)) return;
    var g = lines.filter(function (l) { return l[3] === p && l[1] === '알짜'; }).length;
    var d = lines.filter(function (l) { return l[3] === p && l[1] === '알짜(도전)'; }).length;
    rows.push([span, label.slice(11), p, '브라우저', login, n || '0', bad || '없음', '',
      'Aside / 알짜 ' + g + ', 도전 ' + d + (memo ? ' / ' + memo : '')]);
    var failed = bad && bad !== '없음';
    var streak = failed ? (Number(parserRowText_(r, c, '연속 실패')) || 0) + 1 : 0;
    var rest = failed ? Utilities.formatDate(new Date(Date.now() + 16 * 3600000), PARSER_TZ_, 'yyyy-MM-dd HH:mm') : '';
    plan.getRange(i + 2, c['이번 후보 수'] + 1, 1, 7).setNumberFormat('@')
      .setValues([['', '', '', '', label, String(streak), rest]]);
  });
  if (rows.length && log) {
    var at = log.getLastRow() + 1;
    if (log.getMaxRows() < at + rows.length) log.insertRowsAfter(log.getMaxRows(), rows.length);
    log.getRange(at, 1, rows.length, 9).setNumberFormat('@').setValues(rows);
  }
}

/**
 * 웹훅이 부를 때마다 실행된다(파서 실행과 30분마다 오는 메일 확인).
 * 새 회차 시간대인데 보고가 아직 없거나, '조회 중'이 50분 넘게 멈춰 있으면
 * 시트가 초안을 대신 쓴다. Aside가 끝낸 보고는 건드리지 않는다.
 */
function gemTick_(ss) {
  // Aside가 시킨 보고가 시간 제한으로 끊겼으면(3분 넘게 '하는 중') 이어서 끝낸다.
  var autoSh = ss.getSheetByName(GEM_AUTO_);
  var cut = autoSh && gemStamp_(autoSh.getRange('H1').getValue())
    .match(/^보고 하는 중 (\d{4})-(\d{2})-(\d{2})\D+(\d{1,2}):(\d{2})/);
  if (cut && Date.now() - Date.UTC(+cut[1], cut[2] - 1, +cut[3], cut[4] - 9, +cut[5]) > 3 * 60000) {
    var done = gemReport_(ss, true);
    autoSh.getRange('H1').setValue(done + ' ' + gemNow_('MM-dd HH:mm:ss') + ' (이어서 끝냄)');
    return done;
  }
  var round = gemRound_();
  var from = round.evening ? 0 : (round.weekend ? 9 * 60 : 6 * 60);
  var rep = ss.getSheetByName(GEM_REPORT_);
  if (rep && round.minutes >= from && round.minutes < 22 * 60) {
    var h = rep.getRange(1, 1, 1, 8).getValues()[0].map(gemStamp_);
    var stuck = false;
    if (h[3] === '조회 중') {
      var m = h[5].match(/(\d{4})-(\d{2})-(\d{2})\D+(\d{1,2}):(\d{2})/);
      stuck = !m || Date.now() - Date.UTC(+m[1], m[2] - 1, +m[3], m[4] - 9, +m[5]) > 50 * 60000;
    }
    var mine = h[1] === round.label;
    if (stuck || (h[3] !== '조회 중' && (!mine || h[7] === '시트 자동'))) return gemReport_(ss, false);
  }
  gemBuild_(ss);
  return '다시 계산';
}

/** 회차 시작: 보고 탭을 '조회 중'으로 바꾸고 시작 시각을 남긴다. */
function gemStart_(ss) {
  var b = gemBuild_(ss), now = gemNow_();
  b.sheets.plan.getRange('N20:O20').setNumberFormat('@').setValues([['이번 조회 시작', now]]);
  ss.getSheetByName(GEM_REPORT_).getRange(1, 1, 1, 8).setNumberFormat('@')
    .setValues([['회차', b.round.label, '보고 상태', '조회 중', '작성 시각', now, '작성자', 'Aside']]);
  return b.round.label + ' 시작함';
}

/** 기존 onEdit에서 부른다. '알짜 자동' F1의 명령만 처리한다. */
function gemOnEdit_(e) {
  if (!e || !e.range) return;
  var sh = e.range.getSheet();
  if (sh.getName() !== GEM_AUTO_ || e.range.getRow() !== 1) return;
  var cmd = parserText_(sh.getRange('F1').getValue());
  if (cmd !== '시작' && cmd !== '다시 계산' && cmd !== '보고' && cmd !== '점검') return;
  var ss = e.source || SpreadsheetApp.getActiveSpreadsheet(), msg;
  sh.getRange('F1').clearContent();
  sh.getRange('H1').setValue(cmd + ' 하는 중 ' + gemNow_());
  try {
    if (cmd === '보고') msg = gemReport_(ss, true);
    else if (cmd === '시작') msg = gemStart_(ss);
    else if (cmd === '점검') msg = gemAudit_(ss, gemPick_(ss, gemSetup_(ss)));
    else { gemBuild_(ss); msg = '다시 계산함'; }
  } catch (err) {
    msg = '실패: ' + String(err && err.message ? err.message : err).slice(0, 150);
  }
  sh.getRange('H1').setValue(msg + ' ' + gemNow_('MM-dd HH:mm:ss'));
}
