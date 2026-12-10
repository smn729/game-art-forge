"""Deterministic cycle-window extraction for SCAIL outputs (SKILL.md §9.4).

Frame-count authority is the action cycle itself (N frames), never the
SCAIL output count. Protocol:
  - Guide input to SCAIL is N + E frames: one full cycle (N) plus E extra
    context frames (the head of the next cycle). E of ~12-16 covers the
    measured chunk-start warm-up zone (~8 frames) plus truncation (k<=3);
    2N input (E=N) works but wastes generation, 1.5N is enough for N>=24.
  - SCAIL output is M-k frames (k = truncation, measured by probing both
    files). Which side is truncated is NOT assumed.
  - The deliverable cycle is window [O-N-3, O-3): N consecutive output
    frames with >=3 reserve frames on BOTH sides (Owner rule). Any N
    consecutive frames of a periodic action are one full cycle, so the
    loop seam is a normal step regardless of which side SCAIL truncated;
    the tail reserve (>=3) absorbs the measured truncation (k<=3), and
    maximizing the front reserve pushes the window head past the
    warm-up zone (~8 frames). Both reserves are asserted from measured
    counts, and the seam gate below verifies the result on pixels.
  - A programmatic seam gate verifies the extracted window: seam diff,
    first-step diff and max step diff vs. the median step diff.

All counts come from ffprobe; nothing is eyeballed. Exit codes:
0 ok, 2 count/assert fail, 3 seam gate fail.

Usage:
  python3 frame_window.py --cycle N --input-mp4 GUIDE.mp4 \
      --output-mp4 SCAIL_OUT.mp4 --out-dir FRAMES_OUT
  python3 frame_window.py --selftest
"""
import argparse, json, os, subprocess, sys

WARMUP_FRAMES = 8  # measured chunk-start warm-up zone (idle/run raw outputs)

def probe_count(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                        '-count_frames', '-show_entries', 'stream=nb_read_frames',
                        '-of', 'default=noprint_wrappers=1:nokey=1', path],
                       capture_output=True, text=True)
    return int(r.stdout.strip())

MIN_RESERVE = 3  # Owner rule: reserve >=3 frames before and after the window

def compute_window(n, m, o):
    """Pure window math. Returns (start, end, k). Raises ValueError on bad counts.

    Window = [O-N-MIN_RESERVE, O-MIN_RESERVE): tail reserve exactly
    MIN_RESERVE (absorbs measured truncation k<=3), front reserve
    maximized (start) so the window head clears the warm-up zone.
    """
    if m <= n:
        raise ValueError(f'input frames {m} must exceed one cycle N={n} (need context frames)')
    k = m - o
    if k < 0:
        raise ValueError(f'output frames {o} > input {m} (k={k} < 0)')
    if o < n + 2 * MIN_RESERVE:
        raise ValueError(
            f'output frames {o} < N+2*reserve {n + 2 * MIN_RESERVE} '
            f'(cannot reserve >={MIN_RESERVE} frames on both sides; feed more input)')
    start = o - n - MIN_RESERVE
    return start, start + n, k

def predict_output(m, chunk_frames=81):
    """SCAIL2-Easy single-chunk output count (nodes.py _wan_frame_count_floor)."""
    if m > chunk_frames:
        raise ValueError(f'M={m} > chunk_frames={chunk_frames}: multi-chunk budgeting unsupported')
    return 1 + ((m - 1) // 4) * 4

def budget_input(n, front=8, tail=3, chunk_frames=81):
    """Smallest input M whose predicted output covers N + front + tail reserves."""
    o_needed = n + front + tail
    m = 1 + ((o_needed - 1 + 3) // 4) * 4  # cover up to the 1-mod-4 grid
    o = predict_output(m, chunk_frames)
    assert o >= o_needed
    return m, o

def extract_window(mp4, start, n, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    vf = f"select='between(n,{start},{start + n - 1})'"
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', mp4,
                    '-vf', vf, '-fps_mode', 'vfr', '-frames:v', str(n),
                    os.path.join(out_dir, 'f_%02d.png')], check=True)

def seam_gate(out_dir, n):
    from PIL import Image
    import numpy as np
    frames = []
    for i in range(1, n + 1):
        p = os.path.join(out_dir, 'f_%02d.png' % i)
        frames.append(np.array(Image.open(p).convert('RGB')).astype(int))
    diffs = [float(np.abs(frames[i + 1] - frames[i]).mean()) for i in range(n - 1)]
    seam = float(np.abs(frames[0] - frames[-1]).mean())
    med = float(np.median(diffs)) if diffs else 0.0
    mx = float(np.max(diffs)) if diffs else 0.0
    r = lambda a: round(a / med, 2) if med > 0 else None
    return {
        'median_step_diff': round(med, 4),
        'first_step_diff': round(diffs[0], 4) if diffs else None,
        'max_step_diff': round(mx, 4),
        'seam_diff': round(seam, 4),
        'seam_ratio': r(seam),
        'first_step_ratio': r(diffs[0]) if diffs else None,
        'max_step_ratio': r(mx),
        'seam_ok': bool(med > 0 and seam <= 3 * med),
        'first_ok': bool(med > 0 and diffs and diffs[0] <= 3 * med),
    }

def selftest():
    cases = [
        # (N, M, O) -> (start, end, k); window [O-N-3, O-3), reserves >=3 both sides
        ((28, 56, 53), (22, 50, 3)),   # 2N idle input, truncation 3: front 22, tail 3
        ((28, 42, 39), (8, 36, 3)),    # 1.5N idle: front 8 (=warm-up), tail 3
        ((18, 36, 35), (14, 32, 1)),   # 2N run input
        ((18, 27, 26), (5, 23, 1)),    # 1.5N run: front 5, tail 3 (gate judges warm-up)
        ((25, 50, 50), (22, 47, 0)),   # walking: no truncation
    ]
    for (n, m, o), exp in cases:
        got = compute_window(n, m, o)
        assert got == exp, ((n, m, o), got, exp)
        st, en, _k = got
        assert st >= MIN_RESERVE and o - en >= MIN_RESERVE
    for bad in [(28, 28, 28), (28, 34, 33), (28, 56, 20), (28, 56, 60), (28, 40, 33)]:
        try:
            compute_window(*bad)
            raise AssertionError(f'should have raised: {bad}')
        except ValueError:
            pass
    assert budget_input(28) == (41, 41) and budget_input(25) == (37, 37) and budget_input(18) == (29, 29)
    assert predict_output(38) == 37 and predict_output(56) == 53 and predict_output(18) == 17
    assert predict_output(25) == 25 and predict_output(28) == 25
    print('SELFTEST PASS: window math with >=3 frame reserves (5 valid + 5 invalid cases) + budget formula')

def main():
    if '--selftest' in sys.argv:
        selftest()
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument('--cycle', type=int, default=None, help='N, frames per action cycle')
    ap.add_argument('--budget', action='store_true', help='only compute required input frames for --cycle')
    ap.add_argument('--front', type=int, default=8, help='front reserve frames in budget mode')
    ap.add_argument('--tail', type=int, default=MIN_RESERVE, help='tail reserve frames in budget mode')
    ap.add_argument('--chunk-frames', type=int, default=81, help='SCAIL chunk_frames (single-chunk budget limit)')
    ap.add_argument('--input-mp4', required=False, default=None, help='guide mp4 fed to SCAIL (N+E frames)')
    ap.add_argument('--output-mp4', required=False, default=None, help='SCAIL output mp4')
    ap.add_argument('--out-dir', required=False, default=None, help='window frames output dir')
    a = ap.parse_args()
    if a.budget:
        if a.cycle is None:
            ap.error('--budget requires --cycle')
        m, o = budget_input(a.cycle, a.front, a.tail, a.chunk_frames)
        print(json.dumps({'cycle_N': a.cycle, 'front_reserve': a.front, 'tail_reserve': a.tail,
                          'feed_frames_M': m, 'predicted_output_O': o,
                          'window': [o - a.cycle - a.tail, o - a.tail]}, indent=2))
        return 0
    if a.cycle is None:
        ap.error('--cycle required outside --budget mode')

    if not (a.input_mp4 and a.output_mp4 and a.out_dir):
        ap.error('extraction mode requires --input-mp4 --output-mp4 --out-dir')
    N = a.cycle
    M = probe_count(a.input_mp4)
    O = probe_count(a.output_mp4)
    rep = {'cycle_N': N, 'input_frames_M': M, 'output_frames_O': O,
           'extra_context_E': M - N}
    try:
        o_pred = predict_output(M, a.chunk_frames)
    except ValueError as e:
        rep['error'] = str(e)
        print(json.dumps(rep, indent=2))
        return 2
    rep['predicted_O'] = o_pred
    if O != o_pred:
        rep['error'] = f'output frames {O} != predicted {o_pred} (pack config/formula drift?)'
        print(json.dumps(rep, indent=2))
        return 2
    try:
        start, end, k = compute_window(N, M, O)
    except ValueError as e:
        rep['error'] = str(e)
        print(json.dumps(rep, indent=2))
        return 2
    rep['truncation_k'] = k
    rep['window'] = [start, end]
    rep['front_reserve'] = start
    rep['tail_reserve'] = O - end
    extract_window(a.output_mp4, start, N, a.out_dir)
    got = len([f for f in os.listdir(a.out_dir) if f.endswith('.png')])
    rep['extracted'] = got
    if got != N:
        rep['error'] = f'extracted {got} != N {N}'
        print(json.dumps(rep, indent=2))
        return 2
    rep['gate'] = seam_gate(a.out_dir, N)
    print(json.dumps(rep, indent=2))
    if not (rep['gate']['seam_ok'] and rep['gate']['first_ok']):
        return 3
    return 0

if __name__ == '__main__':
    sys.exit(main())
