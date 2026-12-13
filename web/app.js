// nodeflow 화면: 파이프라인 보기·편집·실행 보기. 실행은 항상 서버의 엔진이 한다.
import React, { useState, useEffect, useCallback, useMemo, useContext, useRef, createContext } from 'react';
import { createRoot } from 'react-dom/client';
import {
  ReactFlow, ReactFlowProvider, Background, Controls, MiniMap, Handle, Position,
  useNodesState, useEdgesState, useReactFlow, useUpdateNodeInternals, MarkerType, ConnectionLineType,
  NodeResizer, Panel,
} from '@xyflow/react';
import htm from 'htm';
import dagre from '@dagrejs/dagre';

const html = htm.bind(React.createElement);
const TypesCtx = createContext({});
const StatusCtx = createContext({});
const DirtyCtx = createContext(() => {});
const IssuesCtx = createContext({}); // 노드 id -> {level: 'error'|'warn', msgs: [...]} (14-3)
const HistoryCtx = createContext(() => {}); // record(작업 이름): 바뀌기 직전 모습을 작업 이력에 쌓는다 (13-9)
const FoldCtx = createContext(() => {}); // setFold([id...], 접을지): 노드 접기·펴기 (13-10). 보기만 바꾸므로 이력에 넣지 않는다
const McpKindsCtx = createContext({}); // MCP 연결 이름 -> 종류 (http / fake / mock). 목업 꼬리표 (15-4)

// 노드가 쓰는 MCP 연결 이름들: MCP 노드는 connection, 에이전트는 기본 연결 + tools의 '연결/도구' (15-4·15-5)
function mcpConnsOf(spec, kinds) {
  const cfg = spec.config || {};
  if (spec.type === 'mcp.call') return cfg.connection ? [cfg.connection] : [];
  if (spec.type !== 'ai.agent') return [];
  const out = [];
  for (const e of cfg.tools || []) {
    const i = String(e).indexOf('/');
    const c = i > 0 && kinds[String(e).slice(0, i)] ? String(e).slice(0, i) : cfg.connection;
    if (c && !out.includes(c)) out.push(c);
  }
  return out.length ? out : (cfg.connection ? [cfg.connection] : []);
}

// 접힘 표시를 넣거나 뺀 spec
function withFold(spec, folded) {
  if (folded) return { ...spec, collapsed: true };
  const { collapsed, ...rest } = spec;
  return rest;
}

// 펼친 노드에 보일 설정값 한 줄 요약 (14-1). 긴 SQL·설명·설정 전체는 오른쪽 설정 창에서 본다.
// SQL이면 "SELECT … FROM users"처럼 줄이고, 아니면 첫 설정값 하나만 "이름: 값"으로.
function sqlSummary(sql) {
  const s = String(sql).replace(/\s+/g, ' ').trim();
  const verb = s.split(' ')[0].toUpperCase();
  const table = (s.match(/\b(?:from|into|update)\s+([A-Za-z_][\w.]*)/i) || [])[1];
  if (!table) return s;
  if (verb === 'SELECT') return `SELECT … FROM ${table}`;
  if (verb === 'INSERT') return `INSERT INTO ${table}`;
  if (verb === 'UPDATE') return `UPDATE ${table} …`;
  if (verb === 'DELETE') return `DELETE FROM ${table} …`;
  return s;
}
function configSummary(config) {
  const cfg = config || {};
  if (typeof cfg.sql === 'string' && cfg.sql.trim()) return sqlSummary(cfg.sql);
  if (typeof cfg.tool === 'string' && cfg.tool) return `${cfg.connection || '?'} › ${cfg.tool}`; // MCP 도구 (15-1)
  if (cfg.template && cfg.template !== 'custom') { // llm 프롬프트 틀 (15-2)
    const detail = cfg.template === 'classify' ? (cfg.labels || []).join(' / ')
      : cfg.template === 'extract' ? Object.keys(cfg.fields || {}).join(', ') : cfg.condition || '';
    return `${cfg.template}${detail ? ': ' + detail : ''}`.replace(/\s+/g, ' ');
  }
  for (const [k, v] of Object.entries(cfg)) {
    if (v === null || v === undefined || v === '' || (typeof v === 'object' && !Object.keys(v).length)) continue;
    const s = (typeof v === 'string' ? v : JSON.stringify(v)).replace(/\s+/g, ' ');
    return `${k}: ${s}`;
  }
  return '';
}
const HISTORY_MAX = 100;
const NODE_MIN = { width: 170, height: 70 };

// ------------------------------------------------------------------ 언어 (설계서 13-3)
// 화면 글은 여기 한곳에 언어별로 둔다. 다른 언어는 칸만 추가하면 된다.
// 서버가 보내는 검사·오류 문구는 아직 한국어 그대로다.
const STR = {
  ko: {
    pickPipeline: '파이프라인 고르기', new: '새로', save: '저장', saveCopy: '사본으로 저장', check: '검사', run: '▶ 실행',
    unsaved: '● 저장 안 됨', edges: '연결선', curve: '곡선', step: '직선 (90° 꺾임)', left: '◧ 왼쪽', right: '◨ 오른쪽',
    leftTip: '왼쪽 영역 접기/펼치기', rightTip: '오른쪽 영역 접기/펼치기', lang: '언어', dev: '개발자 모드',
    devTip: '켜면 영문 이름(id, type, 파일)이 옆에 같이 보입니다',
    nodesTab: '노드', runsTab: '실행 기록', foldLeft: '왼쪽 영역 접기', foldRight: '오른쪽 영역 접기', open: '펼치기',
    delete: '삭제', connBtn: '🔌 DB 연결', connBtnTip: 'DB 연결 관리: 연결 이름을 만들고 연결 시험',
    connTitle: 'DB 연결 관리', connNew: '+ 새 연결', connName: '연결 이름', connKind: 'DB 종류',
    connNameNeeded: '연결 이름을 적으세요', connDeleteAsk: "'{name}' 연결을 지울까요? 이 이름을 쓰는 노드는 실행 전 검사에서 막힙니다.",
    conn_host: '주소 (호스트·IP)', conn_port: '포트', conn_database: 'DB 이름', conn_user: '계정', conn_password: '비밀번호',
    conn_path: '파일 위치 (프로젝트 폴더 기준)', connPwKeep: '저장된 비밀번호 있음 · 바꾸지 않으려면 비워 두세요',
    connUrlKind: 'URL (예전 방식)', connUrlHelp: 'secrets.json에 URL로 적혀 있던 연결입니다. 비밀번호는 가려서 보이고, 그대로 두면 바뀌지 않습니다.',
    connNoDriver: '드라이버 없음', connDriver: '파이썬 드라이버: {d}', connInstall: '설치: uv pip install "{p}"',
    connOptions: '추가 설정 (줄마다 key=value)', connTest: '연결 시험', connTesting: '시험 중…',
    connOk: '연결 성공', connFail: '연결 실패 — {step} 단계에서 막힘',
    connHelp: '연결 정보는 프로젝트의 secrets.json에만 저장되고 파이프라인 파일에는 이름만 남습니다. 테스트 DB와 실제 DB를 바꿔 돌리려면 노드의 연결 이름만 바꾸세요.',
    connPick: 'DB 연결', connManage: '연결 관리…', connMissing: '(없는 연결: {name})',
    mcpBtn: '🧩 MCP 연결', mcpBtnTip: 'MCP 연결 관리: 서버 주소·인증을 이름 붙여 저장하고 연결 시험',
    mcpTitle: 'MCP 연결 관리', mcpKind: '종류', mcpKindHttp: 'HTTP 서버 (Streamable HTTP)', mcpKindFake: '가짜 서버 (연습용, 외부 호출 없음)',
    mcpUrl: '서버 주소', mcpAuth: '인증', auth_none: '없음', auth_bearer: 'Bearer 토큰', auth_header: '헤더에 키 넣기',
    mcpHeader: '헤더 이름', mcpToken: '인증 값', mcpTokenKeep: '저장된 값 있음 · 바꾸지 않으려면 비워 두세요',
    mcpSavedOk: '저장했고 연결 시험도 통과했습니다', mcpSavedBad: '저장했지만 연결 시험이 실패했습니다',
    mcpHelp: '주소와 인증 값은 프로젝트의 secrets.json에만 저장되고 파이프라인 파일에는 연결 이름만 남습니다. 저장하면 initialize와 tools/list로 바로 연결 시험을 합니다.',
    mcpPick: 'MCP 연결', mcpTool: '도구', mcpToolPick: '도구 고르기…', mcpRefresh: '↻ 도구 목록 새로고침',
    mcpToolMissing: '(서버에 없는 도구: {name})', mcpLoading: '도구 목록 받는 중…', mcpArgs: '입력값 (도구의 inputSchema에서 만든 포트)',
    mcpNoArgs: '이 도구는 입력값이 없습니다', mcpRequired: '필수',
    llmBtn: '🤖 LLM 연결', llmBtnTip: 'LLM 연결 관리: OpenAI 호환 API(딥시크, 로컬 모델, Claude 등)를 이름 붙여 저장하고 연결 시험',
    llmTitle: 'LLM 연결 관리', llmBase: '주소 (base_url)', llmModel: '기본 모델', llmKey: 'API 키',
    llmKeyKeep: '저장된 키 있음 · 바꾸지 않으려면 비워 두세요',
    llmHelp: 'OpenAI 호환 API를 같은 방식으로 붙입니다. 키 값은 secrets.json의 keys에만 저장되고 파이프라인 파일에는 연결 이름만 남습니다. 연습용 가짜 LLM 이름은 fake입니다.',
    llmProvider: 'LLM 연결', llmFake: 'fake (연습용 가짜 LLM)', llmTemplate: '프롬프트 틀', llmTemplateHelp: '틀을 고르면 시스템 프롬프트와 프롬프트가 채워집니다. 채워진 뒤에도 고쳐 쓸 수 있습니다.',
    llmCondition: '판정 조건 (사용자 답이 채워야 할 것)', llmLabels: '분류 보기 (줄마다 하나, 보기마다 출구가 생김)',
    llmFields: '뽑을 항목 (줄마다 "이름: 설명")', llmMaxSent: '요약 문장 수', llmSystem: '시스템 프롬프트', llmPrompt: '프롬프트',
    llmExits: '출구: {exits}',
    agentWarn: '고급 노드입니다. 안에서 무슨 일이 일어날지 그림에 보이지 않으니, 노드를 이어 그릴 수 없을 때만 쓰세요.',
    agentGoal: '목표 (시스템 프롬프트)', agentTools: '쓸 수 있는 도구 (고른 것만 부를 수 있음)', agentConfirm: '실행 전 확인',
    agentSteps: '최대 반복 횟수', agentTime: '전체 시간 제한 (초)', agentStepsLog: '에이전트가 부른 도구 ({n})',
    formatRetry: '형식이 틀려 한 번 다시 물음', advanced: '고급',
    subTab: '서브플로우', subSearch: '찾기 (이름·설명)', subCommon: '공통 노드', subMine: '내가 만든 것',
    subHint: '끌어다 놓으면 이 서브플로우가 골라진 노드가 놓입니다. 두 번 누르면 열어 편집합니다.',
    subOpenTip: '두 번 누르면 열어 편집', subVer: '버전 {v}', subNone: '맞는 서브플로우가 없습니다',
    subSelf: '지금 열린 파이프라인 자신이라 넣을 수 없습니다',
    emptySub: '빈 서브플로우', emptySubDesc: '내용은 나중에 채운다. 이름·설명·포트만 먼저 정해 큰 흐름의 틀을 잡을 때 쓴다',
    draft: '미완성', draftTip: '아직 안에 노드가 없습니다. 실행하면 여기서 멈춥니다',
    mcpKindMock: '목업 서버 (직접 만든 도구·예시 응답)', mockTag: '목업', mockTagTip: '실제 서버가 아닌 목업·가짜 MCP 연결을 씁니다: {names}',
    mockHelp: '저장하면 {file} 파일에 도구와 예시 응답이 저장됩니다. 파일이라 다른 PC로 복사하거나 Claude Code에게 만들어 달라고 할 수 있습니다.',
    mockAddTool: '+ 도구 추가', mockToolDelete: "도구 '{name}'를 지울까요?", mockCounts: '입력 {a} · 응답 {r}',
    mockToolName: '도구 이름 (영문·숫자·_ - .)', mockToolDesc: '설명', mockDelay: '지연 (ms)', mockInputs: '입력값 (→ inputSchema)',
    mockNoInputs: '입력값이 없습니다', mockAddInput: '+ 입력값', mockResponses: '예시 응답',
    mockRespHelp: '위에서부터 입력이 맞는 첫 줄을 돌려줍니다. 빈칸은 아무 값이나 맞고, * 는 값이 있으면 맞습니다. 맞는 줄이 없으면 기본 응답을 돌려줍니다.',
    mockWhen: '입력이', mockAlways: '항상', mockAny: '아무 값', mockResultPh: '응답 (JSON 또는 글). 예: {"name": "홍길동"}',
    mockIsError: '오류로 돌려주기 (is_error)', mockUp: '위로', mockAddResp: '+ 응답 줄', mockDefault: '기본 응답 (맞는 줄이 없을 때)',
    mockCopy: '목업으로 복사', mockCopyTip: '이 서버의 도구 목록(이름·설명·inputSchema)을 가져와 목업을 만듭니다. 예시 응답만 채우면 됩니다',
    mockCopied: '도구 {n}개를 가져왔습니다. 예시 응답을 채우고 저장하면 이 연결이 목업 서버로 바뀝니다 (실제 서버 주소는 남겨 둡니다). 이름을 바꾸면 새 연결로 저장합니다.',
    mockKeepsUrl: '실제 서버 설정({url})은 남겨 둡니다. 종류를 HTTP 서버로 되돌리면 파이프라인을 고치지 않고 실제 서버로 돕니다.',
    connOffTag: '비연결', connOffTitle: '🔌 비연결: 이 노드가 쓰는 연결이 지금 안 됩니다. 실행 전 검사에서 막힙니다',
    connPartialTitle: '🔌 일부 비연결: 고른 도구 중 일부의 연결이 안 됩니다. 되는 도구만으로 실행합니다',
    connKind_mcp: 'MCP 연결', connKind_llm: 'LLM 연결', connKind_db: 'DB 연결', connBadTools: '안 되는 도구: {tools}',
    connDblTip: '노드를 더블클릭하면 그 연결 관리 창이 열립니다',
    agentAddConn: '+ 다른 MCP 연결의 도구 추가', agentConnRemove: '이 연결의 도구 빼기',    draftNewHelp: '이름과 설명을 적고, 필요하면 포트를 미리 정하세요. 저장하면 그 이름으로 빈 서브플로우 파일이 만들어지고 위쪽 콤보와 서브플로우 탭에 올라갑니다.',
    draftInputs: '입력 포트 (미리 정하기)', draftOutputs: '출력 포트 (미리 정하기)',
    draftEmptyHelp: '아직 비어 있는 서브플로우입니다. 두 번 누르거나 아래 단추로 열어 안을 채우세요.',
    draftCreated: '빈 서브플로우 파일을 만들었습니다: {files}',
    subCycle: '이 안에 지금 파이프라인이 들어 있어서 넣으면 순환이 생깁니다',
    foldAll: '⊟ 전체 접기', unfoldAll: '⊞ 전체 펴기',
    foldTip: '이 층의 노드를 모두 접어 이름만 보이게 합니다 (Ctrl+Shift+[). 하나씩은 노드의 ▸/▾ 단추로',
    unfoldTip: '이 층의 노드를 모두 펴서 포트·설정·설명을 보입니다 (Ctrl+Shift+]). 하나씩은 노드의 ▸/▾ 단추로',
    foldedN: '노드 {n}개를 접었습니다', unfoldedN: '노드 {n}개를 폈습니다', foldNone: '바꿀 노드가 없습니다',
    splitTip: '끌어서 너비 조절 · 두 번 누르면 기본 크기', nodeFoldTip: '접기·펴기 (제목줄 두 번 누르기도 됨)',
    nodeList: '노드 목록', nodeSettings: '노드 설정', edge: '연결', pipelineSettings: '파이프라인 설정',
    dragHint: '끌어다 캔버스에 놓으세요.', palSearch: '노드 찾기 (이름·설명)', recent: '최근 사용', noMatch: '맞는 노드가 없습니다.', refresh: '새로 고침', noRuns: '아직 실행 기록이 없습니다.',
    all: '전체', depth: '{n}층', pathTip: '누르면 그 층으로 돌아갑니다',
    pickFirst: '파이프라인을 고르세요.',
    name: '영문 이름 (name)', version: '버전', label: '표시 이름', description: '설명', ko: '한국어', en: 'English',
    start: '시작 노드 (start)', choose: '(고르세요)', registerAs: 'register_as (노드처럼 쓸 이름, 선택)',
    inputsHelp: '예: {"user_id": "string", "memo": "string?"}', paramsLabel: 'params (부모 subflow가 덮어쓰는 값)',
    formHelp: '노드를 누르면 설정이, 선을 누르면 연결 정보가 나옵니다. subflow·공통 노드는 두 번 누르면 안쪽이 열립니다. Delete 키로 지웁니다. 위쪽 작은 손잡이는 값 없이 순서만 잇는 선입니다.',
    publish: '공통 노드로 올리기', publishHelp: '여러 화면에서 쓰는 서브플로우를 공통 노드 칸에 버전을 붙여 올립니다. 이미 올린 버전은 고칠 수 없습니다.',
    publishName: '공통 노드 이름 (영문, 예: approval_line)', publishVersion: '올릴 버전 (예: 1.0)',
    published: '공통 노드로 올렸습니다: {type} v{v}', saveFirst: '먼저 저장하세요.',
    check_: '실행 전 검사', passed: '통과',
    unknownType: '등록되지 않은 노드 종류입니다.', id: '영문 id', rename: '바꾸기', note: '메모 (노드에 보임)',
    config: 'config (설정값)', retry: 'retry (비우면 기본 {n})', timeout: 'timeout 초 (기본 {n})', none: '없음',
    example: '예시', size: '크기', sized: '{w} × {h} (직접 바꿈)', autoSize: '내용에 맞춤 · 노드 테두리 손잡이로 바꿀 수 있습니다',
    resetSize: '크기 원래대로', deleteNode: '노드 지우기', childPipeline: '안에 넣을 파이프라인', openInside: '안쪽 열기',
    commonVersion: '버전', latest: '최신 {v}', moveLatest: '최신 버전으로 옮기기',
    pinHelp: '버전을 고정해 두면 공통 노드가 새 버전을 내도 이 화면은 바뀌지 않습니다.',
    runLog: '실행 기록', notRun: '이 노드는 아직 실행되지 않았습니다.', status: '상태', time: '시간', error: '에러',
    info: '안내', model: '모델', input: '입력', output: '출력',
    edgeTitle: '연결', from: '보내는 쪽', to: '받는 쪽', orderOnly: '(순서만)', pathLabel: '값 안의 칸만 넘기기 (선택, 예: reason 또는 user.name)',
    pathPh: '비우면 값 전체', apply: '적용', deleteEdge: '선 지우기',
    close: '닫기', outputs: '출력', answerNow: '답하기', waitingFor: '답을 기다리는 중: {n}개',
    versionChanged: '이 Run은 도중에 새 버전으로 갈아탔습니다: {v}', endedBy: '종료 노드 {node}에서 끝났습니다',
    messages: '보낸 메시지', notify: '알림', end: '종료',
    runTitle: '실행: {name}', noInputs: '입력이 없는 파이프라인입니다.', optional: '선택', cancel: '취소',
    contextLabel: '공용 정보 (context, JSON)', contextHelp: '사용자 id처럼 모든 노드가 보는 값. 예: {"user_id": "u1"}',
    send: '답 보내고 이어 가기', yes: '예', no: '아니오', later: '나중에', ok: '확인',
    popupTitle: '실행 중 메시지', typeAnswer: '답을 적어 주세요',
    saved: '저장했습니다', savedWithErrors: '저장했지만 검사에서 문제가 있습니다', checkOk: '검사 통과', checkErrors: '검사 오류 {n}개',
    viewingChild: '하위 파이프라인을 보는 중입니다. 맨 위로 돌아가서 실행하세요.',
    leave: '저장하지 않은 변경이 있습니다. 버리고 이동할까요?', newName: '새 파이프라인 파일 이름 (영문, 예: my_flow)',
    copyName: '사본 파일 이름 (영문, 예: approval_line_v2)',
    badId: 'id는 글자·숫자·_·- 로만 (점, 빈칸, $ 금지)', dupId: '같은 id가 이미 있습니다',
    readonly: '공통 노드 {name} v{v} — 읽기만 합니다. 고치려면 사본으로 저장해 고친 뒤 새 버전으로 올리세요.',
    contextBad: 'context는 JSON 객체로 적어 주세요',
    st_running: '실행 중', st_done: '완료', st_waiting: '대기', st_failed: '실패', st_skipped: '건너뜀',
    undo: '↶ 되돌리기', redo: '↷ 다시 하기', undoTip: '{what} 되돌리기 (Ctrl+Z)', redoTip: '{what} 다시 하기 (Ctrl+Y)',
    nothingUndo: '되돌릴 작업이 없습니다', nothingRedo: '다시 할 작업이 없습니다',
    undone: '{what} 되돌렸습니다', redone: '{what} 다시 했습니다',
    h_addNode: '노드 추가', h_deleteNodes: '노드 삭제', h_deleteNodesN: '노드 {n}개 삭제', h_deleteEdges: '선 끊기',
    h_deleteEdgesN: '선 {n}개 끊기', h_moveNodes: '노드 이동', h_moveNodesN: '노드 {n}개 이동', h_connect: '선 연결',
    h_config: '설정값 변경', h_labels: '이름·설명 변경', h_note: '메모 변경', h_rename: 'id 바꾸기', h_edgePath: '선 설정 변경',
    h_resize: '크기 변경', h_resetSize: '크기 원래대로', h_fold: '접기·펴기', h_meta: '파이프라인 설정 변경',
    h_arrange: '자동 정렬',
    view: '보기', fit: '⤢ 화면에 맞추기', fitTip: '노드 전체가 한 화면에 들어오게 맞춥니다',
    zoom100Tip: '노드 제목이 읽히는 원래 크기(100%)로',
    arrange: '자동 정렬', arrangeTip: '시작 노드부터 단계별로 노드를 가지런히 놓습니다 ({dir}). 노드를 2개 이상 골라 두면 고른 노드만 정렬합니다 (Ctrl+Z로 되돌림)',
    arranged: '노드를 자동 정렬했습니다', arrangedSel: '고른 노드 {n}개를 정렬했습니다',
    arrangeMenuTip: '정렬 방향 고르기', dirLR: '가로 (왼쪽 → 오른쪽)', dirTB: '세로 (위 → 아래)',
    arrangeSelHint: '노드를 2개 이상 골라 두면 고른 노드만 정렬합니다',
    checkTip: '실행 전 검사', checkTipErr: '오류 {e}개 · 경고 {w}개 — 오른쪽 설정 창의 문장을 누르면 그 노드로 갑니다',
    issueErr: '오류', issueWarn: '경고', goIssue: '누르면 그 노드로 갑니다',
  },
  en: {
    pickPipeline: 'Pick a pipeline', new: 'New', save: 'Save', saveCopy: 'Save a copy', check: 'Check', run: '▶ Run',
    unsaved: '● Unsaved', edges: 'Edges', curve: 'Curved', step: 'Straight (90° turns)', left: '◧ Left', right: '◨ Right',
    leftTip: 'Fold/unfold the left pane', rightTip: 'Fold/unfold the right pane', lang: 'Language', dev: 'Developer mode',
    devTip: 'Also shows the English ids (id, type, file)',
    nodesTab: 'Nodes', runsTab: 'Runs', foldLeft: 'Fold the left pane', foldRight: 'Fold the right pane', open: 'Unfold',
    delete: 'Delete', connBtn: '🔌 DB connections', connBtnTip: 'Manage DB connections: name them and test them',
    connTitle: 'DB connections', connNew: '+ New connection', connName: 'Connection name', connKind: 'DB type',
    connNameNeeded: 'Enter a connection name', connDeleteAsk: "Delete connection '{name}'? Nodes using this name will fail the pre-run check.",
    conn_host: 'Host / IP', conn_port: 'Port', conn_database: 'Database', conn_user: 'User', conn_password: 'Password',
    conn_path: 'File path (from the project folder)', connPwKeep: 'Password saved · leave blank to keep it',
    connUrlKind: 'URL (old style)', connUrlHelp: 'This connection is written as a URL in secrets.json. The password is masked; leave it as is to keep it.',
    connNoDriver: 'no driver', connDriver: 'Python driver: {d}', connInstall: 'install: uv pip install "{p}"',
    connOptions: 'Extra options (key=value per line)', connTest: 'Test connection', connTesting: 'Testing…',
    connOk: 'Connected', connFail: 'Failed at the {step} step',
    connHelp: 'Connection details are kept only in the project secrets.json; pipeline files keep just the name. To switch between test and real DBs, change only the connection name on the node.',
    connPick: 'DB connection', connManage: 'Manage…', connMissing: '(missing connection: {name})',
    mcpBtn: '🧩 MCP connections', mcpBtnTip: 'Manage MCP connections: name server URLs and auth, then test them',
    mcpTitle: 'MCP connections', mcpKind: 'Type', mcpKindHttp: 'HTTP server (Streamable HTTP)', mcpKindFake: 'Fake server (practice, no external calls)',
    mcpUrl: 'Server URL', mcpAuth: 'Auth', auth_none: 'None', auth_bearer: 'Bearer token', auth_header: 'Key in a header',
    mcpHeader: 'Header name', mcpToken: 'Auth value', mcpTokenKeep: 'A value is saved · leave empty to keep it',
    mcpSavedOk: 'Saved, and the connection test passed', mcpSavedBad: 'Saved, but the connection test failed',
    mcpHelp: 'URLs and auth values are stored only in the project secrets.json; pipeline files keep just the connection name. Saving runs initialize and tools/list as a connection test.',
    mcpPick: 'MCP connection', mcpTool: 'Tool', mcpToolPick: 'Pick a tool…', mcpRefresh: '↻ Refresh tool list',
    mcpToolMissing: '(tool not on server: {name})', mcpLoading: 'Loading tools…', mcpArgs: 'Arguments (ports made from the tool inputSchema)',
    mcpNoArgs: 'This tool takes no arguments', mcpRequired: 'required',
    llmBtn: '🤖 LLM connections', llmBtnTip: 'Manage LLM connections: name OpenAI-compatible APIs (DeepSeek, local models, Claude…) and test them',
    llmTitle: 'LLM connections', llmBase: 'URL (base_url)', llmModel: 'Default model', llmKey: 'API key',
    llmKeyKeep: 'A key is saved · leave empty to keep it',
    llmHelp: 'Any OpenAI-compatible API connects the same way. Key values live only in secrets.json (keys); pipelines keep just the connection name. The practice fake LLM is called fake.',
    llmProvider: 'LLM connection', llmFake: 'fake (practice LLM)', llmTemplate: 'Prompt template', llmTemplateHelp: 'Picking a template fills the system prompt and prompt. You can still edit them afterwards.',
    llmCondition: 'Condition (what the answer must satisfy)', llmLabels: 'Labels (one per line; each becomes an exit)',
    llmFields: 'Fields to extract (one "name: description" per line)', llmMaxSent: 'Max sentences', llmSystem: 'System prompt', llmPrompt: 'Prompt',
    llmExits: 'Exits: {exits}',
    agentWarn: 'Advanced node. The steps inside are not visible in the drawing, so use it only when the flow cannot be drawn with nodes.',
    agentGoal: 'Goal (system prompt)', agentTools: 'Allowed tools (only these can be called)', agentConfirm: 'Confirm first',
    agentSteps: 'Max steps', agentTime: 'Time limit (s)', agentStepsLog: 'Tools the agent called ({n})',
    formatRetry: 'asked again once (wrong format)', advanced: 'Advanced',
    subTab: 'Subflows', subSearch: 'Search (name, description)', subCommon: 'Common nodes', subMine: 'Made by me',
    subHint: 'Drop one on the canvas to place a node with it already chosen. Double-click to open and edit it.',
    subOpenTip: 'Double-click to open and edit', subVer: 'version {v}', subNone: 'No matching subflow',
    subSelf: 'This is the pipeline you have open, so it cannot go inside itself',
    emptySub: 'Empty subflow', emptySubDesc: 'Fill it in later. Set only the name, description and ports first to sketch the big flow',
    draft: 'draft', draftTip: 'No nodes inside yet. A run stops here',
    mcpKindMock: 'Mock server (your own tools and sample replies)', mockTag: 'mock', mockTagTip: 'Uses a mock/fake MCP connection, not a real server: {names}',
    mockHelp: 'Saving writes the tools and sample replies to {file}. It is a file, so you can copy it to another PC or ask Claude Code to write it.',
    mockAddTool: '+ Add tool', mockToolDelete: "Delete tool '{name}'?", mockCounts: '{a} inputs · {r} replies',
    mockToolName: 'Tool name (letters, digits, _ - .)', mockToolDesc: 'Description', mockDelay: 'Delay (ms)', mockInputs: 'Inputs (→ inputSchema)',
    mockNoInputs: 'No inputs', mockAddInput: '+ Input', mockResponses: 'Sample replies',
    mockRespHelp: 'The first row whose inputs match is returned, top to bottom. Blank matches anything, * matches any given value. If none match, the default reply is returned.',
    mockWhen: 'When', mockAlways: 'always', mockAny: 'any', mockResultPh: 'Reply (JSON or text). e.g. {"name": "Kim"}',
    mockIsError: 'Return as error (is_error)', mockUp: 'Move up', mockAddResp: '+ Reply row', mockDefault: 'Default reply (when no row matches)',
    mockCopy: 'Copy to mock', mockCopyTip: "Takes this server's tool list (names, descriptions, inputSchema) to make a mock. Just fill in sample replies",
    mockCopied: 'Copied {n} tools. Fill in sample replies and save: this connection becomes a mock server (the real server address is kept). Rename it to save as a new connection instead.',
    mockKeepsUrl: 'The real server settings ({url}) are kept. Switch the type back to HTTP server to run against the real server without changing pipelines.',
    connOffTag: 'offline', connOffTitle: '🔌 Offline: a connection this node uses is not working. The pre-run check blocks the run',
    connPartialTitle: '🔌 Partly offline: some chosen tools cannot be reached. The run uses only the working tools',
    connKind_mcp: 'MCP connection', connKind_llm: 'LLM connection', connKind_db: 'DB connection', connBadTools: 'Unavailable tools: {tools}',
    connDblTip: 'Double-click the node to open that connection manager',
    agentAddConn: '+ Add tools from another MCP connection', agentConnRemove: "Remove this connection's tools",    draftNewHelp: 'Enter a name and description, and the ports if you like. Saving creates an empty subflow file with that name and lists it in the top combo and the Subflows tab.',
    draftInputs: 'Input ports (planned)', draftOutputs: 'Output ports (planned)',
    draftEmptyHelp: 'This subflow is still empty. Double-click it or use the button below to open and fill it in.',
    draftCreated: 'Created empty subflow files: {files}',
    subCycle: 'It already contains the open pipeline, so putting it in would make a cycle',
    foldAll: '⊟ Fold all', unfoldAll: '⊞ Unfold all',
    foldTip: 'Fold every node on this level to show only names (Ctrl+Shift+[). One node: its ▸/▾ button',
    unfoldTip: 'Unfold every node on this level to show ports, settings and description (Ctrl+Shift+]). One node: its ▸/▾ button',
    foldedN: 'Folded {n} node(s)', unfoldedN: 'Unfolded {n} node(s)', foldNone: 'Nothing to change',
    splitTip: 'Drag to resize · double-click for default width', nodeFoldTip: 'Fold/unfold (or double-click the title bar)',
    nodeList: 'Node list', nodeSettings: 'Node settings', edge: 'Edge', pipelineSettings: 'Pipeline settings',
    dragHint: 'Drag onto the canvas.', palSearch: 'Find a node (name, description)', recent: 'Recently used', noMatch: 'No matching nodes.', refresh: 'Refresh', noRuns: 'No runs yet.',
    all: 'All', depth: 'level {n}', pathTip: 'Click to go back to that level',
    pickFirst: 'Pick a pipeline.',
    name: 'Name (English id)', version: 'Version', label: 'Display name', description: 'Description', ko: '한국어', en: 'English',
    start: 'Start node', choose: '(choose)', registerAs: 'register_as (use as a node type, optional)',
    inputsHelp: 'E.g. {"user_id": "string", "memo": "string?"}', paramsLabel: 'params (a parent subflow can override)',
    formHelp: 'Click a node for its settings or an edge for its details. Double-click a subflow or common node to open it. Delete removes. The small top handle is an order-only edge.',
    publish: 'Publish as common node', publishHelp: 'Publishes a subflow used by many screens to the common nodes, with a version. Published versions cannot be changed.',
    publishName: 'Common node name (English, e.g. approval_line)', publishVersion: 'Version to publish (e.g. 1.0)',
    published: 'Published as common node: {type} v{v}', saveFirst: 'Save first.',
    check_: 'Pre-run check', passed: 'Passed',
    unknownType: 'This node type is not registered.', id: 'English id', rename: 'Rename', note: 'Note (shown on the node)',
    config: 'config', retry: 'retry (default {n} if empty)', timeout: 'timeout seconds (default {n})', none: 'none',
    example: 'Example', size: 'Size', sized: '{w} × {h} (resized)', autoSize: 'Fits content · resize with the node border handles',
    resetSize: 'Reset size', deleteNode: 'Delete node', childPipeline: 'Pipeline inside', openInside: 'Open inside',
    commonVersion: 'Version', latest: 'latest {v}', moveLatest: 'Move to the latest version',
    pinHelp: 'A pinned version keeps this screen unchanged when the common node releases a new version.',
    runLog: 'Run log', notRun: 'This node has not run yet.', status: 'Status', time: 'Time', error: 'Error',
    info: 'Message', model: 'Model', input: 'Input', output: 'Output',
    edgeTitle: 'Edge', from: 'From', to: 'To', orderOnly: '(order only)', pathLabel: 'Pass only a field of the value (optional, e.g. reason or user.name)',
    pathPh: 'Empty = whole value', apply: 'Apply', deleteEdge: 'Delete edge',
    close: 'Close', outputs: 'Outputs', answerNow: 'Answer', waitingFor: 'Waiting for {n} answer(s)',
    versionChanged: 'This run switched to a new version midway: {v}', endedBy: 'Ended at end node {node}',
    messages: 'Messages sent', notify: 'Notice', end: 'End',
    runTitle: 'Run: {name}', noInputs: 'This pipeline has no inputs.', optional: 'optional', cancel: 'Cancel',
    contextLabel: 'Shared context (JSON)', contextHelp: 'Values every node sees, like the user id. E.g. {"user_id": "u1"}',
    send: 'Send answers and continue', yes: 'Yes', no: 'No', later: 'Later', ok: 'OK',
    popupTitle: 'Messages from the run', typeAnswer: 'Type your answer',
    saved: 'Saved', savedWithErrors: 'Saved, but the check found problems', checkOk: 'Check passed', checkErrors: '{n} check error(s)',
    viewingChild: 'You are viewing a child pipeline. Go back to the top level to run.',
    leave: 'You have unsaved changes. Discard them and leave?', newName: 'New pipeline file name (English, e.g. my_flow)',
    copyName: 'Copy file name (English, e.g. approval_line_v2)',
    badId: 'Ids use letters, digits, _ and - only (no dots, spaces or $)', dupId: 'That id already exists',
    readonly: 'Common node {name} v{v} is read-only. To change it, save a copy, edit it, then publish a new version.',
    contextBad: 'Write the context as a JSON object',
    st_running: 'Running', st_done: 'Done', st_waiting: 'Waiting', st_failed: 'Failed', st_skipped: 'Skipped',
    undo: '↶ Undo', redo: '↷ Redo', undoTip: 'Undo {what} (Ctrl+Z)', redoTip: 'Redo {what} (Ctrl+Y)',
    nothingUndo: 'Nothing to undo', nothingRedo: 'Nothing to redo',
    undone: 'Undid {what}', redone: 'Redid {what}',
    h_addNode: 'add node', h_deleteNodes: 'delete node', h_deleteNodesN: 'delete {n} nodes', h_deleteEdges: 'delete edge',
    h_deleteEdgesN: 'delete {n} edges', h_moveNodes: 'move node', h_moveNodesN: 'move {n} nodes', h_connect: 'connect',
    h_config: 'config change', h_labels: 'name/description change', h_note: 'note change', h_rename: 'id rename',
    h_edgePath: 'edge setting change', h_resize: 'resize', h_resetSize: 'size reset', h_fold: 'fold/unfold',
    h_meta: 'pipeline setting change', h_arrange: 'auto layout',
    view: 'View', fit: '⤢ Fit to screen', fitTip: 'Fit all nodes on one screen',
    zoom100Tip: 'Back to the readable size (100%)',
    arrange: 'Auto layout', arrangeTip: 'Lay the nodes out in steps from the start node ({dir}). Select two or more nodes to lay out only those (Ctrl+Z undoes it)',
    arranged: 'Nodes laid out', arrangedSel: 'Laid out {n} selected nodes',
    arrangeMenuTip: 'Choose the layout direction', dirLR: 'Horizontal (left → right)', dirTB: 'Vertical (top → bottom)',
    arrangeSelHint: 'Select two or more nodes to lay out only those',
    checkTip: 'Pre-run check', checkTipErr: '{e} error(s) · {w} warning(s) — click a message in the settings pane to go to its node',
    issueErr: 'Error', issueWarn: 'Warning', goIssue: 'Click to go to the node',
    cat: { '기본': 'Basic', '데이터': 'Data', '흐름': 'Flow', '사용자': 'User', '코드': 'Code', '외부': 'External', 'AI': 'AI',
      '업무': 'Business', '등록된 subflow': 'Registered subflows', '공통 노드': 'Common nodes', '기타': 'Other' },
  },
};
const LANG_NAMES = { ko: '한국어', en: 'English' };
const LangCtx = createContext({ lang: 'ko', dev: false, t: (k) => k });

function makeT(lang) {
  const d = STR[lang] || STR.ko;
  return (key, vars) => {
    let s = d[key] ?? STR.ko[key] ?? key;
    if (vars) for (const [k, v] of Object.entries(vars)) s = s.split('{' + k + '}').join(String(v));
    return s;
  };
}
// 표시 이름·설명: {"ko": .., "en": ..} 또는 글자 하나(= 한국어). 없는 언어는 한국어로.
function txt(v, lang) {
  if (!v) return '';
  if (typeof v === 'string') return v;
  return v[lang] || v.ko || Object.values(v)[0] || '';
}
const catName = (cat, lang) => ((STR[lang] || {}).cat || {})[cat] || cat;

// ------------------------------------------------------------------ 도움 함수
async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: { 'Content-Type': 'application/json' } };
  if (opts.body !== undefined) init.body = JSON.stringify(opts.body);
  const res = await fetch('/api' + path, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail || {};
    // 405/404인데 서버가 우리 모양({message})으로 답하지 않았으면: 화면은 새 코드인데 서버는 예전 코드로 돌고 있다
    const stale = (res.status === 405 || res.status === 404) && !d.message;
    const err = new Error(stale
      ? `서버가 이 기능(${init.method} /api${path.split('?')[0]})을 모릅니다 (HTTP ${res.status} ${res.statusText}). `
        + '서버가 예전 코드로 돌고 있습니다. 서버를 껐다가 다시 켜 주세요 (nodeflow serve)'
      : d.message || res.statusText);
    err.errors = d.errors || [];
    throw err;
  }
  return data;
}
const filePath = (file) => file.split('/').map(encodeURIComponent).join('/');

const portType = (spec) => {
  if (typeof spec === 'string') return spec.replace(/\?$/, '');
  if (spec && spec.type) return String(spec.type).replace(/\?$/, '');
  return 'any';
};
const portOptional = (spec) =>
  (typeof spec === 'string' && spec.endsWith('?')) || (spec && typeof spec === 'object' && (spec.required === false || 'default' in spec || String(spec.type || '').endsWith('?')));
const compatible = (a, b) => a === 'any' || b === 'any' || a === '*' || b === '*' || a === b;
const ID_RE = /^[A-Za-z_가-힣][\w가-힣-]*$/;
const SUBFLOW_TYPES = new Set(['subflow', 'loop']);
const LOG_STATUS = { ok: 'done', ask: 'waiting', fail: 'failed', skip: 'skipped', retry: 'running', cancelled: 'failed' };
const pretty = (v) => JSON.stringify(v, null, 2);

function parseEnd(text) {
  const parts = String(text).split('.');
  return { node: parts[0], port: parts.length > 1 ? parts[1] : null, path: parts.slice(2).join('.') };
}

function makeEdge(source, sourceHandle, target, targetHandle, path = '', isExit = false) {
  return {
    id: `${source}:${sourceHandle}->${target}:${targetHandle}${path ? ':' + path : ''}`,
    source, sourceHandle, target, targetHandle,
    data: { path },
    label: path ? '.' + path : undefined,
    className: [targetHandle === 'ctl' ? 'edge-ctl' : '', isExit ? 'exit' : ''].join(' ').trim(),
    markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16 },
  };
}

function autoLayout(p) {
  const ids = (p.nodes || []).map((n) => n.id);
  const depth = { $in: 0 };
  ids.forEach((i) => (depth[i] = 1));
  for (let k = 0; k < ids.length; k++) {
    for (const e of p.edges || []) {
      const s = parseEnd(e.from).node, t = parseEnd(e.to).node;
      if (t === '$out' || depth[s] === undefined || depth[t] === undefined) continue;
      if (depth[t] < depth[s] + 1) depth[t] = depth[s] + 1;
    }
  }
  const max = Math.max(1, ...ids.map((i) => depth[i]));
  depth.$out = max + 1;
  const rows = {};
  const pos = {};
  for (const id of ['$in', ...ids, '$out']) {
    const d = depth[id];
    rows[d] = (rows[d] || 0) + 1;
    pos[id] = [40 + d * 250, 40 + (rows[d] - 1) * 170];
  }
  return pos;
}

function toFlow(p, portsMap) {
  const auto = autoLayout(p);
  const at = (pos, fallback) => ({ x: (pos || fallback)[0], y: (pos || fallback)[1] });
  const layout = p.layout || {};
  const nodes = [
    { id: '$in', type: 'io', position: at(layout.$in, auto.$in), data: { kind: 'in', ports: p.inputs || {} }, deletable: false },
  ];
  for (const n of p.nodes || []) {
    const { pos, size, ...spec } = n;
    const node = { id: n.id, type: 'nf', position: at(pos, auto[n.id]), data: { spec, ports: portsMap[n.id] || {} } };
    if (size && size.length === 2) { node.width = size[0]; node.height = size[1]; }
    nodes.push(node);
  }
  nodes.push({ id: '$out', type: 'io', position: at(layout.$out, auto.$out), data: { kind: 'out', ports: p.outputs || {} }, deletable: false });
  const exitsOf = (id) => (portsMap[id] && portsMap[id].exits) || [];
  const edges = (p.edges || []).map((e) => {
    const s = parseEnd(e.from), t = parseEnd(e.to);
    return makeEdge(s.node, 'out:' + s.port, t.node, t.port ? 'in:' + t.port : 'ctl', s.path, exitsOf(s.node).includes(s.port));
  });
  return { nodes, edges };
}

function fromFlow(meta, nodes, edges) {
  const p = { ...meta, nodes: [], edges: [], layout: {} };
  for (const k of ['label', 'description']) if (p[k] === null || p[k] === '' || p[k] === undefined) delete p[k];
  for (const n of nodes) {
    const pos = [Math.round(n.position.x), Math.round(n.position.y)];
    if (n.id === '$in' || n.id === '$out') { p.layout[n.id] = pos; continue; }
    const spec = { ...n.data.spec, id: n.id, pos };
    if (n.width && n.height) spec.size = [Math.round(n.width), Math.round(n.height)];
    else delete spec.size;
    if (!spec.collapsed) delete spec.collapsed;
    for (const k of ['retry', 'timeout', 'note', 'label', 'description']) if (spec[k] === null || spec[k] === '' || spec[k] === undefined) delete spec[k];
    p.nodes.push(spec);
  }
  for (const e of edges) {
    const path = e.data && e.data.path ? '.' + e.data.path : '';
    p.edges.push({
      from: `${e.source}.${e.sourceHandle.slice(4)}${path}`,
      to: e.targetHandle === 'ctl' ? e.target : `${e.target}.${e.targetHandle.slice(3)}`,
    });
  }
  return p;
}

// ------------------------------------------------------------------ 검사 오류를 노드·선에 (14-3)
// 서버 검사 결과는 문장 목록이다. 형식은 바꾸지 않고 문장 앞머리를 읽어 어느 노드·선 이야기인지 찾는다:
//   nodes[2] 'get_user' (db.read): …     edges[3] a.out -> b.in: …     'common1.user_id': …
//   '$out.x': …     'nid': … (닿지 않는 노드 경고)     순환: a -> b -> a  (…)
const edgeEnds = (e) => ({
  from: `${e.source}.${e.sourceHandle.slice(4)}${e.data && e.data.path ? '.' + e.data.path : ''}`,
  to: e.targetHandle === 'ctl' ? e.target : `${e.target}.${e.targetHandle.slice(3)}`,
});

function issueTarget(msg, edges) {
  let m = msg.match(/^nodes\[\d+\] '([^']+)'/);
  if (m) return { node: m[1] };
  m = msg.match(/^edges\[\d+\] (\S+) -> (\S+): /);
  if (m) {
    const e = edges.find((x) => { const t = edgeEnds(x); return t.from === m[1] && t.to === m[2]; });
    return { edge: e ? e.id : null, node: m[1].split('.')[0] };
  }
  m = msg.match(/^'([^'.]+)(?:\.[^']*)?'/);
  if (m) return { node: m[1] };
  m = msg.match(/^순환: (.+?)(?:\s{2}\(|$)/);
  if (m) {
    const ids = m[1].split(' -> ');
    const cyc = edges.filter((e) => ids.some((id, i) => i + 1 < ids.length && e.source === id && e.target === ids[i + 1]));
    return { node: ids[0], cycle: ids, edges: cyc.map((e) => e.id) };
  }
  return null;
}

function parseIssues(report, edges) {
  const nodes = {}, edgeErr = {};
  if (!report) return { nodes, edges: edgeErr };
  const add = (id, level, msg) => {
    const cur = nodes[id] || (nodes[id] = { level, msgs: [] });
    if (level === 'error') cur.level = 'error';
    cur.msgs.push(msg);
  };
  for (const [list, level] of [[report.errors || [], 'error'], [report.warnings || [], 'warn']]) {
    for (const msg of list) {
      const tg = issueTarget(msg, edges);
      if (!tg) continue;
      if (tg.edge) { (edgeErr[tg.edge] = edgeErr[tg.edge] || []).push(msg); continue; }
      if (tg.cycle) {
        tg.cycle.forEach((id) => add(id, level, msg));
        tg.edges.forEach((id) => (edgeErr[id] = edgeErr[id] || []).push(msg));
        continue;
      }
      if (tg.node) add(tg.node, level, msg);
    }
  }
  // 연결 안 된 노드 (15-5): 서버가 노드별 연결 상태를 따로 준다
  for (const [id, st] of Object.entries(report.conn || {})) {
    const cur = nodes[id] || (nodes[id] = { level: st.state === 'off' ? 'error' : 'warn', msgs: [st.message] });
    cur.conn = st;
  }
  return { nodes, edges: edgeErr };
}

// ------------------------------------------------------------------ 자동 정렬 (14-2)
const boxOf = (n) => ({
  x: n.position.x, y: n.position.y,
  w: (n.measured && n.measured.width) || n.width || NODE_MIN.width,
  h: (n.measured && n.measured.height) || n.height || NODE_MIN.height,
});
const LAYOUT_GAP = { node: 36, rank: 90, loose: 80 };
const LAYOUT_DIRS = ['LR', 'TB']; // 가로(왼쪽→오른쪽), 세로(위→아래)
const ARRANGE_MS = 300; // 자동 정렬 때 노드가 움직이는 시간
// 노드 제목은 13px, 14-1의 최소 글자 크기는 12px → 이보다 작게 줄여야 다 보이면 줄이지 않고 시작 노드 쪽을 보여 준다
const READABLE_ZOOM = 12 / 13;

// 배치 계산 엔진 (14-2 자동 정렬 옵션 "라이브러리"): 라이브러리를 바꿔 끼울 수 있게 이 함수 하나만 라이브러리를 안다.
//   받는 것: items [{id, w, h}], links [{source, target, weight}] (한 노드에서 나가는 선은 포트 순서대로), dir 'LR'|'TB'
//   돌려주는 것: id -> {cx, cy} 노드 가운데 좌표. 같은 단계의 노드는 단계 축 좌표가 같아야 한다.
// 지금은 dagre. 갈림길이 많아 선 교차가 줄지 않으면 같은 모양의 elkjs 함수를 만들어 LAYOUT_ENGINE만 바꾼다.
function dagreEngine(items, links, dir) {
  const g = new dagre.graphlib.Graph({ multigraph: true });
  g.setGraph({ rankdir: dir, nodesep: LAYOUT_GAP.node, ranksep: LAYOUT_GAP.rank, edgesep: 14 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const it of items) g.setNode(it.id, { width: it.w, height: it.h });
  links.forEach((l, i) => g.setEdge(l.source, l.target, { weight: l.weight }, 'e' + i));
  dagre.layout(g);
  return Object.fromEntries(items.map((it) => { const d = g.node(it.id); return [it.id, { cx: d.x, cy: d.y }]; }));
}
const LAYOUT_ENGINE = dagreEngine;

// start 노드부터 단계별로(가로면 왼쪽→오른쪽, 세로면 위→아래), 같은 단계는 그 옆으로 나란히, 간격은 일정하게.
// 분기 출구는 위에서 아래(세로 정렬이면 왼쪽에서 오른쪽) 순서로. 선이 하나도 없는 노드는 맨 아래 줄에 모은다.
// ns 안의 노드끼리만 정렬한다 (선택한 노드만 정렬할 때는 ns가 고른 노드). 돌려주는 값: 노드 id -> {x, y} (왼쪽 위)
function layoutPositions(ns, es, dir = 'LR') {
  const byId = Object.fromEntries(ns.map((n) => [n.id, n]));
  const inner = es.filter((e) => byId[e.source] && byId[e.target] && e.source !== e.target);
  const linked = new Set();
  for (const e of inner) { linked.add(e.source); linked.add(e.target); }
  const main = ns.filter((n) => linked.has(n.id));
  const box = (id) => boxOf(byId[id]);
  // 한 노드에서 나가는 선은 포트 순서(출력 → 출구)대로 넣어 나란히 놓이는 순서를 맞춘다
  const portOrder = (n, handle) => {
    const p = (n && n.data && n.data.ports) || {};
    const list = [...Object.keys(p.outputs || {}), ...(p.exits || [])];
    const i = list.indexOf(String(handle).slice(4));
    return i < 0 ? 99 : i;
  };
  const links = [...inner]
    .sort((a, b) => (a.source === b.source ? portOrder(byId[a.source], a.sourceHandle) - portOrder(byId[b.source], b.sourceHandle) : 0))
    .map((e) => ({ source: e.source, target: e.target, weight: e.targetHandle === 'ctl' ? 1 : 2 }));
  const centers = main.length
    ? LAYOUT_ENGINE(main.map((n) => ({ id: n.id, ...box(n.id) })), links, dir) : {};

  // 축 이름: 단계 축(rank)과 단계 안에서 나란히 놓는 축(cross)
  const H = dir !== 'TB';
  const rankOf = (id) => Math.round(H ? centers[id].cx : centers[id].cy);
  const crossLen = (id) => (H ? box(id).h : box(id).w);
  const cross = {}; // 노드의 cross 축 시작(가로 정렬이면 위쪽 y, 세로 정렬이면 왼쪽 x)
  for (const id of Object.keys(centers)) cross[id] = (H ? centers[id].cy : centers[id].cx) - crossLen(id) / 2;
  const byRank = {};
  for (const id of Object.keys(centers)) (byRank[rankOf(id)] = byRank[rankOf(id)] || []).push(id);

  // 분기 노드(if, switch …)의 출구가 가리키는 노드가 같은 단계에 있으면 출구 순서대로 놓는다
  for (const n of main) {
    const exits = (n.data && n.data.ports && n.data.ports.exits) || [];
    if (!exits.length) continue;
    const targets = [];
    for (const x of exits) {
      for (const e of inner) {
        if (e.source === n.id && e.sourceHandle === 'out:' + x && centers[e.target] && !targets.includes(e.target)) targets.push(e.target);
      }
    }
    const groups = {};
    for (const id of targets) (groups[rankOf(id)] = groups[rankOf(id)] || []).push(id);
    for (const ids of Object.values(groups)) {
      if (ids.length < 2) continue;
      const slots = ids.map((id) => cross[id]).sort((a, b) => a - b);
      ids.forEach((id, i) => { cross[id] = slots[i]; });
    }
  }
  // 같은 단계 안에서 겹치면 민다 (노드 사이 간격은 일정하게)
  for (const ids of Object.values(byRank)) {
    ids.sort((a, b) => cross[a] - cross[b]);
    for (let i = 1; i < ids.length; i++) {
      const need = cross[ids[i - 1]] + crossLen(ids[i - 1]) + LAYOUT_GAP.node;
      if (cross[ids[i]] < need) cross[ids[i]] = need;
    }
  }
  const pos = {};
  for (const id of Object.keys(centers)) {
    pos[id] = H
      ? { x: Math.round(centers[id].cx - box(id).w / 2), y: Math.round(cross[id]) }
      : { x: Math.round(cross[id]), y: Math.round(centers[id].cy - box(id).h / 2) };
  }
  // 연결되지 않은 노드: 맨 아래에 한 줄로
  const loose = ns.filter((n) => !pos[n.id]);
  if (loose.length) {
    const ids = Object.keys(pos);
    const bottom = ids.length ? Math.max(...ids.map((id) => pos[id].y + box(id).h)) : 0;
    let x = ids.length ? Math.min(...ids.map((id) => pos[id].x)) : 0;
    for (const n of loose) {
      pos[n.id] = { x, y: bottom + (ids.length ? LAYOUT_GAP.loose : 0) };
      x += boxOf(n).w + LAYOUT_GAP.node;
    }
  }
  return pos;
}

// 놓은 노드가 다른 노드와 겹치면 가장 덜 움직이는 쪽(오른쪽·왼쪽·아래·위)으로 살짝 밀어낸다 (14-2)
function nudgeApart(ns, movedIds, gap = 16) {
  const out = ns.slice();
  const overlap = (a, b) => a.x < b.x + b.w + gap && b.x < a.x + a.w + gap && a.y < b.y + b.h + gap && b.y < a.y + a.h + gap;
  for (const id of movedIds) {
    const i = out.findIndex((n) => n.id === id);
    if (i < 0) continue;
    let dir = null;
    for (let k = 0; k < 20; k++) {
      const me = boxOf(out[i]);
      const hit = out.find((o) => o.id !== id && !movedIds.includes(o.id) && overlap(me, boxOf(o)));
      if (!hit) break;
      const o = boxOf(hit);
      const moves = {
        right: { x: o.x + o.w + gap - me.x, y: 0 }, left: { x: o.x - gap - me.w - me.x, y: 0 },
        down: { x: 0, y: o.y + o.h + gap - me.y }, up: { x: 0, y: o.y - gap - me.h - me.y },
      };
      // 처음 고른 방향으로 계속 밀어 왔다 갔다 하지 않게 한다
      if (!dir) dir = Object.keys(moves).sort((a, b) => (Math.abs(moves[a].x) + Math.abs(moves[a].y)) - (Math.abs(moves[b].x) + Math.abs(moves[b].y)))[0];
      const mv = moves[dir];
      out[i] = { ...out[i], position: { x: me.x + mv.x, y: me.y + mv.y } };
    }
  }
  return out;
}

function handleType(node, handle) {
  if (!node || !handle) return 'any';
  if (handle === 'ctl') return '*';
  const i = handle.indexOf(':');
  const kind = handle.slice(0, i), name = handle.slice(i + 1);
  if (node.type === 'io') return portType(node.data.ports[name]);
  const ports = node.data.ports || {};
  if (kind === 'out') {
    if ((ports.exits || []).includes(name)) return 'any';
    return (ports.outputs && ports.outputs[name] && ports.outputs[name].type) || 'any';
  }
  return (ports.inputs && ports.inputs[name] && ports.inputs[name].type) || 'any';
}

function statusesFor(run, prefix) {
  const out = {};
  if (!run) return out;
  if (!prefix && run.state && run.state.node_status) return { ...run.state.node_status };
  for (const e of run.logs || []) {
    if (!e.node_id || !e.node_id.startsWith(prefix)) continue;
    const rest = e.node_id.slice(prefix.length);
    if (!rest || rest.includes('/')) continue;
    out[rest] = LOG_STATUS[e.status] || out[rest];
  }
  return out;
}

// 노드 안에 다른 파이프라인이 들어 있으면 그 파일 (subflow, loop, register_as, 공통 노드)
function childFile(spec, t) {
  if (SUBFLOW_TYPES.has(spec.type)) return spec.config && spec.config.pipeline;
  if (t && t.alias_of) return t.alias_of;
  if (t && t.common) {
    const v = (spec.config && spec.config.version) || t.latest;
    return `common/${t.common}/${v}.json`;
  }
  return null;
}

// 보기 설정(언어, 개발자 모드 …)은 파이프라인 파일이 아니라 브라우저에 기억한다
function useStored(key, init) {
  const [v, setV] = useState(() => {
    const s = localStorage.getItem(key);
    return s === null ? init : s;
  });
  const set = useCallback((x) => { localStorage.setItem(key, x); setV(x); }, [key]);
  return [v, set];
}

// ------------------------------------------------------------------ 아이콘
// 노드 모양은 모두 같고, 종류는 색과 아이콘으로 구분한다. ui.icon에 아래 이름을 적는다.
const ICONS = {
  db: [['ellipse', { cx: 12, cy: 5, rx: 8, ry: 3 }], ['path', { d: 'M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5' }], ['path', { d: 'M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3' }]],
  'db-write': [['ellipse', { cx: 10, cy: 5, rx: 7, ry: 3 }], ['path', { d: 'M3 5v14c0 1.7 3.1 3 7 3' }], ['path', { d: 'M17 5v4' }], ['path', { d: 'M3 12c0 1.7 3.1 3 7 3' }], ['path', { d: 'M20 11l2 2-7 7h-2v-2z' }]],
  globe: [['circle', { cx: 12, cy: 12, r: 10 }], ['path', { d: 'M2 12h20' }], ['path', { d: 'M12 2a15 15 0 0 1 0 20a15 15 0 0 1 0-20' }]],
  sparkle: [['path', { d: 'M12 3l1.9 5.6 5.6 1.9-5.6 1.9L12 18l-1.9-5.6L4.5 10.5l5.6-1.9z' }], ['path', { d: 'M19 3v4M17 5h4' }]],
  branch: [['path', { d: 'M6 3v12' }], ['circle', { cx: 18, cy: 6, r: 3 }], ['circle', { cx: 6, cy: 18, r: 3 }], ['path', { d: 'M18 9a9 9 0 0 1-9 9' }]],
  switch: [['path', { d: 'M12 21v-8' }], ['path', { d: 'M12 13L5 5' }], ['path', { d: 'M12 13V3' }], ['path', { d: 'M12 13l7-8' }], ['path', { d: 'M3 5h4v4M17 5h4v4' }]],
  chat: [['path', { d: 'M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z' }]],
  code: [['path', { d: 'M8 3H7a2 2 0 0 0-2 2v5a2 2 0 0 1-2 2 2 2 0 0 1 2 2v5a2 2 0 0 0 2 2h1' }], ['path', { d: 'M16 21h1a2 2 0 0 0 2-2v-5a2 2 0 0 1 2-2 2 2 0 0 1-2-2V5a2 2 0 0 0-2-2h-1' }]],
  layers: [['rect', { x: 8, y: 8, width: 13, height: 13, rx: 2 }], ['path', { d: 'M4 16V5a1 1 0 0 1 1-1h11' }]],
  loop: [['path', { d: 'M21 12a9 9 0 1 1-3-6.7L21 8' }], ['path', { d: 'M21 3v5h-5' }]],
  value: [['path', { d: 'M5 9h14M5 15h14' }]],
  plus: [['path', { d: 'M12 5v14M5 12h14' }]],
  check: [['path', { d: 'M20 6L9 17l-5-5' }]],
  box: [['rect', { x: 4, y: 4, width: 16, height: 16, rx: 2 }]],
  bell: [['path', { d: 'M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9' }], ['path', { d: 'M13.7 21a2 2 0 0 1-3.4 0' }]],
  stop: [['path', { d: 'M7.9 2h8.2L22 7.9v8.2L16.1 22H7.9L2 16.1V7.9z' }], ['path', { d: 'M8 12h8' }]],
  key: [['circle', { cx: 7.5, cy: 15.5, r: 4.5 }], ['path', { d: 'M10.7 12.3L21 2' }], ['path', { d: 'M16 7l3 3' }]],
  star: [['path', { d: 'M12 2l3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z' }]],
  robot: [['rect', { x: 4, y: 8, width: 16, height: 12, rx: 2 }], ['path', { d: 'M12 8V4M9 13h.01M15 13h.01M9 17h6' }]],
  plug: [['path', { d: 'M9 2v6M15 2v6' }], ['path', { d: 'M6 8h12v3a6 6 0 0 1-12 0z' }], ['path', { d: 'M12 17v5' }]],
  // 종료: 꽉 찬 ■, 빈 서브플로우: 점선 네모 (14-5)
  square: [['rect', { x: 6, y: 6, width: 12, height: 12, rx: 1.5, fill: 'currentColor' }]],
  dashed: [['rect', { x: 4, y: 4, width: 16, height: 16, rx: 2, strokeDasharray: '3 3' }]],
};

function Icon({ name, color }) {
  const shapes = ICONS[name];
  return html`<span className="nf-icon" style=${{ background: color }}>
    ${shapes
      ? html`<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2"
               strokeLinecap="round" strokeLinejoin="round">
          ${shapes.map(([tag, attrs], i) => React.createElement(tag, { key: i, ...attrs }))}
        </svg>`
      : html`<i>${name || ''}</i>`}
  </span>`;
}

const DEFAULT_UI = { color: '#6b7280', icon: 'box' };
// 분류별 색 (14-5): 색은 노드마다가 아니라 분류마다 하나. 그림판 노드·노드 목록·미니맵이 모두 이 표를 쓴다.
// 서버의 ui.color는 그대로 두고 화면에서만 덮어쓴다. 표에 없는 분류(플러그인 등)는 노드의 ui.color.
const CATEGORY_COLOR = {
  '흐름': '#ea580c', '데이터': '#2563eb', '사용자': '#ca8a04', '외부': '#16a34a',
  'AI': '#9333ea', '코드': '#6b7280', '기본': '#475569',
};
const FLOW_COLOR = CATEGORY_COLOR['흐름'];
// 서브플로우 계열(공통 노드, 등록된 서브플로우)은 흐름 색 (14-5)
const SUBFLOW_CATEGORIES = new Set(['공통 노드', '등록된 subflow']);
const TYPE_ICON = { end: 'square' };
function uiFor(t, draft = false) {
  const ui = { ...DEFAULT_UI, ...((t && t.ui) || {}) };
  if (!t) return ui;
  const color = CATEGORY_COLOR[t.category] || (t.common || SUBFLOW_CATEGORIES.has(t.category) ? FLOW_COLOR : ui.color);
  return { color, icon: draft ? 'dashed' : (TYPE_ICON[t.type] || ui.icon) };
}

// ------------------------------------------------------------------ 노드 그림
function FlowNode({ id, data, selected, width }) {
  const types = useContext(TypesCtx);
  const statuses = useContext(StatusCtx);
  const markDirty = useContext(DirtyCtx);
  const setFold = useContext(FoldCtx);
  const issue = useContext(IssuesCtx)[id];
  const { lang, dev, t: tr } = useContext(LangCtx);
  const update = useUpdateNodeInternals();
  const t = types[data.spec.type];
  const ports = data.ports || {};
  const ins = Object.entries(ports.inputs || {});
  const outs = Object.entries(ports.outputs || {});
  const exits = ports.exits || [];
  const collapsed = !!data.spec.collapsed;
  const record = useContext(HistoryCtx);
  const key = JSON.stringify([ins.map((x) => x[0]), outs.map((x) => x[0]), exits, collapsed]);
  useEffect(() => { update(id); }, [key]);
  const st = statuses[id];
  const toggle = (e) => {
    e.stopPropagation();
    setFold([id], !collapsed);
  };
  const summary = collapsed ? '' : configSummary(data.spec.config);
  // 화면에는 표시 이름을. 없으면 노드 종류의 표시 이름, 그것도 없으면 영문 id.
  // 빈 서브플로우 (13-12): 아직 파일이 없거나 안이 비어 있으면 점선 테두리와 '미완성' 표시
  const isDraft = !!ports.draft || (data.spec.type === 'subflow' && !(data.spec.config || {}).pipeline);
  const ui = uiFor(t, isDraft);
  const title = txt(data.spec.label, lang) || (isDraft ? tr('emptySub') : txt(t && t.label, lang)) || id;
  const tip = txt(data.spec.description, lang) || (t && (txt(t.descriptions, lang) || t.description)) || '';
  const version = t && t.common ? 'v' + ((data.spec.config && data.spec.config.version) || t.latest) : '';
  // 목업 꼬리표 (15-4): 목업·가짜 서버 연결을 쓰는 MCP·에이전트 노드
  const mcpKinds = useContext(McpKindsCtx);
  const mockConns = mcpConnsOf(data.spec, mcpKinds).filter((c) => ['mock', 'fake'].includes(mcpKinds[c]));
  // 연결 안 된 노드 (15-5): 비연결은 회색 점선 + 🔌 + '비연결', 일부 비연결은 노란 테두리 + 🔌
  const conn = issue && issue.conn;
  const connOff = conn && conn.state === 'off';
  const cls = ['nf-node', selected ? 'selected' : '', t ? '' : 'unknown', st ? 'st-' + st : '',
    width ? 'sized' : '', collapsed ? 'collapsed' : '', isDraft ? 'draft' : '',
    connOff ? 'conn-off' : issue ? (issue.level === 'error' ? 'has-error' : 'has-warn') : ''].join(' ');
  const connText = conn ? [
    tr(connOff ? 'connOffTitle' : 'connPartialTitle'),
    ...conn.items.filter((i) => !i.ok).map((i) => `${tr('connKind_' + i.kind)} '${i.name}': ${i.reason}${i.detail ? ' (' + i.detail + ')' : ''}`),
    ...(conn.tools && conn.tools.length ? [tr('connBadTools', { tools: conn.tools.join(', ') })] : []),
    tr('connDblTip')].join('\n') : '';
  const otherMsgs = issue ? issue.msgs.filter((m) => !conn || !m.includes(conn.message)) : [];
  const issueText = [connText, ...otherMsgs.map((m) => (issue.level === 'error' ? '⚠ ' : '• ') + m)].filter(Boolean).join('\n');
  return html`
    <div className=${cls} style=${{ '--c': ui.color }} title=${issueText ? issueText + (tip ? '\n\n' + tip : '') : tip}>
      <${NodeResizer} isVisible=${selected && !collapsed} minWidth=${NODE_MIN.width}
        minHeight=${Math.max(NODE_MIN.height, 46 + (data.spec.note ? 22 : 0) + (dev ? 18 : 0) + (summary ? 22 : 0) + Math.max(ins.length, outs.length + exits.length) * 22)}
        color=${ui.color} onResizeStart=${() => record('resize')} onResizeEnd=${markDirty} />
      <${Handle} type="target" position=${Position.Top} id="ctl" className="h-ctl" />
      ${st && html`<span className=${'nf-status badge ' + st}>${tr('st_' + st)}</span>`}
      <div className="nf-head">
        <button className="nf-fold nodrag" onClick=${toggle} onDoubleClick=${(e) => e.stopPropagation()}
                title=${tr('nodeFoldTip')}>${collapsed ? '▸' : '▾'}</button>
        <${Icon} name=${ui.icon} color=${ui.color} />
        <span className="nf-id">${title}</span>
        ${version && html`<span className="nf-ver">${version}</span>`}
        ${isDraft && html`<span className="nf-draft" title=${tr('draftTip')}>${tr('draft')}</span>`}
        ${mockConns.length > 0 && html`<span className="nf-mock" title=${tr('mockTagTip', { names: mockConns.join(', ') })}>${tr('mockTag')}</span>`}
        ${conn && html`<span className=${'nf-plug' + (connOff ? ' off' : '')} title=${issueText}>🔌</span>`}
        ${connOff && html`<span className="nf-offtag" title=${issueText}>${tr('connOffTag')}</span>`}
        ${issue && !conn && html`<span className=${'nf-issue ' + issue.level} title=${issueText}>⚠</span>`}
        ${conn && otherMsgs.length > 0 && html`<span className=${'nf-issue ' + issue.level} title=${issueText}>⚠</span>`}
      </div>
      ${dev && html`<div className="nf-dev">${id} · ${data.spec.type}</div>`}
      ${collapsed && html`
        ${ins.map(([n]) => html`<${Handle} key=${'i' + n} type="target" position=${Position.Left} id=${'in:' + n} isConnectable=${false} className="h-folded" />`)}
        ${[...outs.map(([n]) => n), ...exits].map((n) => html`<${Handle} key=${'o' + n} type="source" position=${Position.Right} id=${'out:' + n} isConnectable=${false} className="h-folded" />`)}
      `}
      ${!collapsed && data.spec.note && html`<div className="nf-note">${data.spec.note}</div>`}
      ${summary && html`<div className="nf-cfg"><div>${summary}</div></div>`}
      ${!collapsed && html`<div className="nf-ports">
        <div className="nf-col">
          ${ins.map(([n, p]) => html`
            <div key=${n} className="port in">
              <${Handle} type="target" position=${Position.Left} id=${'in:' + n} className=${'t-' + p.type} />
              <span>${n}${p.required ? '' : '?'}</span><small>${p.type}</small>
            </div>`)}
        </div>
        <div className="nf-col right">
          ${outs.map(([n, p]) => html`
            <div key=${n} className="port out">
              <small>${p.type}</small> <span>${n}</span>
              <${Handle} type="source" position=${Position.Right} id=${'out:' + n} className=${'t-' + p.type} />
            </div>`)}
          ${exits.map((x) => html`
            <div key=${'x' + x} className="port out exit">
              <span>${x}</span>
              <${Handle} type="source" position=${Position.Right} id=${'out:' + x} className="exit" />
            </div>`)}
        </div>
      </div>`}
      ${ports.error && html`<div className="nf-err">${ports.error}</div>`}
    </div>`;
}

function IoNode({ data }) {
  const isIn = data.kind === 'in';
  const entries = Object.entries(data.ports || {});
  const { t } = useContext(LangCtx);
  const update = useUpdateNodeInternals();
  const key = entries.map((x) => x[0]).join(',');
  useEffect(() => { update(isIn ? '$in' : '$out'); }, [key]);
  const issue = useContext(IssuesCtx)[isIn ? '$in' : '$out'];
  return html`
    <div className=${'io-node' + (issue ? (issue.level === 'error' ? ' has-error' : ' has-warn') : '')}
         title=${issue ? issue.msgs.join('\n') : ''}>
      <div className="nf-head"><b>${isIn ? '$in ' + t('input') : '$out ' + t('output')}</b></div>
      ${entries.length === 0 && html`<div className="port"><small>(${t('none')})</small></div>`}
      ${entries.map(([n, spec]) => html`
        <div key=${n} className="port" style=${{ textAlign: isIn ? 'right' : 'left' }}>
          ${isIn ? '' : html`<${Handle} type="target" position=${Position.Left} id=${'in:' + n} className=${'t-' + portType(spec)} />`}
          <span>${n}${portOptional(spec) ? '?' : ''}</span> <small>${portType(spec)}</small>
          ${isIn ? html`<${Handle} type="source" position=${Position.Right} id=${'out:' + n} className=${'t-' + portType(spec)} />` : ''}
        </div>`)}
    </div>`;
}

const nodeTypes = { nf: FlowNode, io: IoNode };

// ------------------------------------------------------------------ 왼쪽: 노드 목록, 실행 기록
// 노드 목록 분류 순서 (14-4). 여기 없는 분류는 맨 뒤에.
const CATEGORY_ORDER = ['흐름', '데이터', '사용자', '외부', 'AI', '코드', '기본'];
// 시험용 노드: 개발자 모드에서만 목록에 보인다 (14-4). 이미 놓인 노드는 그대로 보이고 실행된다.
const DEV_ONLY_TYPES = new Set(['math.add']);
// 노드 목록: 그룹(업무, 데이터, 흐름 …)마다 테두리 상자로 묶어 보여 준다.
// 기본 노드와 플러그인 노드만. 서브플로우(빈 subflow 노드, 공통 노드, register_as로 등록된 것)는
// 서브플로우 탭에서만 꺼낸다. 공통 노드 안에서만 쓰는 부품(internal, 예: 결재선 만들기)도 보이지 않는다 (13-12).
// JSON 값을 브라우저에 기억 (최근 사용, 분류 접힘)
function useStoredJson(key, init) {
  const [v, setV] = useState(() => {
    try { const s = localStorage.getItem(key); return s === null ? init : JSON.parse(s); } catch { return init; }
  });
  const set = useCallback((x) => setV((old) => {
    const nv = typeof x === 'function' ? x(old) : x;
    localStorage.setItem(key, JSON.stringify(nv));
    return nv;
  }), [key]);
  return [v, set];
}

// 노드 목록 한 줄 (14-5): 흰 배경 + 얇은 회색 테두리, 색은 왼쪽 24px 아이콘 칸에만.
// 마우스를 올리면 배경이 옅은 회색이 되고 설명은 툴팁(title)으로만 뜬다. 항목이 펼쳐지지는 않는다 (14-5, 7장).
function PalRow({ ui, label, desc, badge, extra, dev, cls = '', draggable = true, title, onDragStart, onDragEnd, onDoubleClick }) {
  return html`
    <div className=${'pal-item ' + cls} draggable=${draggable ? 'true' : 'false'} style=${{ '--c': ui.color }}
         title=${title || desc} onDragStart=${onDragStart} onDragEnd=${onDragEnd} onDoubleClick=${onDoubleClick}>
      <${Icon} name=${ui.icon} color=${ui.color} />
      <div className="pal-text">
        <div className="pal-name"><span>${label}</span>${badge}</div>
        ${dev && html`<div className="pal-dev">${dev}</div>`}
      </div>
      ${extra}
    </div>`;
}

// 분류 제목 (14-5): 작은 글씨 + 개수, 누르면 접힌다. 접힘 상태는 브라우저에 기억.
function PalSection({ id, title, count, folded, onFold, children }) {
  return html`<section className=${'pal-sec' + (folded ? ' folded' : '')}>
    <button className="pal-head" aria-expanded=${!folded} onClick=${() => onFold(id)}>
      <span className="caret">${folded ? '▸' : '▾'}</span>${title}<span className="count">${count}</span>
    </button>
    ${!folded && html`<div className="pal-list">${children}</div>`}
  </section>`;
}

const RECENT_MAX = 5;
const RECENT_KEY = 'nodeflow.recentNodes';
// 최근 사용 (14-5): 노드 탭에서 끌어와 그림판에 놓인 종류를 앞에 넣고 5개까지 기억
function pushRecent(type) {
  let old = [];
  try { old = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]') || []; } catch { old = []; }
  const list = [type, ...old.filter((x) => x !== type)].slice(0, RECENT_MAX);
  localStorage.setItem(RECENT_KEY, JSON.stringify(list));
  window.dispatchEvent(new CustomEvent('nodeflow-recent', { detail: list }));
}
function Palette({ types }) {
  const { lang, dev, t: tr } = useContext(LangCtx);
  const [q, setQ] = useState('');
  const [recent, setRecent] = useStoredJson(RECENT_KEY, []);
  // 그림판에 놓으면(onDrop) pushRecent가 알려 준다
  useEffect(() => {
    const on = (e) => setRecent(e.detail);
    window.addEventListener('nodeflow-recent', on);
    return () => window.removeEventListener('nodeflow-recent', on);
  }, [setRecent]);
  const [folded, setFolded] = useStoredJson('nodeflow.palFolded', {});
  const items = [];
  for (const t of Object.values(types)) {
    if (t.common || t.alias_of || t.internal) continue;
    if (DEV_ONLY_TYPES.has(t.type) && !dev) continue; // 시험용 노드는 개발자 모드에서만 (14-4)
    // 이미 만든 서브플로우는 두지 않고, 새 서브플로우를 시작하는 '빈 서브플로우' 하나만 둔다 (13-12)
    items.push(t.type === 'subflow'
      ? { ...t, draft: true, label: { ko: STR.ko.emptySub, en: STR.en.emptySub }, descriptions: { ko: STR.ko.emptySubDesc, en: STR.en.emptySubDesc },
          sub: { name: 'sub', config: { pipeline: '', params: {}, inputs: {}, outputs: {} } } }
      : t);
  }
  const byType = Object.fromEntries(items.map((t) => [t.type, t]));
  const descOf = (t) => txt(t.descriptions, lang) || t.description || '';
  const needle = q.trim().toLowerCase();
  const match = (t) => [txt(t.label, 'ko'), txt(t.label, 'en'), t.type, catName(t.category, lang),
    txt(t.descriptions, 'ko'), txt(t.descriptions, 'en'), t.description].some((s) => s && String(s).toLowerCase().includes(needle));
  const row = (t, where) => html`<${PalRow} key=${where + t.type}
    ui=${uiFor(t, t.draft)} label=${txt(t.label, lang) || t.type} desc=${descOf(t)} dev=${dev ? t.type : ''}
    badge=${t.advanced && html`<span className="pal-adv">${tr('advanced')}</span>`}
    onDragStart=${(e) => {
      e.dataTransfer.setData('application/nodeflow', t.type);
      if (t.sub) e.dataTransfer.setData('application/nodeflow-sub', JSON.stringify(t.sub));
      e.dataTransfer.setData('application/nodeflow-recent', t.type);
      e.dataTransfer.effectAllowed = 'move';
    }} />`;
  const fold = (id) => setFolded((old) => ({ ...(old || {}), [id]: !(old || {})[id] }));
  const tools = html`<div className="pal-tools">
    <input className="pal-search" type="search" value=${q} placeholder=${tr('palSearch')} onChange=${(e) => setQ(e.target.value)} />
    <span className="help">${tr('dragHint')}</span>
  </div>`;
  // 검색 중: 분류와 상관없이 걸러서 한 목록으로
  if (needle) {
    const hits = items.filter(match);
    return html`<div className="palette">${tools}
      <div className="pal-list flat">${hits.length ? hits.map((t) => row(t, 's:')) : html`<div className="help pal-none">${tr('noMatch')}</div>`}</div>
    </div>`;
  }
  const groups = {};
  for (const t of items) (groups[t.category] = groups[t.category] || []).push(t);
  const rank = (c) => { const i = CATEGORY_ORDER.indexOf(c); return i < 0 ? CATEGORY_ORDER.length : i; };
  const order = Object.keys(groups).sort((a, b) => rank(a) - rank(b));
  const recentItems = (recent || []).map((x) => byType[x]).filter(Boolean);
  return html`<div className="palette">${tools}
    ${recentItems.length > 0 && html`<${PalSection} id="$recent" title=${tr('recent')} count=${recentItems.length}
        folded=${!!(folded || {}).$recent} onFold=${fold}>${recentItems.map((t) => row(t, 'r:'))}<//>`}
    ${order.map((cat) => html`<${PalSection} key=${cat} id=${cat} title=${catName(cat, lang)} count=${groups[cat].length}
        folded=${!!(folded || {})[cat]} onFold=${fold}>${groups[cat].map((t) => row(t, 'c:'))}<//>`)}
  </div>`;
}

// 서브플로우 탭 (13-12): 공통 노드와 내가 만든 파이프라인. 끌어다 놓으면 그 서브플로우가 골라진 노드가 놓이고,
// 두 번 누르면 열어 편집한다. 지금 연 파일 자신이나 넣으면 순환이 생기는 것은 흐리게, 끌 수 없게.
function SubflowPalette({ subflows, types, current, onOpen }) {
  const { lang, dev, t: tr } = useContext(LangCtx);
  const [q, setQ] = useState('');
  const needle = q.trim().toLowerCase();
  const match = (it) => !needle || [txt(it.label, 'ko'), txt(it.label, 'en'), it.name, it.file,
    txt(it.description, 'ko'), txt(it.description, 'en')].some((s) => s && String(s).toLowerCase().includes(needle));
  const blockedWhy = (it) => (it.file === current ? tr('subSelf')
    : (it.reach || []).includes(current) ? tr('subCycle') : '');
  const [folded, setFolded] = useStoredJson('nodeflow.subFolded', {});
  const fold = (id) => setFolded((old) => ({ ...(old || {}), [id]: !(old || {})[id] }));
  // 서브플로우 탭도 노드 목록과 같은 모양: 흰 배경, 아이콘 칸만 흐름 색 (14-5)
  const subUi = { color: FLOW_COLOR, icon: ((types.subflow && types.subflow.ui) || {}).icon || 'layers' };
  const groups = [
    { key: 'common', title: tr('subCommon'), items: (subflows.common || []).filter(match), common: true },
    { key: 'mine', title: tr('subMine'), items: (subflows.mine || []).filter(match), common: false },
  ];
  const item = (it, common) => {
    const why = blockedWhy(it);
    const ui = common ? { color: FLOW_COLOR, icon: uiFor(types[it.type]).icon } : (it.draft ? { ...subUi, icon: 'dashed' } : subUi);
    const version = common ? it.latest : it.version;
    const desc = txt(it.description, lang) || '';
    const tip = why || [desc, version ? tr('subVer', { v: version }) : '', tr('subOpenTip')].filter(Boolean).join('\n');
    const onDragStart = (e) => {
      if (why) { e.preventDefault(); return; }
      const type = common ? it.type : 'subflow';
      const sub = common ? { name: it.name, config: { version: it.latest } }
        : { name: it.name, config: { pipeline: it.file }, label: it.label };
      e.dataTransfer.setData('application/nodeflow', type);
      e.dataTransfer.setData('application/nodeflow-sub', JSON.stringify(sub));
      e.dataTransfer.effectAllowed = 'move';
    };
    return html`<${PalRow} key=${it.file} ui=${ui} label=${txt(it.label, lang) || it.name} desc=${why || desc}
      cls=${(why ? 'blocked' : '') + (it.draft ? ' draft' : '')} draggable=${!why} title=${tip} dev=${dev ? it.file : ''}
      onDragStart=${onDragStart} onDoubleClick=${() => onOpen(it.file)}
      badge=${html`${version && html`<span className="nf-ver">v${version}</span>`}${it.draft && html`<span className="nf-draft" title=${tr('draftTip')}>${tr('draft')}</span>`}`} />`;
  };
  return html`<div className="palette">
    <div className="pal-tools">
      <input className="pal-search" type="search" value=${q} placeholder=${tr('subSearch')} onChange=${(e) => setQ(e.target.value)} />
      <span className="help">${tr('subHint')}</span>
    </div>
    ${groups.map((g) => html`<${PalSection} key=${g.key} id=${g.key} title=${g.title} count=${g.items.length}
        folded=${!!(folded || {})[g.key]} onFold=${fold}>
        ${g.items.length ? g.items.map((it) => item(it, g.common)) : html`<div className="help pal-none">${tr('subNone')}</div>`}<//>`)}
  </div>`;
}

function RunList({ runs, current, onPick, onRefresh }) {
  const { t } = useContext(LangCtx);
  return html`<div>
    <div className="pal-tools run-tools"><button onClick=${onRefresh}>${t('refresh')}</button></div>
    ${runs.length === 0 && html`<div className="help" style=${{ padding: 10 }}>${t('noRuns')}</div>`}
    ${runs.map((r) => html`
      <div key=${r.run_id} className=${'run-item ' + (current === r.run_id ? 'on' : '')} onClick=${() => onPick(r.run_id)}>
        <div><span className=${'badge ' + r.status}>${t('st_' + r.status)}</span> <b>${r.pipeline}</b>@${r.version}</div>
        <div className="help">${r.run_id}</div>
      </div>`)}
  </div>`;
}

// ------------------------------------------------------------------ 오른쪽: 설정
function JsonField({ label, value, onApply, rows = 6, help }) {
  const [text, setText] = useState(pretty(value));
  const [err, setErr] = useState(null);
  useEffect(() => { setText(pretty(value)); setErr(null); }, [JSON.stringify(value)]);
  const apply = () => {
    try { onApply(JSON.parse(text || 'null')); setErr(null); } catch (e) { setErr('JSON: ' + e.message); }
  };
  const changed = text !== pretty(value);
  return html`<div>
    <label>${label}</label>
    <textarea rows=${rows} value=${text} onChange=${(e) => setText(e.target.value)} onBlur=${() => changed && apply()} />
    ${help && html`<div className="help">${help}</div>`}
    ${err && html`<div className="errs"><li>${err}</li></div>`}
  </div>`;
}

// 언어별 글 칸: 한국어·English 두 줄. 비우면 그 언어는 없앤다.
function TextsField({ label, value, onChange, multiline }) {
  const { t } = useContext(LangCtx);
  const cur = typeof value === 'string' ? { ko: value } : (value || {});
  const set = (lang, v) => {
    const next = { ...cur, [lang]: v };
    for (const k of Object.keys(next)) if (!next[k]) delete next[k];
    onChange(Object.keys(next).length ? next : null);
  };
  const Field = multiline ? 'textarea' : 'input';
  return html`<div>
    <label>${label}</label>
    ${['ko', 'en'].map((lang) => html`
      <div key=${lang} className="lang-row">
        <span className="lang-tag">${lang}</span>
        ${React.createElement(Field, { rows: multiline ? 2 : undefined, value: cur[lang] || '', placeholder: t(lang),
          onChange: (e) => set(lang, e.target.value), className: multiline ? 'plain' : '' })}
      </div>`)}
  </div>`;
}

function PipelineForm({ meta, setMeta, nodeIds, report, readonly, onPublish, canPublish, onGo, canGo }) {
  const { t } = useContext(LangCtx);
  const set = (k, v) => setMeta({ ...meta, [k]: v });
  return html`<div>
    <h3>${t('pipelineSettings')}</h3>
    <${TextsField} label=${t('label')} value=${meta.label} onChange=${(v) => set('label', v)} />
    <${TextsField} label=${t('description')} value=${meta.description} onChange=${(v) => set('description', v)} multiline=${true} />
    <div className="row">
      <div><label>${t('name')}</label><input value=${meta.name || ''} onChange=${(e) => set('name', e.target.value)} /></div>
      <div style=${{ maxWidth: 80 }}><label>${t('version')}</label><input value=${meta.version || ''} onChange=${(e) => set('version', e.target.value)} /></div>
    </div>
    <label>${t('start')}</label>
    <select value=${meta.start || ''} onChange=${(e) => set('start', e.target.value || null)}>
      <option value="">${t('choose')}</option>
      ${nodeIds.map((i) => html`<option key=${i} value=${i}>${i}</option>`)}
    </select>
    <label>${t('registerAs')}</label>
    <input value=${meta.register_as || ''} onChange=${(e) => set('register_as', e.target.value || null)} />
    <${JsonField} label="inputs ($in)" rows="3" value=${meta.inputs || {}} onApply=${(v) => set('inputs', v || {})}
      help=${t('inputsHelp')} />
    <${JsonField} label="outputs ($out)" rows="3" value=${meta.outputs || {}} onApply=${(v) => set('outputs', v || {})} />
    <${JsonField} label=${t('paramsLabel')} rows="2" value=${meta.params || {}} onApply=${(v) => set('params', v || {})} />
    <${ReportView} report=${report} onGo=${onGo} canGo=${canGo} />
    ${!readonly && html`<div style=${{ marginTop: 12 }}>
      <button onClick=${onPublish} disabled=${!canPublish}>${t('publish')}</button>
      <div className="help">${t('publishHelp')}</div>
    </div>`}
    <div className="help" style=${{ marginTop: 12 }}>${t('formHelp')}</div>
  </div>`;
}

// 검사 결과. 노드·선을 가리키는 문장은 누르면 그곳으로 간다 (14-3).
function ReportView({ report, onGo, canGo }) {
  const { t } = useContext(LangCtx);
  if (!report) return null;
  const item = (msg, i, cls) => {
    const go = onGo && canGo && canGo(msg);
    return html`<li key=${cls + i} className=${cls + (go ? ' go' : '')} title=${go ? t('goIssue') : ''}
                    onClick=${go ? () => onGo(msg) : undefined}>${msg}</li>`;
  };
  return html`<div>
    <label>${t('check_')}</label>
    ${report.ok ? html`<div className="ok-msg">${t('passed')}</div>` : ''}
    <ul className="errs">
      ${report.errors.map((e, i) => item(e, i, 'err'))}
      ${report.warnings.map((w, i) => item(w, i, 'warn'))}
    </ul>
  </div>`;
}

function NodeForm({ node, types, files, conns, onManageConns, mcpConns, onManageMcp, llmConns, onManageLlm, onChange, onRename, onDelete, onResetSize, onOpen, logs, issue }) {
  const { lang, t: tr } = useContext(LangCtx);
  const spec = node.data.spec;
  const t = types[spec.type] || {};
  const [idText, setIdText] = useState(node.id);
  useEffect(() => setIdText(node.id), [node.id]);
  const help = t.config_help || {};
  const cfg = spec.config || {};
  const setCfg = (k, v) => onChange({ ...spec, config: { ...cfg, [k]: v } }, true);
  const child = childFile(spec, t);
  return html`<div>
    <h3 className="row" style=${{ justifyContent: 'flex-start', gap: 8 }}>
      <span style=${{ flex: 'none' }}><${Icon} name=${uiFor(t).icon} color=${uiFor(t).color} /></span>
      <span style=${{ flex: 'none' }}>${txt(t.label, lang) || spec.type}</span>
      <small className="help" style=${{ flex: 'none' }}>${spec.type}</small>
    </h3>
    <div className="help">${txt(t.descriptions, lang) || t.description || tr('unknownType')}</div>
    ${issue && html`<ul className=${'errs node-issues ' + issue.level}>
      ${issue.msgs.map((m, i) => html`<li key=${i} className=${issue.level === 'error' ? 'err' : 'warn'}>${m}</li>`)}
    </ul>`}
    <${TextsField} label=${tr('label')} value=${spec.label} onChange=${(v) => onChange({ ...spec, label: v })} />
    <${TextsField} label=${tr('description')} value=${spec.description} onChange=${(v) => onChange({ ...spec, description: v })} multiline=${true} />
    <label>${tr('id')}</label>
    <div className="row">
      <input value=${idText} onChange=${(e) => setIdText(e.target.value)} />
      <button style=${{ flex: '0 0 auto' }} disabled=${idText === node.id} onClick=${() => onRename(idText)}>${tr('rename')}</button>
    </div>
    ${SUBFLOW_TYPES.has(spec.type) && html`<div>
      <label>${tr('childPipeline')}</label>
      <select value=${cfg.pipeline || ''} onChange=${(e) => setCfg('pipeline', e.target.value)}>
        <option value="">${tr('choose')}</option>
        ${files.map((f) => html`<option key=${f.file} value=${f.file}>${txt(f.label, lang) || f.name}${f.draft ? ' · ' + tr('draft') : ''} (${f.file})</option>`)}
      </select>
    </div>`}
    ${spec.type === 'subflow' && !cfg.pipeline && html`<div>
      <div className="help draft-help">${tr('draftNewHelp')}</div>
      <${JsonField} label=${tr('draftInputs')} rows="3" value=${cfg.inputs || {}} help=${tr('inputsHelp')}
        onApply=${(v) => setCfg('inputs', v || {})} />
      <${JsonField} label=${tr('draftOutputs')} rows="3" value=${cfg.outputs || {}}
        onApply=${(v) => setCfg('outputs', v || {})} />
    </div>`}
    ${spec.type === 'subflow' && cfg.pipeline && node.data.ports && node.data.ports.draft === 'empty'
      && html`<div className="help draft-help">${tr('draftEmptyHelp')}</div>`}
    ${t.common && html`<div>
      <label>${tr('commonVersion')} <span className="help">· ${tr('latest', { v: t.latest })}</span></label>
      <div className="row">
        <select value=${cfg.version || t.latest} onChange=${(e) => setCfg('version', e.target.value)}>
          ${t.versions.map((v) => html`<option key=${v} value=${v}>v${v}</option>`)}
        </select>
        ${(cfg.version || t.latest) !== t.latest && html`<button style=${{ flex: 'none' }} onClick=${() => setCfg('version', t.latest)}>${tr('moveLatest')}</button>`}
      </div>
      <div className="help">${tr('pinHelp')}</div>
    </div>`}
    ${spec.type.startsWith('db.') && 'connection' in (t.config || {}) && html`<div>
      <label>${tr('connPick')}</label>
      <div className="row">
        <select value=${cfg.connection || ''} onChange=${(e) => setCfg('connection', e.target.value)}>
          <option value="">${tr('choose')}</option>
          ${cfg.connection && !(conns || []).some((c) => c.name === cfg.connection)
            && html`<option value=${cfg.connection}>${tr('connMissing', { name: cfg.connection })}</option>`}
          ${(conns || []).map((c) => html`<option key=${c.name} value=${c.name}>${c.name}</option>`)}
        </select>
        <button style=${{ flex: 'none' }} onClick=${onManageConns}>${tr('connManage')}</button>
      </div>
    </div>`}
    ${spec.type === 'mcp.call' && html`<${McpToolPicker} cfg=${cfg} mcpConns=${mcpConns} onManage=${onManageMcp}
        ports=${node.data.ports} setConfig=${(c) => onChange({ ...spec, config: c }, true)} />`}
    ${spec.type === 'ai.agent' && html`<${AgentSettings} nodeId=${node.id} cfg=${cfg} llmConns=${llmConns} onManageLlm=${onManageLlm}
        mcpConns=${mcpConns} onManageMcp=${onManageMcp} setConfig=${(c) => onChange({ ...spec, config: c }, true)} />`}
    ${spec.type === 'llm' && html`<${LlmSettings} nodeId=${node.id} cfg=${cfg} types=${types} llmConns=${llmConns} onManage=${onManageLlm}
        ports=${node.data.ports} setConfig=${(c) => onChange({ ...spec, config: c }, true)} />`}
    ${child && html`<div style=${{ marginTop: 6 }}><button onClick=${() => onOpen(node)}>${tr('openInside')} ↘</button></div>`}
    <label>${tr('note')}</label>
    <input value=${spec.note || ''} onChange=${(e) => onChange({ ...spec, note: e.target.value })} />
    <${JsonField} label=${tr('config')} rows="9" value=${cfg} onApply=${(v) => onChange({ ...spec, config: v || {} }, true)} />
    ${Object.keys(help).length > 0 && html`<div className="kv" style=${{ marginTop: 6 }}>
      ${Object.entries(help).map(([k, v]) => html`<${React.Fragment} key=${k}><b>${k}</b><span className="help">${v}</span><//>`)}
    </div>`}
    <div className="row">
      <div><label>${tr('retry', { n: t.retry ?? 0 })}</label>
        <input type="number" value=${spec.retry ?? ''} onChange=${(e) => onChange({ ...spec, retry: e.target.value === '' ? null : Number(e.target.value) })} /></div>
      <div><label>${tr('timeout', { n: t.timeout ?? tr('none') })}</label>
        <input type="number" value=${spec.timeout ?? ''} onChange=${(e) => onChange({ ...spec, timeout: e.target.value === '' ? null : Number(e.target.value) })} /></div>
    </div>
    ${t.example && Object.keys(t.example).length > 0 && html`<label>${tr('example')}</label><pre>${pretty(t.example)}</pre>`}
    ${logs && html`<${NodeLogs} logs=${logs} />`}
    <label>${tr('size')}</label>
    <div className="row">
      <span className="help" style=${{ flex: 1 }}>
        ${node.width ? tr('sized', { w: Math.round(node.width), h: Math.round(node.height) }) : tr('autoSize')}
      </span>
      ${node.width && html`<button style=${{ flex: 'none' }} onClick=${onResetSize}>${tr('resetSize')}</button>`}
    </div>
    <div style=${{ marginTop: 12 }}><button className="danger" onClick=${onDelete}>${tr('deleteNode')}</button></div>
  </div>`;
}

function NodeLogs({ logs }) {
  const { t } = useContext(LangCtx);
  if (!logs.length) return html`<div><label>${t('runLog')}</label><div className="help">${t('notRun')}</div></div>`;
  return html`<div>
    <label>${t('runLog')} (${logs.length})</label>
    ${logs.map((e, i) => html`
      <div key=${i} className="log-entry">
        <div className="kv">
          <b>${t('status')}</b><span><span className=${'badge ' + (LOG_STATUS[e.status] || '')}>${e.status}</span>${e.route ? ' → ' + e.route : ''}</span>
          <b>${t('time')}</b><span>${e.elapsed_ms ?? '-'} ms · ${e.ts.slice(11, 23)}</span>
          ${e.error && html`<b>${t('error')}</b><span style=${{ color: 'var(--fail)' }}>${e.error}</span>`}
          ${e.message && html`<b>${t('info')}</b><span>${e.message}</span>`}
          ${e.llm_model && html`<b>${t('model')}</b><span>${e.llm_model} (${e.prompt_version})${e.template && e.template !== 'custom' ? ' · ' + e.template : ''}${e.format_retry ? ' · ' + t('formatRetry') : ''}</span>`}
          ${e.mcp_tool && html`<b>MCP</b><span>${e.mcp_server} › ${e.mcp_tool}</span>`}
        </div>
        <${AgentSteps} steps=${e.agent_steps} />
        ${e.inputs && html`<label>${t('input')}</label><pre>${pretty(e.inputs)}</pre>`}
        ${e.outputs && Object.keys(e.outputs).length > 0 && html`<label>${t('output')}</label><pre>${pretty(e.outputs)}</pre>`}
      </div>`)}
  </div>`;
}

function EdgeForm({ edge, onPath, onDelete }) {
  const { t } = useContext(LangCtx);
  const [path, setPath] = useState((edge.data && edge.data.path) || '');
  useEffect(() => setPath((edge.data && edge.data.path) || ''), [edge.id]);
  return html`<div>
    <h3>${t('edgeTitle')}</h3>
    <div className="kv">
      <b>${t('from')}</b><span>${edge.source}.${edge.sourceHandle.slice(4)}</span>
      <b>${t('to')}</b><span>${edge.targetHandle === 'ctl' ? edge.target + ' ' + t('orderOnly') : edge.target + '.' + edge.targetHandle.slice(3)}</span>
    </div>
    <label>${t('pathLabel')}</label>
    <div className="row">
      <input value=${path} onChange=${(e) => setPath(e.target.value)} placeholder=${t('pathPh')} />
      <button style=${{ flex: '0 0 auto' }} onClick=${() => onPath(path.trim())}>${t('apply')}</button>
    </div>
    <div style=${{ marginTop: 12 }}><button className="danger" onClick=${onDelete}>${t('deleteEdge')}</button></div>
  </div>`;
}

// ------------------------------------------------------------------ 아래: 실행 패널
function Messages({ list }) {
  const { t } = useContext(LangCtx);
  if (!list || !list.length) return null;
  return html`<div className="msgs">
    ${list.map((m, i) => html`<div key=${i} className=${'msg ' + m.type}>
      <span className=${'badge ' + (m.type === 'end' ? 'skipped' : 'running')}>${t(m.type === 'end' ? 'end' : 'notify')}</span>
      <span>${m.message}</span> <small className="help">${m.node}</small>
    </div>`)}
  </div>`;
}

function RunPanel({ run, onAnswer, onClose }) {
  const { t } = useContext(LangCtx);
  if (!run) return null;
  const changes = (run.history || []).filter((h) => h.event === 'version_change');
  return html`<div className="runbar">
    <div className="row" style=${{ justifyContent: 'space-between' }}>
      <div style=${{ flex: 'none' }}>
        <span className=${'badge ' + run.status}>${t('st_' + run.status)}</span>
        <b> ${run.pipeline}</b>@${run.version} <span className="help">${run.run_id}</span>
      </div>
      ${run.status === 'waiting' && html`<button className="primary" style=${{ flex: 'none' }} onClick=${onAnswer}>
        ${t('answerNow')} (${(run.waiting || []).length})</button>`}
      <button style=${{ flex: 'none' }} onClick=${onClose}>${t('close')}</button>
    </div>
    <${Messages} list=${run.messages} />
    ${run.status === 'failed' && html`<div className="errs"><li>${run.message}</li></div>`}
    ${run.status === 'done' && run.ended_by && html`<div className="help">${t('endedBy', { node: run.ended_by })}: ${run.message}</div>`}
    ${run.status === 'done' && html`<div><label>${t('outputs')}</label><pre>${pretty(run.outputs)}</pre></div>`}
    ${run.status === 'waiting' && html`<div className="help">${t('waitingFor', { n: (run.waiting || []).length })}: ${(run.waiting || []).join(', ')}</div>`}
    ${changes.length > 0 && html`<div className="help">${t('versionChanged', { v: changes.map((h) => h.from + '→' + h.to).join(', ') })}</div>`}
  </div>`;
}

// 편집 화면에서 시험 실행할 때는 ask·notify·end를 팝업으로 보여 준다 (서버로 쓰면 채팅 창에 뜬다).
function AskPopup({ run, fresh, onSend, onClose }) {
  const { t } = useContext(LangCtx);
  const [answers, setAnswers] = useState({});
  useEffect(() => setAnswers({}), [run.run_id, JSON.stringify(run.waiting)]);
  const qs = run.status === 'waiting' ? Object.entries(run.questions || {}) : [];
  const set = (path, v) => setAnswers((a) => ({ ...a, [path]: v }));
  const ready = qs.every(([path, q]) => !q.required || (answers[path] !== undefined && answers[path] !== ''));
  return html`<div className="modal-bg" onClick=${onClose}>
    <div className="modal ask-modal" onClick=${(e) => e.stopPropagation()}>
      <h3 style=${{ marginTop: 0 }}>${t('popupTitle')}</h3>
      <${Messages} list=${fresh} />
      ${run.status === 'done' && run.ended_by && html`<div className="help">${t('endedBy', { node: run.ended_by })}</div>`}
      ${qs.map(([path, q]) => html`
        <div key=${path} className="q">
          <div className="q-msg">${q.message}</div>
          <div className="help">${path}</div>
          ${q.answer_type === 'yesno' ? html`<div className="choice-row">
              ${[[true, t('yes')], [false, t('no')]].map(([v, label]) => html`
                <button key=${label} className=${answers[path] === v ? 'primary' : ''} onClick=${() => set(path, v)}>${label}</button>`)}
            </div>`
          : q.choices ? (q.choices.length <= 6
            ? html`<div className="choice-col">
                ${q.choices.map((c, i) => html`<label key=${i} className="choice">
                  <input type="radio" name=${path} checked=${answers[path] === c.value} onChange=${() => set(path, c.value)} />
                  <span>${c.label}</span>${String(c.value) !== c.label && html`<small className="help">${String(c.value)}</small>`}
                </label>`)}
              </div>`
            : html`<select value=${answers[path] === undefined ? '' : String(answers[path])}
                       onChange=${(e) => set(path, q.choices[Number(e.target.value)] ? q.choices[Number(e.target.value)].value : '')}>
                <option value="">${t('choose')}</option>
                ${q.choices.map((c, i) => html`<option key=${i} value=${i}>${c.label} [${String(c.value)}]</option>`)}
              </select>`)
          : html`<textarea rows="3" placeholder=${t('typeAnswer')} value=${answers[path] ?? ''} onChange=${(e) => set(path, e.target.value)} />`}
        </div>`)}
      <div className="row" style=${{ marginTop: 14, justifyContent: 'flex-end' }}>
        <button style=${{ flex: 'none' }} onClick=${onClose}>${qs.length ? t('later') : t('ok')}</button>
        ${qs.length > 0 && html`<button style=${{ flex: 'none' }} className="primary" disabled=${!ready} onClick=${() => onSend(answers)}>${t('send')}</button>`}
      </div>
    </div>
  </div>`;
}

function RunDialog({ meta, onRun, onCancel }) {
  const { t, lang } = useContext(LangCtx);
  const [vals, setVals] = useState({});
  const [ctxText, setCtxText] = useState(() => localStorage.getItem('nodeflow.context') || '{"user_id": "u1"}');
  const [err, setErr] = useState(null);
  const entries = Object.entries(meta.inputs || {});
  const go = () => {
    let context;
    try {
      context = ctxText.trim() ? JSON.parse(ctxText) : {};
      if (typeof context !== 'object' || Array.isArray(context) || context === null) throw new Error();
    } catch (e) { setErr(t('contextBad')); return; }
    localStorage.setItem('nodeflow.context', ctxText);
    const inputs = {};
    for (const [k, v] of Object.entries(vals)) if (v !== '') inputs[k] = v;
    onRun(inputs, context);
  };
  return html`<div className="modal-bg" onClick=${onCancel}>
    <div className="modal" onClick=${(e) => e.stopPropagation()}>
      <h3 style=${{ marginTop: 0 }}>${t('runTitle', { name: txt(meta.label, lang) || meta.name })}</h3>
      ${entries.length === 0 && html`<div className="help">${t('noInputs')}</div>`}
      ${entries.map(([n, spec]) => html`<div key=${n}>
        <label>${n} (${portType(spec)}${portOptional(spec) ? ', ' + t('optional') : ''})</label>
        <input value=${vals[n] ?? ''} onChange=${(e) => setVals({ ...vals, [n]: e.target.value })} />
      </div>`)}
      <label>${t('contextLabel')}</label>
      <textarea rows="2" value=${ctxText} onChange=${(e) => setCtxText(e.target.value)} />
      <div className="help">${t('contextHelp')}</div>
      ${err && html`<div className="errs"><li>${err}</li></div>`}
      <div className="row" style=${{ marginTop: 14, justifyContent: 'flex-end' }}>
        <button style=${{ flex: 'none' }} onClick=${onCancel}>${t('cancel')}</button>
        <button style=${{ flex: 'none' }} className="primary" onClick=${go}>${t('run')}</button>
      </div>
    </div>
  </div>`;
}

// ------------------------------------------------------------------ DB 연결 관리 (13-13)
// DB 종류·주소·포트·계정은 노드마다 넣지 않고 여기서 이름을 붙여 저장한다. 노드 설정에서는 이름만 고른다.
// 비밀번호는 서버가 내보내지 않는다. 비워 두고 저장하면 예전 비밀번호를 그대로 쓴다.
const optsText = (o) => Object.entries(o || {}).map(([k, v]) => k + '=' + v).join('\n');
const optsParse = (s) => Object.fromEntries(String(s || '').split('\n').map((l) => l.trim()).filter(Boolean)
  .map((l) => { const i = l.indexOf('='); return i < 0 ? [l, ''] : [l.slice(0, i).trim(), l.slice(i + 1).trim()]; }));

// MCP 연결 관리 (15-1): DB 연결 관리(13-13)와 같은 모양. 저장하면 서버가 바로 연결 시험(initialize, tools/list)을 한다.
function McpDialog({ data, onClose, onChanged, initial }) {
  const { t } = useContext(LangCtx);
  const conns = data.connections || [];
  const [form, setForm] = useState(null);
  const [result, setResult] = useState(null);
  const [savedMsg, setSavedMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  // 목업 서버 (15-4): 도구·예시 응답은 mcp_mocks/<이름>.json에. 고르면 파일 내용을 받아 온다
  const loadMock = (name, base) => api('/mcp/' + encodeURIComponent(name) + '/mock')
    .then((d) => setForm((f) => (f && f.old_name === base.old_name ? { ...f, mock: d.mock } : f)))
    .catch((e) => setErr(e.message));
  const pick = (c) => {
    setResult(null); setErr(null); setSavedMsg(null);
    const f = c ? { auth: 'none', ...c, old_name: c.name, token: '' }
      : { name: '', kind: 'http', url: 'http://127.0.0.1:8000/mock/mcp', auth: 'none', token: '', isNew: true };
    setForm(f);
    if (c && c.kind === 'mock') loadMock(c.name, f);
  };
  useEffect(() => { if (!form) pick(conns.find((c) => c.name === initial) || conns[0] || null); }, []);
  if (!form) return null;
  const set = (k, v) => {
    const next = { ...form, [k]: v };
    if (k === 'kind' && v === 'mock' && !form.mock) {
      next.mock = { tools: [] };
      if (form.old_name) loadMock(form.old_name, next);
    }
    setForm(next);
  };
  const body = () => {
    const { has_token, isNew, error, test, copiedFrom, mock, ...rest } = form;
    if (copiedFrom && rest.name !== copiedFrom) delete rest.old_name; // 복사한 목업을 새 이름으로: 실제 서버 연결은 그대로 둔다
    return form.kind === 'mock' ? { ...rest, mock: mock || { tools: [] } } : rest;
  };
  const copyToMock = async () => {
    setBusy(true); setErr(null); setResult(null); setSavedMsg(null);
    try {
      const d = await api('/mcp/' + encodeURIComponent(form.old_name) + '/to-mock', { method: 'POST', body: {} });
      setForm({ ...form, kind: 'mock', mock: d.mock, copiedFrom: form.old_name });
      setSavedMsg(t('mockCopied', { n: d.mock.tools.length }));
    } catch (e) { setErr(e.message); }
    setBusy(false);
  };
  const test = async () => {
    setBusy(true); setResult(null); setErr(null); setSavedMsg(null);
    try { setResult(await api('/mcp/test', { method: 'POST', body: body() })); }
    catch (e) { setErr(e.message); }
    setBusy(false);
  };
  const save = async () => {
    setErr(null); setSavedMsg(null);
    if (!form.name) { setErr(t('connNameNeeded')); return; }
    setBusy(true);
    try {
      const saved = await api('/mcp/' + encodeURIComponent(form.name), { method: 'PUT', body: body() });
      await onChanged();
      pick(saved);
      setResult(saved.test);
      setSavedMsg(saved.test && saved.test.ok ? t('mcpSavedOk') : t('mcpSavedBad'));
    } catch (e) { setErr(e.message); }
    setBusy(false);
  };
  const remove = async () => {
    if (!window.confirm(t('connDeleteAsk', { name: form.old_name }))) return;
    try {
      await api('/mcp/' + encodeURIComponent(form.old_name), { method: 'DELETE' });
      const next = await onChanged();
      pick(((next && next.connections) || []).find((c) => c.name !== form.old_name) || null);
    } catch (e) { setErr(e.message); }
  };
  return html`<div className="modal-bg" onClick=${onClose}>
    <div className="modal conn-modal" onClick=${(e) => e.stopPropagation()}>
      <h3 style=${{ marginTop: 0 }}>${t('mcpTitle')}</h3>
      <div className="conn-body">
        <div className="conn-list">
          ${conns.map((c) => html`<div key=${c.name} className=${'conn-item' + (form.old_name === c.name ? ' on' : '')} onClick=${() => pick(c)}>
            <b>${c.name}</b><small>${c.kind === 'fake' ? t('mcpKindFake') : c.kind === 'mock' ? t('mcpKindMock') : (c.url || '')}</small>
          </div>`)}
          <button onClick=${() => pick(null)} style=${{ marginTop: 6, width: '100%' }}>${t('connNew')}</button>
        </div>
        <div className="conn-form">
          <label>${t('connName')}</label>
          <input value=${form.name || ''} onChange=${(e) => set('name', e.target.value)} placeholder="company_mcp" />
          <label>${t('mcpKind')}</label>
          <select value=${form.kind} onChange=${(e) => set('kind', e.target.value)}>
            <option value="http">${t('mcpKindHttp')}</option>
            <option value="fake">${t('mcpKindFake')}</option>
            <option value="mock">${t('mcpKindMock')}</option>
          </select>
          ${form.kind === 'mock' && html`<${MockEditor} mock=${form.mock} name=${form.name} onChange=${(m) => setForm((f) => ({ ...f, mock: m }))} />`}
          ${form.kind === 'mock' && form.url && html`<div className="help">${t('mockKeepsUrl', { url: form.url })}</div>`}
          ${form.kind === 'http' && !form.isNew && form.old_name && html`<div style=${{ marginTop: 6 }}>
            <button onClick=${copyToMock} disabled=${busy} title=${t('mockCopyTip')}>${t('mockCopy')}</button></div>`}
          ${form.kind === 'http' && html`<div>
            <label>${t('mcpUrl')}</label>
            <input value=${form.url || ''} onChange=${(e) => set('url', e.target.value)} placeholder="https://…/mcp" />
            <div className="conn-fields">
              <div><label>${t('mcpAuth')}</label>
                <select value=${form.auth || 'none'} onChange=${(e) => set('auth', e.target.value)}>
                  ${(data.auths || ['none', 'bearer', 'header']).map((a) => html`<option key=${a} value=${a}>${t('auth_' + a)}</option>`)}
                </select></div>
              ${form.auth === 'header' && html`<div><label>${t('mcpHeader')}</label>
                <input value=${form.header_name || ''} onChange=${(e) => set('header_name', e.target.value)} placeholder="X-API-Key" /></div>`}
            </div>
            ${form.auth && form.auth !== 'none' && html`<div><label>${t('mcpToken')}</label>
              <input type="password" autoComplete="new-password" value=${form.token || ''} onChange=${(e) => set('token', e.target.value)}
                     placeholder=${form.has_token ? t('mcpTokenKeep') : ''} /></div>`}
          </div>`}
          ${savedMsg && html`<div className="help" style=${{ marginTop: 8 }}><b>${savedMsg}</b></div>`}
          ${result && html`<div className=${'conn-result ' + (result.ok ? 'ok' : 'bad')}>
            <b>${result.ok ? t('connOk') : t('connFail', { step: result.failed_step })}</b> <small>${result.elapsed_ms} ms</small>
            ${result.steps.map((s, i) => html`<div key=${i} className="conn-step"><span>${s.ok ? '✔' : '✘'} ${s.step}</span> ${s.message}</div>`)}
          </div>`}
          ${err && html`<div className="errs"><li>${err}</li></div>`}
          <div className="row" style=${{ marginTop: 12 }}>
            <button onClick=${test} disabled=${busy}>${busy ? t('connTesting') : t('connTest')}</button>
            <button className="primary" onClick=${save} disabled=${busy}>${t('save')}</button>
            ${!form.isNew && html`<button className="danger" onClick=${remove}>${t('delete')}</button>`}
          </div>
          <div className="help" style=${{ marginTop: 8 }}>${t('mcpHelp')}</div>
        </div>
      </div>
      <div className="row" style=${{ marginTop: 10, justifyContent: 'flex-end' }}>
        <button style=${{ flex: 'none' }} onClick=${onClose}>${t('close')}</button>
      </div>
    </div>
  </div>`;
}

// 값 칸: JSON이면 그 값으로, 아니면 글로 (목업 예시 응답). 칸을 떠날 때 반영한다.
function JsonArea({ value, onChange, rows = 2, placeholder }) {
  const shown = value === undefined || value === null ? '' : typeof value === 'string' ? value : JSON.stringify(value, null, 1);
  const parse = (s) => {
    if (!s.trim()) return null;
    try { return JSON.parse(s); } catch (e) { return s; }
  };
  return html`<textarea key=${shown} rows=${rows} defaultValue=${shown} placeholder=${placeholder}
    onBlur=${(e) => e.target.value !== shown && onChange(parse(e.target.value))} />`;
}

const MOCK_TYPES = ['string', 'number', 'integer', 'boolean', 'object', 'array'];

// 목업 서버 도구 만들기 (15-4): 도구 이름·설명·입력값(→ inputSchema)·예시 응답·지연 시간.
// 예시 응답은 위에서부터 맞는 첫 줄을 돌려주고, 맞는 게 없으면 기본 응답. 빈칸은 아무 값이나 맞음.
function MockEditor({ mock, name, onChange }) {
  const { t } = useContext(LangCtx);
  const [open, setOpen] = useState(0);
  const m = mock || { tools: [] };
  const tools = m.tools || [];
  const setTools = (next) => onChange({ ...m, tools: next });
  const setTool = (i, tool) => setTools(tools.map((x, j) => (j === i ? tool : x)));
  const addTool = () => {
    let n = tools.length + 1;
    while (tools.some((x) => x.name === 'tool_' + n)) n += 1;
    setTools([...tools, { name: 'tool_' + n, description: '', inputSchema: { type: 'object', properties: {}, required: [] },
      responses: [], default: { result: {} } }]);
    setOpen(tools.length);
  };
  return html`<div className="mock-ed">
    <div className="help">${t('mockHelp', { file: 'mcp_mocks/' + (name || '<이름>') + '.json' })}</div>
    ${tools.map((tool, i) => html`<div key=${i} className=${'mock-tool' + (open === i ? ' open' : '')}>
      <div className="mock-head" onClick=${() => setOpen(open === i ? -1 : i)}>
        <span>${open === i ? '▾' : '▸'}</span> <b>${tool.name}</b>
        <small>${tool.description || ''}</small>
        <small>${t('mockCounts', { a: Object.keys((tool.inputSchema || {}).properties || {}).length, r: (tool.responses || []).length })}</small>
        <button className="danger mini" onClick=${(e) => { e.stopPropagation(); if (window.confirm(t('mockToolDelete', { name: tool.name }))) setTools(tools.filter((_, j) => j !== i)); }}>✕</button>
      </div>
      ${open === i && html`<${MockToolForm} tool=${tool} onChange=${(x) => setTool(i, x)} />`}
    </div>`)}
    <button onClick=${addTool} style=${{ marginTop: 6 }}>${t('mockAddTool')}</button>
  </div>`;
}

function MockToolForm({ tool, onChange }) {
  const { t } = useContext(LangCtx);
  const schema = tool.inputSchema || { type: 'object', properties: {} };
  const props = schema.properties || {};
  const req = schema.required || [];
  const names = Object.keys(props);
  const set = (k, v) => onChange({ ...tool, [k]: v });
  const setSchema = (p, r) => set('inputSchema', { ...schema, type: 'object', properties: p, required: r });
  const renameInput = (old, nw) => {
    nw = nw.trim();
    if (!nw || nw === old || props[nw]) return;
    const p = Object.fromEntries(Object.entries(props).map(([k, v]) => [k === old ? nw : k, v]));
    const responses = (tool.responses || []).map((r) => ({ ...r, when: Object.fromEntries(Object.entries(r.when || {}).map(([k, v]) => [k === old ? nw : k, v])) }));
    onChange({ ...tool, inputSchema: { ...schema, properties: p, required: req.map((x) => (x === old ? nw : x)) }, responses });
  };
  const addInput = () => {
    let n = names.length + 1;
    while (props['arg' + n]) n += 1;
    setSchema({ ...props, ['arg' + n]: { type: 'string' } }, req);
  };
  const resps = tool.responses || [];
  const setResp = (i, r) => set('responses', resps.map((x, j) => (j === i ? r : x)));
  const moveResp = (i) => { if (i < 1) return; const a = [...resps]; [a[i - 1], a[i]] = [a[i], a[i - 1]]; set('responses', a); };
  const setWhen = (i, k, v) => {
    const when = { ...(resps[i].when || {}) };
    if (v === '') delete when[k]; else when[k] = v;
    setResp(i, { ...resps[i], when });
  };
  const dflt = tool.default || { result: {} };
  return html`<div className="mock-form">
    <div className="row">
      <div><label>${t('mockToolName')}</label>
        <input key=${'n' + tool.name} defaultValue=${tool.name} onBlur=${(e) => e.target.value.trim() && e.target.value !== tool.name && set('name', e.target.value.trim())} /></div>
      <div style=${{ flex: 'none', width: 110 }}><label>${t('mockDelay')}</label>
        <input type="number" min="0" max="30000" step="100" value=${tool.delay_ms || 0} onChange=${(e) => set('delay_ms', Math.max(0, Number(e.target.value) || 0))} /></div>
    </div>
    <label>${t('mockToolDesc')}</label>
    <input key=${'d' + tool.name} defaultValue=${tool.description || ''} onBlur=${(e) => e.target.value !== (tool.description || '') && set('description', e.target.value)} />
    <label>${t('mockInputs')}</label>
    ${names.length === 0 && html`<div className="help">${t('mockNoInputs')}</div>`}
    ${names.map((n) => html`<div key=${n} className="mock-input">
      <input key=${'i' + n} defaultValue=${n} onBlur=${(e) => renameInput(n, e.target.value)} />
      <select value=${(props[n] || {}).type || 'string'} onChange=${(e) => setSchema({ ...props, [n]: { ...props[n], type: e.target.value } }, req)}>
        ${MOCK_TYPES.map((x) => html`<option key=${x} value=${x}>${x}</option>`)}
      </select>
      <label className="chk"><input type="checkbox" checked=${req.includes(n)}
        onChange=${(e) => setSchema(props, e.target.checked ? [...req, n] : req.filter((x) => x !== n))} /> ${t('mcpRequired')}</label>
      <button className="mini" onClick=${() => {
        const p = { ...props }; delete p[n];
        onChange({ ...tool, inputSchema: { ...schema, properties: p, required: req.filter((x) => x !== n) },
          responses: resps.map((r) => { const w = { ...(r.when || {}) }; delete w[n]; return { ...r, when: w }; }) });
      }}>✕</button>
    </div>`)}
    <button className="mini-btn" onClick=${addInput}>${t('mockAddInput')}</button>
    <label>${t('mockResponses')}</label>
    <div className="help">${t('mockRespHelp')}</div>
    ${resps.map((r, i) => html`<div key=${i} className=${'mock-resp' + (r.is_error ? ' err' : '')}>
      <div className="mock-when">
        <b>${i + 1}.</b> ${t('mockWhen')}
        ${names.length === 0 ? html`<small>${t('mockAlways')}</small>` : names.map((n) => html`<span key=${n}>
          ${n} = <input key=${'w' + i + n + String((r.when || {})[n] ?? '')} defaultValue=${(r.when || {})[n] === undefined ? '' : (typeof r.when[n] === 'string' ? r.when[n] : JSON.stringify(r.when[n]))}
            placeholder=${t('mockAny')} onBlur=${(e) => setWhen(i, n, e.target.value)} /></span>`)}
      </div>
      <${JsonArea} value=${r.result} onChange=${(v) => setResp(i, { ...r, result: v })} placeholder=${t('mockResultPh')} />
      <div className="row mock-resp-tools">
        <label className="chk"><input type="checkbox" checked=${!!r.is_error} onChange=${(e) => setResp(i, { ...r, is_error: e.target.checked })} /> ${t('mockIsError')}</label>
        <button className="mini" disabled=${i === 0} onClick=${() => moveResp(i)} title=${t('mockUp')}>↑</button>
        <button className="mini" onClick=${() => set('responses', resps.filter((_, j) => j !== i))}>✕</button>
      </div>
    </div>`)}
    <button className="mini-btn" onClick=${() => set('responses', [...resps, { when: {}, result: {} }])}>${t('mockAddResp')}</button>
    <label>${t('mockDefault')}</label>
    <${JsonArea} value=${dflt.result} onChange=${(v) => set('default', { ...dflt, result: v })} placeholder=${t('mockResultPh')} />
    <label className="chk"><input type="checkbox" checked=${!!dflt.is_error} onChange=${(e) => set('default', { ...dflt, is_error: e.target.checked })} /> ${t('mockIsError')}</label>
  </div>`;
}

// MCP 노드의 도구 고르기 (15-1): 연결을 고르면 tools/list로 도구 목록을 받아 콤보로. 이름 옆에 설명.
// 도구를 고르면 tool과 그 inputSchema(tool_schema)를 같이 적는다 → 서버가 입력 포트를 만든다.
function McpToolPicker({ cfg, setConfig, mcpConns, onManage, ports }) {
  const { t } = useContext(LangCtx);
  const [tools, setTools] = useState(null);
  const [err, setErr] = useState(null);
  const conn = cfg.connection || '';
  const load = (refresh) => {
    if (!conn) { setTools([]); return; }
    setTools(null); setErr(null);
    api('/mcp/' + encodeURIComponent(conn) + '/tools' + (refresh ? '?refresh=true' : ''))
      .then((d) => setTools(d.tools)).catch((e) => { setErr(e.message); setTools([]); });
  };
  useEffect(() => { load(false); }, [conn]);
  const cur = (tools || []).find((x) => x.name === cfg.tool);
  const pickTool = (name) => {
    const tool = (tools || []).find((x) => x.name === name);
    setConfig({ ...cfg, tool: name, tool_schema: tool ? tool.inputSchema || {} : {} });
  };
  const ins = Object.entries((ports && ports.inputs) || {});
  return html`<div>
    <label>${t('mcpPick')}</label>
    <div className="row">
      <select value=${conn} onChange=${(e) => setConfig({ ...cfg, connection: e.target.value })}>
        <option value="">${t('choose')}</option>
        ${conn && !(mcpConns || []).some((c) => c.name === conn) && html`<option value=${conn}>${t('connMissing', { name: conn })}</option>`}
        ${(mcpConns || []).map((c) => html`<option key=${c.name} value=${c.name}>${c.name}</option>`)}
      </select>
      <button style=${{ flex: 'none' }} onClick=${onManage}>${t('connManage')}</button>
    </div>
    <label>${t('mcpTool')}</label>
    <select value=${cfg.tool || ''} onChange=${(e) => pickTool(e.target.value)} disabled=${tools === null}>
      <option value="">${tools === null ? t('mcpLoading') : t('mcpToolPick')}</option>
      ${cfg.tool && tools && !cur && html`<option value=${cfg.tool}>${t('mcpToolMissing', { name: cfg.tool })}</option>`}
      ${(tools || []).map((x) => html`<option key=${x.name} value=${x.name} title=${x.description}>
        ${x.name}${x.description ? ' — ' + (x.description.length > 48 ? x.description.slice(0, 47) + '…' : x.description) : ''}</option>`)}
    </select>
    ${cur && cur.description && html`<div className="help">${cur.description}</div>`}
    ${err && html`<div className="errs"><li>${err}</li></div>`}
    <div style=${{ marginTop: 4 }}><button onClick=${() => load(true)} disabled=${!conn}>${t('mcpRefresh')}</button></div>
    ${cfg.tool && html`<div className="mcp-args">
      <label>${t('mcpArgs')}</label>
      ${ins.length === 0 ? html`<div className="help">${t('mcpNoArgs')}</div>` : html`<div className="kv">
        ${ins.map(([n, p]) => html`<${React.Fragment} key=${n}><b>${n}${p.required ? ' *' : ''}</b>
          <span className="help">${p.type}${p.required ? ' · ' + t('mcpRequired') : ''}${p.default !== undefined ? ' · = ' + JSON.stringify(p.default) : ''}${p.description ? ' · ' + p.description : ''}</span><//>`)}
      </div>`}
    </div>`}
  </div>`;
}

// 에이전트 노드 설정 (15-3): LLM 연결, 목표, MCP 연결, 쓸 도구(직접 고름)와 실행 전 확인할 도구, 상한.
// 에이전트의 MCP 연결 하나에서 도구 고르기. 기본 연결의 도구는 이름만, 다른 연결의 도구는 '연결/도구'로 적는다 (15-5)
function AgentToolGroup({ conn, prefixed, known, cfg, setConfig, onRemove }) {
  const { t } = useContext(LangCtx);
  const [tools, setTools] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    if (!conn) { setTools([]); return; }
    setTools(null); setErr(null);
    api('/mcp/' + encodeURIComponent(conn) + '/tools').then((d) => setTools(d.tools)).catch((e) => { setErr(e.message); setTools([]); });
  }, [conn]);
  const entry = (n) => (prefixed ? conn + '/' + n : n);
  const chosen = cfg.tools || [];
  const confirm = cfg.confirm_tools || [];
  const isPrefixed = (e) => String(e).includes('/') && (known || []).includes(String(e).split('/')[0]);
  const mine = chosen.filter((e) => (prefixed ? String(e).startsWith(conn + '/') : !isPrefixed(e))).map((e) => (prefixed ? e.slice(conn.length + 1) : e));
  const toggle = (key, name, on) => {
    const e = entry(name);
    const list = (cfg[key] || []).filter((x) => x !== e);
    const next = { ...cfg, [key]: on ? [...list, e] : list };
    if (key === 'tools' && !on) next.confirm_tools = (cfg.confirm_tools || []).filter((x) => x !== e);
    setConfig(next);
  };
  const names = [...new Set([...(tools || []).map((x) => x.name), ...mine])];
  return html`<div className="agent-group">
    ${prefixed && html`<div className="agent-group-head"><b>${conn}</b>
      <button className="mini" onClick=${onRemove} title=${t('agentConnRemove')}>✕</button></div>`}
    ${err && html`<div className="help" style=${{ color: '#b45309' }}>🔌 ${err}</div>`}
    ${tools === null ? html`<div className="help">${t('mcpLoading')}</div>` : html`<div className="agent-tools">
      ${names.map((n) => {
        const info = (tools || []).find((x) => x.name === n);
        const on = chosen.includes(entry(n));
        return html`<div key=${n} className=${'agent-tool' + (info ? '' : ' gone')} title=${(info && info.description) || t('mcpToolMissing', { name: n })}>
          <label><input type="checkbox" checked=${on} onChange=${(e) => toggle('tools', n, e.target.checked)} /> <b>${n}</b></label>
          <label className=${'confirm' + (on ? '' : ' off')}><input type="checkbox" disabled=${!on} checked=${confirm.includes(entry(n))}
            onChange=${(e) => toggle('confirm_tools', n, e.target.checked)} /> ${t('agentConfirm')}</label>
          ${info && info.description && html`<small>${info.description}</small>`}
        </div>`;
      })}
    </div>`}
  </div>`;
}

function AgentSettings({ nodeId, cfg, setConfig, llmConns, onManageLlm, mcpConns, onManageMcp }) {
  const { t } = useContext(LangCtx);
  const conn = cfg.connection || '';
  const known = (mcpConns || []).map((c) => c.name);
  const used = [...new Set((cfg.tools || []).map((e) => String(e)).filter((e) => e.includes('/') && known.includes(e.split('/')[0]))
    .map((e) => e.split('/')[0]))].filter((c) => c !== conn);
  const [added, setAdded] = useState([]);
  const extra = [...used, ...added.filter((c) => !used.includes(c) && c !== conn)];
  const removeConn = (c) => {
    setAdded(added.filter((x) => x !== c));
    setConfig({ ...cfg, tools: (cfg.tools || []).filter((e) => !String(e).startsWith(c + '/')),
      confirm_tools: (cfg.confirm_tools || []).filter((e) => !String(e).startsWith(c + '/')) });
  };
  const keepPrefixed = (list) => (list || []).filter((e) => String(e).includes('/') && known.includes(String(e).split('/')[0]));
  const provider = cfg.provider || 'fake';
  return html`<div>
    <div className="help agent-warn">${t('agentWarn')}</div>
    <label>${t('llmProvider')}</label>
    <div className="row">
      <select value=${provider} onChange=${(e) => setConfig({ ...cfg, provider: e.target.value })}>
        <option value="fake">${t('llmFake')}</option>
        ${(llmConns || []).map((c) => html`<option key=${c.name} value=${c.name}>${c.name}${c.model ? ' · ' + c.model : ''}</option>`)}
      </select>
      <button style=${{ flex: 'none' }} onClick=${onManageLlm}>${t('connManage')}</button>
    </div>
    <label>${t('agentGoal')}</label>
    <textarea key=${nodeId + ':goal'} rows="3" defaultValue=${cfg.goal || ''}
      onBlur=${(e) => e.target.value !== (cfg.goal || '') && setConfig({ ...cfg, goal: e.target.value })} />
    <label>${t('mcpPick')}</label>
    <div className="row">
      <select value=${conn} onChange=${(e) => setConfig({ ...cfg, connection: e.target.value,
        tools: keepPrefixed(cfg.tools), confirm_tools: keepPrefixed(cfg.confirm_tools) })}>
        <option value="">${t('choose')}</option>
        ${(mcpConns || []).map((c) => html`<option key=${c.name} value=${c.name}>${c.name}</option>`)}
      </select>
      <button style=${{ flex: 'none' }} onClick=${onManageMcp}>${t('connManage')}</button>
    </div>
    <label>${t('agentTools')}</label>
    <${AgentToolGroup} key=${'main:' + conn} conn=${conn} prefixed=${false} known=${known} cfg=${cfg} setConfig=${setConfig} />
    ${extra.map((c) => html`<${AgentToolGroup} key=${'x:' + c} conn=${c} prefixed=${true} known=${known} cfg=${cfg} setConfig=${setConfig} onRemove=${() => removeConn(c)} />`)}
    ${known.filter((c) => c !== conn && !extra.includes(c)).length > 0 && html`<select value="" className="agent-add-conn"
        onChange=${(e) => e.target.value && setAdded([...added, e.target.value])}>
      <option value="">${t('agentAddConn')}</option>
      ${known.filter((c) => c !== conn && !extra.includes(c)).map((c) => html`<option key=${c} value=${c}>${c}</option>`)}
    </select>`}
    <div className="row">
      <div><label>${t('agentSteps')}</label>
        <input type="number" min="1" max="20" value=${cfg.max_steps ?? 5} onChange=${(e) => setConfig({ ...cfg, max_steps: Number(e.target.value) || 5 })} /></div>
      <div><label>${t('agentTime')}</label>
        <input type="number" min="1" value=${cfg.time_limit ?? 120} onChange=${(e) => setConfig({ ...cfg, time_limit: Number(e.target.value) || 120 })} /></div>
    </div>
  </div>`;
}

// 실행 기록에서 에이전트가 부른 도구 순서 (15-3)
function AgentSteps({ steps }) {
  const { t } = useContext(LangCtx);
  if (!steps || !steps.length) return null;
  return html`<div className="agent-steps"><label>${t('agentStepsLog', { n: steps.length })}</label>
    <ol>${steps.map((s, i) => html`<li key=${i} className=${s.status === 'ok' ? '' : 'bad'}>
      <b>${s.tool}</b> <span className="badge">${s.status}</span>${s.elapsed_ms != null ? html` <small>${s.elapsed_ms} ms</small>` : ''}
      <div><small>${t('input')}: ${JSON.stringify(s.arguments)}</small></div>
      <div><small>${t('output')}: ${typeof s.result === 'string' ? s.result : JSON.stringify(s.result)}</small></div>
    </li>`)}</ol></div>`;
}

// LLM 연결 관리 (15-2): OpenAI 호환 API를 이름으로. 키 값은 keys에, llm에는 키 이름만.
function LlmDialog({ data, onClose, onChanged, initial }) {
  const { t } = useContext(LangCtx);
  const conns = data.connections || [];
  const [form, setForm] = useState(null);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const pick = (c) => {
    setResult(null); setErr(null);
    setForm(c ? { ...c, old_name: c.name, key_value: '' }
      : { name: '', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', key_value: '', isNew: true });
  };
  useEffect(() => { if (!form) pick(conns.find((c) => c.name === initial) || conns[0] || null); }, []);
  if (!form) return null;
  const set = (k, v) => setForm({ ...form, [k]: v });
  const body = () => { const { has_key, isNew, api_key, ...rest } = form; return rest; };
  const test = async () => {
    setBusy(true); setResult(null); setErr(null);
    try { setResult(await api('/llm/test', { method: 'POST', body: body() })); } catch (e) { setErr(e.message); }
    setBusy(false);
  };
  const save = async () => {
    setErr(null);
    if (!form.name) { setErr(t('connNameNeeded')); return; }
    try {
      const saved = await api('/llm/' + encodeURIComponent(form.name), { method: 'PUT', body: body() });
      await onChanged();
      pick(saved);
    } catch (e) { setErr(e.message); }
  };
  const remove = async () => {
    if (!window.confirm(t('connDeleteAsk', { name: form.old_name }))) return;
    try {
      await api('/llm/' + encodeURIComponent(form.old_name), { method: 'DELETE' });
      const next = await onChanged();
      pick(((next && next.connections) || []).find((c) => c.name !== form.old_name) || null);
    } catch (e) { setErr(e.message); }
  };
  return html`<div className="modal-bg" onClick=${onClose}>
    <div className="modal conn-modal" onClick=${(e) => e.stopPropagation()}>
      <h3 style=${{ marginTop: 0 }}>${t('llmTitle')}</h3>
      <div className="conn-body">
        <div className="conn-list">
          <div className="conn-item" title=${t('llmFake')} style=${{ cursor: 'default', opacity: 0.7 }}><b>fake</b><small>${t('llmFake')}</small></div>
          ${conns.map((c) => html`<div key=${c.name} className=${'conn-item' + (form.old_name === c.name ? ' on' : '')} onClick=${() => pick(c)}>
            <b>${c.name}</b><small>${c.model || ''} · ${c.base_url}</small>
          </div>`)}
          <button onClick=${() => pick(null)} style=${{ marginTop: 6, width: '100%' }}>${t('connNew')}</button>
        </div>
        <div className="conn-form">
          <label>${t('connName')}</label>
          <input value=${form.name || ''} onChange=${(e) => set('name', e.target.value)} placeholder="deepseek" />
          <label>${t('llmBase')}</label>
          <input value=${form.base_url || ''} onChange=${(e) => set('base_url', e.target.value)} placeholder="https://…/v1" />
          <div className="conn-fields">
            <div><label>${t('llmModel')}</label>
              <input value=${form.model || ''} onChange=${(e) => set('model', e.target.value)} placeholder="deepseek-chat" /></div>
            <div><label>${t('llmKey')}</label>
              <input type="password" autoComplete="new-password" value=${form.key_value || ''} onChange=${(e) => set('key_value', e.target.value)}
                     placeholder=${form.has_key ? t('llmKeyKeep') : ''} /></div>
          </div>
          ${result && html`<div className=${'conn-result ' + (result.ok ? 'ok' : 'bad')}>
            <b>${result.ok ? t('connOk') : t('connFail', { step: result.failed_step })}</b> <small>${result.elapsed_ms} ms</small>
            ${result.steps.map((s, i) => html`<div key=${i} className="conn-step"><span>${s.ok ? '✔' : '✘'} ${s.step}</span> ${s.message}</div>`)}
          </div>`}
          ${err && html`<div className="errs"><li>${err}</li></div>`}
          <div className="row" style=${{ marginTop: 12 }}>
            <button onClick=${test} disabled=${busy}>${busy ? t('connTesting') : t('connTest')}</button>
            <button className="primary" onClick=${save}>${t('save')}</button>
            ${!form.isNew && html`<button className="danger" onClick=${remove}>${t('delete')}</button>`}
          </div>
          <div className="help" style=${{ marginTop: 8 }}>${t('llmHelp')}</div>
        </div>
      </div>
      <div className="row" style=${{ marginTop: 10, justifyContent: 'flex-end' }}>
        <button style=${{ flex: 'none' }} onClick=${onClose}>${t('close')}</button>
      </div>
    </div>
  </div>`;
}

// llm 노드 설정 (15-2): 연결 고르기, 프롬프트 틀 고르기(시스템 프롬프트·프롬프트 채움), 틀마다 필요한 칸.
function LlmSettings({ nodeId, cfg, types, setConfig, llmConns, onManage, ports }) {
  const { lang, t } = useContext(LangCtx);
  const tpls = (types.llm && types.llm.templates) || {};
  const tpl = cfg.template || 'custom';
  const pickTemplate = (k) => {
    const x = tpls[k] || { system: '', prompt: '{text}' };
    setConfig({ ...cfg, template: k, system: x.system, prompt: x.prompt });
  };
  const exits = (ports && ports.exits) || [];
  const linesOf = (v) => (Array.isArray(v) ? v.join('\n') : '');
  const fieldsOf = (v) => Object.entries(v || {}).map(([k, d]) => (d ? `${k}: ${d}` : k)).join('\n');
  const parseFields = (s) => Object.fromEntries(s.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
    const i = l.indexOf(':');
    return i < 0 ? [l, ''] : [l.slice(0, i).trim(), l.slice(i + 1).trim()];
  }));
  const provider = cfg.provider || 'fake';
  return html`<div>
    <label>${t('llmProvider')}</label>
    <div className="row">
      <select value=${provider} onChange=${(e) => setConfig({ ...cfg, provider: e.target.value })}>
        <option value="fake">${t('llmFake')}</option>
        ${provider !== 'fake' && !(llmConns || []).some((c) => c.name === provider) && html`<option value=${provider}>${t('connMissing', { name: provider })}</option>`}
        ${(llmConns || []).map((c) => html`<option key=${c.name} value=${c.name}>${c.name}${c.model ? ' · ' + c.model : ''}</option>`)}
      </select>
      <button style=${{ flex: 'none' }} onClick=${onManage}>${t('connManage')}</button>
    </div>
    <label>${t('llmTemplate')}</label>
    <select value=${tpl} onChange=${(e) => pickTemplate(e.target.value)}>
      ${Object.entries(tpls).map(([k, x]) => html`<option key=${k} value=${k}>${txt(x.label, lang) || k}</option>`)}
    </select>
    <div className="help">${t('llmTemplateHelp')}${exits.length ? ' · ' + t('llmExits', { exits: exits.join(', ') }) : ''}</div>
    ${tpl === 'judge' && html`<div><label>${t('llmCondition')}</label>
      <textarea key=${nodeId + ':cond'} rows="2" defaultValue=${cfg.condition || ''}
        onBlur=${(e) => e.target.value !== (cfg.condition || '') && setConfig({ ...cfg, condition: e.target.value })} /></div>`}
    ${tpl === 'classify' && html`<div><label>${t('llmLabels')}</label>
      <textarea key=${nodeId + ':labels'} rows="3" defaultValue=${linesOf(cfg.labels)}
        onBlur=${(e) => { const v = e.target.value.split('\n').map((s) => s.trim()).filter(Boolean);
          if (JSON.stringify(v) !== JSON.stringify(cfg.labels || [])) setConfig({ ...cfg, labels: v }); }} /></div>`}
    ${tpl === 'extract' && html`<div><label>${t('llmFields')}</label>
      <textarea key=${nodeId + ':fields'} rows="3" defaultValue=${fieldsOf(cfg.fields)}
        onBlur=${(e) => { const v = parseFields(e.target.value);
          if (JSON.stringify(v) !== JSON.stringify(cfg.fields || {})) setConfig({ ...cfg, fields: v }); }} /></div>`}
    ${tpl === 'summarize' && html`<div><label>${t('llmMaxSent')}</label>
      <input type="number" min="1" value=${cfg.max_sentences || 3} onChange=${(e) => setConfig({ ...cfg, max_sentences: Number(e.target.value) || 3 })} /></div>`}
    <label>${t('llmSystem')}</label>
    <textarea key=${nodeId + ':sys:' + tpl} rows="3" defaultValue=${cfg.system || ''}
      placeholder=${(tpls[tpl] || {}).system || ''}
      onBlur=${(e) => e.target.value !== (cfg.system || '') && setConfig({ ...cfg, system: e.target.value })} />
    <label>${t('llmPrompt')}</label>
    <textarea key=${nodeId + ':prompt:' + tpl} rows="2" defaultValue=${cfg.prompt || ''}
      placeholder=${(tpls[tpl] || {}).prompt || ''}
      onBlur=${(e) => e.target.value !== (cfg.prompt || '') && setConfig({ ...cfg, prompt: e.target.value })} />
  </div>`;
}

function ConnDialog({ data, onClose, onChanged, initial }) {
  const { t } = useContext(LangCtx);
  const kinds = Object.fromEntries((data.kinds || []).map((k) => [k.kind, k]));
  const conns = data.connections || [];
  const [form, setForm] = useState(null);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const pick = (c) => {
    setResult(null); setErr(null);
    setForm(c ? { ...c, old_name: c.name, password: '', optionsText: optsText(c.options) }
      : { name: '', kind: 'sqlite', path: 'data/new.db', password: '', optionsText: '', isNew: true });
  };
  useEffect(() => { if (!form) pick(conns.find((c) => c.name === initial) || conns[0] || null); }, []);
  if (!form) return null;
  const kind = kinds[form.kind];
  const set = (k, v) => setForm({ ...form, [k]: v });
  const body = () => {
    const { optionsText, has_password, isNew, error, ...rest } = form;
    return { ...rest, options: optsParse(optionsText) };
  };
  const test = async () => {
    setBusy(true); setResult(null); setErr(null);
    try { setResult(await api('/connections/test', { method: 'POST', body: body() })); }
    catch (e) { setErr(e.message); }
    setBusy(false);
  };
  const save = async () => {
    setErr(null);
    if (!form.name) { setErr(t('connNameNeeded')); return; }
    try {
      const saved = await api('/connections/' + encodeURIComponent(form.name), { method: 'PUT', body: body() });
      await onChanged();
      pick(saved);
    } catch (e) { setErr(e.message); }
  };
  const remove = async () => {
    if (!window.confirm(t('connDeleteAsk', { name: form.old_name }))) return;
    try {
      await api('/connections/' + encodeURIComponent(form.old_name), { method: 'DELETE' });
      const next = await onChanged();
      pick(((next && next.connections) || []).find((c) => c.name !== form.old_name) || null);
    } catch (e) { setErr(e.message); }
  };
  const field = (f) => {
    const label = f === 'database' && kind && kind.database_label ? kind.database_label : t('conn_' + f);
    if (f === 'password') {
      return html`<div key=${f}><label>${label}</label>
        <input type="password" autoComplete="new-password" value=${form.password || ''} onChange=${(e) => set('password', e.target.value)}
               placeholder=${form.has_password ? t('connPwKeep') : ''} /></div>`;
    }
    return html`<div key=${f}><label>${label}</label>
      <input value=${form[f] ?? ''} onChange=${(e) => set(f, e.target.value)}
             placeholder=${f === 'port' && kind && kind.default_port ? String(kind.default_port) : ''} /></div>`;
  };
  return html`<div className="modal-bg" onClick=${onClose}>
    <div className="modal conn-modal" onClick=${(e) => e.stopPropagation()}>
      <h3 style=${{ marginTop: 0 }}>${t('connTitle')}</h3>
      <div className="conn-body">
        <div className="conn-list">
          ${conns.map((c) => html`<div key=${c.name} className=${'conn-item' + (form.old_name === c.name ? ' on' : '')} onClick=${() => pick(c)}>
            <b>${c.name}</b><small>${(kinds[c.kind] && kinds[c.kind].label) || (c.kind === 'url' ? 'URL' : c.kind)}</small>
          </div>`)}
          <button onClick=${() => pick(null)} style=${{ marginTop: 6, width: '100%' }}>${t('connNew')}</button>
        </div>
        <div className="conn-form">
          <label>${t('connName')}</label>
          <input value=${form.name || ''} onChange=${(e) => set('name', e.target.value)} placeholder="Sales_MySQL" />
          <label>${t('connKind')}</label>
          <select value=${form.kind} onChange=${(e) => set('kind', e.target.value)}>
            ${form.kind === 'url' && html`<option value="url">${t('connUrlKind')}</option>`}
            ${(data.kinds || []).map((k) => html`<option key=${k.kind} value=${k.kind}>${k.label}${k.installed ? '' : ' — ' + t('connNoDriver')}</option>`)}
          </select>
          ${kind && html`<div className="help">${t('connDriver', { d: kind.driver })}${kind.installed ? '' : ' · ' + t('connInstall', { p: kind.pip })}</div>`}
          ${form.kind === 'url'
            ? html`<div><label>URL</label><input value=${form.url || ''} onChange=${(e) => set('url', e.target.value)} />
                <div className="help">${t('connUrlHelp')}</div></div>`
            : html`<div className="conn-fields">${(kind ? kind.fields : []).map(field)}</div>`}
          ${form.kind !== 'url' && form.kind !== 'sqlite' && html`<div>
            <label>${t('connOptions')}</label>
            <textarea rows="2" value=${form.optionsText} onChange=${(e) => set('optionsText', e.target.value)}
                      placeholder=${form.kind === 'mssql' ? 'driver=ODBC Driver 17 for SQL Server' : 'key=value'} />
          </div>`}
          ${result && html`<div className=${'conn-result ' + (result.ok ? 'ok' : 'bad')}>
            <b>${result.ok ? t('connOk') : t('connFail', { step: result.failed_step })}</b> <small>${result.elapsed_ms} ms</small>
            ${result.steps.map((s, i) => html`<div key=${i} className="conn-step"><span>${s.ok ? '✔' : '✘'} ${s.step}</span> ${s.message}</div>`)}
          </div>`}
          ${err && html`<div className="errs"><li>${err}</li></div>`}
          <div className="row" style=${{ marginTop: 12 }}>
            <button onClick=${test} disabled=${busy}>${busy ? t('connTesting') : t('connTest')}</button>
            <button className="primary" onClick=${save}>${t('save')}</button>
            ${!form.isNew && html`<button className="danger" onClick=${remove}>${t('delete')}</button>`}
          </div>
          <div className="help" style=${{ marginTop: 8 }}>${t('connHelp')}</div>
        </div>
      </div>
      <div className="row" style=${{ marginTop: 10, justifyContent: 'flex-end' }}>
        <button style=${{ flex: 'none' }} onClick=${onClose}>${t('close')}</button>
      </div>
    </div>
  </div>`;
}

// ------------------------------------------------------------------ 패널 접기
// 접힘 상태는 브라우저(localStorage)에 기억해 다음에 열 때도 유지한다.
function usePanelState(key) {
  const [open, setOpen] = useState(() => localStorage.getItem(key) !== '0');
  const set = useCallback((v) => {
    setOpen((cur) => {
      const next = typeof v === 'function' ? v(cur) : v;
      localStorage.setItem(key, next ? '1' : '0');
      return next;
    });
  }, [key]);
  return [open, set];
}

// 좌우 영역 너비 (13-11). 사람마다 편한 크기가 다르므로 파이프라인 파일이 아니라 브라우저에 기억한다.
const PANE = { left: { min: 160, max: 400, def: 220 }, right: { min: 240, max: 600, def: 320 } };
const CANVAS_MIN = 300; // 그림판은 늘 이만큼 남긴다
const BAR_W = 38; // 접힌 영역 막대 너비
const clampW = (side, w) => Math.round(Math.min(PANE[side].max, Math.max(PANE[side].min, w)));

function usePaneWidths() {
  const [w, setW] = useState(() => {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem('nodeflow.paneW') || '{}') || {}; } catch (e) { saved = {}; }
    return {
      left: clampW('left', Number(saved.left) || PANE.left.def),
      right: clampW('right', Number(saved.right) || PANE.right.def),
    };
  });
  const save = useCallback((next) => {
    setW(next);
    localStorage.setItem('nodeflow.paneW', JSON.stringify(next));
  }, []);
  return [w, setW, save];
}

// 영역 사이 경계선. 끌면 너비가 바뀌고, 두 번 누르면 기본 너비로.
function Splitter({ side, onDown, onReset }) {
  const { t } = useContext(LangCtx);
  return html`<div className=${'splitter splitter-' + side} title=${t('splitTip')}
    onPointerDown=${(e) => onDown(side, e)} onDoubleClick=${() => onReset(side)}></div>`;
}

function CollapsedBar({ side, label, onOpen }) {
  const { t } = useContext(LangCtx);
  return html`<div className=${'collapsed-bar pane-' + side + '-bar'} onClick=${onOpen} title=${label + ' ' + t('open')}>
    <span className="arrow">${side === 'left' ? '▶' : '◀'}</span>
    <span className="vlabel">${label}</span>
  </div>`;
}

// ------------------------------------------------------------------ 본체
function Editor({ lang, setLang, dev, setDev }) {
  const flow = useReactFlow();
  const t = useMemo(() => makeT(lang), [lang]);
  const [typeList, setTypeList] = useState([]);
  const [files, setFiles] = useState([]);
  const [stack, setStack] = useState([]); // [{file, prefix, label, readonly}] 안쪽으로 들어간 층
  const [meta, setMeta] = useState(null);
  const [nodes, setNodes, onNodesChangeRaw] = useNodesState([]);
  const [edges, setEdges, onEdgesChangeRaw] = useEdgesState([]);
  const [report, setReport] = useState(null);
  const [dirty, setDirty] = useState(false);
  const [sel, setSel] = useState(null);
  const [run, setRun] = useState(null);
  const [runs, setRuns] = useState([]);
  const [tab, setTab] = useState('nodes');
  const [subflows, setSubflows] = useState({ common: [], mine: [] }); // 서브플로우 탭 (13-12)
  const [connData, setConnData] = useState({ kinds: [], connections: [] }); // DB 연결 (13-13)
  const [connOpen, setConnOpen] = useState(false);
  const [mcpData, setMcpData] = useState({ connections: [], auths: [] }); // MCP 연결 (15-1)
  const [mcpOpen, setMcpOpen] = useState(false);
  const [llmData, setLlmData] = useState({ connections: [] }); // LLM 연결 (15-2)
  const [llmOpen, setLlmOpen] = useState(false);
  const [dialog, setDialog] = useState(false);
  const [popup, setPopup] = useState(false);
  const [seenMsgs, setSeenMsgs] = useState(0);
  const [toast, setToast] = useState(null);
  const [leftOpen, setLeftOpen] = usePanelState('nodeflow.leftOpen');
  const [rightOpen, setRightOpen] = usePanelState('nodeflow.rightOpen');
  // 좌우 영역 너비 조절 (13-11). 보기만 바꾸므로 되돌리기 이력에 넣지 않는다.
  const [paneW, setPaneW, savePaneW] = usePaneWidths();
  const [resizing, setResizing] = useState(null);
  const bodyRef = useRef(null);
  const paneRef = useRef({});
  paneRef.current = { paneW, leftOpen, rightOpen };
  const bodyWidth = () => (bodyRef.current ? bodyRef.current.clientWidth : window.innerWidth);
  const startResize = (side, e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const startX = e.clientX;
    const startW = paneRef.current.paneW[side];
    const other = side === 'left' ? 'right' : 'left';
    let cur = { ...paneRef.current.paneW };
    const move = (ev) => {
      const d = ev.clientX - startX;
      const raw = side === 'left' ? startW + d : startW - d;
      if (raw < PANE[side].min - 40) { // 최소 너비보다 더 줄이려 하면 그 영역을 접는다 (펴면 끌기 전 너비로)
        stop();
        savePaneW({ ...cur, [side]: startW });
        (side === 'left' ? setLeftOpen : setRightOpen)(false);
        return;
      }
      const otherOpen = other === 'left' ? paneRef.current.leftOpen : paneRef.current.rightOpen;
      const room = bodyWidth() - (otherOpen ? cur[other] : BAR_W) - CANVAS_MIN;
      cur = { ...cur, [side]: Math.round(Math.max(PANE[side].min, Math.min(PANE[side].max, room, raw))) };
      setPaneW(cur);
    };
    const stop = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      setResizing(null);
    };
    const up = () => { stop(); savePaneW(cur); };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    setResizing(side);
  };
  const resetPane = (side) => savePaneW({ ...paneRef.current.paneW, [side]: PANE[side].def });
  // 창이 좁아져 그림판이 최소 너비보다 작아지면 오른쪽 설정 창부터 접는다
  useEffect(() => {
    const fit = () => {
      const { paneW: w, leftOpen: lo, rightOpen: ro } = paneRef.current;
      const total = bodyWidth();
      const L = lo ? w.left : BAR_W;
      if (total - L - (ro ? w.right : BAR_W) >= CANVAS_MIN) return;
      if (ro) {
        setRightOpen(false);
        if (total - L - BAR_W >= CANVAS_MIN) return;
      }
      if (lo) setLeftOpen(false);
    };
    fit();
    window.addEventListener('resize', fit);
    return () => window.removeEventListener('resize', fit);
  }, []);
  // 연결선 곡선/직선: 보기 설정이라 파이프라인 파일이 아니라 브라우저에 기억한다
  const [edgeType, setEdgeTypeRaw] = useState(() => (localStorage.getItem('nodeflow.edgeType') === 'straight' ? 'straight' : 'default'));
  const setEdgeType = (v) => { localStorage.setItem('nodeflow.edgeType', v); setEdgeTypeRaw(v); };
  const markDirty = useCallback(() => setDirty(true), []);
  // 선 위에 마우스를 올리면 그 선과 양 끝 노드를 강조한다 (14-2)
  const [hoverEdge, setHoverEdge] = useState(null);
  const hovered = hoverEdge ? edges.find((e) => e.id === hoverEdge) : null;
  // 검사 오류를 노드·선에 (14-3)
  const issues = useMemo(() => parseIssues(report, edges), [report, edges]);
  const issueCount = { errors: report ? (report.errors || []).length : 0, warnings: report ? (report.warnings || []).length : 0 };
  // 접힌 노드는 바꿔 둔 높이를 잠시 쓰지 않는다 (제목줄 높이만). 펴면 원래 높이로 돌아간다.
  const nodesView = useMemo(() => nodes.map((n) => {
    let v = n;
    if (n.data && n.data.spec && n.data.spec.collapsed && n.height) {
      const { height, ...rest } = n;
      v = rest;
    }
    const hl = hovered && (hovered.source === n.id || hovered.target === n.id);
    return hl ? { ...v, className: 'hl-node' } : v;
  }), [nodes, hovered]);
  // 직선 = 가로·세로 선만 써서 90도로 꺾어 잇는 선 (React Flow의 step)
  const rfEdgeType = edgeType === 'straight' ? 'step' : 'default';
  const edgesView = useMemo(() => edges.map((e) => {
    const extra = [issues.edges[e.id] ? 'edge-err' : '', e.id === hoverEdge ? 'hl' : ''].filter(Boolean).join(' ');
    return { ...e, type: rfEdgeType, className: extra ? [e.className, extra].filter(Boolean).join(' ') : e.className };
  }), [edges, rfEdgeType, issues, hoverEdge]);

  const types = useMemo(() => Object.fromEntries(typeList.map((x) => [x.type, x])), [typeList]);
  const level = stack[stack.length - 1];
  const prefix = level ? level.prefix : '';
  const readonly = !!(level && level.readonly);
  const statuses = useMemo(() => statusesFor(run, prefix), [run, prefix]);
  const langValue = useMemo(() => ({ lang, dev, t }), [lang, dev, t]);

  const notify = (msg, err = false) => {
    setToast({ msg, err });
    setTimeout(() => setToast(null), err ? 6000 : 2500);
  };
  const fail = (e) => notify(e.message + (e.errors && e.errors.length ? ' — ' + e.errors.slice(0, 3).join(' / ') : ''), true);

  const refreshSubflows = () => api('/subflows').then(setSubflows).catch(fail);
  // DB 연결 관리 (13-13)
  const refreshConns = () => api('/connections').then((d) => { setConnData(d); return d; }).catch(fail);
  // 연결 관리 창 열기: 이름을 주면 그 연결을 골라 연다 (15-5 비연결 노드 더블클릭). 단추 클릭이면 이벤트가 온다
  const which = (name) => (typeof name === 'string' && name ? name : true);
  const openConns = async (name) => { await refreshConns(); setConnOpen(which(name)); };
  useEffect(() => { refreshConns(); }, []);
  const refreshMcp = () => api('/mcp').then((d) => { setMcpData(d); return d; }).catch(fail);
  const openMcp = async (name) => { await refreshMcp(); setMcpOpen(which(name)); };
  useEffect(() => { refreshMcp(); }, []);
  const refreshLlm = () => api('/llm').then((d) => { setLlmData(d); return d; }).catch(fail);
  const openLlm = async (name) => { await refreshLlm(); setLlmOpen(which(name)); };
  const mcpKinds = useMemo(() => Object.fromEntries((mcpData.connections || []).map((c) => [c.name, c.kind])), [mcpData]);
  useEffect(() => { refreshLlm(); }, []);
  const refreshFiles = () => { refreshSubflows(); return api('/pipelines').then(setFiles).catch(fail); };
  const refreshRuns = () => api('/runs').then(setRuns).catch(fail);
  const refreshTypes = () => { refreshSubflows(); return api('/node-types').then(setTypeList).catch(fail); };

  // ---------------------------------------------------------------- 되돌리기·다시 하기 (13-9)
  // 작업마다 "바뀌기 직전 모습"(노드·선·파이프라인 설정)을 작업 이력에 쌓는다.
  // 되돌리면 지금 모습을 다시 하기 목록으로 옮기고 직전 모습을 펼친다. 실행(Run)은 대상이 아니다.
  // 층(서브플로우)마다 이력을 따로 두고, 다른 파이프라인을 열면 새로 시작한다.
  const stateRef = useRef({});
  stateRef.current = { nodes, edges, meta, dirty };
  const histRef = useRef({ undo: [], redo: [] }); // 지금 층의 이력
  const levelHist = useRef({}); // 다른 층에 두고 온 이력: "경로|파일" -> {undo, redo}
  const levelKeyRef = useRef('');
  const lastRec = useRef(null);
  const [, setHistTick] = useState(0);
  const bump = () => setHistTick((x) => x + 1);

  const snap = () => {
    const s = stateRef.current;
    return { nodes: (s.nodes || []).map(({ dragging, ...n }) => n), edges: s.edges || [], meta: s.meta };
  };
  // merge: 같은 칸에 글자를 계속 칠 때처럼 이어지는 작업은 1.5초 안이면 하나로 친다
  const record = useCallback((key, vars = {}, merge = null) => {
    const h = histRef.current;
    const now = Date.now();
    const last = lastRec.current;
    if (merge && last && last.merge === merge && now - last.at < 1500 && h.undo.length) { last.at = now; return; }
    h.undo.push({ key, vars, before: snap() });
    if (h.undo.length > HISTORY_MAX) h.undo.shift();
    h.redo = []; // 되돌린 뒤 새 작업을 하면 다시 하기 목록은 비운다
    lastRec.current = { merge, at: now };
    bump();
  }, []);
  const histLabel = (e) => t(e.vars && e.vars.n > 1 ? 'h_' + e.key + 'N' : 'h_' + e.key, e.vars || {});
  const applySnap = (s) => {
    // 접기·펴기는 되돌리기 대상이 아니므로(13-10) 지금 접힘 상태를 그대로 둔다
    const fold = Object.fromEntries(stateRef.current.nodes
      .filter((n) => n.type === 'nf').map((n) => [n.id, !!n.data.spec.collapsed]));
    const ns = s.nodes.map((n) => (n.type === 'nf' && n.id in fold && !!n.data.spec.collapsed !== fold[n.id]
      ? { ...n, data: { ...n.data, spec: withFold(n.data.spec, fold[n.id]) } } : n));
    setNodes(ns); setEdges(s.edges); setMeta(s.meta); setDirty(true); setSel(null);
  };

  // 노드 접기·펴기 (13-10). 하나씩은 노드에 붙은 ▸/▾ 단추나 두 번 누르기로만, 위쪽 단추·단축키는 이 층 전체.
  const setFold = useCallback((ids, folded) => {
    setNodes((ns) => ns.map((n) => (n.type === 'nf' && ids.includes(n.id) && !!n.data.spec.collapsed !== folded
      ? { ...n, data: { ...n.data, spec: withFold(n.data.spec, folded) } } : n)));
    setDirty(true);
  }, []);
  const foldMany = (folded) => {
    const targets = stateRef.current.nodes
      .filter((n) => n.type === 'nf' && !!n.data.spec.collapsed !== folded).map((n) => n.id);
    if (!targets.length) { notify(t('foldNone')); return; }
    setFold(targets, folded);
    notify(t(folded ? 'foldedN' : 'unfoldedN', { n: targets.length }));
  };
  const step = (from, to, doneKey) => {
    const h = histRef.current;
    const e = h[from].pop();
    if (!e) return;
    if (animRef.current) animRef.current.finish(); // 정렬 중에 되돌리면 움직임을 먼저 끝낸다
    h[to].push({ ...e, before: snap() });
    applySnap(e.before);
    lastRec.current = null;
    bump();
    notify(t(doneKey, { what: histLabel(e) }));
  };
  const undo = () => step('undo', 'redo', 'undone');
  const redo = () => step('redo', 'undo', 'redone');
  const keysRef = useRef(null); // 키보드 처리기가 늘 최신 undo/redo를 부르도록
  keysRef.current = { undo, redo, foldMany };

  // 층을 옮길 때 이력 바꿔 끼우기. 저장 안 한 채 떠난 층의 이력은 버린다 (화면 내용도 버려지므로).
  const switchHistory = (newKey, keepLevels) => {
    const old = levelKeyRef.current;
    if (!keepLevels) levelHist.current = {};
    else if (old) {
      if (stateRef.current.dirty) delete levelHist.current[old];
      else levelHist.current[old] = histRef.current;
    }
    histRef.current = levelHist.current[newKey] || { undo: [], redo: [] };
    delete levelHist.current[newKey];
    levelKeyRef.current = newKey;
    lastRec.current = null;
    bump();
  };

  useEffect(() => {
    const onKey = (e) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      const el = e.target;
      // 글 칸 안에서는 브라우저의 글자 되돌리기를 그대로 쓴다
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable)) return;
      // 한글 입력 상태에서도 되도록 글자(key)가 아니라 자판 위치(code)로 본다
      // 전체(또는 고른 노드) 접기 Ctrl+Shift+[ / 펴기 Ctrl+Shift+]
      if (e.shiftKey && (e.code === 'BracketLeft' || e.code === 'BracketRight')) {
        e.preventDefault(); keysRef.current.foldMany(e.code === 'BracketLeft'); return;
      }
      if (e.code === 'KeyZ' && !e.shiftKey) { e.preventDefault(); keysRef.current.undo(); }
      else if (e.code === 'KeyY' || (e.code === 'KeyZ' && e.shiftKey)) { e.preventDefault(); keysRef.current.redo(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // 노드 이동: 끌기 시작할 때 모습을 잡아 두었다가, 놓았을 때 실제로 움직였으면 한 번으로 쌓는다
  const dragStart = useRef(null);
  const onDragStart = () => { dragStart.current = snap(); };
  const onDragStop = (moved) => {
    const before = dragStart.current;
    dragStart.current = null;
    if (!before || !moved || !moved.length) return;
    const was = Object.fromEntries(before.nodes.map((n) => [n.id, n.position]));
    const changed = moved.filter((n) => was[n.id] && (Math.abs(was[n.id].x - n.position.x) > 0.5 || Math.abs(was[n.id].y - n.position.y) > 0.5));
    if (!changed.length) return;
    const h = histRef.current;
    h.undo.push({ key: 'moveNodes', vars: { n: changed.length }, before });
    if (h.undo.length > HISTORY_MAX) h.undo.shift();
    h.redo = [];
    lastRec.current = null;
    bump();
    // 다른 노드 위에 놓았으면 살짝 밀어낸다. 같은 이동 작업이라 Ctrl+Z 한 번에 함께 돌아간다.
    const ids = changed.map((n) => n.id);
    setNodes((ns) => nudgeApart(ns, ids));
  };

  // 자동 정렬 (14-2). 한 번의 작업으로 이력에 쌓아 Ctrl+Z로 정렬 전 배치로 돌아간다.
  // 옵션: 방향(가로·세로, 마지막 고른 것을 기억), 고른 노드만(2개 이상 골랐을 때, 묶음의 왼쪽 위는 그대로),
  // 약 0.3초 부드럽게 이동, 끝나면 정렬된 노드가 다 보이게 화면 맞추기.
  const [layoutDir, setLayoutDir] = useStored('nodeflow.layoutDir', 'LR');
  const dirNow = LAYOUT_DIRS.includes(layoutDir) ? layoutDir : 'LR';
  const [arrangeMenu, setArrangeMenu] = useState(false);
  const arrangeBoxRef = useRef(null);
  useEffect(() => {
    if (!arrangeMenu) return undefined;
    const close = (e) => { if (arrangeBoxRef.current && !arrangeBoxRef.current.contains(e.target)) setArrangeMenu(false); };
    window.addEventListener('pointerdown', close);
    return () => window.removeEventListener('pointerdown', close);
  }, [arrangeMenu]);

  // 노드를 새 위치로 약 0.3초 동안 부드럽게 옮긴다. 화면이 그리기를 쉬어도(뒤쪽 탭 등) 끝 위치는 꼭 맞춘다.
  const animRef = useRef(null);
  const moveSmoothly = (pos, done) => {
    if (animRef.current) animRef.current.finish();
    const from = Object.fromEntries(stateRef.current.nodes.filter((n) => pos[n.id]).map((n) => [n.id, n.position]));
    const apply = (k) => setNodes((cur) => cur.map((n) => (pos[n.id] && from[n.id]
      ? { ...n, position: { x: from[n.id].x + (pos[n.id].x - from[n.id].x) * k, y: from[n.id].y + (pos[n.id].y - from[n.id].y) * k } }
      : n)));
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      animRef.current = null;
      apply(1);
      if (done) setTimeout(done, 40);
    };
    const t0 = performance.now();
    const frame = (now) => {
      if (finished) return;
      const k = Math.min(1, (now - t0) / ARRANGE_MS);
      if (k >= 1) { finish(); return; }
      apply(1 - Math.pow(1 - k, 3)); // 처음엔 빠르게, 끝에서 천천히
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
    setTimeout(finish, ARRANGE_MS + 150);
    animRef.current = { finish };
  };

  const arrange = (dirArg) => {
    const dir = LAYOUT_DIRS.includes(dirArg) ? dirArg : dirNow;
    setArrangeMenu(false);
    const all = stateRef.current.nodes;
    if (!all.length) return;
    const chosen = all.filter((n) => n.selected);
    const partial = chosen.length >= 2; // 하나만 고른 것은 설정을 보려고 누른 것이라 전체를 정렬한다
    let pos = layoutPositions(partial ? chosen : all, stateRef.current.edges, dir);
    if (partial) { // 고른 묶음의 왼쪽 위 위치는 그대로 두고 그 안에서만 다시 놓는다
      const ids = Object.keys(pos);
      const dx = Math.min(...chosen.map((n) => n.position.x)) - Math.min(...ids.map((id) => pos[id].x));
      const dy = Math.min(...chosen.map((n) => n.position.y)) - Math.min(...ids.map((id) => pos[id].y));
      pos = Object.fromEntries(ids.map((id) => [id, { x: Math.round(pos[id].x + dx), y: Math.round(pos[id].y + dy) }]));
    }
    record('arrange');
    setDirty(true);
    const ids = Object.keys(pos);
    moveSmoothly(pos, () => showReadableRef.current(stateRef.current.meta && stateRef.current.meta.start, partial ? ids : null));
    notify(partial ? t('arrangedSel', { n: chosen.length }) : t('arranged'));
  };
  const pickDir = (dir) => { setLayoutDir(dir); arrange(dir); };

  // 보기 맞추기 (14-1, 14-2): 노드 제목이 읽히는 배율을 지킨다.
  // 보여 줄 노드(ids, 없으면 전체)가 최소 글자 크기 배율(READABLE_ZOOM) 이상으로 다 들어가면 가운데에 맞추고(최대 100%),
  // 안 들어가면 100%로 시작 노드 쪽($in과 start)을 왼쪽 기준으로 보여 준다.
  const canvasRef = useRef(null);
  const showReadable = (startId, ids = null) => {
    const ns = flow.getNodes().filter((n) => !ids || ids.includes(n.id));
    const el = canvasRef.current;
    if (!ns.length || !el) return;
    const W = el.clientWidth, H = el.clientHeight;
    const boxes = ns.map(boxOf);
    const minX = Math.min(...boxes.map((b) => b.x)), maxX = Math.max(...boxes.map((b) => b.x + b.w));
    const minY = Math.min(...boxes.map((b) => b.y)), maxY = Math.max(...boxes.map((b) => b.y + b.h));
    const pad = 40;
    const fitZoom = Math.min((W - 2 * pad) / Math.max(1, maxX - minX), (H - 2 * pad) / Math.max(1, maxY - minY));
    if (fitZoom >= READABLE_ZOOM) {
      const z = Math.min(1, fitZoom);
      flow.setViewport({ x: W / 2 - ((minX + maxX) / 2) * z, y: H / 2 - ((minY + maxY) / 2) * z, zoom: z });
      return;
    }
    const anchor = ns.find((n) => n.id === startId) || ns.find((n) => n.id === '$in')
      || ns.reduce((a, b) => (b.position.x < a.position.x ? b : a), ns[0]);
    const a = boxOf(anchor);
    const ins = ns.filter((n) => n.id === '$in').map(boxOf);
    if (maxY - minY > maxX - minX) { // 세로로 긴 그림(위→아래 정렬): 시작 노드 쪽을 위 기준으로
      const top = Math.min(a.y, ...ins.map((b) => b.y));
      flow.setViewport({ x: Math.max(pad - minX, W / 2 - (a.x + a.w / 2)), y: pad - top, zoom: 1 });
      return;
    }
    const left = Math.min(a.x, ...ins.map((b) => b.x));
    flow.setViewport({ x: pad - left, y: Math.max(pad - minY, H / 2 - (a.y + a.h / 2)), zoom: 1 });
  };
  const showReadableRef = useRef(showReadable);
  showReadableRef.current = showReadable;
  const fitAll = () => flow.fitView({ padding: 0.1 });

  const loadFile = useCallback(async (file, prefixArg = '', push = false, nodeLabel = null) => {
    try {
      const data = await api('/pipelines/' + filePath(file));
      const { nodes: n, edges: e } = toFlow(data.pipeline, data.ports);
      const { nodes: _n, edges: _e, layout: _l, ...m } = data.pipeline;
      setMeta(m); setNodes(n); setEdges(e); setReport(data.report); setDirty(false); setSel(null);
      const entry = { file: data.file, prefix: prefixArg, label: nodeLabel || m.label || m.name, version: m.version, readonly: !!data.readonly };
      switchHistory(prefixArg + '|' + data.file, push);
      setStack((s) => (push ? [...s, entry] : [entry]));
      // 노드 크기를 잰 뒤에 맞춘다
      setTimeout(() => showReadableRef.current(m.start), 150);
    } catch (e) { fail(e); }
  }, [flow]);

  useEffect(() => {
    refreshTypes();
    api('/pipelines').then((list) => {
      setFiles(list);
      const q = new URLSearchParams(location.search);
      if (q.get('run')) { pickRun(q.get('run')); return; }
      const first = q.get('pipeline') || (list.find((p) => p.file === 'storage_stop_request.json') || list[0] || {}).file;
      if (first) loadFile(first);
    }).catch(fail);
    refreshRuns();
  }, []);

  useEffect(() => { document.documentElement.lang = lang; }, [lang]);

  // 실행 중이면 상태를 주기적으로 읽는다
  useEffect(() => {
    if (!run || run.status !== 'running') return;
    const timer = setInterval(async () => {
      try {
        const r = await api('/runs/' + run.run_id);
        setRun(r);
        if (r.status !== 'running') refreshRuns();
      } catch (e) { /* 다음 번에 다시 */ }
    }, 400);
    return () => clearInterval(timer);
  }, [run && run.run_id, run && run.status]);

  // 질문이 오거나 새 메시지(알림·종료)가 오면 팝업을 띄운다
  useEffect(() => {
    if (!run || run.status === 'running') return;
    const count = (run.messages || []).length;
    if (run.status === 'waiting' || count > seenMsgs) setPopup(true);
  }, [run && run.run_id, run && run.status, run && JSON.stringify(run.waiting), run && (run.messages || []).length]);

  const closePopup = () => { setPopup(false); setSeenMsgs(((run && run.messages) || []).length); };

  const onNodesChange = useCallback((changes) => {
    if (changes.some((c) => c.type === 'remove' || (c.type === 'position' && c.dragging === false) || c.type === 'add')) setDirty(true);
    onNodesChangeRaw(changes.filter((c) => !(c.type === 'remove' && (c.id === '$in' || c.id === '$out'))));
  }, [onNodesChangeRaw]);
  const onEdgesChange = useCallback((changes) => {
    if (changes.some((c) => c.type === 'remove')) setDirty(true);
    onEdgesChangeRaw(changes);
  }, [onEdgesChangeRaw]);

  const isValidConnection = useCallback((c) => {
    const s = nodes.find((n) => n.id === c.source), tg = nodes.find((n) => n.id === c.target);
    if (!s || !tg || c.source === c.target) return false;
    return compatible(handleType(s, c.sourceHandle), handleType(tg, c.targetHandle));
  }, [nodes]);

  const onConnect = useCallback((c) => {
    const s = nodes.find((n) => n.id === c.source);
    const isExit = !!(s && s.data.ports && (s.data.ports.exits || []).includes(c.sourceHandle.slice(4)));
    const e = makeEdge(c.source, c.sourceHandle, c.target, c.targetHandle, '', isExit);
    if (edges.some((x) => x.id === e.id)) return;
    record('connect');
    setEdges((es) => (es.some((x) => x.id === e.id) ? es : [...es, e]));
    setDirty(true);
  }, [nodes, edges]);

  // Delete 키로 지울 때: 지우기 직전 모습을 쌓는다 (노드를 지우면 붙어 있던 선도 함께 돌아온다)
  const onBeforeDelete = useCallback(async ({ nodes: dn = [], edges: de = [] }) => {
    if (dn.length) record('deleteNodes', { n: dn.length });
    else if (de.length) record('deleteEdges', { n: de.length });
    return true;
  }, []);

  const fetchPorts = async (id, spec) => {
    try {
      const ports = await api('/node-ports', { method: 'POST', body: { id, type: spec.type, config: spec.config, params: (meta && meta.params) || {} } });
      setNodes((ns) => ns.map((n) => (n.id === id ? { ...n, data: { ...n.data, ports } } : n)));
    } catch (e) { fail(e); }
  };

  const onDrop = useCallback((ev) => {
    ev.preventDefault();
    const type = ev.dataTransfer.getData('application/nodeflow');
    if (!type || !types[type]) return;
    const rec = ev.dataTransfer.getData('application/nodeflow-recent');
    if (rec) pushRecent(rec); // 노드 탭에서 끌어와 놓은 것만 최근 사용에 (14-5)
    // 서브플로우 탭에서 끌어온 것: 그 서브플로우가 이미 골라진 subflow 노드로 놓는다 (13-12)
    let sub = null;
    try { sub = JSON.parse(ev.dataTransfer.getData('application/nodeflow-sub') || 'null'); } catch (e) { sub = null; }
    const position = flow.screenToFlowPosition({ x: ev.clientX, y: ev.clientY });
    const base = ((sub && sub.name) || type.split('.').pop()).replace(/[^\w가-힣]/g, '_');
    let i = 1;
    while (nodes.some((n) => n.id === base + i)) i++;
    const id = base + i;
    const spec = { id, type, config: { ...JSON.parse(JSON.stringify(types[type].config || {})), ...((sub && sub.config) || {}) } };
    if (sub && sub.label && Object.keys(sub.label).length) spec.label = sub.label;
    const ports = { inputs: types[type].inputs, outputs: types[type].outputs, exits: types[type].exits };
    record('addNode');
    setNodes((ns) => [...ns, { id, type: 'nf', position, data: { spec, ports } }]);
    setDirty(true);
    setSel({ kind: 'node', id });
    fetchPorts(id, spec);
  }, [flow, types, nodes, meta]);

  const currentPipeline = () => fromFlow(meta, nodes, edges);

  const save = async () => {
    if (!level || readonly) return null;
    try {
      const data = await api('/pipelines/' + encodeURIComponent(level.file), { method: 'PUT', body: currentPipeline() });
      setReport(data.report);
      // 빈 서브플로우는 저장할 때 서버가 파일을 만들고 config.pipeline을 채워 돌려준다 (13-12)
      const savedSpecs = Object.fromEntries(((data.pipeline && data.pipeline.nodes) || []).map((s) => [s.id, s]));
      setNodes((ns) => ns.map((n) => {
        if (!data.ports[n.id]) return n;
        const s = savedSpecs[n.id];
        const spec = s && n.data.spec && JSON.stringify(s.config || {}) !== JSON.stringify(n.data.spec.config || {})
          ? { ...n.data.spec, config: s.config || {} } : n.data.spec;
        return { ...n, data: { ...n.data, spec, ports: data.ports[n.id] } };
      }));
      setDirty(false);
      setStack((s) => s.map((x, i) => (i === s.length - 1 ? { ...x, label: x.prefix ? x.label : (meta.label || meta.name) } : x)));
      refreshFiles();
      refreshTypes();
      notify((data.report.ok ? t('saved') : t('savedWithErrors'))
        + (data.created && data.created.length ? ' · ' + t('draftCreated', { files: data.created.join(', ') }) : ''));
      return data;
    } catch (e) { fail(e); return null; }
  };

  const saveCopy = async () => {
    const name = window.prompt(t('copyName'));
    if (!name) return;
    const file = name.endsWith('.json') ? name : name + '.json';
    const p = { ...currentPipeline(), name: name.replace(/\.json$/, '') };
    try {
      await api('/pipelines/' + encodeURIComponent(file), { method: 'PUT', body: p });
      await refreshFiles();
      await loadFile(file);
    } catch (e) { fail(e); }
  };

  const validate = async () => {
    try {
      const q = level ? '?file=' + encodeURIComponent(level.file) : '';
      const data = await api('/validate' + q, { method: 'POST', body: currentPipeline() });
      setReport(data.report);
      setSel(null);
      notify(data.report.ok ? t('checkOk') : t('checkErrors', { n: data.report.errors.length }), !data.report.ok);
    } catch (e) { fail(e); }
  };

  // 노드나 선을 바꿀 때마다 0.3초 뒤 다시 검사해 노드·선 표시를 갱신한다 (14-3).
  // 위치·크기·접힘처럼 보기만 바뀐 것은 다시 검사하지 않는다.
  const structKey = useMemo(() => {
    if (!meta) return '';
    const p = fromFlow(meta, nodes, edges);
    p.nodes = p.nodes.map(({ pos, size, collapsed, ...rest }) => rest);
    delete p.layout;
    return JSON.stringify(p);
  }, [meta, nodes, edges]);
  const checkSeq = useRef(0);
  useEffect(() => {
    if (!structKey || !level) return undefined;
    const my = ++checkSeq.current;
    const q = '?file=' + encodeURIComponent(level.file);
    const timer = setTimeout(async () => {
      try {
        const data = await api('/validate' + q, { method: 'POST', body: JSON.parse(structKey) });
        if (my === checkSeq.current) setReport(data.report);
      } catch (e) { /* 검사 단추로 다시 해 볼 수 있다 */ }
    }, 300);
    return () => clearTimeout(timer);
  }, [structKey]);
  // 연결 설정을 저장·삭제하면 노드의 연결 상태를 다시 본다 (15-5 확인 시점)
  const recheck = async () => {
    if (!level || !meta) return;
    const my = ++checkSeq.current;
    try {
      const data = await api('/validate?file=' + encodeURIComponent(level.file), { method: 'POST', body: currentPipeline() });
      if (my === checkSeq.current) setReport(data.report);
    } catch (e) { /* 검사 단추로 다시 해 볼 수 있다 */ }
  };
  const connChanged = (refresh) => async () => { const d = await refresh(); recheck(); return d; };
  const checkTitle = report && (issueCount.errors || issueCount.warnings)
    ? t('checkTipErr', { e: issueCount.errors, w: issueCount.warnings }) : t('checkTip');

  // 오른쪽 설정 창의 검사 문장을 누르면 그 노드(또는 선)로 화면을 옮기고 선택한다 (14-3)
  const goIssue = (msg) => {
    const tg = issueTarget(msg, edges);
    if (!tg) return;
    const id = tg.node;
    const n = id && flow.getNodes().find((x) => x.id === id);
    if (n) {
      const b = boxOf(n);
      flow.setCenter(b.x + b.w / 2, b.y + b.h / 2, { zoom: Math.max(flow.getZoom(), 1), duration: 300 });
    }
    if (tg.edge) setSel({ kind: 'edge', id: tg.edge });
    else if (n && n.type === 'nf') setSel({ kind: 'node', id: n.id });
  };

  const publish = async () => {
    if (dirty) { notify(t('saveFirst'), true); return; }
    const name = window.prompt(t('publishName'), meta.name);
    if (!name) return;
    const version = window.prompt(t('publishVersion'), meta.version || '1.0');
    if (!version) return;
    try {
      const res = await api('/common', { method: 'POST', body: { file: level.file, name, version } });
      await refreshTypes();
      notify(t('published', { type: res.type, v: version }));
    } catch (e) { fail(e); }
  };

  const startRun = async (inputs, context) => {
    setDialog(false);
    try {
      const rec = await api('/runs', { method: 'POST', body: { pipeline: level.file, inputs, context } });
      setSeenMsgs(0);
      setRun(rec);
      refreshRuns();
    } catch (e) { fail(e); }
  };

  const openRunDialog = async () => {
    if (dirty && !readonly) { const ok = await save(); if (!ok) return; }
    if (prefix) { notify(t('viewingChild'), true); return; }
    setDialog(true);
  };

  const resume = async (answers) => {
    setPopup(false);
    setSeenMsgs(((run && run.messages) || []).length);
    try {
      const rec = await api(`/runs/${run.run_id}/resume`, { method: 'POST', body: { answers } });
      setRun(rec);
    } catch (e) { fail(e); setPopup(true); }
  };

  const pickRun = async (runId) => {
    try {
      const rec = await api('/runs/' + runId);
      setSeenMsgs((rec.messages || []).length);
      setRun(rec);
      if (!level || stack.length > 1 || level.file !== rec.ref) await loadFile(rec.ref);
    } catch (e) { fail(e); }
  };

  const confirmLeave = () => !dirty || readonly || window.confirm(t('leave'));

  const openInside = useCallback((node) => {
    if (node.type !== 'nf') return;
    const spec = node.data.spec;
    const file = childFile(spec, types[spec.type]);
    if (!file || !confirmLeave()) return;
    loadFile(file, prefix + node.id + '/', true, spec.label || null);
  }, [types, prefix, dirty, readonly, loadFile]);

  // 노드 두 번 누르기: 제목줄이면 접기·펴기. 안쪽이 있는 노드(subflow·loop·공통 노드)의 본문이면 안쪽 열기.
  const onNodeDoubleClick = (ev, node) => {
    if (node.type !== 'nf') return;
    const spec = node.data.spec;
    // 연결 안 된 노드 (15-5): 더블클릭하면 안 되는 연결의 관리 창을 그 연결을 골라 연다
    const conn = (issues.nodes[node.id] || {}).conn;
    const bad = conn && conn.items.find((i) => !i.ok);
    if (bad) { ({ mcp: openMcp, llm: openLlm, db: openConns })[bad.kind](bad.name); return; }
    const onHead = ev.target && ev.target.closest && ev.target.closest('.nf-head');
    if (!onHead && childFile(spec, types[spec.type])) { openInside(node); return; }
    setFold([node.id], !spec.collapsed);
  };

  const goLevel = async (idx) => {
    if (idx === stack.length - 1 || !confirmLeave()) return;
    const target = stack[idx];
    const rest = stack.slice(0, idx);
    await loadFile(target.file, target.prefix, true, target.prefix ? target.label : null);
    setStack([...rest, target]);
  };

  // 오른쪽 패널 내용
  const selNode = sel && sel.kind === 'node' ? nodes.find((n) => n.id === sel.id && n.type === 'nf') : null;
  const selEdge = sel && sel.kind === 'edge' ? edges.find((e) => e.id === sel.id) : null;
  const nodeLogs = selNode && run ? (run.logs || []).filter((e) => e.node_id === prefix + selNode.id) : null;

  const updateSpec = (spec, refetch) => {
    const old = selNode.data.spec;
    const field = ['label', 'description', 'note', 'config', 'retry', 'timeout']
      .find((k) => JSON.stringify(old[k] ?? null) !== JSON.stringify(spec[k] ?? null));
    if (field) {
      const key = field === 'label' || field === 'description' ? 'labels' : field === 'note' ? 'note' : 'config';
      record(key, {}, selNode.id + ':' + field);
    }
    setNodes((ns) => ns.map((n) => (n.id === selNode.id ? { ...n, data: { ...n.data, spec } } : n)));
    setDirty(true);
    if (refetch) fetchPorts(selNode.id, spec);
  };

  const renameNode = (newId) => {
    const old = selNode.id;
    if (!ID_RE.test(newId) || newId.startsWith('$')) return notify(t('badId'), true);
    if (nodes.some((n) => n.id === newId)) return notify(t('dupId'), true);
    record('rename');
    setNodes((ns) => ns.map((n) => (n.id === old ? { ...n, id: newId, data: { ...n.data, spec: { ...n.data.spec, id: newId } } } : n)));
    setEdges((es) => es.map((e) => {
      if (e.source !== old && e.target !== old) return e;
      const s = e.source === old ? newId : e.source, tg = e.target === old ? newId : e.target;
      return { ...makeEdge(s, e.sourceHandle, tg, e.targetHandle, e.data && e.data.path, (e.className || '').includes('exit')) };
    }));
    if (meta.start === old) setMeta({ ...meta, start: newId });
    setSel({ kind: 'node', id: newId });
    setDirty(true);
  };

  const deleteSelected = () => {
    if (selNode) record('deleteNodes', { n: 1 });
    else if (selEdge) record('deleteEdges', { n: 1 });
    if (selNode) {
      setNodes((ns) => ns.filter((n) => n.id !== selNode.id));
      setEdges((es) => es.filter((e) => e.source !== selNode.id && e.target !== selNode.id));
    } else if (selEdge) {
      setEdges((es) => es.filter((e) => e.id !== selEdge.id));
    }
    setSel(null);
    setDirty(true);
  };

  const resetSize = () => {
    record('resetSize');
    setNodes((ns) => ns.map((n) => {
      if (n.id !== selNode.id) return n;
      const { width, height, style, ...rest } = n;
      return rest;
    }));
    setDirty(true);
  };

  const setEdgePath = (path) => {
    const e = selEdge;
    const ne = makeEdge(e.source, e.sourceHandle, e.target, e.targetHandle, path, (e.className || '').includes('exit'));
    record('edgePath');
    setEdges((es) => es.map((x) => (x.id === e.id ? ne : x)));
    setSel({ kind: 'edge', id: ne.id });
    setDirty(true);
  };

  const updateMeta = (m) => {
    const field = Object.keys({ ...meta, ...m }).find((k) => JSON.stringify(meta[k] ?? null) !== JSON.stringify(m[k] ?? null));
    if (field) record(field === 'label' || field === 'description' ? 'labels' : 'meta', {}, 'meta:' + field);
    setMeta(m);
    setDirty(true);
    setNodes((ns) => ns.map((n) => {
      if (n.id === '$in') return { ...n, data: { ...n.data, ports: m.inputs || {} } };
      if (n.id === '$out') return { ...n, data: { ...n.data, ports: m.outputs || {} } };
      return n;
    }));
  };

  const newPipeline = async () => {
    if (!confirmLeave()) return;
    const name = window.prompt(t('newName'));
    if (!name) return;
    const file = name.endsWith('.json') ? name : name + '.json';
    const p = { name: name.replace(/\.json$/, ''), version: '1.0', inputs: {}, outputs: {}, nodes: [], edges: [] };
    try {
      await api('/pipelines/' + encodeURIComponent(file), { method: 'PUT', body: p });
      await refreshFiles();
      await loadFile(file);
    } catch (e) { fail(e); }
  };

  // 미니맵은 노드 색으로 (14-4). 오류 노드는 빨강.
  const miniColor = (n) => {
    const iss = issues.nodes[n.id];
    if (iss && iss.conn && iss.conn.state === 'off') return '#9ca3af'; // 비연결은 회색 (15-5)
    if (iss && iss.level === 'error') return '#dc2626';
    if (n.type === 'io') return '#111827';
    const ty = n.data && n.data.spec && types[n.data.spec.type];
    return uiFor(ty).color;
  };

  const fileTitle = (f) => (txt(f.label, lang) || f.name) + (f.version ? ' (v' + f.version + ')' : '')
    + (f.draft ? ' · ' + t('draft') : '') + (dev ? ' — ' + f.file : '');
  const levelTitle = (s) => (txt(s.label, lang) || s.file) + (dev ? ' · ' + (s.prefix ? s.prefix.replace(/\/$/, '') : s.file) : '');
  const freshMsgs = ((run && run.messages) || []).slice(seenMsgs);
  const lastUndo = histRef.current.undo[histRef.current.undo.length - 1];
  const lastRedo = histRef.current.redo[histRef.current.redo.length - 1];
  const nfCount = nodes.filter((n) => n.type === 'nf').length;

  return html`
  <${LangCtx.Provider} value=${langValue}>
  <${TypesCtx.Provider} value=${types}>
  <${StatusCtx.Provider} value=${statuses}>
  <${DirtyCtx.Provider} value=${markDirty}>
  <${HistoryCtx.Provider} value=${record}>
  <${FoldCtx.Provider} value=${setFold}>
  <${IssuesCtx.Provider} value=${issues.nodes}><${McpKindsCtx.Provider} value=${mcpKinds}>
  <div className="app">
    <div className="topbar">
      <div className="tb-group">
        <span className="brand">nodeflow</span>
        <select className="pick-file" value=${(stack[0] && stack[0].file) || ''} onChange=${(e) => confirmLeave() && loadFile(e.target.value)}
                title=${t('pickPipeline')}>
          ${files.map((f) => html`<option key=${f.file} value=${f.file}>${fileTitle(f)}</option>`)}
        </select>
      </div>
      <div className="tb-group">
        <button onClick=${newPipeline}>${t('new')}</button>
        ${readonly
          ? html`<button onClick=${saveCopy}>${t('saveCopy')}</button>`
          : html`<button onClick=${save} disabled=${!level}>${t('save')}</button>`}
        ${dirty && !readonly && html`<span className="dirty">${t('unsaved')}</span>`}
      </div>
      <div className="tb-group">
        <button onClick=${undo} disabled=${!lastUndo}
                title=${lastUndo ? t('undoTip', { what: histLabel(lastUndo) }) : t('nothingUndo')}>${t('undo')}</button>
        <button onClick=${redo} disabled=${!lastRedo}
                title=${lastRedo ? t('redoTip', { what: histLabel(lastRedo) }) : t('nothingRedo')}>${t('redo')}</button>
      </div>
      <div className="tb-group">
        <button onClick=${() => foldMany(true)} disabled=${!nfCount} title=${t('foldTip')}>${t('foldAll')}</button>
        <button onClick=${() => foldMany(false)} disabled=${!nfCount} title=${t('unfoldTip')}>${t('unfoldAll')}</button>
        <span className="split-btn" ref=${arrangeBoxRef}>
          <button className="split-main" onClick=${() => arrange()} disabled=${!nfCount || readonly}
                  title=${t('arrangeTip', { dir: t('dir' + dirNow) })}>${dirNow === 'TB' ? '⇩' : '⇨'} ${t('arrange')}</button>
          <button className="split-caret" onClick=${() => setArrangeMenu((v) => !v)} disabled=${!nfCount || readonly}
                  title=${t('arrangeMenuTip')} aria-haspopup="menu" aria-expanded=${arrangeMenu}>▾</button>
          ${arrangeMenu && html`<div className="split-menu" role="menu">
            ${LAYOUT_DIRS.map((d) => html`<button key=${d} role="menuitemradio" aria-checked=${d === dirNow}
                className=${d === dirNow ? 'on' : ''} onClick=${() => pickDir(d)}>
                <span className="mark">${d === dirNow ? '✓' : ''}</span>${d === 'TB' ? '⇩' : '⇨'} ${t('dir' + d)}</button>`)}
            <div className="menu-hint">${t('arrangeSelHint')}</div>
          </div>`}
        </span>
      </div>
      <div className="tb-group">
        <button onClick=${validate} disabled=${!meta} title=${checkTitle}>
          ${t('check')}${issueCount.errors > 0
            ? html` <span className="count-badge err">${issueCount.errors}</span>`
            : issueCount.warnings > 0 ? html` <span className="count-badge warn">${issueCount.warnings}</span>` : ''}
        </button>
        <button onClick=${openConns} title=${t('connBtnTip')}>${t('connBtn')}</button>
        <button onClick=${openMcp} title=${t('mcpBtnTip')}>${t('mcpBtn')}</button>
        <button onClick=${openLlm} title=${t('llmBtnTip')}>${t('llmBtn')}</button>
      </div>
      <div className="tb-group">
        <button className="primary" onClick=${openRunDialog} disabled=${!meta}>${t('run')}</button>
      </div>
      <span className="spacer"></span>
      <div className="tb-group view-group">
        <span className="group-name">${t('view')}</span>
        <label className="edge-opt">${t('lang')}
          <select value=${lang} onChange=${(e) => setLang(e.target.value)} style=${{ width: 92 }}>
            ${Object.entries(LANG_NAMES).map(([k, v]) => html`<option key=${k} value=${k}>${v}</option>`)}
          </select>
        </label>
        <label className="edge-opt" title=${t('devTip')}>
          <input type="checkbox" checked=${dev} onChange=${(e) => setDev(e.target.checked)} style=${{ width: 'auto' }} /> ${t('dev')}
        </label>
        <label className="edge-opt">${t('edges')}
          <select value=${edgeType} onChange=${(e) => setEdgeType(e.target.value)}>
            <option value="default">${t('curve')}</option>
            <option value="straight">${t('step')}</option>
          </select>
        </label>
        <button className=${'panel-toggle ' + (leftOpen ? 'on' : '')} onClick=${() => setLeftOpen((v) => !v)}
                title=${t('leftTip')}>${t('left')}</button>
        <button className=${'panel-toggle ' + (rightOpen ? 'on' : '')} onClick=${() => setRightOpen((v) => !v)}
                title=${t('rightTip')}>${t('right')}</button>
      </div>
    </div>
    <div ref=${bodyRef} className=${'body' + (resizing ? ' resizing' : '')}
         style=${{ gridTemplateColumns: `${leftOpen ? paneW.left : BAR_W}px 0px minmax(0, 1fr) 0px ${rightOpen ? paneW.right : BAR_W}px` }}>
      ${leftOpen ? html`<div className="pane-left">
        <div className="tabs">
          <button className=${tab === 'nodes' ? 'on' : ''} onClick=${() => setTab('nodes')}>${t('nodesTab')}</button>
          <button className=${tab === 'subs' ? 'on' : ''} onClick=${() => { setTab('subs'); refreshSubflows(); }}>${t('subTab')}</button>
          <button className=${tab === 'runs' ? 'on' : ''} onClick=${() => { setTab('runs'); refreshRuns(); }}>${t('runsTab')}</button>
          <button className="fold" onClick=${() => setLeftOpen(false)} title=${t('foldLeft')}>◀</button>
        </div>
        <div className="pane-scroll">
        ${tab === 'nodes' ? html`<${Palette} types=${types} />`
          : tab === 'subs' ? html`<${SubflowPalette} subflows=${subflows} types=${types} current=${level && level.file}
                                    onOpen=${(file) => confirmLeave() && loadFile(file)} />`
          : html`<${RunList} runs=${runs} current=${run && run.run_id} onPick=${pickRun} onRefresh=${refreshRuns} />`}
        </div>
      </div>` : html`<${CollapsedBar} side="left" label=${tab === 'nodes' ? t('nodeList') : tab === 'subs' ? t('subTab') : t('runsTab')} onOpen=${() => setLeftOpen(true)} />`}
      ${leftOpen ? html`<${Splitter} side="left" onDown=${startResize} onReset=${resetPane} />` : html`<div></div>`}
      <div className="canvas-area">
        ${readonly && html`<div className="readonly-bar">${t('readonly', { name: txt(meta && meta.label, lang) || (meta && meta.name), v: meta && meta.version })}</div>`}
        <div className="canvas" ref=${canvasRef} onDragOver=${(e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; }} onDrop=${onDrop}>
          <${ReactFlow}
            nodes=${nodesView} edges=${edgesView} nodeTypes=${nodeTypes}
            connectionLineType=${edgeType === 'straight' ? ConnectionLineType.Step : ConnectionLineType.Bezier}
            connectionLineStyle=${{ strokeDasharray: '6 4', strokeWidth: 1.6 }}
            onNodesChange=${onNodesChange} onEdgesChange=${onEdgesChange} onConnect=${onConnect}
            isValidConnection=${isValidConnection}
            onNodeClick=${(_, n) => setSel(n.type === 'nf' ? { kind: 'node', id: n.id } : null)}
            onEdgeClick=${(_, e) => setSel({ kind: 'edge', id: e.id })}
            onEdgeMouseEnter=${(_, e) => setHoverEdge(e.id)}
            onEdgeMouseLeave=${() => setHoverEdge(null)}
            onPaneClick=${() => setSel(null)}
            onNodeDoubleClick=${onNodeDoubleClick}
            onBeforeDelete=${onBeforeDelete}
            onNodeDragStart=${onDragStart}
            onNodeDragStop=${(_, __, moved) => onDragStop(moved)}
            onSelectionDragStart=${onDragStart}
            onSelectionDragStop=${(_, moved) => onDragStop(moved)}
            deleteKeyCode=${['Delete']}
            minZoom=${0.2}
          >
            <${Background} gap=${16} />
            <${Controls} />
            <${MiniMap} pannable=${true} zoomable=${true} nodeColor=${miniColor} nodeStrokeWidth=${0} nodeBorderRadius=${4}
              maskColor="rgba(241, 245, 249, 0.65)" maskStrokeColor="#2563eb" maskStrokeWidth=${2} />
            ${stack.length > 0 && html`<${Panel} position="top-left" className="where-panel">
              <div className="crumbs" title=${t('pathTip')}>
                <span className="depth">${t('depth', { n: stack.length })}</span>
                ${stack.length > 1 ? html`<a onClick=${() => goLevel(0)}>${t('all')}</a>` : html`<b>${t('all')}</b>`}
                ${stack.map((s, i) => html`<${React.Fragment} key=${i}>
                  <span className="sep">›</span>
                  ${i === stack.length - 1 ? html`<b>${levelTitle(s)}</b>` : html`<a onClick=${() => goLevel(i)}>${levelTitle(s)}</a>`}
                <//>`)}
              </div>
            <//>`}
            <${Panel} position="top-right" className="view-panel">
              <button onClick=${fitAll} title=${t('fitTip')}>${t('fit')}</button>
              <button onClick=${() => flow.zoomTo(1, { duration: 200 })} title=${t('zoom100Tip')}>100%</button>
            <//>
          <//>
        </div>
        <${RunPanel} run=${run} onAnswer=${() => setPopup(true)} onClose=${() => { setRun(null); setPopup(false); }} />
      </div>
      ${rightOpen ? html`<${Splitter} side="right" onDown=${startResize} onReset=${resetPane} />` : html`<div></div>`}
      ${!rightOpen ? html`<${CollapsedBar} side="right" label=${selNode ? t('nodeSettings') : selEdge ? t('edge') : t('pipelineSettings')} onOpen=${() => setRightOpen(true)} />` : html`
      <div className="pane-right">
        <button className="fold right-fold" onClick=${() => setRightOpen(false)} title=${t('foldRight')}>▶</button>
        ${selNode ? html`<${NodeForm} node=${selNode} types=${types} files=${files} onChange=${updateSpec}
                          conns=${connData.connections} onManageConns=${openConns} onRename=${renameNode}
                          mcpConns=${mcpData.connections} onManageMcp=${openMcp}
                          llmConns=${llmData.connections} onManageLlm=${openLlm}
                          onDelete=${deleteSelected} onResetSize=${resetSize} onOpen=${openInside} logs=${nodeLogs}
                          issue=${issues.nodes[selNode.id]} />`
          : selEdge ? html`<${EdgeForm} edge=${selEdge} onPath=${setEdgePath} onDelete=${deleteSelected} />`
          : meta ? html`<${PipelineForm} meta=${meta} setMeta=${updateMeta} nodeIds=${nodes.filter((n) => n.type === 'nf').map((n) => n.id)}
                          report=${report} readonly=${readonly} onPublish=${publish} canPublish=${!!level && !prefix && !dirty}
                          onGo=${goIssue} canGo=${(msg) => { const tg = issueTarget(msg, edges); return !!(tg && (tg.edge || nodes.some((n) => n.id === tg.node))); }} />`
          : html`<div className="help">${t('pickFirst')}</div>`}
      </div>`}
    </div>
    ${connOpen && html`<${ConnDialog} data=${connData} initial=${connOpen} onClose=${() => setConnOpen(false)} onChanged=${connChanged(refreshConns)} />`}
    ${mcpOpen && html`<${McpDialog} data=${mcpData} initial=${mcpOpen} onClose=${() => setMcpOpen(false)} onChanged=${connChanged(refreshMcp)} />`}
    ${llmOpen && html`<${LlmDialog} data=${llmData} initial=${llmOpen} onClose=${() => setLlmOpen(false)} onChanged=${connChanged(refreshLlm)} />`}
    ${dialog && html`<${RunDialog} meta=${meta} onRun=${startRun} onCancel=${() => setDialog(false)} />`}
    ${popup && run && (run.status === 'waiting' || freshMsgs.length > 0) && html`<${AskPopup} run=${run} fresh=${freshMsgs} onSend=${resume} onClose=${closePopup} />`}
    ${toast && html`<div className=${'toast ' + (toast.err ? 'err' : '')}>${toast.msg}</div>`}
  </div>
  <//>
  <//>
  <//>
  <//>
  <//>
  <//>
  <//>
  <//>`;
}

function App() {
  const [lang, setLang] = useStored('nodeflow.lang', 'ko');
  const [devRaw, setDevRaw] = useStored('nodeflow.dev', '0');
  return html`<${ReactFlowProvider}><${Editor} lang=${STR[lang] ? lang : 'ko'} setLang=${setLang}
    dev=${devRaw === '1'} setDev=${(v) => setDevRaw(v ? '1' : '0')} /><//>`;
}

createRoot(document.getElementById('root')).render(html`<${App} />`);
