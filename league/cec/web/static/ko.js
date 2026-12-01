// Every Korean text of the screens lives here.
export const KO = {
  title: "체스 엔진 챔피언십",
  tabs: {
    live: "생중계", multi: "다중 보드", standings: "순위표", replay: "다시보기", player: "선수", challenge: "도전",
    control: "제어", connect: "접속",
  },
  player: {
    pick: "선수를 고르세요",
    notFound: "그런 선수가 없습니다",
    division: (name) => name,
    abilities: "능력치",
    abilityNames: {
      calc: "계산력", vision: "시야", focus: "집중력", mental: "멘탈", opening: "오프닝 지식",
      endgame: "엔드게임 지식", positional: "포지션 감각", memory: "기억력", diligence: "성실도",
    },
    awakenedAll: "각성 중에는 모든 능력치를 20으로 보입니다",
    personality: "성향",
    personalityNames: {
      aggression: "공격성", materialism: "물질 집착", structure: "구조 선호", trade: "교환 성향",
      contempt: "무승부 회피", budget_habit: "예산 습관",
    },
    record: "전적",
    recordLine: (g, w, d, l) => `${g}판 ${w}승 ${d}무 ${l}패`,
    colour: (name, g, p) => `${name} ${g}판 ${p}점`,
    white: "백", black: "흑",
    season: "시즌",
    seasonLine: (div, rank, pts, played, elo) => `시범 리그 · ${div} ${rank}위 · ${pts}점 (${played}판) · Elo ${elo}`,
    noSeason: "아직 끝난 판이 없습니다",
    rating: "레이팅 추이",
    style: "스타일 통계",
    statNames: {
      sacrifices: "판당 희생", plies: "평균 경기 길이(수)", draw: "무승부율", blunders: "판당 블런더",
      loss: "정확도(수마다 평균 손실, 폰)", swing: "평가 기복(표준편차, 폰)", trades: "판당 교환",
      pawns_at_60: "백·흑 각 30번 둔 시점의 남은 폰", behind_share: "기물 합이 뒤진 채 둔 수의 비율",
      phase_budget: "예산 사용 비율 (오프닝·중반·종반)", crisis_share: "예산 위기에서 둔 수의 비율",
    },
    games: (n) => `${n}판`,
    opponents: "상대 전적",
    opponent: "상대", gamesHead: "판", pointsHead: "점수",
    rival: "라이벌",
    noRival: "아직 없습니다 (두 판 이상 둔 상대가 없음)",
    recent: "최근 판",
    representative: "대표 경기 (평가 기복이 가장 큰 판)",
    history: "각성 이력",
    declared: (since) => `시범 리그 가상 이력: ${since}시즌부터 각성`,
    notAwakened: "각성한 적이 없습니다",
    noData: "자료 없음",
    scout: "스카우트 별점, 국적, 나이, 스승과 제자",
    none: "아직 없습니다",
    vs: (name) => `상대 ${name}`,
    round: (n) => `${n}라운드`,
  },
  challenge: {
    title: "도전",
    intro: "리그 선수 한 명과 직접 둡니다. 시간 제한은 없고, 리그 기록에는 들어가지 않습니다.",
    opponent: "상대",
    colour: "내 색",
    white: "백", black: "흑", random: "무작위",
    start: "도전 시작",
    busy: "다른 화면에서 도전 중입니다. 끝나면 새로 시작할 수 있습니다.",
    yourMove: "둘 차례입니다. 기물을 끌어다 놓거나, 기물을 누르고 갈 칸을 누르세요",
    illegalDrop: "그 칸으로는 갈 수 없습니다",
    cancel: "취소",
    thinking: (name) => `${name} 선수가 생각하는 중입니다`,
    resign: "기권",
    confirmResign: "기권할까요?",
    promote: "승급할 기물",
    over: "끝났습니다",
    pgn: "PGN 내려받기",
    again: "새 도전",
    result: { win: "이겼습니다", loss: "졌습니다", draw: "비겼습니다", aborted: "중단되었습니다" },
    ending: {
      checkmate: "체크메이트", stalemate: "스테일메이트", draw_insufficient: "기물 부족", draw_50move: "50수 규칙",
      draw_repetition: "세 번 반복", move_cap: "500수", resign: "기권", abandoned: "10분 동안 화면이 없어 중단",
      engine_error: "엔진 오류로 중단",
    },
    error: "도전을 시작하지 못했습니다",
    viewer: "보기만 할 수 있습니다",
  },
  clock: {
    idle: "시작 전", running: "방송 중", paused: "멈춤", no_viewers: "보는 화면 없음",
    waiting: "준비 중", finished: "끝",
  },
  mode: { watch: "관전 모드", fast: "고속 모드" },
  roundPhase: { none: "", intro: "소개", live: "진행", outro: "정리", finished: "끝" },
  gamePhase: { scheduled: "대기", pregame: "경기 전", live: "진행", postgame: "경기 후", done: "끝", waiting: "대기" },
  family: {
    alphabeta: "정통파", human: "인간형", knowledge: "지식형", mcts: "직관파", planner: "계획형", baseline: "기준점",
  },
  plan: {
    kingside_attack: "킹사이드 공격", queenside_advance: "퀸사이드 폰 전진", central_break: "중앙 돌파",
    weak_pawn: "약한 폰 공략", open_file: "열린 파일 장악", trade_down: "교환 후 엔드게임",
    outpost: "전초기지 확보", consolidate: "수비 정비", none: "계획 없음",
  },
  termination: {
    checkmate: "체크메이트", stalemate: "스테일메이트", draw_insufficient: "기물 부족 무승부",
    draw_50move: "50수 무승부", draw_repetition: "세 번 반복 무승부", adjudication_resign: "기권 판정",
    adjudication_draw: "무승부 판정", move_cap: "최대 수 도달", illegal_move: "불법수로 패배",
    budget: "예산 초과로 패배", no_response: "응답 없음으로 패배", crash: "엔진 멈춤으로 패배",
    protocol: "통신 오류로 패배",
  },
  commentKind: {
    blunder: "블런더", sacrifice: "희생", reversal: "역전", brilliancy: "묘수", dream: "동상이몽",
    budget_crisis: "예산 위기", plan_change: "계획 변경", upset: "이변", giant_kill: "거인 사냥",
    rival_meet: "맞수 대결", succession: "세대교체", game_start: "시작", book_end: "오프닝 지식 끝",
    plan_pick: "계획 선택", plan_overruled: "계획 검사", result: "결과",
  },
  stakes: { champion: "우승 경쟁", promotion: "승격 경쟁", relegation: "강등권", qualification: "진출 경쟁" },
  zone: { champion: "우승", promotion: "승격 구역", relegation: "강등 구역", qualification: "진출" },
  style: {
    aggression: ["공격적", "수비적"], materialism: ["기물 중시", "기물을 던짐"], structure: ["닫힌 판", "열린 판"],
    trade: ["교환형", "복잡형"], contempt: ["무승부 싫어함", "무승부 수용"], budget_habit: ["예산 절약", "예산 일찍 씀"],
  },
  balanced: "균형형",
  awakened: "각성",
  reading: "읽는 중",
  lastMove: "둔 수",
  depth: "깊이",
  nodes: "노드",
  pv: "수순",
  shortNotation: "간략 기보",
  budget: "남은 예산",
  budgetStart: (base, inc) => `(시작 ${base}, 수마다 +${inc})`,
  book: "오프닝 지식",
  tilt: "흔들림",
  picked: (best, cp) => `성향으로 고른 수${best ? ` (최선은 ${best} ${cp})` : ""}`,
  rootCandidates: (sel, root) => `루트 후보 ${root}${sel ? ` · 평균 후보 ${(Number(sel) / 10).toFixed(1)}` : ""}`,
  evalSort: (pct) => `평가 정렬 ${pct}%`,
  playouts: (n, tree) => `플레이아웃 ${n}${tree ? ` · 트리 ${tree}` : ""}`,
  planAge: (n) => `${n}수째`,
  planFits: "이번 수 계획에 맞음",
  planOverruled: "계획 검사가 계획을 접음",
  referee: "심판 평가",
  refereeBest: "심판의 최선",
  graph: "평가 그래프",
  graphLegend: "굵은 선: 심판 · 가는 실선: 백 · 가는 점선: 흑",
  moves: "기보",
  comments: "해설",
  noComments: "아직 해설이 없습니다",
  opening: "오프닝",
  openingScore: "오프닝 평가",
  autoDirect: "자동 연출로",
  following: "자동 연출",
  pinned: "고른 판",
  fastNote: "고속 모드: 하이라이트만 알립니다",
  reason: "고른 이유",
  gamesOfRound: "이번 라운드의 판",
  board: (d, b, g) => `${d}부 ${b}번 보드 ${g}국`,
  boardShort: (d, b) => `${d}부 ${b}번 보드`,
  gameNo: (g) => `${g}국`,
  versus: "대",
  plies: (n) => `진행 ${n}수`,
  startCardTitle: "시범 리그",
  startCardText: (players, divisions, rounds) =>
    `${divisions}개 부 ${players}명, ${rounds}라운드. 폰은 같은 와이파이에서 아래 주소나 QR로 들어옵니다.`,
  startButton: "시범 리그 시작",
  waitingText: "다음 라운드를 준비하고 있습니다",
  notStarted: "아직 시작하지 않았습니다",
  noGame: "보여 줄 판이 없습니다",
  finishedText: "모든 라운드가 끝났습니다",
  result: { "1-0": "백 승", "0-1": "흑 승", "1/2-1/2": "무승부" },
  resultShort: { "1-0": "1-0", "0-1": "0-1", "1/2-1/2": "½-½" },
  matchScore: "대진 점수",
  intro: {
    title: (label) => `${label} 소개`,
    text: "이번 라운드의 대진입니다. 곧 1국이 시작됩니다.",
    first: "먼저 볼 판",
  },
  outro: { title: (label) => `${label} 정리`, text: "이번 라운드까지의 순위입니다." },
  pre: {
    title: "경기 전",
    h2h: "상대 전적",
    firstMeeting: "첫 대결",
    h2hText: (n, w, b) => `${n}판 ${w} : ${b}`,
    expected: "예상 승점",
    recent: "최근 5판",
    noRecent: "기록 없음",
    budgets: "예산 (기본분 + 추가분)",
    rival: "맞수 대결: 각성 선수끼리",
    firstGame: "1국 결과",
    stakes: "걸린 것",
  },
  post: {
    title: "경기 후",
    accuracy: "정확도",
    accuracyText: (v) => (v === null || v === undefined ? "-" : `평균 손실 ${v.toFixed(2)}폰`),
    accuracyNote: "낮을수록 정확",
    decisive: "결정적인 수",
    noDecisive: "크게 흔들린 수가 없었습니다",
    eloChange: "레이팅 변화",
    kind: { loss: "가장 큰 손실", sacrifice: "희생", brilliancy: "묘수" },
  },
  recentLetter: { W: "승", D: "무", L: "패" },
  standings: {
    title: "순위표",
    rank: "순위", player: "선수", played: "판", wdl: "승-무-패", points: "승점", h2h: "맞대결", wins: "승수",
    sb: "SB", elo: "Elo", recent: "최근", cross: "크로스테이블", tie: "동점",
    crossNote: "칸마다 그 상대와 둔 판의 점수입니다(행 선수 기준).",
    empty: "아직 끝난 판이 없습니다",
  },
  multi: { title: "다중 보드", empty: "아직 라운드가 시작되지 않았습니다", focus: "자동 연출" },
  replay: {
    title: "다시보기",
    filterRound: "라운드", filterPlayer: "선수", filterKind: "해설 종류", all: "모두",
    empty: "방송이 끝난 판이 아직 없습니다",
    back: "목록으로", first: "처음", prev: "이전", next: "다음", last: "끝",
    play: "재생", stop: "멈춤", speed: "속도",
    plyOf: (p) => `${p}수`,
    start: "시작 포지션",
  },
  notFound: "아직 볼 수 없는 판입니다",
  phoneNote: "폰의 자동 잠금을 끄면 계속 볼 수 있습니다. 화면이 잠기면 방송이 멈춥니다.",
  qrPanel: "폰으로 보기",
  close: "닫기",
  connection: { ws: "실시간 연결", poll: "느린 연결(폴링)", down: "연결 끊김, 다시 연결하는 중" },
  control: {
    title: "진행 제어",
    viewOnly: "이 화면은 보기 전용입니다",
    password: "비밀번호",
    login: "제어하기",
    loginFailed: "비밀번호가 맞지 않습니다",
    start: "시범 리그 시작", pause: "일시정지", resume: "재개",
    skipRound: "다음 라운드로", skipCompetition: "다음 대회로 (리그 끝까지)",
    toFast: "고속 모드로", toWatch: "관전 모드로", retry: "다시 시도", shutdown: "서버 끄기",
    confirmSkipRound: "지금 라운드의 남은 판을 모두 바로 보입니다. 넘길까요?",
    confirmSkipCompetition: "리그가 끝날 때까지 고속 모드로 돕니다. 결과가 바로 보입니다. 넘길까요?",
    confirmShutdown: "서버를 끕니다. 방송 위치는 저장됩니다. 끌까요?",
    compute: (ready, needed) => `다음 라운드 계산 ${ready}/${needed}판`,
    jobs: (n) => `동시 경기 ${n}판`,
    viewers: (n) => `보는 화면 ${n}개`,
    viewerRule: "보는 화면: 페이지가 보이고 25초 안에 소식이 온 화면입니다. 숨긴 탭, 잠긴 폰, 최소화되거나 다른 창에 다 가린 창은 세지 않습니다.",
    failed: (n) => `계산에 문제가 있는 판 ${n}개`,
    stopped: "계산이 멈췄습니다. 터미널을 보세요",
    noViewersNote: "보는 화면이 없어 멈춤",
    shuttingDown: "서버를 끄는 중입니다",
    loading: "진행 상태를 불러오는 중입니다",
    finished: "리그가 끝났습니다. 다시 보려면 다시보기 탭을 쓰세요. 새 리그는 서버를 끄고 --new로 켭니다.",
    focus: (reason) => `자동 연출: ${reason}`,
  },
  connect: {
    title: "접속 안내",
    howto: "폰을 이 PC와 같은 와이파이에 연결하고 카메라로 QR을 비추세요.",
    phones: (n) => `폰 접속 ${n}`,
    viewers: (n) => `지금 보는 화면 ${n}개`,
    controlNote: "제어는 이 PC에서만 할 수 있습니다. 폰은 보기 전용입니다(비밀번호를 설정하면 폰에서도 제어할 수 있습니다).",
    trouble: "폰이 안 들어올 때",
    tips: [
      "윈도우 방화벽에서 Python을 허용하세요(개인 네트워크).",
      "와이파이를 '개인 네트워크'로 바꾸세요.",
      "손님용 와이파이는 기기끼리 막는 경우가 많습니다. 집 와이파이를 쓰세요.",
      "VPN을 끄세요.",
      "아이폰의 Chrome·Firefox는 '로컬 네트워크' 권한을 물을 수 있습니다. 허용하세요.",
      "다른 포트로 켜 보세요(scripts\\watch.cmd --port 8800).",
    ],
  },
};

export function familyName(key) {
  return KO.family[key] || key || "";
}

export function pawns(cp, mate) {
  if (mate !== null && mate !== undefined) return (mate > 0 ? "+M" : "-M") + Math.abs(mate);
  if (cp === null || cp === undefined) return "-";
  const value = cp / 100;
  return (value > 0 ? "+" : "") + value.toFixed(2);
}

export function bigNumber(n) {
  if (n === null || n === undefined) return "-";
  return Number(n).toLocaleString("ko-KR");
}

export function styleTag(personality) {
  // The strongest axis at +-1.0 (stored +-100) or beyond, else "균형형".
  let best = null;
  for (const [axis, words] of Object.entries(KO.style)) {
    const value = Number((personality || {})[axis] || 0);
    if (Math.abs(value) >= 100 && (!best || Math.abs(value) > best[0])) best = [Math.abs(value), words[value > 0 ? 0 : 1]];
  }
  return best ? best[1] : KO.balanced;
}

export function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export function score(value) {
  // 1.5 -> "1½", 0.5 -> "½"
  const whole = Math.floor(value);
  const half = value - whole >= 0.5;
  if (!half) return String(whole);
  return whole ? `${whole}½` : "½";
}
