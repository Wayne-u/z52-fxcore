"""Compare independently exported sRGB JPEGs of the same RAW/settings (not a color certification)."""
import argparse, math
from PIL import Image, ImageOps, ImageChops, ImageStat
p=argparse.ArgumentParser(description=__doc__)
for n in ('result','reference','neutral'):p.add_argument(n,help='sRGB JPEG; neutral is NX GUI export with the preset disabled')
a=p.parse_args()
def read(f):
    with Image.open(f) as im:return ImageOps.exif_transpose(im).convert('RGB')
got,ref,neutral=map(read,(a.result,a.reference,a.neutral))
if got.size!=ref.size or got.size!=neutral.size:p.exit(2,'Different dimensions/orientation; check exporter settings first.\n')
def rmse(a,b):
    stat=ImageStat.Stat(ImageChops.difference(a,b))
    return math.sqrt(sum(x*x for x in stat.rms)/3)
match,baseline,separation=rmse(got,ref),rmse(got,neutral),rmse(ref,neutral)
print(f'8-bit RGB RMSE (lower = closer): result/reference={match:.4f}, result/neutral={baseline:.4f}, reference/neutral={separation:.4f}')
if separation<1: p.exit(2,'Inconclusive: use a stronger color change for the diagnostic.\n')
if match>=baseline:p.exit(1,'Result is not closer to the reference preset than neutral. Check profile application.\n')
print('Closer to the reference preset than neutral; this alone does not prove color equivalence.')
