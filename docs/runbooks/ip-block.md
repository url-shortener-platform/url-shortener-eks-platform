# IP 차단(T3) 런북

공격하는 공인 IPv4 하나를 정한 시간(10·30·60분)만 API 80·443에서 403으로 막는다. 막을 IP는 이 문서·Issue·PR에 적지 않는다.

## 막기
Slack에서 approver·admin이 새 글로 요청한다. 같은 IP의 24시간 합계가 60분을 넘으면 화면 승인을 거친다.

## 지금 막힌 것 보기(IP는 나오지 않음)
```bash
kubectl -n url-shortener get ingressroute -l ops-exec/block=true -o custom-columns='NAME:.metadata.name,MINUTES:.metadata.annotations.ops-exec/minutes,REQUEST:.metadata.annotations.ops-exec/request-id,CREATED:.metadata.creationTimestamp'
```

## 일찍 풀기(관리자)
자동 해제는 기한이 지난 뒤 5분 안팎에 `ops-block/ops-block-expire`가 한다. 잘못 막았으면 기다리지 말고 손으로 푼다.
요청 하나만 풀 때는 위 표에서 자리를 확인하고 두 포트를 함께 지운다.
```bash
kubectl -n url-shortener delete ingressroute block-01-web block-01-websecure
```
모두 풀 때:
```bash
kubectl -n url-shortener delete ingressroute -l ops-exec/block=true
```
손으로 풀어도 24시간 합계에서는 빠지지 않는다. 다시 막을 때 승인이 필요할 수 있다.

## 자동 해제가 안 될 때
`kubectl -n ops-block get cronjob,job`으로 마지막 실행을 본다. 원인을 찾기 전에 위 명령으로 먼저 푼다.
