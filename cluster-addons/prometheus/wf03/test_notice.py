"""Offline template/routing contracts. Set WF03_AMTOOL to pinned v0.32.0."""
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import yaml
from prepare import build_candidate, build_prod, notice_template, render_values

ROOT=Path(__file__).resolve().parent


LIVE_SOURCE_ALIAS='eks-seoul'


class CandidateFixture:
    def setUp(self):
        # The transition input: values.yaml as it was before WF11 (byte copy).
        self.values=yaml.safe_load((ROOT/'legacy-values.yaml').read_text())

    def candidate(self,values=None):
        return build_candidate(values or self.values,source_alias='lab-seoul',investigation_channel='#ai-ops')


class CandidateTest(CandidateFixture, unittest.TestCase):
    def test_preserves_slack_destination_heartbeat_inhibition_and_intervals(self):
        before=copy.deepcopy(self.values); new=self.candidate()
        self.assertEqual(self.values,before)
        a=before['alertmanager']; b=new['alertmanager']
        self.assertEqual(a['alertmanagerSpec'],b['alertmanagerSpec'])
        self.assertEqual(a['config']['inhibit_rules'],b['config']['inhibit_rules'])
        self.assertEqual(a['config']['global'],b['config']['global'])
        for key in ('group_by','group_wait','repeat_interval','receiver'):
            self.assertEqual(a['config']['route'][key],b['config']['route'][key])
        self.assertEqual(a['config']['route']['routes'][0],b['config']['route']['routes'][0])
        for name in ('heartbeat-receiver','null'):
            self.assertEqual(next(r for r in a['config']['receivers'] if r['name']==name),next(r for r in b['config']['receivers'] if r['name']==name))
        old=next(r for r in a['config']['receivers'] if r['name']=='slack-notifications')['slack_configs'][0]
        new=next(r for r in b['config']['receivers'] if r['name']=='slack-notifications')['slack_configs'][0]
        self.assertEqual(old['api_url_file'],new['api_url_file']); self.assertTrue(new['send_resolved'])
        self.assertEqual(new['mrkdwn_in'],[]); self.assertFalse(new['link_names'])
        self.assertNotIn('channel',new)

    def test_explicit_transition_keeps_two_independent_receivers(self):
        config=self.candidate()['alertmanager']['config']
        self.assertEqual(config['route']['routes'][1:], [{'receiver':'slack-notifications','continue':True},{'receiver':'ai-events'}])
        event=next(r for r in config['receivers'] if r['name']=='ai-events')['webhook_configs'][0]
        self.assertEqual(event['url'],'https://ai-ops-webhook.ai-ops.svc:9443/v1/events')
        self.assertFalse(event['http_config']['follow_redirects']);self.assertEqual(event['timeout'],'5s')
        self.assertNotIn('ai-investigation',[r['name'] for r in config['receivers']])

    def test_unreviewed_routes_and_tls_rejected_without_input_mutation(self):
        for mutation in (
            lambda v:v['alertmanager']['config']['route']['routes'][0].update({'continue':True}),
            lambda v:v['alertmanager']['config']['route']['routes'].append({'receiver':'other'}),
            lambda v:v['alertmanager']['config']['receivers'][-1]['webhook_configs'][0]['http_config']['tls_config'].update({'insecure_skip_verify':True}),
            lambda v:v['alertmanager']['config']['receivers'][2]['slack_configs'][0].update({'api_url':'https://secret.invalid/'}),
        ):
            value=copy.deepcopy(self.values);mutation(value); before=copy.deepcopy(value)
            with self.assertRaises(ValueError): self.candidate(value)
            self.assertEqual(value,before)
        with self.assertRaises(ValueError):self.candidate(self.candidate())

    def test_configuration_cannot_inject_template_or_mentions(self):
        for source,channel in [('{{bad}}','#ai-ops'),('a/b','#ai-ops'),('ok','<!channel>'),('ok','#bad name')]:
            with self.assertRaises(ValueError):notice_template(source,channel)

    def test_alternate_config_sources_and_extra_slack_templates_are_rejected(self):
        for field,value in [('tplConfig',True),('useExistingSecret',True),('stringConfig','external')]:
            config=copy.deepcopy(self.values);config['alertmanager'][field]=value
            with self.assertRaises(ValueError):self.candidate(config)
        config=copy.deepcopy(self.values)
        config['alertmanager']['config']['receivers'][2]['slack_configs'][0]['pretext']='{{ .CommonLabels }}'
        with self.assertRaises(ValueError):self.candidate(config)


def receivers(config):
    return {r['name']:r for r in config['receivers']}


class LiveValuesTest(CandidateFixture, unittest.TestCase):
    """values.yaml(Argo가 배포하는 값)은 legacy 파일에서 prod 모드로 만든 결과와 같아야 한다(ops-agent 6단계-3e)."""
    def live(self):
        return yaml.safe_load((ROOT.parent/'values.yaml').read_text())

    def prod(self,values=None):
        return build_prod(values or self.values,source_alias=LIVE_SOURCE_ALIAS,investigation_channel='#ai-ops')

    def test_live_values_equal_the_generated_transition(self):
        before=copy.deepcopy(self.values)
        self.assertEqual(self.live(),self.prod())
        self.assertEqual(self.values,before)
        self.assertEqual((ROOT.parent/'values.yaml').read_text(),
                         render_values((ROOT/'legacy-values.yaml').read_text(),self.prod()))

    def test_live_values_differ_from_legacy_only_in_reviewed_places(self):
        live=self.live(); a=self.values['alertmanager']; b=live['alertmanager']
        self.assertEqual({k:v for k,v in live.items() if k!='alertmanager'},{k:v for k,v in self.values.items() if k!='alertmanager'})
        self.assertEqual({k:v for k,v in b['alertmanagerSpec'].items() if k!='secrets'},{k:v for k,v in a['alertmanagerSpec'].items() if k!='secrets'})
        # 없는 Secret이 목록에 있으면 파드가 뜨지 않는다. 옛 AI Secret은 남지 않아야 한다.
        self.assertEqual(b['alertmanagerSpec']['secrets'],['alertmanager-slack-secret','alertmanager-heartbeat-secret','alert-sender'])
        for key in ('global','inhibit_rules'): self.assertEqual(a['config'][key],b['config'][key])
        self.assertEqual({k:v for k,v in a['config']['route'].items() if k!='routes'},{k:v for k,v in b['config']['route'].items() if k!='routes'})
        for name in ('null','heartbeat-receiver'): self.assertEqual(receivers(a['config'])[name],receivers(b['config'])[name])
        notice=receivers(build_candidate(self.values,source_alias=LIVE_SOURCE_ALIAS,investigation_channel='#ai-ops')['alertmanager']['config'])['slack-notifications']
        notice['slack_configs'][0]['title_link']='{{ "" }}'
        self.assertEqual(receivers(b['config'])['slack-notifications'],notice)

    def test_live_routes(self):
        watchdog,ops,irm,rest=self.live()['alertmanager']['config']['route']['routes']
        self.assertEqual((watchdog['matchers'],watchdog['receiver'],watchdog['group_interval'],watchdog['repeat_interval']),
                         (['alertname="Watchdog"'],'heartbeat-receiver','1m','50s'))
        self.assertNotIn('continue',watchdog)
        self.assertEqual((ops['matchers'],ops['receiver'],ops['continue']),(['ai_ops="enabled"'],'ops-prod-alerts',True))
        self.assertEqual((irm['matchers'],irm['receiver'],irm['group_wait']),(['ai_ops="enabled"'],'irm-oncall','20m'))
        self.assertNotIn('continue',irm)
        self.assertEqual(ops['group_by'],irm['group_by'])
        self.assertEqual(rest,{'receiver':'slack-notifications'})

    def test_live_config_has_file_paths_only(self):
        config=self.live()['alertmanager']['config']; text=json.dumps(config,ensure_ascii=False)
        self.assertEqual(re.findall(r'https?://[^"\s]+',text),['https://slack.com/api/chat.postMessage'],'고정 주소는 Slack API 하나')
        for bad in (r'xox[a-z]-',r'hooks\.slack\.com',r'hc-ping\.com',r'grafana\.net',r'\b[CGUW][A-Z0-9]{8,}\b',r'\b[0-9]{12}\b'):
            self.assertIsNone(re.search(bad,text),bad)
        for old in ('ai-events','ai-investigation','ai-ops-alertmanager-auth','ai-ops.svc'):
            self.assertNotIn(old,(ROOT.parent/'values.yaml').read_text())
        mounted={'/etc/alertmanager/secrets/'+s for s in self.live()['alertmanager']['alertmanagerSpec']['secrets']}
        files=[]
        def walk(node):
            for k,v in (node.items() if isinstance(node,dict) else enumerate(node)):
                if isinstance(v,(dict,list)): walk(v)
                elif isinstance(k,str) and k.endswith('_file'): files.append(v)
        walk(config); files+=config['templates']
        self.assertEqual(sorted(files),['/etc/alertmanager/secrets/alert-sender/irm-url','/etc/alertmanager/secrets/alert-sender/ops-prod.tmpl',
            '/etc/alertmanager/secrets/alert-sender/token','/etc/alertmanager/secrets/alertmanager-heartbeat-secret/webhook-url',
            '/etc/alertmanager/secrets/alertmanager-slack-secret/webhook-url'])
        for f in files: self.assertIn(f.rsplit('/',1)[0],mounted,'마운트하지 않은 Secret을 가리킨다')

    def test_no_empty_strings_that_the_operator_would_drop(self):
        # operator가 빈 문자열 칸을 지우면 Slack 기본 제목·내부 링크가 되살아난다(12-22 lab 확인).
        config=self.live()['alertmanager']['config']
        for name in ('slack-notifications','ops-prod-alerts'):
            slack=receivers(config)[name]['slack_configs'][0]
            self.assertNotIn('',[v for v in slack.values() if isinstance(v,str)],name)
            for key in ('title','title_link','text'): self.assertIn(key,slack,name)
            self.assertEqual(slack['title_link'],'{{ "" }}')

    def test_prod_mode_rejects_unreviewed_input(self):
        def heartbeat(v): receivers(v['alertmanager']['config'])['heartbeat-receiver']['webhook_configs'][0]['send_resolved']=True
        for mutation in (heartbeat,
                         lambda v:v['alertmanager']['alertmanagerSpec']['secrets'].append('alert-sender'),
                         lambda v:v['alertmanager']['config'].update(templates=['/tmp/*.tmpl']),
                         lambda v:v['alertmanager']['config']['global'].update(http_config={'proxy_url':'http://proxy.invalid'}),
                         lambda v:v['alertmanager']['config']['inhibit_rules'].append({'target_matchers':['ai_ops="enabled"']}),
                         lambda v:v['alertmanager']['alertmanagerSpec'].update(configSecret='other'),
                         lambda v:v['alertmanager']['config']['receivers'].append({'name':'other'}),
                         lambda v:v['alertmanager']['config']['route']['routes'].append({'receiver':'other'})):
            value=copy.deepcopy(self.values);mutation(value)
            with self.assertRaises(ValueError): self.prod(value)
        with self.assertRaises(ValueError): self.prod(self.prod())

    def test_event_service_name_is_validated(self):
        for bad in ('ai-ops-events.ai-ops','https://x.y.svc','Ai.ai.svc','x.y.svc.cluster.local','a..svc'):
            with self.subTest(bad=bad),self.assertRaisesRegex(ValueError,'event receiver service'):
                build_candidate(self.values,source_alias='lab-seoul',investigation_channel='#ai-ops',event_service=bad)


@unittest.skipUnless(os.environ.get('WF03_AMTOOL'),'explicit local amtool binary required')
class LiveAlertmanagerTest(unittest.TestCase):
    """Pinned amtool against the deployed values.yaml config (not a candidate)."""
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.tool=os.environ['WF03_AMTOOL']
        self.assertIn('version 0.32.0',subprocess.check_output([self.tool,'--version'],stderr=subprocess.STDOUT,text=True))
        self.config=Path(self.temp.name)/'config.json'
        live=yaml.safe_load((ROOT.parent/'values.yaml').read_text())
        self.config.write_text(json.dumps(live['alertmanager']['config'],ensure_ascii=False))

    def test_live_config_checks_and_routes(self):
        subprocess.run([self.tool,'check-config',str(self.config)],capture_output=True,check=True,timeout=10)
        prod='ops-prod-alerts,irm-oncall'
        for labels,expected in [(['alertname=Watchdog'],'heartbeat-receiver'),
                                (['alertname=Watchdog','ai_ops=enabled'],'heartbeat-receiver'),
                                (['alertname=OpsApiMemoryHigh','ai_ops=enabled','cluster_id=urlshortener','namespace=url-shortener','severity=warning'],prod),
                                (['alertname=OpsVolumeUsageHigh','ai_ops=enabled','cluster_id=urlshortener','namespace=monitoring'],prod),
                                (['alertname=HighErrorRate','ai_ops=enabled'],prod),
                                (['alertname=NodeDown','cluster_id=urlshortener'],'slack-notifications'),
                                (['alertname=HighErrorRate','ai_ops=disabled'],'slack-notifications')]:
            with self.subTest(labels=labels):
                subprocess.run([self.tool,'config','routes','test','--config.file='+str(self.config),
                                '--verify.receivers='+expected,*labels],capture_output=True,check=True,timeout=10)

    def render(self,field,status,extra=()):
        slack=receivers(json.loads(self.config.read_text()))['ops-prod-alerts']['slack_configs'][0]
        ids=Path(self.temp.name)/'ops-prod.tmpl'
        ids.write_text('{{ define "ops.prod.channel" }}CTESTPROD1{{ end }}{{ define "ops.prod.agent" }}UTESTAGENT{{ end }}\n')
        labels={'alertname':'OpsApiMemoryHigh','namespace':'url-shortener','cluster_id':'urlshortener','ai_ops':'enabled'}
        data=Path(self.temp.name)/'data.json'
        data.write_text(json.dumps({'receiver':'ops-prod-alerts','status':status,'commonLabels':labels,'alerts':[{'status':status,'labels':labels,
            'annotations':{'summary':'api 메모리가 한도의 90%를 넘음'},'startsAt':'2026-12-22T08:00:00Z','endsAt':'2026-12-22T08:10:00Z','fingerprint':'0123456789abcdef'},*extra]}))
        return subprocess.check_output([self.tool,'template','render','--template.glob='+str(ids),
            '--template.text='+slack[field],'--template.data='+str(data)],text=True,timeout=10).rstrip('\n')

    def test_prod_message_matches_what_the_agent_parses(self):
        self.assertEqual(self.render('channel','firing'),'CTESTPROD1')
        firing=self.render('message_text','firing').split('\n')
        self.assertEqual(firing,['<@UTESTAGENT> *🚨 알람 발생: OpsApiMemoryHigh*','*위치:* url-shortener · urlshortener',
            '*요약:* api 메모리가 한도의 90%를 넘음','*시작:* 17:00:00 KST','*지문:* `0123456789abcdef`'])
        # ops-agent hermes/plugins/ops-fake/autochain.py의 FIRING_RE·FP_RE와 같은 식
        self.assertRegex(firing[0],r'🚨 알람 발생: ([A-Za-z][A-Za-z0-9_]{0,59})\*')
        self.assertRegex(firing[4],r'지문:\*?\s*`?([0-9a-f]{16})`?')
        for field in ('title','title_link','text'): self.assertEqual(self.render(field,'firing'),'')
        resolved=self.render('message_text','resolved')
        self.assertTrue(resolved.startswith('*✅ 알람 해소: OpsApiMemoryHigh*')); self.assertNotIn('<@',resolved)

    def test_prod_message_points_at_a_firing_alert_and_strips_mentions(self):
        def other(status,fp,summary): return {'status':status,'labels':{},'annotations':{'summary':summary},
            'startsAt':'2026-12-22T09:00:00Z','endsAt':'2026-12-22T09:10:00Z','fingerprint':fp}
        base=self.render('message_text','firing',[other('firing','b'*16,'둘째')])
        self.assertIn('0123456789abcdef',base); self.assertIn('발생 중 2건',base)
        # 묶음의 첫 알람이 이미 풀렸으면 발생 중인 알람의 지문·요약을 쓴다
        slack=self.mixed([other('resolved','a'*16,'풀림'),other('firing','b'*16,'<!channel> 발생')])
        self.assertIn('`'+'b'*16+'`',slack); self.assertNotIn('a'*16,slack); self.assertNotIn('<!channel>',slack); self.assertNotIn('같은 묶음',slack)

    def mixed(self,alerts):
        text=receivers(json.loads(self.config.read_text()))['ops-prod-alerts']['slack_configs'][0]['message_text']
        ids=Path(self.temp.name)/'ids.tmpl'; ids.write_text('{{ define "ops.prod.agent" }}UTESTAGENT{{ end }}')
        data=Path(self.temp.name)/'mixed.json'; data.write_text(json.dumps({'status':'firing','commonLabels':{'alertname':'X'},'alerts':alerts}))
        return subprocess.check_output([self.tool,'template','render','--template.glob='+str(ids),'--template.text='+text,
                                        '--template.data='+str(data)],text=True,timeout=10)


@unittest.skipUnless(os.environ.get('WF03_AMTOOL'),'explicit local amtool binary required')
class ActualAlertmanagerTest(CandidateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.directory=Path(self.temp.name)
        self.tool=os.environ['WF03_AMTOOL']
        version=subprocess.check_output([self.tool,'--version'],stderr=subprocess.STDOUT,text=True)
        self.assertIn('version 0.32.0',version)
        (self.directory/'notice.tmpl').write_text(notice_template('lab-seoul','#ai-ops'))
        self.config=self.directory/'config.json'
        self.config.write_text(json.dumps(self.candidate()['alertmanager']['config']))

    def render(self,alerts):
        data=self.directory/'data.json';data.write_text(json.dumps({'receiver':'slack-notifications','status':'firing','alerts':alerts}))
        return subprocess.check_output([self.tool,'template','render','--template.glob='+str(self.directory/'notice.tmpl'),
            '--template.text={{ template "wf03.notice" . }}','--template.data='+str(data)],text=True,timeout=10)

    def alert(self,**changes):
        value={'status':'firing','labels':{'alertname':'HighErrorRate','severity':'warning'},'annotations':{},
               'startsAt':'2026-11-18T21:00:00.123456789+09:00','endsAt':'2026-11-18T21:01:00+09:00','fingerprint':'0123456789abcdef'}
        value.update(changes);return value

    def test_real_config_and_routes_all_alerts_watchdog(self):
        subprocess.run([self.tool,'check-config',str(self.config)],capture_output=True,check=True,timeout=10)
        for labels,expected in [(['alertname=Watchdog','ai_ops=enabled'],'heartbeat-receiver'),
                                (['alertname=HighErrorRate','ai_ops=enabled'],'slack-notifications,ai-events'),
                                (['alertname=NodeDown'],'slack-notifications,ai-events')]:
            subprocess.run([self.tool,'config','routes','test','--config.file='+str(self.config),'--verify.receivers='+expected,*labels],capture_output=True,check=True,timeout=10)

    def test_real_nanosecond_offset_roundtrip_and_resolved(self):
        text=self.render([self.alert()])
        self.assertIn('al1/lab-seoul/0123456789abcdef/2026-11-18T12:00:00.123456789Z',text)
        same=self.render([self.alert(startsAt='2026-11-18T12:00:00.123456789Z')])
        self.assertEqual(text,same)
        resolved=self.render([self.alert(status='resolved')])
        self.assertIn('경보 해제',resolved);self.assertIn('해제 시각: 2026-11-18T12:01:00.000000000Z',resolved)

    def test_untrusted_annotation_and_label_not_forwarded(self):
        text=self.render([self.alert(annotations={'summary':'token=private-value','description':'<!channel> http://evil'},
            labels={'alertname':'<!channel>','severity':'<@USER>','namespace':'http://evil','service':'x'*1000})])
        for value in ('private-value','<!channel>','<@USER>','http://evil','x'*1000): self.assertNotIn(value,text)
        self.assertIn('미확인',text)

    def test_multi_alert_limit_and_invalid_fingerprint(self):
        alert=self.alert(labels={k:'x'*64 for k in ('alertname','cluster_id','namespace','workload','service','environment')})
        text=self.render([alert]*32)
        self.assertEqual(text.count('사건 참조: al1/'),3)
        self.assertIn('표시 상한',text);self.assertLess(len(text),3000)
        self.assertNotIn('al1/',self.render([self.alert(fingerprint='invalid')]))

    def test_slack_default_fallback_leak_and_candidate_inline_fields(self):
        data=self.directory/'unsafe.json'
        data.write_text(json.dumps({'status':'firing','receiver':'slack-notifications',
            'commonLabels':{'private_label':'synthetic-private-value'},'externalURL':'https://private.invalid/',
            'alerts':[self.alert()]}))
        def render(text):
            return subprocess.check_output([self.tool,'template','render','--template.glob='+str(self.directory/'notice.tmpl'),
                '--template.text='+text,'--template.data='+str(data)],text=True,timeout=10)
        self.assertIn('synthetic-private-value',render('{{ template "slack.default.fallback" . }}'))
        slack=next(r for r in self.candidate()['alertmanager']['config']['receivers'] if r['name']=='slack-notifications')['slack_configs'][0]
        output='\n'.join(render(slack[k]) for k in ('text','title','fallback'))
        self.assertEqual(slack['title_link'],'')
        self.assertNotIn('synthetic-private-value',output);self.assertNotIn('private.invalid',output)
        self.assertIn('al1/lab-seoul/0123456789abcdef/',output)


if __name__=='__main__':unittest.main()
