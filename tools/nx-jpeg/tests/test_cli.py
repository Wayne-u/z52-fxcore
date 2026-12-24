import base64, hashlib, os, struct, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import xml.etree.ElementTree as ET
from PIL import Image
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import nxjpeg as app

def sample(curve=False):
    fields={0x100:b'0310',**{i:b'\x80\0' for i in range(0x1900,0x1f00,256)},0x1f00:bytes(28),0x2000:bytes(20)}
    if curve:fields[2]=bytes(578)
    return b'NCP\0'+b''.join(struct.pack('>II',k,len(v))+v for k,v in fields.items())+bytes(4)

class CLI(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.d=Path(t.name)
        self.raw=self.d/'相机 shot.NEF';self.raw.write_bytes(b'synthetic test fixture, not a real NEF')
        self.np=self.d/'样式.NP3';self.np.write_bytes(sample())
        self.out=self.d/'image.jpg';self.engine=self.d/'contract.py'
        self.engine.write_text("""import sys
from pathlib import Path
from PIL import Image
assert sys.argv[1:]==['input.nef','--ncp','profile.np3','--output','render.png']
assert Path('profile.np3').read_bytes().startswith(b'NCP')
assert Path('input.nef').read_bytes().startswith(b'synthetic')
Image.new('RGB',(20,16),(150,28,183)).save('render.png')
""",encoding='utf8')
    def cli(self,*args):
        return subprocess.run([sys.executable,str(ROOT/'nxjpeg.py'),str(self.raw),str(self.np),str(self.out),'--renderer',str(self.engine),'--wine',sys.executable,*args],capture_output=True)
    def test_sdk_contract(self):
        before=[hashlib.sha256(p.read_bytes()).digest() for p in (self.raw,self.np)]
        r=self.cli();self.assertEqual(r.returncode,0,r.stderr)
        with Image.open(self.out) as im:self.assertEqual((im.format,im.size),('JPEG',(20,16)))
        self.assertEqual(before,[hashlib.sha256(p.read_bytes()).digest() for p in (self.raw,self.np)])
        self.assertFalse(list(self.d.glob('.nxjpeg-*')))
    def test_refuse_overwrite(self):
        self.out.write_bytes(b'prior');self.assertNotEqual(self.cli().returncode,0);self.assertEqual(self.out.read_bytes(),b'prior')
    def test_curve_fail_then_explicit(self):
        self.np.write_bytes(sample(True));self.assertNotEqual(self.cli().returncode,0);self.assertFalse(self.out.exists());self.assertEqual(self.cli('--allow-partial').returncode,0)
    def test_bad_profile(self):
        self.np.write_bytes(b'garbage');self.assertNotEqual(self.cli().returncode,0)
    def test_truncated(self):
        self.np.write_bytes(sample()[:-5]);self.assertNotEqual(self.cli().returncode,0)
    def test_bad_png(self):
        self.engine.write_text("open('render.png','wb').write(b'bad')");self.assertNotEqual(self.cli().returncode,0);self.assertFalse(self.out.exists())
    def test_backend_exit(self):
        self.engine.write_text("raise SystemExit(13)");r=self.cli();self.assertNotEqual(r.returncode,0);self.assertIn(b'13',r.stderr);self.assertFalse(self.out.exists())
    def test_timeout(self):
        self.engine.write_text("import time;time.sleep(30)");self.assertNotEqual(self.cli('--timeout','1').returncode,0);self.assertFalse(self.out.exists())
    def test_nx_contract(self):
        def runner(cmd,**kwargs):
            self.assertEqual(cmd[1],'TCJ');job=dict(s.split('=',1) for s in Path(cmd[2]).read_text().splitlines());self.assertEqual(job['UsePreview'],'0')
            outer=ET.parse(job['SidecarFile']);inner=ET.fromstring(outer.find('.//{http://ns.nikon.com/nine/1.0/}NineEdits').text)
            blob=inner.find('.//ExportData').text;self.assertEqual(len(blob),int(inner.find('.//ExportDataSize').text));self.assertEqual(base64.b64decode(blob),self.np.read_bytes())
            Image.new('RGB',(31,19)).save(job['OutputFile']);return subprocess.CompletedProcess(cmd,0)
        with patch.object(app.subprocess,'run',runner):
            self.assertEqual(app.main([str(self.raw),str(self.np),str(self.out),'--backend','nx','--renderer',str(self.engine)]),0)
        with Image.open(self.out) as im:self.assertEqual(im.size,(31,19))

if __name__=='__main__':unittest.main()
