#!/usr/bin/env python3
"""Matched loopback HTTP experiment, using only Python's standard library.

No real AWS credentials or network endpoints are accepted. No existing resources
are reused; generated resource names are recorded, and only those are cleaned up.
"""
import argparse, datetime, hashlib, hmac, http.client, json, math, os, platform
import statistics, time, uuid, xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlencode, urlsplit

REGION = 'us-east-1'
WORKLOADS = ('s3','dynamodb','sqs','event_to_sqs')
TARGETS = {'dynamodb':('DynamoDB_20120810','1.0'),
           'sqs':('AmazonSQS','1.0'),'events':('AWSEvents','1.1')}
DIGEST = lambda b: hashlib.sha256(b).hexdigest()

class Client:
    def __init__(self, endpoint):
        p=urlsplit(endpoint)
        if p.scheme!='http' or p.hostname!='127.0.0.1' or not p.port or p.path not in ('','/') or p.query or p.fragment or p.username:
            raise ValueError('Only http://127.0.0.1:<port> is allowed')
        self.host=f'127.0.0.1:{p.port}'
        self.port=p.port
    def request(self, service, method, path, body=b'', headers=None, expected=(200,), timeout=5):
        # The generated paths contain ASCII unreserved characters and slashes only.
        now=datetime.datetime.now(datetime.timezone.utc)
        date=now.strftime('%Y%m%d'); stamp=now.strftime('%Y%m%dT%H%M%SZ')
        headers={k.lower():v for k,v in (headers or {}).items()}
        headers.update({'host':self.host,'x-amz-date':stamp,'x-amz-content-sha256':DIGEST(body)})
        signed=';'.join(sorted(headers))
        canonical=''.join(f'{k}:{headers[k].strip()}\n' for k in sorted(headers))
        request='\n'.join([method,path,'',canonical,signed,DIGEST(body)])
        scope=f'{date}/{REGION}/{service}/aws4_request'
        string='\n'.join(['AWS4-HMAC-SHA256',stamp,scope,DIGEST(request.encode())])
        key=b'AWS4test'
        for part in (date,REGION,service,'aws4_request'):
            key=hmac.digest(key,part.encode(),'sha256')
        signature=hmac.new(key,string.encode(),'sha256').hexdigest()
        headers['authorization']=f'AWS4-HMAC-SHA256 Credential=test/{scope}, SignedHeaders={signed}, Signature={signature}'
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=max(.1,timeout))
        try:
            conn.request(method,path,body=body,headers=headers)
            response=conn.getresponse(); data=response.read()
            if response.status not in expected:
                raise RuntimeError(f'{service} {method} {path}: HTTP {response.status}; {data[:300]!r}')
            return data
        finally:
            conn.close()
    def rpc(self, svc, op, payload, timeout=5):
        target,ver=TARGETS[svc]
        data=self.request(svc,'POST','/',json.dumps(payload,separators=(',',':')).encode(),
            {'content-type':'application/x-amz-json-'+ver,'x-amz-target':target+'.'+op}, timeout=timeout)
        return json.loads(data or b'{}')
    def account(self):
        data=self.request('sts','POST','/',urlencode({'Action':'GetCallerIdentity','Version':'2011-06-15'}).encode(),
                          {'content-type':'application/x-www-form-urlencoded'})
        return next(x.text for x in ET.fromstring(data).iter() if x.tag.split('}')[-1]=='Account')
    def health(self,name):
        path='/_localcloud/health' if name=='LocalCloud' else '/_localstack/health'
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)
        try:
            conn.request('GET',path); res=conn.getresponse(); data=res.read()
            if res.status!=200: raise RuntimeError(f'{name} health HTTP {res.status}')
            return json.loads(data)
        finally: conn.close()

def require(expr, message):
    if not expr: raise AssertionError(message)

def run_workload(c, work, n, warmup, tag):
    # Independent resource set for every target/block/workload.
    record={'workload':work,'resource_prefix':tag,'scheduled':n,'warmup_requested':warmup,
            'warmup_completed':0,'samples':[],'checks':{},'cleanup_errors':[]}
    cleanup=[]
    def rpc(s,o,p,timeout=5): return c.rpc(s,o,p,timeout)
    def add_cleanup(f): cleanup.append(f)
    def recv_ack(queue,expected,event=False):
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            msgs=rpc('sqs','ReceiveMessage',{'QueueUrl':queue,'MaxNumberOfMessages':1,'WaitTimeSeconds':0,'VisibilityTimeout':30},
                     timeout=deadline-time.monotonic()).get('Messages',[])
            if msgs:
                msg=msgs[0]
                body=json.loads(msg['Body'])['detail'] if event else msg['Body']
                require(body==expected,'Unexpected message payload')
                rpc('sqs','DeleteMessage',{'QueueUrl':queue,'ReceiptHandle':msg['ReceiptHandle']},
                    timeout=deadline-time.monotonic())
                require(time.monotonic()<=deadline,'Acknowledgement exceeded observation deadline')
                return
            if not event: raise AssertionError('Immediate SQS receive returned no message')
            time.sleep(.01)
        raise TimeoutError('Event-to-SQS observation deadline exceeded')
    try:
        if work=='s3':
            bucket=tag
            c.request('s3','PUT','/'+bucket)
            add_cleanup(lambda:c.request('s3','DELETE','/'+bucket,expected=(204,200)))
            keys=set()
            def drop_objects():
                for k in sorted(keys):
                    c.request('s3','DELETE',f'/{bucket}/{k}',expected=(204,200))
            add_cleanup(drop_objects)
            payload=b'x'*4096
            def cycle(i):
                key=f'obj-{i}'; keys.add(key); path=f'/{bucket}/{key}'
                c.request('s3','PUT',path,payload)
                require(c.request('s3','GET',path)==payload,'S3 bytes differ')
            def probe():
                c.request('s3','GET',f'/{bucket}/missing-object',expected=(404,))
        elif work=='dynamodb':
            rpc('dynamodb','CreateTable',{'TableName':tag,'KeySchema':[{'AttributeName':'id','KeyType':'HASH'}],
                'AttributeDefinitions':[{'AttributeName':'id','AttributeType':'S'}],'BillingMode':'PAY_PER_REQUEST'})
            add_cleanup(lambda:rpc('dynamodb','DeleteTable',{'TableName':tag}))
            deadline=time.monotonic()+30
            while rpc('dynamodb','DescribeTable',{'TableName':tag})['Table']['TableStatus']!='ACTIVE':
                if time.monotonic()>deadline: raise TimeoutError('Table readiness timeout')
                time.sleep(.2)
            def cycle(i):
                item={'id':{'S':f'item-{i}'},'payload':{'S':'x'*1024}}
                rpc('dynamodb','PutItem',{'TableName':tag,'Item':item})
                result=rpc('dynamodb','GetItem',{'TableName':tag,'Key':{'id':item['id']},'ConsistentRead':True})
                require(result.get('Item')==item,'DynamoDB item differs')
            def probe():
                result=rpc('dynamodb','GetItem',{'TableName':tag,'Key':{'id':{'S':'missing-item'}},'ConsistentRead':True})
                require(not result.get('Item'),'Missing item returned data')
        else:
            attrs={'VisibilityTimeout':'30','ReceiveMessageWaitTimeSeconds':'0'}
            if work=='event_to_sqs':
                account=c.account()
                rulearn=f'arn:aws:events:{REGION}:{account}:rule/{tag}'
                queuearn=f'arn:aws:sqs:{REGION}:{account}:{tag}'
                attrs['Policy']=json.dumps({'Version':'2012-10-17','Statement':[{'Effect':'Allow',
                    'Principal':{'Service':'events.amazonaws.com'},'Action':'sqs:SendMessage',
                    'Resource':queuearn,'Condition':{'ArnEquals':{'aws:SourceArn':rulearn}}}]})
            queue=rpc('sqs','CreateQueue',{'QueueName':tag,'Attributes':attrs})['QueueUrl']
            add_cleanup(lambda:rpc('sqs','DeleteQueue',{'QueueUrl':queue}))
            if work=='sqs':
                def cycle(i):
                    msg='m'*1024+str(i)
                    rpc('sqs','SendMessage',{'QueueUrl':queue,'MessageBody':msg})
                    recv_ack(queue,msg)
            else:
                arn=rpc('sqs','GetQueueAttributes',{'QueueUrl':queue,'AttributeNames':['QueueArn']})['Attributes']['QueueArn']
                rpc('events','PutRule',{'Name':tag,'EventPattern':json.dumps({'source':[tag]}),'State':'ENABLED'})
                add_cleanup(lambda:rpc('events','DeleteRule',{'Name':tag}))
                r=rpc('events','PutTargets',{'Rule':tag,'Targets':[{'Id':'target','Arn':arn}]})
                require(r.get('FailedEntryCount')==0,'PutTargets rejected entry')
                add_cleanup(lambda:rpc('events','RemoveTargets',{'Rule':tag,'Ids':['target']}))
                def cycle(i):
                    detail={'i':i}
                    r=rpc('events','PutEvents',{'Entries':[{'Source':tag,'DetailType':'sample','Detail':json.dumps(detail)}]})
                    require(r.get('FailedEntryCount')==0,'PutEvents rejected entry')
                    recv_ack(queue,detail,True)
            def probe():
                reply=rpc('sqs','ReceiveMessage',{'QueueUrl':queue,'MaxNumberOfMessages':1,'WaitTimeSeconds':0})
                require(not reply.get('Messages'),'Queue not empty after acknowledged cycles')
        for i in range(warmup):
            cycle(i);record['warmup_completed']+=1
        for i in range(n):
            start=time.perf_counter_ns()
            try:
                cycle(i)
                entry={'index':i,'status':'pass'}
            except Exception as exc:
                entry={'index':i,'status':'fail','error':f'{type(exc).__name__}: {exc}'}
            entry['elapsed_ms']=(time.perf_counter_ns()-start)/1e6
            record['samples'].append(entry)
        try:
            probe();record['checks']['negative_or_empty']='pass'
        except Exception as exc:
            record['checks']['negative_or_empty']={'status':'fail','error':str(exc)}
    except Exception as exc:
        record['setup_or_warmup_error']=f'{type(exc).__name__}: {exc}'
    finally:
        for f in reversed(cleanup):
            try: f()
            except Exception as exc: record['cleanup_errors'].append(str(exc))
    return record

def summarize(blocks,names):
    summary={}
    for name in names:
        summary[name]={}
        for work in WORKLOADS:
            rows=[r for b in blocks for r in b['runs'] if r['backend']==name and r['workload']==work]
            xs=[s['elapsed_ms'] for r in rows for s in r['samples'] if s['status']=='pass']
            failed=sum(s['status']=='fail' for r in rows for s in r['samples'])
            planned=sum(r['scheduled'] for r in rows)
            x=sorted(xs)
            q=lambda p: x[math.ceil(p*len(x))-1] if x else None
            medians=[statistics.median([s['elapsed_ms'] for s in r['samples'] if s['status']=='pass'])
                     for r in rows if any(s['status']=='pass' for s in r['samples'])]
            summary[name][work]={'scheduled':planned,'passed':len(x),'failed':failed,'not_run':planned-len(x)-failed,
                'median_success_ms':statistics.median(x) if x else None,'p95_success_ms':q(.95),'p99_success_ms':q(.99),
                'successful_cycles_per_measured_second':1000*len(x)/sum(s['elapsed_ms'] for r in rows for s in r['samples']) if x else None,
                'block_medians_ms':medians,'negative_or_empty_passed':sum(r['checks'].get('negative_or_empty')=='pass' for r in rows)}
    return summary

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--localcloud',default='http://127.0.0.1:4566')
    p.add_argument('--localstack',default='http://127.0.0.1:14566')
    p.add_argument('--localcloud-only',action='store_true',help='Smoke test; not comparative evidence')
    p.add_argument('--blocks',type=int,default=5);p.add_argument('--cycles',type=int,default=100);p.add_argument('--events',type=int,default=10)
    p.add_argument('--localcloud-version',required=True);p.add_argument('--localstack-version',default='not supplied')
    p.add_argument('--localstack-plan',default='not supplied')
    p.add_argument('--output',type=Path,default=Path('comparison_results.json'))
    a=p.parse_args()
    if min(a.blocks,a.cycles,a.events)<1: p.error('Counts must be positive')
    if not a.localcloud_only and (a.localstack_version=='not supplied' or a.localstack_plan=='not supplied'): p.error('Record LocalStack image tag/digest and plan')
    clients={'LocalCloud':Client(a.localcloud)}
    if not a.localcloud_only:
        clients['LocalStack']=Client(a.localstack)
        if clients['LocalCloud'].port==clients['LocalStack'].port: p.error('Use two distinct ports')
    runid=uuid.uuid4().hex[:10]
    cpu=next((l.split(':',1)[1].strip() for l in Path('/proc/cpuinfo').read_text().splitlines() if l.startswith('model name')),'unknown') if Path('/proc/cpuinfo').exists() else 'unknown'
    result={'study':'matched-loopback-v1','run_id':runid,'timestamp_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'mode':'localcloud-only' if a.localcloud_only else 'paired-comparison',
            'environment':{'platform':platform.platform(),'python':platform.python_version(),'cpu':cpu,'logical_cpus':os.cpu_count()},
            'configuration':{'region':REGION,'blocks':a.blocks,'cycles_per_block':a.cycles,'events_per_block':a.events,
                'warmup_sync':10,'warmup_events':3,'fresh_connection_each_request':True,'credentials':'synthetic test/test',
                'LocalCloud_version':a.localcloud_version,'LocalStack_version':a.localstack_version,'LocalStack_plan':a.localstack_plan},
            'endpoints':{},'blocks':[]}
    for name,c in clients.items():
        result['endpoints'][name]={'url':'http://'+c.host,'health':c.health(name)}
    def save():
        result['summary']=summarize(result['blocks'],clients)
        temp=a.output.with_suffix(a.output.suffix+'.tmp')
        temp.write_text(json.dumps(result,indent=2)+'\n');temp.replace(a.output)
    save()
    for block in range(a.blocks):
        order=list(clients)
        if block%2: order.reverse()
        b={'block':block+1,'order':order,'runs':[]};result['blocks'].append(b)
        for name in order:
            for j,work in enumerate(WORKLOADS):
                tag=f'lc-exp-{runid}-{block+1}-{j}'
                print(f'Block {block+1}/{a.blocks}: {name} / {work}',flush=True)
                r=run_workload(clients[name],work,a.events if work=='event_to_sqs' else a.cycles,3 if work=='event_to_sqs' else 10,tag)
                r['backend']=name;b['runs'].append(r);save()
                print(f"  {sum(x['status']=='pass' for x in r['samples'])}/{r['scheduled']} passed; setup/warmup error: {r.get('setup_or_warmup_error','none')}",flush=True)
    print(json.dumps(result['summary'],indent=2))
    print(f'Wrote {a.output}')
    return 0 if all(v['passed']==v['scheduled'] for s in result['summary'].values() for v in s.values()) else 1
if __name__=='__main__':
    raise SystemExit(main())
