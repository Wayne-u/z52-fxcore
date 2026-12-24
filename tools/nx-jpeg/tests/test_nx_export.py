"""NX native output contracts without a local NX Studio dependency."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nxjpeg


def rgb16():
    # Little-endian, 2x1 RGB strip. Deliberately nonzero low bytes.
    tags = [(256,4,1,2), (257,4,1,1), (258,3,3,122), (259,3,1,1),
            (262,3,1,2), (273,4,1,128), (277,3,1,3), (278,4,1,1), (279,4,1,12)]
    return (struct.pack('<2sHIH', b'II', 42, 8, len(tags)) +
            b''.join(struct.pack('<HHII', *t) for t in tags) +
            struct.pack('<I9H', 0,16,16,16, 1,256,513,1023,32767,65535))


class TestNX(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / 'a.NEF'
        self.raw.write_bytes(b'test')
        self.out = self.root / 'result.tif'
        self.args = ['--as-shot','--backend','nx','--renderer',__file__]

    def render(self, cmd, **kwargs):
        job = dict(s.split('=',1) for s in Path(cmd[2]).read_text().splitlines())
        self.assertEqual(job['SidecarFile'], '')
        self.assertEqual((job['ConvertWidth'],job['ConvertHeight'],job['UsePreview']), ('0','0','0'))
        Path(job['OutputFile']).write_bytes(rgb16())
        return subprocess.CompletedProcess(cmd,0)

    def test_preserve_low_bits(self):
        with patch.object(nxjpeg.subprocess,'run',self.render):
            self.assertEqual(nxjpeg.main(self.args+[str(self.raw),str(self.out)]),0)
        self.assertEqual(self.out.read_bytes(),rgb16())

    def test_reject_8bit(self):
        def fake(cmd, **kwargs):
            Image.new('RGB',(2,1)).save(Path(cmd[2]).with_suffix('.tif'))
            return subprocess.CompletedProcess(cmd,0)
        with patch.object(nxjpeg.subprocess,'run',fake):
            self.assertEqual(nxjpeg.main(self.args+[str(self.raw),str(self.out)]),1)
        self.assertFalse(self.out.exists())

    def test_batch_preflight(self):
        dest = self.root/'dest'
        dest.mkdir()
        (self.root/'z.nef').write_bytes(b'test')
        prior = dest/'z.tif'
        prior.write_bytes(b'prior')
        args = self.args + ['--batch','tif',str(self.root),str(dest)]
        with patch.object(nxjpeg.subprocess,'run',self.render):
            self.assertEqual(nxjpeg.main(args),1)
            self.assertFalse((dest/'a.tif').exists())
            self.assertEqual(prior.read_bytes(),b'prior')
            prior.unlink()
            self.assertEqual(nxjpeg.main(args),0)
        self.assertEqual((dest/'a.tif').read_bytes(),rgb16())
        self.assertEqual(prior.read_bytes(),rgb16())
