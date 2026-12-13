"""플러그인 예시: 파일 하나만 추가해서 새 노드 종류를 만든다 (실행기는 고치지 않는다).

파이프라인에서 "type": "approval.line" 으로 쓴다.

설계서 13-12: 결재선은 서브플로우 탭의 공통 결재선(common.approval_line)만 쓴다. 이 노드는 그 안에서 쓰는
부품으로만 남기고 노드 탭에는 보이지 않게 한다 (internal). 이미 이 노드를 쓰는 파이프라인은 그대로 돈다.
"""

from nodeflow import Node, Result, register


@register("approval.line")  # 이 이름으로 공구함에 등록
class ApprovalLineNode(Node):
    # 표시 이름과 설명은 언어별로 적는다 (설계서 13-3). 화면은 고른 언어로 보여 준다.
    label = {"ko": "결재선 만들기", "en": "Build approval line"}
    description = {
        "ko": "신청자 정보로 결재선(결재자 목록)을 만든다. 허가부서_필수면 허가 부서를 끝에 붙인다. (가짜 데이터)",
        "en": "Builds the approval line (list of approvers) from the requester. Adds the permit department "
              "when 허가부서_필수 is on. (fake data)",
    }
    category = "업무"
    internal = "공통 결재선(common.approval_line) 안에서 쓰는 부품. 결재선이 필요하면 공통 결재선을 쓴다"
    inputs = {"requester": "object", "허가부서": "string?"}
    outputs = {"approvers": "list"}
    config = {"허가부서_필수": False}
    config_help = {"허가부서_필수": "true면 허가 부서 결재를 추가. 허가부서 입력이 비면 정보보호팀"}
    example = {
        "config": {"허가부서_필수": True},
        "inputs": {"requester": {"name": "홍길동", "dept": "생산기술팀", "team_leader": "김팀장"}},
        "outputs": {"approvers": [{"step": 1, "role": "팀장", "name": "김팀장"},
                                  {"step": 2, "role": "허가부서", "name": "정보보호팀 담당자"}]},
    }
    ui = {"color": "#be185d", "icon": "check"}
    timeout = 5

    def run(self, inputs, ctx):
        req = inputs["requester"] or {}
        approvers = [{"step": 1, "role": "팀장", "name": req.get("team_leader") or "팀장"}]
        if self.config.get("허가부서_필수"):
            dept = inputs.get("허가부서") or "정보보호팀"
            approvers.append({"step": len(approvers) + 1, "role": "허가부서", "name": f"{dept} 담당자"})
        return Result(status="ok", outputs={"approvers": approvers})
