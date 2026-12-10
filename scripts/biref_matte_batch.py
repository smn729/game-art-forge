"""Batch BiRefNet-HR matting for a frame sequence via remote ComfyUI.

Usage:
  python3 biref_matte_batch.py --frames-dir DIR --out-dir DIR --prefix NAME --count N
      [--server http://192.168.0.123:12345] [--start 1]

Frames are read as f_{i:02d}.png from frames-dir; RGBA results (port 0 of
BiRefNetRMBG, background=Alpha) are written to out-dir with the same names.
Resumable: existing outputs > 1000B are skipped. Uploads use unique names
(<prefix>_fNN.png) because ComfyUI auto-renames collisions with " (1)".
All HTTP goes through curl subprocesses (no urllib; see project rules).
Note: the internal '--loop' flag must not consume the next arg (parser fix, v1.32.1).
"""
import subprocess, sys, json, os, time

opts = {}
argv = sys.argv[1:]
i = 0
while i < len(argv):
    a = argv[i]
    if a == '--loop':
        i += 1
        continue
    if a.startswith('--') and i + 1 < len(argv):
        opts[a[2:]] = argv[i + 1]
        i += 2
    else:
        i += 1

FRAMES = opts['frames-dir']
OUTDIR = opts['out-dir']
PREFIX = opts.get('prefix', 'biref')
COUNT = int(opts.get('count', '17'))
START = int(opts.get('start', '1'))
HOST = opts.get('server', 'http://192.168.0.123:12345')
LOG = f'/tmp/biref_{PREFIX}.log'

if '--loop' not in sys.argv:
    log = open(LOG, 'w')
    p = subprocess.Popen([sys.executable, '-u', __file__, '--loop',
                          '--frames-dir', FRAMES, '--out-dir', OUTDIR,
                          '--prefix', PREFIX, '--count', str(COUNT),
                          '--start', str(START), '--server', HOST],
                         stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True, close_fds=True)
    print('pid', p.pid)
    sys.exit(0)

os.makedirs(OUTDIR, exist_ok=True)

def curl_json(args, timeout=60):
    r = subprocess.run(['curl', '-s', '-m', str(timeout)] + args, capture_output=True, text=True)
    if not r.stdout.strip():
        return None
    return json.loads(r.stdout)

for n in range(START, START + COUNT):
    src = os.path.join(FRAMES, 'f_%02d.png' % n)
    out = os.path.join(OUTDIR, 'f_%02d.png' % n)
    if os.path.exists(out) and os.path.getsize(out) > 1000:
        print('SKIP %d exists' % n, flush=True)
        continue
    up_name = '%s_f%02d.png' % (PREFIX, n)
    r = subprocess.run(['curl', '-s', '-m', '120', '-F', 'image=@' + src,
                        HOST + '/upload/image'], capture_output=True, text=True)
    up = json.loads(r.stdout)
    fname = up.get('name', up_name)
    wf = {
        "1": {"class_type": "LoadImage", "inputs": {"image": fname, "upload": "image"}},
        "2": {"class_type": "BiRefNetRMBG", "inputs": {
            "image": ["1", 0], "model": "BiRefNet-HR", "sensitivity": 1.0,
            "mask_blur": 0, "mask_offset": 0, "invert_output": False,
            "refine_foreground": True, "unload_model": False,
            "background": "Alpha", "background_color": "#222222"}},
        "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0], "filename_prefix": "biref_" + PREFIX}}
    }
    body = {"prompt": wf, "client_id": "biref-batch-%s-%02d" % (PREFIX, n)}
    bf = f'/tmp/biref_{PREFIX}_submit.json'
    json.dump(body, open(bf, 'w'))
    resp = curl_json(['-X', 'POST', '-H', 'Content-Type: application/json', '--data', '@' + bf, HOST + '/prompt'], timeout=30)
    pid = resp.get('prompt_id') if resp else None
    if not pid:
        print('FRAME %d SUBMIT-FAIL %s' % (n, str(resp)[:300]), flush=True)
        continue
    print('FRAME %d submitted %s' % (n, pid), flush=True)
    done = False
    for _ in range(60):
        time.sleep(3)
        h = curl_json([HOST + '/history/' + pid], timeout=30)
        if h and pid in h:
            v = h[pid]
            st = v.get('status', {}).get('status_str')
            if st == 'success':
                imgs = v.get('outputs', {}).get('3', {}).get('images', [])
                if imgs:
                    fn = imgs[0]['filename']
                    subprocess.run(['curl', '-sL', '-m', '60',
                                    HOST + '/view?filename=' + fn + '&type=output',
                                    '-o', out], check=False)
                    sz = os.path.getsize(out) if os.path.exists(out) else 0
                    print('FRAME %d SAVED %s %d bytes' % (n, out, sz), flush=True)
                done = True
                break
            if st == 'error':
                print('FRAME %d ERROR %s' % (n, str(v.get('status'))[:400]), flush=True)
                done = True
                break
    if not done:
        print('FRAME %d TIMEOUT' % n, flush=True)
print('ALL_DONE', flush=True)
