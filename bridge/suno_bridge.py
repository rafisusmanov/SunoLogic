#!/usr/bin/env python3
"""Standalone Suno MCP client. No ChatGPT dependency. Python 3.9+, macOS Keychain."""
import http.server as http_server
import base64, hashlib, json, os, pathlib, secrets, subprocess, sys, time, urllib.error, urllib.parse, urllib.request, uuid, webbrowser

SERVER = 'https://api.suno.com/mcp'
APP = pathlib.Path.home() / 'Library/Application Support/Suno Logic'
SERVICE = 'SunoLogic.MCP.v1'
SCOPES = ['api:v0','profile:read','library:read','library:write','library:search','credits:spend','download','offline_access']
class BridgeError(Exception): pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): return None


def http(url, method='GET', payload=None, headers=None, limit=16*1024*1024, redirects=False):
    if urllib.parse.urlsplit(url).scheme != 'https': raise BridgeError('HTTPS is required')
    req=urllib.request.Request(url, data=payload, headers={'User-Agent':'SunoLogic/0.1', **(headers or {})}, method=method)
    try:
        opener=urllib.request.build_opener() if redirects else urllib.request.build_opener(NoRedirect())
        with opener.open(req, timeout=90) as r:
            data=r.read(limit+1)
            if len(data)>limit: raise BridgeError('Server response exceeds size limit')
            return data, r.headers
    except urllib.error.HTTPError as e:
        # Do not expose signed URLs or bearer tokens in logs.
        msg='HTTP '+str(e.code)
        try:
            j=json.loads(e.read(8192)); msg += ': '+str(j.get('error_description') or j.get('message') or j.get('error') or '')[:500]
        except Exception: pass
        raise BridgeError(msg) from None
    except urllib.error.URLError as e: raise BridgeError('Network error: '+str(e.reason)[:200]) from None

def getjson(url): return json.loads(http(url)[0])
def postjson(url, obj): return json.loads(http(url,'POST',json.dumps(obj).encode(),{'Content-Type':'application/json'})[0])
def form(url, obj): return json.loads(http(url,'POST',urllib.parse.urlencode(obj).encode(),{'Content-Type':'application/x-www-form-urlencoded'})[0])
def keychain_read():
    p=subprocess.run(['/usr/bin/security','find-generic-password','-s',SERVICE,'-a','oauth','-w'],capture_output=True,text=True)
    return json.loads(p.stdout) if p.returncode==0 else None

def keychain_write(data):
    # security's argv is transiently visible to same-user processes; do not print it.
    p=subprocess.run(['/usr/bin/security','add-generic-password','-U','-s',SERVICE,'-a','oauth','-w',json.dumps(data)],capture_output=True,text=True)
    if p.returncode: raise BridgeError('Cannot store authorization in macOS Keychain')

def metadata():
    resource=None
    for url in ['https://api.suno.com/.well-known/oauth-protected-resource/mcp','https://api.suno.com/.well-known/oauth-protected-resource']:
        try: resource=getjson(url); break
        except BridgeError: pass
    if not resource or not resource.get('authorization_servers'): raise BridgeError('Suno OAuth resource discovery unavailable; no private API fallback')
    issuer=resource['authorization_servers'][0].rstrip('/')
    p=urllib.parse.urlsplit(issuer)
    if p.scheme!='https' or not (p.hostname=='suno.com' or (p.hostname or '').endswith('.suno.com')): raise BridgeError('Unexpected OAuth issuer')
    base=p.scheme+'://'+p.netloc
    auth=None
    for url in [base+'/.well-known/oauth-authorization-server'+p.path, issuer+'/.well-known/openid-configuration']:
        try: auth=getjson(url); break
        except BridgeError: pass
    if not auth: raise BridgeError('Suno OAuth authorization discovery unavailable')
    for field in ['authorization_endpoint','token_endpoint','registration_endpoint']:
        if field in auth:
            host=urllib.parse.urlsplit(auth[field]);
            if host.scheme!='https' or not (host.hostname=='suno.com' or (host.hostname or '').endswith('.suno.com')): raise BridgeError('Unexpected Suno OAuth endpoint: '+field)
    return resource, auth

def login():
    resource, auth=metadata()
    verifier=secrets.token_urlsafe(48); state=secrets.token_urlsafe(32)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    callback={}
    class Handler(http_server.BaseHTTPRequestHandler):
        def log_message(self,*a): pass
        def do_GET(self):
            u=urllib.parse.urlsplit(self.path); q=urllib.parse.parse_qs(u.query)
            if u.path!='/callback' or q.get('state',[''])[0]!=state:
                self.send_error(400,'Invalid OAuth callback'); return
            callback.update({k:v[0] for k,v in q.items()}); self.send_response(200); self.send_header('Content-Type','text/plain; charset=utf-8'); self.end_headers(); self.wfile.write(b'Suno Logic: authorization received. Return to Logic Pro.')
    with http_server.HTTPServer(('127.0.0.1',0),Handler) as server:
        redirect='http://127.0.0.1:%d/callback'%server.server_port
        if not auth.get('registration_endpoint'): raise BridgeError('Suno does not advertise dynamic client registration. A registered client ID is required; contact Suno.')
        scopes=resource.get('scopes_supported') or auth.get('scopes_supported') or SCOPES
        scope=' '.join(x for x in SCOPES if x in scopes)
        reg=postjson(auth['registration_endpoint'],{'client_name':'Suno Logic (personal AU)','redirect_uris':[redirect],'grant_types':['authorization_code','refresh_token'],'response_types':['code'],'token_endpoint_auth_method':'none','scope':scope})
        client=reg['client_id']; resource_url=resource.get('resource',SERVER)
        args={'response_type':'code','client_id':client,'redirect_uri':redirect,'state':state,'code_challenge':challenge,'code_challenge_method':'S256','scope':scope,'resource':resource_url}
        url=auth['authorization_endpoint']+('&' if '?' in auth['authorization_endpoint'] else '?')+urllib.parse.urlencode(args)
        if not webbrowser.open(url): subprocess.run(['/usr/bin/open',url],check=True)
        server.timeout=1; deadline=time.monotonic()+180
        while not callback and time.monotonic()<deadline: server.handle_request()
        if not callback.get('code'): raise BridgeError('Authorization cancelled, denied or timed out')
        token=form(auth['token_endpoint'],{'grant_type':'authorization_code','code':callback['code'],'client_id':client,'redirect_uri':redirect,'code_verifier':verifier,'resource':resource_url})
    token.update({'client_id':client,'token_endpoint':auth['token_endpoint'],'resource':resource_url,'expires_at':time.time()+int(token.get('expires_in',900))})
    keychain_write(token); return token

def credentials(interactive=False):
    data=keychain_read()
    if not data:
        if interactive: return login()
        raise BridgeError('Click Connect Suno first')
    if float(data.get('expires_at',0))>time.time()+60: return data
    if data.get('refresh_token'):
        try:
            fresh=form(data['token_endpoint'],{'grant_type':'refresh_token','refresh_token':data['refresh_token'],'client_id':data['client_id'],'resource':data['resource']})
            data.update(fresh); data['expires_at']=time.time()+int(fresh.get('expires_in',900)); keychain_write(data); return data
        except BridgeError:
            if not interactive: raise BridgeError('Authorization expired; click Connect Suno again')
    if interactive: return login()
    raise BridgeError('Authorization expired; click Connect Suno again')

def decode_rpc(raw):
    try: return [json.loads(raw)]
    except (json.JSONDecodeError,UnicodeDecodeError): pass
    result=[]; data=[]
    for line in raw.decode('utf-8').splitlines()+['']:
        if line.startswith('data:'): data.append(line[5:].lstrip())
        elif not line and data:
            result.append(json.loads('\n'.join(data))); data=[]
    return result

def unwrap(result):
    structured=result.get('structuredContent')
    if isinstance(structured,dict): obj=structured
    else:
        obj=None
        for part in result.get('content',[]):
            if part.get('type')=='text':
                try: obj,_=json.JSONDecoder().raw_decode(part['text'].lstrip()); break
                except (ValueError,KeyError): pass
        if obj is None: raise BridgeError('Unrecognized MCP result: '+str(result.get('content',''))[:250])
    if not isinstance(obj,dict): raise BridgeError('Unexpected MCP payload type')
    if result.get('isError') or (obj.get('error') and not obj.get('status')): raise BridgeError(str(obj.get('message') or obj.get('error') or obj)[:500])
    return obj

class MCP:
    def __init__(self, token):
        self.token=token; self.session=None; self.version='2025-03-26'; self.serial=0
        init=self.rpc('initialize',{'protocolVersion':self.version,'capabilities':{},'clientInfo':{'name':'Suno Logic','version':'0.1.0'}})
        self.version=init.get('protocolVersion',self.version)
        self.rpc('notifications/initialized',{},notification=True)
        self.tools={}; cursor=None
        while True:
            result=self.rpc('tools/list',{'cursor':cursor} if cursor else {})
            for tool in result.get('tools',[]): self.tools[tool['name']]=tool
            cursor=result.get('nextCursor')
            if not cursor: break
    def rpc(self,method,params,notification=False):
        self.serial+=1; msg={'jsonrpc':'2.0','method':method,'params':params}
        if not notification: msg['id']=self.serial
        h={'Authorization':'Bearer '+self.token,'Content-Type':'application/json','Accept':'application/json, text/event-stream','MCP-Protocol-Version':self.version}
        if self.session: h['Mcp-Session-Id']=self.session
        raw,headers=http(SERVER,'POST',json.dumps(msg).encode(),h)
        self.session=headers.get('Mcp-Session-Id',self.session)
        if notification: return {}
        for answer in decode_rpc(raw):
            if answer.get('id')==self.serial:
                if 'error' in answer: raise BridgeError(str(answer['error'].get('message','MCP error'))[:500])
                return answer['result']
        raise BridgeError('No matching MCP response')
    def call(self,name,args):
        key=next((k for k in self.tools if k.replace('_','-')==name),None)
        if not key: raise BridgeError('Suno tool not available: '+name)
        return unwrap(self.rpc('tools/call',{'name':key,'arguments':args}))

def wait_clip(client,id,seconds=240):
    end=time.monotonic()+seconds
    while True:
        v=client.call('audio-retrieve',{'id':id})
        if v.get('status')=='complete': return v
        if v.get('status') in ('error','failed'): raise BridgeError(str(v.get('error') or 'Suno generation failed'))
        if time.monotonic()>end: raise BridgeError('Clip still processing: '+id+'; check Suno library; do not generate again blindly')
        time.sleep(3)

def upload(client,path):
    p=pathlib.Path(path)
    if not p.is_file() or p.stat().st_size>64*1024*1024: raise BridgeError('Reference missing or exceeds 64 MB')
    s=client.call('audio-upload-create',{'title':p.stem[:200]})
    id=s.get('id') or s.get('upload_session_id'); url=s.get('upload_url')
    if not id or not url: raise BridgeError('Suno did not provide a direct upload session')
    http(url,'PUT',p.read_bytes(),{},limit=1024*1024)
    client.call('audio-upload-complete',{'id':id}); return wait_clip(client,id)

def save_url(url,path,kind):
    data,_=http(url,limit=128*1024*1024,redirects=True)
    if kind=='midi' and not data.startswith(b'MThd'): raise BridgeError('Invalid MIDI response')
    if kind=='wav' and not (data[:4] in (b'RIFF',b'RF64') and data[8:12]==b'WAVE'): raise BridgeError('Invalid WAV response')
    p=pathlib.Path(path); p.parent.mkdir(parents=True,exist_ok=True); tmp=p.with_suffix(p.suffix+'.tmp'); tmp.write_bytes(data); tmp.replace(p); return str(p)

def execute(client,req):
    action=req['action']
    if action=='connect':
        u=client.call('account-usage',{}); a=u.get('suno_account',{}); return {'message':str(a.get('plan',{}).get('name','Connected'))+' | '+str(a.get('credits_remaining','?'))+' generation credits | '+str(a.get('download_credits_remaining','?'))+' downloads','tools':sorted(client.tools),'usage':u}
    if action=='generate':
        instrument=req.get('instrument','').strip(); description=req.get('description','').strip(); bpm=int(req['bpm']); key=req.get('key',''); bars=int(req['bars']); meter=int(req.get('meter',4)); denominator=int(req.get('denominator',4))
        if not instrument or not 1<=bpm<=300 or not 1<=bars<=64 or not 1<=meter<=16 or denominator not in (1,2,4,8,16): raise BridgeError('Invalid musical parameters')
        duration=bars*meter*4/denominator*60/bpm
        prompt=f'Isolated {instrument} only, no vocals, no backing instruments. {bpm} BPM, {meter}/{denominator}, {bars} bars, key {key or "as reference"}. {description}'
        idem=req['request_id']; mode=req.get('mode','loop')
        if mode=='reference':
            ref=upload(client,req['reference'])
            # Edit request is experimental: server may return the whole mix, not an isolated stem.
            r=client.call('audio-create',{'description':(f'Using {ref.get("title","the reference")}, create a new complementary {instrument} part, preserving the exact timing, chord progression and musical feel. Return only the new instrument, not the original mix. '+prompt)[:3000],'reference_audio_ids':[ref['id']],'idempotency_key':idem})
        elif mode in ('loop','sample'):
            args={'description':prompt[:500],'tempo':bpm,'loop':mode=='loop','idempotency_key':idem,'title':('Suno Logic - '+instrument)[:256]}
            if key: args['key']=key
            r=client.call('sounds-create',args)
        else:
            r=client.call('audio-create',{'description':prompt[:3000],'instrumental':True,'duration':max(15,min(360,round(duration))),'idempotency_key':idem})
        ids=r.get('clip_ids') or ([r['id']] if r.get('id') else [])
        if not ids: raise BridgeError('No clip IDs returned')
        # Persist IDs before polling, so a timeout never conceals a charged generation.
        recovery=pathlib.Path(req['output_dir'])/'last_generation.json'; recovery.parent.mkdir(parents=True,exist_ok=True); recovery.write_text(json.dumps({'ids':ids,'request_id':idem}))
        clips=[]
        for id in ids:
            try: clips.append(wait_clip(client,id))
            except BridgeError as e: clips.append({'id':id,'status':'unavailable','error':str(e)})
        return {'message':'Generation finished or submitted. Check each take; harmony and isolation are not guaranteed.','clips':clips}
    if action in ('midi','wav','analysis','retrieve'):
        id=str(uuid.UUID(req['clip_id']))
        if action=='retrieve': return {'message':'Clip status','clips':[client.call('audio-retrieve',{'id':id})]}
        if action=='analysis':
            deadline=time.monotonic()+75
            while True:
                analysis=client.call('audio-analysis',{'id':id})
                if analysis.get('status')!='processing' or time.monotonic()>deadline: break
                time.sleep(3)
            return {'message':'Suno analysis','analysis':analysis}
        out=pathlib.Path(req['output_dir'])
        if action=='midi':
            end=time.monotonic()+180
            while True:
                r=client.call('audio-midi',{'id':id})
                if r.get('status')=='ok': break
                if r.get('status')!='processing' or time.monotonic()>end: raise BridgeError('MIDI: '+str(r.get('status'))+'; '+str(r.get('reason','')))
                time.sleep(3)
            path=save_url(r['url'],out/(id+'.mid'),'midi'); return {'message':'MIDI ready (all returned instrument tracks)','midi':path,'instruments':r.get('instruments',[])}
        r=client.call('audio-download',{'id':id,'format':'wav','confirm':False})
        if r.get('status')=='requires_credit':
            if not req.get('confirm_download'): return {'message':'WAV requires one download credit. Not spent.','requires_credit':True}
            r=client.call('audio-download',{'id':id,'format':'wav','confirm':True})
        if not r.get('url'): raise BridgeError('WAV not ready: '+str(r.get('status','unknown')))
        return {'message':'WAV ready','wav':save_url(r['url'],out/(id+'.wav'),'wav')}
    raise BridgeError('Unknown action')

def main():
    if len(sys.argv)!=3: return 2
    request=pathlib.Path(sys.argv[1]); output=pathlib.Path(sys.argv[2]); result={}
    try:
        req=json.loads(request.read_text()); token=credentials(req['action']=='connect'); client=MCP(token['access_token']); result=execute(client,req); result['ok']=True
    except Exception as e: result={'ok':False,'message':str(e)[:800] if isinstance(e,BridgeError) else 'Bridge failure: '+type(e).__name__+' (see setup and schema compatibility)'}
    temp=output.with_suffix('.tmp'); temp.write_text(json.dumps(result,ensure_ascii=False)); temp.replace(output)
    return 0 if result['ok'] else 1
if __name__=='__main__': sys.exit(main())
