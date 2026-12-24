"""Offline candidate generator; never applies Helm, contacts Slack or reads Secrets."""
import argparse
import copy
import json
from pathlib import Path
import re
import yaml

ROOT = Path(__file__).resolve().parent


def notice_template(source_alias, investigation_channel):
    if not isinstance(source_alias,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}',source_alias):
        raise ValueError('invalid configured source alias')
    if not isinstance(investigation_channel,str) or not re.fullmatch(r'#[a-z0-9_-]{1,80}',investigation_channel):
        raise ValueError('invalid investigation channel display name')
    return (ROOT/'notice.tmpl').read_text().replace('__SOURCE_ALIAS__',source_alias).replace('__INVESTIGATION_CHANNEL__',investigation_channel)


LEGACY_EVENT_SERVICE = 'ai-ops-webhook.ai-ops.svc'
SERVICE = re.compile(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.svc')


def build_candidate(values, *, source_alias, investigation_channel, event_service=LEGACY_EVENT_SERVICE):
    """``event_service`` is the in-cluster DNS name of the event receiver Service
    (``<name>.<namespace>.svc``); it is both the URL host and the TLS server_name."""
    if not isinstance(event_service,str) or not SERVICE.fullmatch(event_service):
        raise ValueError('invalid event receiver service name')
    template = notice_template(source_alias,investigation_channel)
    result = copy.deepcopy(values)
    am = result['alertmanager']
    if am.get('tplConfig') or am.get('useExistingSecret') or am.get('stringConfig'):
        raise ValueError('alternate config source requires separate review')
    config = am['config']; route = config['route']
    routes=route.get('routes',[])
    if (len(routes)!=3 or route.get('receiver')!='slack-notifications' or route.get('group_by')!=['...']
            or routes[0].get('matchers')!=['alertname="Watchdog"'] or routes[0].get('receiver')!='heartbeat-receiver'
            or routes[0].get('continue',False) is not False
            or routes[1]!={'matchers':['ai_ops="enabled"'],'receiver':'ai-investigation','continue':True}
            or routes[2]!={'receiver':'slack-notifications'} or routes[0].get('routes')):
        raise ValueError('unreviewed routing; refusing to replace')
    receivers=config['receivers']; names=[r['name'] for r in receivers]
    if any(names.count(n)!=1 for n in ('slack-notifications','heartbeat-receiver','ai-investigation')) or 'ai-events' in names:
        raise ValueError('unexpected receivers')
    slack=next(r for r in receivers if r['name']=='slack-notifications')
    legacy=next(r for r in receivers if r['name']=='ai-investigation')
    directory='/etc/alertmanager/secrets/ai-ops-alertmanager-auth'
    expected={'name':'ai-investigation','webhook_configs':[{
        'url':'https://ai-ops-webhook.ai-ops.svc:9443/v1/alerts','send_resolved':True,'timeout':'5s','max_alerts':32,
        'http_config':{'authorization':{'type':'Bearer','credentials_file':directory+'/token'},'follow_redirects':False,
                       'tls_config':{'ca_file':directory+'/ca.crt','server_name':'ai-ops-webhook.ai-ops.svc'}}}]}
    if legacy!=expected or am['alertmanagerSpec']['secrets'].count('ai-ops-alertmanager-auth')!=1:
        raise ValueError('unreviewed event TLS/auth boundary')
    if (len(slack.get('slack_configs',[]))!=1 or slack['slack_configs'][0].get('api_url_file')!='/etc/alertmanager/secrets/alertmanager-slack-secret/webhook-url'
            or set(slack['slack_configs'][0]) - {'api_url_file','title','text','send_resolved','channel'}
            or slack['slack_configs'][0].get('send_resolved') is not True):
        raise ValueError('unreviewed Slack destination')
    # Candidate only: explicit transition from the legacy automatic route to metadata intake.
    route['routes']=[routes[0],{'receiver':'slack-notifications','continue':True},{'receiver':'ai-events'}]
    legacy['name']='ai-events'; legacy['webhook_configs'][0]['url']=f'https://{event_service}:9443/v1/events'
    legacy['webhook_configs'][0]['http_config']['tls_config']['server_name']=event_service
    text=template+'{{ template "wf03.notice" . }}'
    # The upstream fallback renders all common labels even when title is overridden.
    slack['slack_configs'][0].update(title='경보 발생·해제 사실',text=text,
        fallback='경보 발생·해제 사실: 채널의 사건 참조와 상세 내용을 확인하세요.',
        title_link='',mrkdwn_in=[],link_names=False)
    return result


# ── prod 모드(ops-agent 6단계-3e, 결정 ㉥ A) ─────────────────────────────
# EKS 알람을 ops-agent가 받는다. 값(봇 토큰·채널 ID·에이전트 ID·URL)은 설정에 넣지 않고 Secret 파일 경로만 둔다.
#   alert-sender                    token(alert-sender 봇 토큰), irm-url(Grafana IRM EKS 통합 URL), ops-prod.tmpl(아래 두 이름)
#   alertmanager-heartbeat-secret   webhook-url(Healthchecks EKS 체크)
#   alertmanager-slack-secret       webhook-url(기존 Incoming Webhook 공지)
# Slack channel 칸은 파일을 못 읽지만 템플릿은 받는다. 그래서 채널·에이전트 ID는 ops-prod.tmpl에 define으로 둔다.
OPS_SECRET = 'alert-sender'
OPS_DIR = '/etc/alertmanager/secrets/' + OPS_SECRET
OPS_TEMPLATE_FILE = OPS_DIR + '/ops-prod.tmpl'
LEGACY_AUTH_SECRET = 'ai-ops-alertmanager-auth'
AI_ALERT = ['ai_ops="enabled"']
# 글 꼴은 lab(ops-agent bin/target-alerts.py)과 같다. Hermes가 첫 줄과 지문으로 알람을 알아본다.
# 발생 글만 맨 앞에서 에이전트를 멘션하고 해소 글은 멘션하지 않는다.
OPS_MESSAGE = (
    '{{ if eq .Status "firing" }}<@{{ template "ops.prod.agent" . }}> *🚨 알람 발생: {{ .CommonLabels.alertname }}*'
    '{{ else }}*✅ 알람 해소: {{ .CommonLabels.alertname }}*{{ end }}\n'
    '*위치:* {{ .CommonLabels.namespace }} · {{ .CommonLabels.cluster_id }}\n'
    # 한 묶음에 해소된 알람이 섞여도 발생 중인 알람을 가리킨다(Hermes는 지문이 활성일 때만 조치한다).
    '{{ with index (or .Alerts.Firing .Alerts) 0 }}'
    '*요약:* {{ .Annotations.summary | reReplaceAll "[<>]" "" }}\n'
    '*시작:* {{ (.StartsAt | tz "Asia/Seoul").Format "15:04:05" }} KST\n'
    '*지문:* `{{ .Fingerprint }}`{{ end }}'
    '{{ if gt (len .Alerts.Firing) 1 }}\n*같은 묶음:* 발생 중 {{ len .Alerts.Firing }}건(위는 그중 하나){{ end }}')
# prometheus-operator는 설정을 다시 쓰면서 빈 문자열 칸을 지운다. 그러면 Slack 기본 제목·내부 Alertmanager 링크가
# 되살아난다(12-22 lab 확인). 그래서 빈 칸은 빈 글자를 내는 템플릿으로 둔다.
EMPTY = '{{ "" }}'
REVIEWED_GLOBAL = {'resolve_timeout': '5m'}
REVIEWED_INHIBIT = [{'source_matchers': ['severity="critical"'], 'target_matchers': ['severity="warning"'],
                     'equal': ['alertname', 'namespace', 'pod', 'service']}]


def build_prod(values, *, source_alias, investigation_channel):
    """검토된 원본(legacy)만 받아 prod 배포값을 만든다. 원본 검사와 공지 글은 build_candidate를 그대로 쓴다."""
    result = build_candidate(values, source_alias=source_alias, investigation_channel=investigation_channel)
    am = result['alertmanager']; config = am['config']; secrets = am['alertmanagerSpec']['secrets']
    if OPS_SECRET in secrets or 'templates' in config:
        raise ValueError('unreviewed ops secret or templates')
    if 'configSecret' in am['alertmanagerSpec'] or config['global'] != REVIEWED_GLOBAL or config['inhibit_rules'] != REVIEWED_INHIBIT:
        raise ValueError('unreviewed global, inhibition or config source')
    heartbeat = {'url_file': '/etc/alertmanager/secrets/alertmanager-heartbeat-secret/webhook-url',
                 'send_resolved': False, 'timeout': '10s'}
    receivers = {r['name']: r for r in config['receivers']}
    if set(receivers) != {'null', 'heartbeat-receiver', 'slack-notifications', 'ai-events'}:
        raise ValueError('unreviewed receivers')
    receivers['slack-notifications']['slack_configs'][0]['title_link'] = EMPTY
    if receivers['heartbeat-receiver'] != {'name': 'heartbeat-receiver', 'webhook_configs': [heartbeat]}:
        raise ValueError('unreviewed heartbeat receiver')
    # 옛 AI 수신기는 받는 쪽이 없다. Secret도 목록에서 빼야 한다(없는 Secret이 있으면 Alertmanager 파드가 뜨지 않는다).
    secrets[secrets.index(LEGACY_AUTH_SECRET)] = OPS_SECRET
    config['templates'] = [OPS_TEMPLATE_FILE]
    config['route']['routes'] = [
        # Healthchecks 체크 주기가 1분이다. 이름이 같은 Watchdog이 둘이어도 핑은 하나로 묶는다.
        # repeat이 group_interval과 같으면 시각 오차로 핑이 한 번씩 빠진다(0.32.0 실측). 그래서 조금 짧게 둔다.
        {'matchers': ['alertname="Watchdog"'], 'receiver': 'heartbeat-receiver', 'group_by': ['alertname'],
         'group_wait': '0s', 'group_interval': '1m', 'repeat_interval': '50s'},
        {'matchers': list(AI_ALERT), 'receiver': 'ops-prod-alerts', 'continue': True,
         'group_by': ['alertname', 'namespace'], 'group_wait': '15s', 'group_interval': '1m', 'repeat_interval': '4h'},
        # 바닥 경로: 20분 안에 풀리지 않으면 Hermes·노트북과 상관없이 IRM이 사람을 부른다.
        {'matchers': list(AI_ALERT), 'receiver': 'irm-oncall',
         'group_by': ['alertname', 'namespace'], 'group_wait': '20m', 'group_interval': '5m', 'repeat_interval': '4h'},
        {'receiver': 'slack-notifications'},
    ]
    config['receivers'] = [receivers['null'], receivers['heartbeat-receiver'], receivers['slack-notifications'],
        {'name': 'ops-prod-alerts', 'slack_configs': [{
            'api_url': 'https://slack.com/api/chat.postMessage',
            'http_config': {'authorization': {'type': 'Bearer', 'credentials_file': OPS_DIR + '/token'}, 'follow_redirects': False},
            'channel': '{{ template "ops.prod.channel" . }}', 'message_text': OPS_MESSAGE, 'title': EMPTY, 'title_link': EMPTY, 'text': EMPTY,
            'fallback': '{{ .CommonLabels.alertname }} {{ .Status }}', 'send_resolved': True}]},
        {'name': 'irm-oncall', 'webhook_configs': [{
            'url_file': OPS_DIR + '/irm-url', 'send_resolved': True, 'max_alerts': 50, 'timeout': '10s'}]}]
    return result


HEADER = """  # ops-agent 6단계-3e(2026-12-22): wf03/prepare.py --mode prod가 legacy-values.yaml에서 만든 설정이다.
  # 직접 고치지 말고 wf03/README.md의 명령으로 다시 만든다. 시험(test_live_values_*)이 생성 결과와의 일치를 강제한다.
"""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(str, lambda d, s: d.represent_scalar('tag:yaml.org,2002:str', s, style='|' if '\n' in s else None))


def render_values(source, value):
    """원본 글자(주석 포함)를 두고 Secret 한 줄과 Alertmanager config 블록만 생성 결과로 바꾼다."""
    head, sep, _ = source.partition('\n  config:\n')
    line = [l for l in head.split('\n') if l.strip().startswith('- ' + LEGACY_AUTH_SECRET)]
    if not sep or len(line) != 1:
        raise ValueError('unexpected values layout')
    head = head.replace(line[0], '      - ' + OPS_SECRET + '   # ops-agent 알람 봇 토큰·IRM URL·채널 템플릿 파일')
    body = yaml.dump({'config': value['alertmanager']['config']}, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=1000)
    text = head.rstrip('\n') + '\n\n' + HEADER + ''.join('  ' + l if l.strip() else l for l in body.splitlines(True))
    if yaml.safe_load(text) != value:
        raise ValueError('rendered values differ from the generated result')
    return text


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--values',type=Path,required=True)
    parser.add_argument('--source-alias',required=True)
    parser.add_argument('--investigation-channel',required=True)
    parser.add_argument('--event-service',default=LEGACY_EVENT_SERVICE,help='<service>.<namespace>.svc of the event receiver')
    parser.add_argument('--mode',choices=('candidate','prod'),default='candidate',
                        help='prod: ops-agent 수신 경로로 배포값(YAML)을 만든다')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.mode=='prod':
        if args.event_service!=LEGACY_EVENT_SERVICE: parser.error('--event-service는 prod 모드에서 쓰지 않는다')
        source=args.values.read_text()
        text=render_values(source,build_prod(yaml.safe_load(source),source_alias=args.source_alias,
                                             investigation_channel=args.investigation_channel))
        with args.output.open('x') as stream: stream.write(text)
        return
    value=build_candidate(yaml.safe_load(args.values.read_text()),source_alias=args.source_alias,
                          investigation_channel=args.investigation_channel,event_service=args.event_service)
    # Exclusive creation prevents silently overwriting a previously reviewed candidate.
    with args.output.open('x') as stream: json.dump(value,stream,ensure_ascii=False,indent=2)


if __name__=='__main__': main()
