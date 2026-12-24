#!/usr/bin/env python3
"""Render Nikon Flexible Color NP3 + NEF to JPEG or native 16-bit TIFF, without opening NX Studio."""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from PIL import Image, ImageOps
from support.sidecar import nksc

ROOT = Path(__file__).resolve().parent
MAX_PROFILE = 1024 * 1024

def profile(p):
    if p.suffix.lower() != '.np3': raise ValueError('Expected a .NP3 profile')
    if not 12 <= p.stat().st_size <= MAX_PROFILE: raise ValueError('Invalid NP3 size')
    b = p.read_bytes()
    if b[:4] != b'NCP\0': raise ValueError('Invalid NP3 header')
    i, fields = 4, {}
    while i+4 <= len(b):
        tag, = struct.unpack_from('>I', b, i); i += 4
        if not tag: break
        if i+4 > len(b): raise ValueError('Truncated NP3 length')
        n, = struct.unpack_from('>I', b, i); i += 4
        if n > len(b)-i or tag in fields: raise ValueError('Malformed NP3 fields')
        fields[tag] = b[i:i+n]; i += n
    else: raise ValueError('NP3 missing end marker')
    if not fields.get(0x0100): raise ValueError('NP3 version tag not found')
    for k,n in {**{i:1 for i in range(0x1900,0x1f00,0x100)},0x1f00:24,0x2000:19}.items():
        if len(fields.get(k,b'')) < n: raise ValueError('Only Flexible Color NP3 is supported')
    return b, fields

def exe_path(a):
    if a.renderer:
        exe = Path(a.renderer).expanduser().resolve()
    elif a.backend == 'sdk':
        exe = ROOT/'backend'/'nkfl-cli.exe'
    else:
        if sys.platform=='darwin':
            candidates=[Path('/Applications/Nikon Software/NX Studio/NX Studio.app/Contents/MacOS/SaveProcess')]
        else:
            vendor = Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'Nikon'
            candidates=[vendor/'NXStudio'/'SaveProcess.exe',vendor/'NX Studio'/'SaveProcess.exe']
            if vendor.is_dir(): candidates.extend(vendor.rglob('SaveProcess.exe'))
        exe=next((p for p in candidates if p.is_file()),candidates[0])
    if not exe.is_file(): raise ValueError(f'Renderer not found: {exe}. See README or use --renderer.')
    return exe

def jobfile(p, use_profile=True):
    # SaveProcess 1.10 on Windows treats 65535 as a resize request.
    # Zero leaves dimensions native, including the camera's active crop.
    values={'InputFile':p/'input.nef','OutputFile':p/'render.tif','SidecarFile':p/'profile.nksc' if use_profile else '',
            'Format':'FileType_TIFF','TiffOption':'ColorType_RGB16','JpegQuality':100,
            'ConvertWidth':0,'ConvertHeight':0,'ConvertTosRGB':1,'UsePreview':0,
            'ApplicationName':'NX_Studio','DevelopColorMode':0,'UpScaleRawSize':0,
            'DynamicRange':0,'HeifOption':0,'IsUseRGBProfileInstead':0,'TaskTypeSet':0}
    return ''.join(f'{k}={v}\n' for k,v in values.items())

def run(a):
    raw = a.raw.resolve(strict=True)
    if a.as_shot == (a.np3 is not None):
        raise ValueError('Choose exactly one NP3 or --as-shot')
    out = a.output.absolute()
    if raw.suffix.lower() != '.nef' or not raw.is_file(): raise ValueError('Only Nikon .NEF supported')
    native = out.suffix.lower() in {'.tif','.tiff'}
    if not out.parent.is_dir() or (not native and out.suffix.lower() not in {'.jpg','.jpeg'}):
        raise ValueError('Expected JPEG or TIFF and an existing output directory')
    if a.backend != 'nx' and (native or a.as_shot):
        raise ValueError('Native TIFF and --as-shot require --backend nx')
    if os.path.lexists(out): raise FileExistsError(f'Will not overwrite: {out}')
    if not 1<=a.quality<=100 or a.timeout<1: raise ValueError('Quality must be 1..100; timeout > 0')
    if not a.as_shot:
        b,tags = profile(a.np3.resolve(strict=True))
    exe = exe_path(a)
    if a.wine and a.backend!='sdk': raise ValueError('--wine is only for the Windows SDK backend on Linux')
    if a.backend=='sdk':
        if 2 in tags and not a.allow_partial:
            raise ValueError('Custom tone curve (tag 0x0002) unsupported by SDK adapter. Use --backend nx or explicitly --allow-partial.')
        print('SDK mode: sharpening/clarity are not reproduced.'+
              (' Ignoring custom tone curve (--allow-partial).' if 2 in tags else ''),file=sys.stderr)
    if any(c in str(out.parent) for c in '\r\n'): raise ValueError('Line breaks in work paths unsupported')
    # Windows SaveProcess should not be given WSL UNC paths. Render on
    # the local Windows volume, then publish on the destination volume.
    work = None if os.name == 'nt' and a.backend == 'nx' else out.parent
    with tempfile.TemporaryDirectory(prefix='.nxjpeg-',dir=work) as td:
        d=Path(td).resolve()
        shutil.copyfile(raw,d/'input.nef')  # never pass original into a proprietary process
        if a.backend=='sdk':
            (d/'profile.np3').write_bytes(b)
            cmd=([a.wine] if a.wine else [])+[str(exe),'input.nef','--ncp','profile.np3','--output','render.png']
            cwd=d; img=d/'render.png'; expected='PNG'
        else:
            if not a.as_shot:
                (d/'profile.nksc').write_text(nksc(b),encoding='utf-8')
            jf=d/'render.hyd'; jf.write_text(jobfile(d,not a.as_shot),encoding='utf-8')
            cmd=[str(exe),'TCJ',str(jf)]; cwd=exe.parent; img=d/'render.tif'; expected='TIFF'
        opts={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}
        with (d/'backend.log').open('wb') as log:
            res=subprocess.run(cmd,cwd=cwd,stdout=log,stderr=subprocess.STDOUT,timeout=a.timeout,check=False,**opts)
        if res.returncode or not img.is_file():
            with (d/'backend.log').open('rb') as log:
                log.seek(max(0,log.seek(0,2)-3000))
                tail=log.read().decode('utf8','replace')
            raise ValueError(f'Renderer failed ({res.returncode}), or missing {img.name}. {tail[-3000:]}')
        if native:
            with Image.open(img,formats=['TIFF']) as im:
                if im.mode != 'RGB' or im.tag_v2.get(258) != (16,16,16) or im.tag_v2.get(262)!=2:
                    raise ValueError('Expected native RGB16 TIFF from SaveProcess')
                im.load()
                dims=im.size
            # Keep the renderer bytes: a Pillow RGB re-save would lose low bits.
            publish(img,out)
            return out,dims
        jpg=d/'output.jpg'
        with Image.open(img,formats=[expected]) as im:
            im.load()
            if im.mode!='RGB': raise ValueError(f'Unexpected renderer pixels: {im.mode}')
            corrected=ImageOps.exif_transpose(im)
            kw={}
            if im.info.get('icc_profile'): kw['icc_profile']=im.info['icc_profile']
            corrected.save(jpg,format='JPEG',quality=a.quality,subsampling=0,**kw)
            dims=corrected.size
        with Image.open(jpg,formats=['JPEG']) as im:
            im.load()
            if dims!=im.size: raise ValueError('JPEG validation failed')
        publish(jpg,out)
        return out,dims

def publish(source,out):
    if os.name != 'nt':
        os.link(source,out)
        return
    with tempfile.TemporaryDirectory(prefix='.nxpublish-',dir=out.parent) as td:
        stage=Path(td)/out.name
        shutil.copyfile(source,stage)
        os.rename(stage,out)  # Windows refuses existing destinations

def jobs(args):
    if not args.batch:
        return [args]
    if not args.raw.is_dir() or not args.output.is_dir():
        raise ValueError('Batch input and output must be existing directories')
    if args.batch == 'tif' and args.backend != 'nx':
        raise ValueError('Batch TIFF requires --backend nx')
    files=sorted(f for f in args.raw.iterdir() if f.suffix.lower()=='.nef' and f.is_file())
    if not files:
        raise ValueError('No .NEF files in input directory')
    planned=[]
    names=set()
    for f in files:
        job=argparse.Namespace(**vars(args))
        job.raw=f
        job.output=args.output/(f.stem+'.'+args.batch)
        name=job.output.name.casefold()
        if name in names or os.path.lexists(job.output):
            raise FileExistsError(f'Batch destination already used: {job.output}')
        names.add(name)
        planned.append(job)
    return planned

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('raw',type=Path);p.add_argument('np3',type=Path,nargs='?');p.add_argument('output',type=Path)
    p.add_argument('--batch',choices=['jpg','tif'],help='Process NEFs in an input directory into an existing output directory')
    p.add_argument('--as-shot',action='store_true',help='NX only: use the NEF settings without a sidecar, omit NP3')
    p.add_argument('--backend',choices=['sdk','nx'],default='sdk',help='sdk (default); nx = experimental installed NX Studio SaveProcess')
    p.add_argument('--renderer',help='Absolute path to the chosen backend executable')
    p.add_argument('--wine',help='Path to Wine loader (SDK on Linux only)')
    p.add_argument('--allow-partial',action='store_true',help='Allow ignoring SDK-unsupported custom tone curve')
    p.add_argument('--quality',type=int,default=95);p.add_argument('--timeout',type=int,default=300)
    a=p.parse_args(argv)
    try:
        for job in jobs(a):
            out,size=run(job)
            fmt='RGB16 TIFF' if out.suffix.lower() in {'.tif','.tiff'} else 'JPEG'
            print(f'{out} [{size[0]} x {size[1]} {fmt}]',flush=True)
    except (OSError,ValueError,subprocess.SubprocessError,Image.DecompressionBombError) as e:
        print(f'nxjpeg: {e}',file=sys.stderr)
        return 1
    return 0

if __name__=='__main__': sys.exit(main())
