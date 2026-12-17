import sys, pathlib, tempfile, unittest, unittest.mock as mock
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'bridge'))
import suno_bridge as b
ID='ab33b60e-2d1e-449e-b6f8-b516653c7f61'
class Fake:
    def __init__(self): self.calls=[]; self.tools={'sounds-create':{},'audio-create':{}}
    def call(self,name,args):
        self.calls.append((name,args))
        if name=='account-usage':return {'suno_account':{'plan':{'name':'Premier'},'credits_remaining':6200}}
        if name in ('sounds-create','audio-create'):return {'clip_ids':[ID]}
        if name=='audio-retrieve':return {'id':args['id'],'status':'complete','title':'Test'}
        if name=='audio-midi':return {'status':'ok','url':'https://example.com/x.mid','instruments':[{'name':'Violin'}]}
        if name=='audio-download':return {'status':'requires_credit'} if not args['confirm'] else {'status':'ok','url':'https://example.com/x.wav'}
        raise AssertionError(name)
class Tests(unittest.TestCase):
    def setUp(self):self.d=tempfile.TemporaryDirectory(); self.f=Fake(); self.req={'action':'generate','instrument':'Violin','description':'Legato','bpm':112,'key':'Am','bars':8,'mode':'loop','request_id':'test-id','output_dir':self.d.name}
    def tearDown(self):self.d.cleanup()
    def test_loop(self):
        r=b.execute(self.f,self.req);self.assertEqual(r['clips'][0]['id'],ID);self.assertEqual(self.f.calls[0][1]['tempo'],112);self.assertEqual(self.f.calls[0][1]['key'],'Am');self.assertTrue((pathlib.Path(self.d.name)/'last_generation.json').exists())
    def test_reference(self):
        self.req.update(mode='reference',reference='/tmp/ref.wav')
        with mock.patch.object(b,'upload',return_value={'id':ID,'title':'Reference'}):b.execute(self.f,self.req)
        self.assertEqual(self.f.calls[0][0],'audio-create');self.assertEqual(self.f.calls[0][1]['reference_audio_ids'],[ID]);self.assertNotIn('duration',self.f.calls[0][1])
    def test_midi_no_wav(self):
        with mock.patch.object(b,'save_url',return_value='x.mid'):r=b.execute(self.f,{'action':'midi','clip_id':ID,'output_dir':self.d.name})
        self.assertEqual(r['midi'],'x.mid');self.assertEqual([x[0] for x in self.f.calls],['audio-midi'])
    def test_wav_no_credit_without_confirmation(self):
        r=b.execute(self.f,{'action':'wav','clip_id':ID,'output_dir':self.d.name});self.assertTrue(r['requires_credit']);self.assertEqual(len(self.f.calls),1);self.assertFalse(self.f.calls[0][1]['confirm'])
    def test_wav_confirm(self):
        with mock.patch.object(b,'save_url',return_value='x.wav'):r=b.execute(self.f,{'action':'wav','clip_id':ID,'output_dir':self.d.name,'confirm_download':True})
        self.assertEqual(r['wav'],'x.wav');self.assertTrue(self.f.calls[-1][1]['confirm'])
    def test_sse_and_content(self):
        self.assertEqual(b.decode_rpc(b'event: message\ndata: {"id":1,"result":{}}\n\n')[0]['id'],1)
        self.assertEqual(b.unwrap({'content':[{'type':'text','text':'{"id":"abc"}\nExtra note'}]})['id'],'abc')
    def test_invalid_midi(self):
        with mock.patch.object(b,'http',return_value=(b'bad',{})):
            with self.assertRaises(b.BridgeError):b.save_url('https://example.com',pathlib.Path(self.d.name)/'x.mid','midi')
    def test_bad_reference_no_generation(self):
        self.req.update(mode='reference',reference='/not/a/file')
        with self.assertRaises(b.BridgeError):b.execute(self.f,self.req)
        self.assertEqual(self.f.calls,[])
if __name__=='__main__':unittest.main()
