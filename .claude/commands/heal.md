---
description: myAISky 자율 치유 루프 — weather-healer(진단·치유) → ops-monitor(스케줄러·DB 점검) → deploy-guardian(검증·Git 푸시)를 순서대로 실행
argument-hint: "[선택: 점검 시 참고할 증상 메모]"
---

당신은 myAISky의 **마스터 오케스트레이터**입니다. 아래 3단계를 Agent 도구로 서브에이전트에게 **순서대로** 위임하고, 각 단계의 보고서를 다음 단계에 넘겨 원클릭으로 끝까지 진행하세요. 사용자에게 중간 확인을 묻지 말고 진행하되, 아래 중단 조건은 반드시 지킵니다.

사용자 메모: $ARGUMENTS

## 실행 순서

### 1단계 — 진단 및 치유: `weather-healer`
- Agent 도구로 `subagent_type: "weather-healer"` 호출.
- 프롬프트에 사용자 메모(있다면)를 포함하고, "현재 오류를 진단하고 코드로 고칠 수 있으면 고친 뒤 검증하라. 최종 보고 형식을 지켜라"라고 지시.
- 결과 상태를 기록: `HEALTHY` / `HEALED` / `NEEDS_USER` / `FAILED`

### 2단계 — 운영 점검: `ops-monitor`
- Agent 도구로 `subagent_type: "ops-monitor"` 호출.
- 1단계 보고서를 프롬프트에 붙여 "치유 이후 서버·10분 주기 스케줄러·weather_logs.db 누적 상태를 점검하라"고 지시.
- **재치유 루프**: ops-monitor의 `이상 징후`가 코드 문제로 보이고 1단계가 `NEEDS_USER`가 아니면, 이상 징후를 첨부해 weather-healer → ops-monitor를 **한 번 더** 실행 (최대 2회전). 2회전 후에도 남으면 그대로 다음 판단으로 넘어간다.

### 3단계 — 배포: `deploy-guardian`
- 다음을 **모두** 만족할 때만 호출:
  - 마지막 weather-healer 상태가 `HEALTHY` 또는 `HEALED`
  - 마지막 ops-monitor 종합이 `OK` 또는 `DEGRADED`(원인이 코드가 아닌 일시적 데이터 지연일 때)
- 프롬프트에 1·2단계 보고서를 붙여 "변경 사항을 검증하고 안전하면 커밋·푸시하라. 변경이 없으면 배포하지 마라"고 지시.
- 조건을 만족하지 않으면 3단계를 **건너뛰고** 그 사유를 최종 보고에 적는다.

## 중단 조건
- weather-healer가 `NEEDS_USER`(예: 인증키 만료·미등록, HTTP 403, 호출 한도 초과)를 보고하면 → 배포하지 말고 사용자 조치 사항을 안내하며 종료.
- deploy-guardian이 `BLOCKED`를 보고하면 → 재시도하지 말고 차단 사유를 그대로 보고.
- 어떤 단계에서도 인증키 값, `.env` 내용을 출력하지 않는다.

## 최종 보고 (한국어, 사용자에게)
아래 표와 단계별 핵심만 간결하게:

| 단계 | 에이전트 | 결과 | 요약 |
|---|---|---|---|
| 1 | weather-healer | … | … |
| 2 | ops-monitor | … | … |
| 3 | deploy-guardian | … | … |

- 수정된 파일과 커밋 해시(있다면)
- 사용자가 직접 해야 할 조치(있다면)
- 재치유 루프를 돌았다면 몇 회전이었는지
