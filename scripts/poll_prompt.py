"""Poll a ComfyUI prompt until it completes; write result JSON atomically.

Usage:
  python3 poll_prompt.py <prompt_id> <tag> [server]
  e.g. python3 poll_prompt.py 49585d0a-... scail_jody http://192.168.0.123:12345

Writes /tmp/<tag>_poll.log (progress lines) and /tmp/<tag>_result.json
({prompt_id, status, completed, outputs[], elapsed}) when history appears.
Run detached (nohup) for long video jobs; check the result file in later steps.
"""
import json, subprocess, sys, time

args = [a for a in sys.argv[1:] if a != '--loop']
PID = args[0]
TAG = args[1] if len(args) > 1 else 'prompt'
SERVER = args[2] if len(args) > 2 else 'http://192.168.0.123:12345'
LOG = f'/tmp/{TAG}_poll.log'
RES = f'/tmp/{TAG}_result.json'

def curl_json(url):
    r = subprocess.run(['curl', '-s', '-m', '30', url], capture_output=True, text=True)
    if not r.stdout.strip():
        return None
    try:
        return json.loads(r.stdout)
    except Exception:
        return None

def main():
    t0 = time.time()
    with open(LOG, 'a') as f:
        f.write(f'START {PID} {time.strftime("%H:%M:%S")}\n'); f.flush()
    while True:
        d = curl_json(f'{SERVER}/history/{PID}')
        el = int(time.time() - t0)
        if d and PID in d:
            e = d[PID]
            st = e.get('status', {}) or {}
            outs = []
            for node, out in (e.get('outputs') or {}).items():
                for k in ('gifs', 'images', 'videos'):
                    for it in (out.get(k) or []):
                        outs.append(it.get('filename'))
            res = {'prompt_id': PID, 'status': st.get('status_str'),
                   'completed': st.get('completed'), 'outputs': outs, 'elapsed': el}
            tmp = RES + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(res, f)
            subprocess.run(['mv', tmp, RES])
            with open(LOG, 'a') as f:
                f.write(f'DONE {json.dumps(res)[:700]}\n'); f.flush()
            return
        with open(LOG, 'a') as f:
            f.write(f'poll elapsed={el}s alive={bool(d)}\n'); f.flush()
        time.sleep(20)

if __name__ == '__main__':
    if '--loop' in sys.argv:
        main()
    else:
        subprocess.Popen([sys.executable, '-u', __file__, '--loop', PID, TAG, SERVER],
                         start_new_session=True,
                         stdout=open(f'/tmp/{TAG}_poll_spawn.log', 'w'),
                         stderr=subprocess.STDOUT)
        print('spawned poller')
