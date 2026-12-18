"""접근 부여 함수(ops-agent 6단계-2a, 결정 11 수정 A). AWS Lambda로 배포한다(6-2b).

플랫폼 access-apply 환경 job(사용자 화면 승인 뒤에만 OIDC 자격이 나옴)이 요청 번호·별칭·시간·not_after·IP 버전·확인 코드만
넘겨 이 함수를 부른다. IP는 이 함수가 SSM SecureString에서 직접 읽으므로 공개 러너에 들어가지 않는다.
규칙 추가 권한은 이 함수의 역할에만 둔다(IAM은 포트·CIDR을 묶지 못한다는 문서 확인, 12-18). 그래서 내용 검사를 여기서 한다.

순서: 입력 검사 → SSM에서 등록 값(IP·salt·공개키)·버전 읽기 → 버전·확인 코드 대조 → 요청 번호 1회 표지
      → 요청 번호별 공개키(/ops/access/key/<rid>, 덮어쓰기 금지, 6-2c) → 태그 붙은 규칙 1개
      → 회수 1회 예약(못 만들면 규칙 삭제) → 규칙 조회 확인(최종 일관성 지연은 몇 초 다시 봄, 어긋나면 규칙 삭제).
bastion 타이머는 살아 있는 규칙이 있는 요청 번호만 그 공개키로 계정을 만든다. 공개키 값은 비밀이 아니지만 결과에는 지문만 낸다.
규칙 생성 호출이 예외로 끝나면 같은 요청 번호 태그의 규칙을 찾아 지운다(응답 유실 뒤 재시도의 Duplicate 등).
실패 뒤에도 회수 예약은 지우지 않는다: 규칙 삭제가 실패했거나 조회 지연으로 규칙이 남았을 때의 뒷받침이다.
결과 outcome: granted / refused(아무것도 만들지 않음) / failed(만들다 멈춤, rule_left: False·True·"unknown").
결과에는 IP·계정 ID·ARN을 넣지 않는다(오류는 코드만, 자세한 문구는 IP를 가려 CloudWatch에만). 남은 규칙은 bastion 타이머와 ops-sweep이 fail-closed로 회수한다(결정 3 수정).
"""
import datetime as dt
import hmac
import json
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import access_rules as ar

SCHEDULE_TARGET = "arn:aws:scheduler:::aws-sdk:ec2:revokeSecurityGroupIngress"
NOT_AFTER_MAX = dt.timedelta(minutes=60)
DESCRIBE_WAITS = (0, 1, 2, 4)  # 막 만든 규칙 조회의 최종 일관성 지연을 기다리는 간격(초)
# 함수 시간 제한(6-2b에서 120초)과 호출 하나의 최대 시간(연결 3초 + 읽기 5초, 2회)으로 정한 남은 시간 하한(초).
# 규칙 생성 + 예약 생성이 최악에도 끝나야 "예약 없는 규칙"이 생기지 않는다.
MIN_LEFT_BEFORE_CLAIM = 60
MIN_LEFT_BEFORE_CREATE = 45
CONFIG_ENV = {"group_id": "ACCESS_SG_ID", "schedule_group": "ACCESS_SCHEDULE_GROUP", "schedule_role_arn": "ACCESS_SCHEDULE_ROLE_ARN",
              "dlq_arn": "ACCESS_SCHEDULE_DLQ_ARN"}


class NotSecureString(Exception):
    """등록 값이 SecureString이 아니다(평문 IP). ops-exec 등록 역할의 PutParameter는 형식을 IAM으로 묶지 못한다."""


class Refused(Exception):
    def __init__(self, check: str, reason: str):
        super().__init__(reason)
        self.check, self.reason = check, reason


def _code(err: BaseException) -> str:
    """botocore ClientError의 오류 코드. 모양이 다르면 빈 글(예외 처리 안에서 또 예외가 나지 않게)."""
    try:
        code = err.response["Error"]["Code"]  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return ""
    return ar.mask_ips(code)[:80] if isinstance(code, str) else ""


def _short(err: BaseException) -> str:
    """호출자에게 주는 오류 표시: 오류 코드나 예외 종류만. 결과는 공개 러너 로그에 보일 수 있고,
    AWS 오류 문구에는 IP·계정 ID·역할 ARN이 들어갈 수 있다. 자세한 문구는 _log로 CloudWatch(비공개)에만 남긴다."""
    return _code(err) or type(err).__name__


LOG: Callable[[str], None] = print  # Lambda에서는 CloudWatch(비공개)로 간다. 시험은 목록으로 바꾼다.


def _log(step: str, err: BaseException) -> None:
    LOG(json.dumps({"step": step, "error": ar.mask_ips(f"{type(err).__name__}: {err}")[:500]}, ensure_ascii=False))


def check_event(event: Any, now: dt.datetime) -> Dict[str, Any]:
    """입력 모양 검사. 맞으면 정리한 값, 아니면 Refused."""
    if not isinstance(event, dict):
        raise Refused("input", "입력이 객체가 아님")
    rid, alias, code, run_id = event.get("rid"), event.get("alias"), event.get("code"), event.get("run_id")
    minutes, version, not_after = event.get("minutes"), event.get("ip_version"), event.get("not_after")
    if not isinstance(rid, str) or not ar.RID_RE.match(rid):
        raise Refused("rid", "요청 번호 형식이 아님")
    if not isinstance(alias, str) or not ar.ALIAS_RE.match(alias):
        raise Refused("alias", "IP 별칭 형식이 아님")
    if not isinstance(code, str) or not ar.CODE_RE.match(code):
        raise Refused("code", "확인 코드 형식이 아님")
    if not isinstance(run_id, str) or not ar.RUN_RE.match(run_id):
        raise Refused("run_id", "게이트 run 번호 형식이 아님")
    if type(minutes) is not int or not ar.MIN_MINUTES <= minutes <= ar.MAX_MINUTES:
        raise Refused("minutes", f"시간은 {ar.MIN_MINUTES}~{ar.MAX_MINUTES}분 정수만")
    if type(version) is not int or version < 1:
        raise Refused("ip_version", "IP 버전 형식이 아님")
    na = ar.parse_utc(not_after)
    if na is None:
        raise Refused("not_after", "not_after 형식이 아님")
    if now > na:
        raise Refused("not_after", "승인 유효 시각이 지남")
    if na - now > NOT_AFTER_MAX:
        raise Refused("not_after", "승인 유효 시각이 너무 멂")
    return {"rid": rid, "alias": alias, "code": code, "run_id": run_id, "minutes": minutes,
            "ip_version": version, "not_after": not_after}


def read_ip(aws: Any, ev: Dict[str, Any]) -> Tuple[str, str]:
    """SSM에서 등록 값을 읽어 버전·코드를 대조한다. 맞으면 (CIDR, 공개키), 아니면 Refused(문구에 IP 없음)."""
    try:
        got = aws.get_ip(ev["alias"])
    except LookupError:
        raise Refused("ip", "등록된 IP가 없음")
    except NotSecureString:
        raise Refused("ip", "등록 값이 SecureString이 아님")
    except Exception as e:  # noqa: BLE001 - 호출자에게는 오류 코드만 낸다
        _log("get_ip", e)
        raise Refused("ip", "IP 조회 실패: " + _short(e))
    value, version = got
    if version != ev["ip_version"]:
        raise Refused("ip_version", "승인 뒤 IP가 다시 등록됨(버전이 다름)")
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        raise Refused("ip", "등록 값 형식이 아님")
    if not isinstance(data, dict):
        raise Refused("ip", "등록 값 형식이 아님")
    cidr, salt = ar.public_cidr(data.get("cidr")), data.get("salt")
    if cidr is None:
        raise Refused("ip", "등록 값이 공인 IPv4 /32가 아님")
    if not isinstance(salt, str) or not ar.SALT_RE.match(salt):
        raise Refused("ip", "등록 값에 salt가 없음")
    key = ar.ssh_key(data.get("key"))
    if key is None:
        raise Refused("key", "등록 값에 ed25519 공개키 한 줄이 없음")
    want = ar.confirm_code(ev["rid"], ev["alias"], ev["minutes"], ev["not_after"], ar.ip_hash(salt, cidr), version,
                           ar.key_fp(key))
    if not hmac.compare_digest(want, ev["code"]):
        raise Refused("code", "확인 코드가 다름")
    return cidr, key


def verify_rule(rule: Optional[Dict[str, Any]], gid: str, cidr: str, tags: Dict[str, str], now: dt.datetime) -> List[str]:
    if not rule:
        return ["만든 규칙을 조회하지 못함"]
    problems = ar.rule_problems(rule, now)
    if rule.get("GroupId") != gid:
        problems.append("규칙의 SG가 다름")
    if rule.get("IsEgress"):
        problems.append("egress 규칙임")
    if rule.get("CidrIpv4") != cidr:
        problems.append("규칙 CIDR이 등록 값과 다름")
    got = ar.tag_map(rule)
    if any(got.get(k) != v for k, v in tags.items()):
        problems.append("규칙 태그가 만든 값과 다름")
    return problems


def _sweep_rid(aws: Any, gid: str, rid: str, sleep: Callable[[float], None]) -> Tuple[Any, str]:
    """규칙 생성 호출이 예외로 끝났을 때(응답 유실 뒤 재시도의 Duplicate, 시간 초과 등) 그 요청 번호 태그의 규칙을 찾아 지운다.
    막 만든 규칙은 조회에 늦게 보일 수 있어 DESCRIBE_WAITS 간격으로 다시 본다."""
    ids: List[str] = []
    err: Optional[BaseException] = None
    for wait in DESCRIBE_WAITS:
        if wait:
            sleep(wait)
        try:
            ids, err = aws.find_rules(gid, rid), None
        except Exception as e:  # noqa: BLE001
            _log("find_rules", e)
            err = e
            continue
        if ids:
            break
    if not ids:
        if err is not None:
            return "unknown", " / 남은 규칙 조회 실패: " + _short(err)
        return "unknown", " / 남은 규칙 못 찾음(조회 지연일 수 있음)"
    failed = 0
    for rule_id in ids:
        try:
            aws.revoke(gid, rule_id)
        except Exception as e:  # noqa: BLE001
            _log("revoke", e)
            failed += 1
    if failed:
        return True, f" / 남은 규칙 {failed}개 삭제 실패"
    return False, f" / 남은 규칙 {len(ids)}개 지움"


def grant(event: Any, aws: Any, now: dt.datetime, cfg: Dict[str, str], sleep: Callable[[float], None] = time.sleep,
          time_left: Optional[Callable[[], float]] = None) -> Dict[str, Any]:
    """time_left: 함수에 남은 시간(초). 규칙을 만든 뒤 예약 전에 시간 제한으로 멈추지 않게, 모자라면 만들기 전에 거절한다."""
    now = now.astimezone(dt.timezone.utc).replace(microsecond=0)
    rid = event.get("rid") if isinstance(event, dict) and isinstance(event.get("rid"), str) and ar.RID_RE.match(event["rid"]) else None
    try:
        if any(not cfg.get(k) for k in CONFIG_ENV):
            raise Refused("config", "함수 설정(SG·예약 그룹·예약 역할)이 비어 있음")
        ev = check_event(event, now)
        cidr, key = read_ip(aws, ev)
    except Refused as r:
        return {"outcome": "refused", "rid": rid, "check": r.check, "reason": r.reason}
    except Exception as e:  # noqa: BLE001
        _log("check", e)
        return {"outcome": "refused", "rid": rid, "check": "unexpected", "reason": "검사 중 오류: " + _short(e)}
    if time_left is not None and time_left() < MIN_LEFT_BEFORE_CLAIM:
        return {"outcome": "refused", "rid": rid, "check": "time", "reason": "함수 남은 시간 부족(요청 번호는 아직 안 씀)"}
    try:
        claimed = aws.claim(ev["rid"], json.dumps({"run": ev["run_id"], "at": ar.utc_text(now)}, separators=(",", ":")))
    except Exception as e:  # noqa: BLE001
        _log("claim", e)
        return {"outcome": "refused", "rid": rid, "check": "claim", "reason": "요청 번호 표지 실패: " + _short(e)}
    if not claimed:
        return {"outcome": "refused", "rid": rid, "check": "rid", "reason": "이미 쓴 요청 번호(다시 실행 0회)"}

    expires = now + dt.timedelta(minutes=ev["minutes"])
    tags = ar.access_tags(ev["rid"], now, expires, ev["run_id"])
    gid, schedule = cfg["group_id"], ar.SCHEDULE_PREFIX + ev["rid"]
    base = {"rid": ev["rid"], "expires": ar.utc_text(expires), "schedule": schedule, "key_fp": ar.key_fp(key)}
    try:
        put = aws.put_key(ev["rid"], json.dumps({"rid": ev["rid"], "key": key, "expires": ar.utc_text(expires)},
                                                separators=(",", ":")))
    except Exception as e:  # noqa: BLE001
        _log("put_key", e)
        return dict(base, outcome="failed", step="key", reason="공개키 기록 실패(규칙 안 만듦): " + _short(e), rule_left=False)
    if not put:
        return dict(base, outcome="failed", step="key", reason="요청 번호의 공개키가 이미 있음(규칙 안 만듦)", rule_left=False)
    if time_left is not None and time_left() < MIN_LEFT_BEFORE_CREATE:
        return {"outcome": "refused", "rid": rid, "check": "time", "reason": "함수 남은 시간 부족(규칙 안 만듦, 요청 번호는 씀)"}
    try:
        rule_id = aws.authorize(gid, cidr, f"ops access {ev['rid']}", tags)
    except Exception as e:  # noqa: BLE001
        _log("authorize", e)
        left, note = _sweep_rid(aws, gid, ev["rid"], sleep)
        return dict(base, outcome="failed", step="authorize", reason="규칙 생성 실패: " + _short(e) + note, rule_left=left)

    def undo(step: str, reason: str, uncertain: bool = False) -> Dict[str, Any]:
        # 회수 예약은 지우지 않는다: 규칙 삭제가 실패했거나 조회 지연으로 규칙이 남았을 때의 뒷받침이다.
        # 규칙이 이미 없으면 예약은 만료 때 InvalidSecurityGroupRuleId.NotFound로 실패해 실패 큐로 간다.
        # 그 메시지는 "이미 지워짐"으로 무해하다. ops-sweep(6-2c)이 실패 큐를 비우며 NotFound를 무해로 가른다.
        left: Any = "unknown" if uncertain else False
        try:
            aws.revoke(gid, rule_id)
        except Exception as e:  # noqa: BLE001
            _log("revoke", e)
            left, reason = True, reason + " / 규칙 삭제 실패: " + _short(e)
        return dict(base, outcome="failed", step=step, reason=reason, rule_id=rule_id, rule_left=left)

    try:
        aws.create_schedule(cfg["schedule_group"], schedule, ar.utc_text(expires), gid, rule_id, cfg["schedule_role_arn"],
                            cfg["dlq_arn"])
    except Exception as e:  # noqa: BLE001
        _log("create_schedule", e)
        return undo("schedule", "회수 예약 실패: " + _short(e))
    rule, err = None, None
    for wait in DESCRIBE_WAITS:
        if wait:
            sleep(wait)
        try:
            rule, err = aws.describe_rule(gid, rule_id), None
        except Exception as e:  # noqa: BLE001
            _log("describe_rule", e)
            err = e
            continue
        if rule:
            break
    if not rule:
        return undo("verify", "만든 규칙 조회 실패: " + (_short(err) if err else "없음"), uncertain=True)
    problems = verify_rule(rule, gid, cidr, tags, now)
    if problems:
        return undo("verify", "조회 확인 어긋남: " + ", ".join(problems))
    return dict(base, outcome="granted", rule_id=rule_id)


class Boto3Aws:
    """boto3 클라이언트를 감싼다(ec2·ssm·scheduler). 시험은 같은 모양의 가짜 클라이언트로 한다."""

    def __init__(self, ec2: Any, ssm: Any, scheduler: Any):
        self.ec2, self.ssm, self.scheduler = ec2, ssm, scheduler

    def get_ip(self, alias: str) -> Tuple[str, int]:
        try:
            p = self.ssm.get_parameter(Name=ar.IP_PARAM_PREFIX + alias, WithDecryption=True)["Parameter"]
        except Exception as e:  # noqa: BLE001
            if _code(e) == "ParameterNotFound":
                raise LookupError(alias)
            raise
        if p.get("Type") != "SecureString":
            raise NotSecureString(alias)
        return p["Value"], int(p["Version"])

    def claim(self, rid: str, body: str) -> bool:
        try:
            self.ssm.put_parameter(Name=ar.USED_PARAM_PREFIX + rid, Value=body, Type="String", Overwrite=False)
        except Exception as e:  # noqa: BLE001
            if _code(e) == "ParameterAlreadyExists":
                return False
            raise
        return True

    def put_key(self, rid: str, body: str) -> bool:
        try:
            self.ssm.put_parameter(Name=ar.KEY_PARAM_PREFIX + rid, Value=body, Type="String", Overwrite=False)
        except Exception as e:  # noqa: BLE001
            if _code(e) == "ParameterAlreadyExists":
                return False
            raise
        return True

    def authorize(self, group_id: str, cidr: str, description: str, tags: Dict[str, str]) -> str:
        resp = self.ec2.authorize_security_group_ingress(
            GroupId=group_id,
            IpPermissions=[{"IpProtocol": "tcp", "FromPort": ar.PORT, "ToPort": ar.PORT,
                            "IpRanges": [{"CidrIp": cidr, "Description": description}]}],
            TagSpecifications=[{"ResourceType": "security-group-rule",
                                "Tags": [{"Key": k, "Value": v} for k, v in sorted(tags.items())]}])
        rules = resp.get("SecurityGroupRules") or []
        if len(rules) != 1 or not rules[0].get("SecurityGroupRuleId"):
            raise RuntimeError(f"만든 규칙 수가 1이 아님({len(rules)})")
        return rules[0]["SecurityGroupRuleId"]

    def create_schedule(self, group: str, name: str, at_utc: str, group_id: str, rule_id: str, role_arn: str,
                        dlq_arn: str) -> None:
        """회수 1회 예약. 재시도까지 실패하면 실패 큐(6-2b의 SQS, 알람 연결)로 간다. 설명은 ASCII(서비스 문구 제약 회피)."""
        self.scheduler.create_schedule(
            Name=name, GroupName=group,
            ScheduleExpression=f"at({at_utc[:-1]})", ScheduleExpressionTimezone="UTC",
            FlexibleTimeWindow={"Mode": "OFF"}, ActionAfterCompletion="DELETE",
            Description=f"ops access revoke {name}",
            Target={"Arn": SCHEDULE_TARGET, "RoleArn": role_arn,
                    "Input": json.dumps({"GroupId": group_id, "SecurityGroupRuleIds": [rule_id]}),
                    "RetryPolicy": {"MaximumRetryAttempts": 5, "MaximumEventAgeInSeconds": 3600},
                    "DeadLetterConfig": {"Arn": dlq_arn}})

    def delete_schedule(self, group: str, name: str) -> None:
        try:
            self.scheduler.delete_schedule(Name=name, GroupName=group)
        except Exception as e:  # noqa: BLE001
            if _code(e) != "ResourceNotFoundException":
                raise

    def revoke(self, group_id: str, rule_id: str) -> None:
        try:
            self.ec2.revoke_security_group_ingress(GroupId=group_id, SecurityGroupRuleIds=[rule_id])
        except Exception as e:  # noqa: BLE001
            if _code(e) != "InvalidSecurityGroupRuleId.NotFound":
                raise

    def find_rules(self, group_id: str, rid: str) -> List[str]:
        out = self.ec2.describe_security_group_rules(
            Filters=[{"Name": "group-id", "Values": [group_id]}, {"Name": "tag:" + ar.TAG_RID, "Values": [rid]}])
        return [r["SecurityGroupRuleId"] for r in out.get("SecurityGroupRules") or []
                if r.get("GroupId") == group_id and not r.get("IsEgress") and ar.tag_map(r).get(ar.TAG_RID) == rid
                and r.get("SecurityGroupRuleId")]

    def describe_rule(self, group_id: str, rule_id: str) -> Optional[Dict[str, Any]]:
        try:
            rules = self.ec2.describe_security_group_rules(SecurityGroupRuleIds=[rule_id]).get("SecurityGroupRules") or []
        except Exception as e:  # noqa: BLE001
            if _code(e) == "InvalidSecurityGroupRuleId.NotFound":
                return None
            raise
        rules = [r for r in rules if r.get("SecurityGroupRuleId") == rule_id and r.get("GroupId") == group_id]
        return rules[0] if len(rules) == 1 else None


def config_from_env(env: Dict[str, str]) -> Dict[str, str]:
    return {k: env.get(v, "") for k, v in CONFIG_ENV.items()}


def handler(event: Any, context: Any) -> Dict[str, Any]:  # pragma: no cover - AWS 실물에서만
    import boto3  # Lambda 런타임에 있음. 시험은 이 함수를 부르지 않는다.
    from botocore.config import Config
    # 호출 하나를 최대 약 16초(연결 3 + 읽기 5, 2회)로 묶어 MIN_LEFT_BEFORE_CREATE(45초) 안에 규칙·예약이 끝나게 한다.
    conf = Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 2, "mode": "standard"})
    aws = Boto3Aws(boto3.client("ec2", config=conf), boto3.client("ssm", config=conf), boto3.client("scheduler", config=conf))
    return grant(event, aws, dt.datetime.now(dt.timezone.utc), config_from_env(dict(os.environ)),
                 time_left=lambda: context.get_remaining_time_in_millis() / 1000.0)
