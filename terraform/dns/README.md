# terraform/dns — AI 운영 에이전트 DNS 레코드(하위 존)

운영 도메인 `bidservice.store`(가비아 → Route 53 위임) 아래에 **하위 존 `ops.bidservice.store`**를 두고,
AI 경로는 그 하위 존 안의 레코드만 바꾼다(설계 결정 2, T3). 상위 존의 `api`·`argocd` 레코드와 NS·SOA는 사람만 다룬다.

| 폴더 | 다루는 것 | apply |
|---|---|---|
| `zone/` | 하위 존 생성, 상위 존에 위임(NS) 한 줄 | 설치 때 사용자 터미널만 |
| `.`(이 폴더) | 하위 존 안의 레코드(A 별칭·CNAME·TXT) | 4단계부터 `apply.yml` + `dns-apply` 화면 승인 클릭(gha-dns 역할). 2단계는 apply 없음 |
| `../modules/dns_values/` | 값 검증(공급자 없음) | 없음. ops-check가 PR 값으로 plan·test |

## 값 파일

`surface.auto.tfvars.json`만 AI PR이 바꿀 수 있다(`ops/catalog.yaml`의 `dns_records`). 담당자 없는 파일이라 검사를 통과하면 자동 병합된다.

```json
{
  "dns_records": {
    "status": { "type": "A", "value": "traefik-nlb" },
    "docs": { "type": "CNAME", "value": "api.bidservice.store", "ttl": 600 },
    "_acme-challenge.status": { "type": "TXT", "value": "token" }
  }
}
```

- 이름: 하위 존 안의 상대 이름만(`status` → `status.ops.bidservice.store`). 밑줄 이름은 TXT만.
- 종류: A·CNAME·TXT만. NS·SOA 등은 거절.
- A: IP가 아니라 별칭(`traefik-nlb`)만. 실제 NLB 대상은 SSM `/urlshortener/dns-alias/<별칭>`에 사람이 둔 JSON(`dns_name`, `zone_id`)을 apply 때 읽는다.
- CNAME: `.bidservice.store`로 끝나는 호스트만. TXT: 255자 이하 ASCII. IP·비밀값 형식은 모든 값에서 거절. ttl 60~86400(기본 300). 20개까지.
- 같은 규칙이 세 곳에 있고 시험이 대조한다: `ops/catalog.yaml` · `ops/checks/catalog.py`(`dns_record_errors`) · `modules/dns_values/variables.tf`.

## 설치 때(4단계-3부터, 사용자 터미널)

1. 상위 존이 있는 계정을 조회해 `expected_account_id`로 정한다(기본값 없음). 11-02 기록상 상위 존은 옛 계정에 있었으므로 지금 계정을 먼저 확인한다.
2. backend: 핵심 root와 같은 state 버킷, 다른 key(`urlshortener/dns/zone.tfstate`, `urlshortener/dns/records.tfstate`).
3. `zone/` apply → 상위 존 위임 줄 확인(`dig ops.bidservice.store NS`). 하위 존 비용은 월 약 $0.50.
4. Traefik NLB가 생긴 뒤 SSM `/urlshortener/dns-alias/traefik-nlb`에 `{"dns_name": …, "zone_id": …}`를 String으로 둔다.
5. 레코드 root apply는 4단계 경로(apply.yml)로만 한다. 그 역할(gha-dns-plan·gha-dns-apply)과 OIDC 공급자는 `../github-oidc/`(4단계-3).

정리(destroy) 때 하위 존은 상위 존처럼 지우지 않는다(`prevent_destroy`). 레코드 root의 레코드는 정리할 수 있다.
