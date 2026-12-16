#!/usr/bin/env python3
"""Smaran one-command reel pipeline.

Run it on a reel folder after the voice lines exist (or their AI Awaaz links are in urls.txt):

    python3 make_reel.py <reel_dir>                  # everything: voice -> render -> join -> audio -> final -> check
    python3 make_reel.py <reel_dir> --from audio     # start at a later step (voice|render|join|audio|final|check)
    python3 make_reel.py <reel_dir> --scenes 3,5     # re-render only these scenes, then join, mux and check
    python3 make_reel.py <reel_dir> --sheet          # pre-render look: contact sheet of key frames, nothing rendered

What the folder needs (same layout as every reel so far):
    narration.txt   one line per caption block (the approved script)
    voice/lNN.mp3   one file per line, or urls.txt with one AI Awaaz link per line (links last 24 h)
    anim.html       the page with TM (from tm.js), SCN, sceneStart(i) and renderAt(T)
                    (felt-craft reels instead: "renderer": "felt" in reel.json + parts.js + scenes.py, drawn by
                    felt_engine.py / felt_sprites.py from the felt kit; they sit in the reel folder or next to this script)
    audio_build.py  the reel's own SFX cue list; called as: audio_build.py voice.wav <voice dB> <drone> <sfx>
    reel.json       optional settings, see DEFAULTS below

    cover.jpg       optional 1080x1920 cover; if present (or --cover / reel.json "cover"), the final step also
                    writes out/<name>_buffer.mp4 with the cover as the first 3 frames (0.1 s), ready for Buffer

Output: out/<name>.mp4, out/<name>_buffer.mp4 (with a cover), out/check_frames.jpg (12 frames),
out/check_captions.jpg (one frame per line), and a short report with duration, loudness and true peak.

Reel made somewhere else? Add the cover alone:
    python3 make_reel.py --add-cover cover.jpg reel.mp4 reel_buffer.mp4
Then hand it to the outbox: python3 outbox.py push <post.json>  (see outbox.py)
"""
import argparse, concurrent.futures as cf, json, math, os, re, shutil, subprocess, sys, time, urllib.request

DEFAULTS = {
    "name": None,            # output file name; default: folder name + "_reel"
    "lead": 0.12,            # silence before line 1 (s)
    "gap": 0.45,             # pause between lines (s)
    "tail": 1.8,             # silence after the last line (s)
    "extra_gaps": {},        # {"9": 1.9} adds a longer pause after line index 9 (quiz beats)
    "voice_db": 4.6, "drone": 2.6, "sfx": 1.05,   # mix gains passed to audio_build.py
    "workers": 4,            # parallel Chrome renderers
    "fps": 30,
    "chrome": "/usr/bin/google-chrome",
    "cover": None,           # cover image; also picked up automatically from cover.jpg in the folder
    "renderer": "svg",       # "svg" = anim.html in Chrome; "felt" = felt kit (felt_engine.py + parts.js + scenes.py)
}
STEPS = ["voice", "render", "join", "audio", "final", "check"]
SR = 44100


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


def ff(*args):
    run(["ffmpeg", "-v", "error", "-y", *args])


# ---------------------------------------------------------------- voice
def phrases(line):
    return [p.strip() for p in re.split(r"\.\.\.|[!।,?]", line) if p.strip()]


def syllables(t):
    n = 0
    for i, ch in enumerate(t):
        o = ord(ch)
        if 0x915 <= o <= 0x939 or 0x958 <= o <= 0x95F:
            if i + 1 < len(t) and t[i + 1] == "्":
                continue
            n += 1
        elif 0x904 <= o <= 0x914 or o == 0x950:
            n += 1
    return max(n, 1)


def step_voice(d, cfg):
    import numpy as np
    lines = [l.strip() for l in open(f"{d}/narration.txt", encoding="utf-8") if l.strip()]
    os.makedirs(f"{d}/voice", exist_ok=True)
    urls = []
    if os.path.exists(f"{d}/urls.txt"):
        urls = [u.strip() for u in open(f"{d}/urls.txt") if u.strip()]
    for i in range(len(lines)):
        mp3 = f"{d}/voice/l{i:02d}.mp3"
        if os.path.exists(mp3) and os.path.getsize(mp3) > 1000:
            continue
        if i >= len(urls):
            sys.exit(f"Line {i} has no voice file and no link in urls.txt. Generate it with AI Awaaz first.")
        log(f"downloading line {i}")
        try:
            with urllib.request.urlopen(urls[i], timeout=120) as r:
                open(mp3, "wb").write(r.read())
        except Exception as e:
            sys.exit(f"Could not download line {i} ({e}). AI Awaaz links last 24 h: regenerate the line.")

    def load(path):
        r = run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True)
        return np.frombuffer(r.stdout, np.float32)

    def db_curve(x):
        hop = int(SR * .01)
        rms = np.sqrt(np.convolve(x ** 2, np.ones(hop) / hop, "same")[::hop])
        return 20 * np.log10(rms + 1e-9), hop

    def trim(x):
        db, hop = db_curve(x)
        on = np.where(db > db.max() - 40)[0]
        a, b = max(0, on[0] - 2), min(len(db), on[-1] + 4)
        return x[a * hop:b * hop]

    def chunks(x):
        db, _ = db_curve(x)
        on = db > db.max() - 40
        segs, i = [], 0
        while i < len(on):
            if on[i]:
                j = i
                while j < len(on) and on[j]:
                    j += 1
                segs.append([i / 100, j / 100]); i = j
            else:
                i += 1
        out = []
        for a, b in segs:
            if out and a - out[-1][1] < 0.2:
                out[-1][1] = b
            elif b - a >= 0.06:
                out.append([a, b])
        return out

    extra = {int(k): float(v) for k, v in cfg["extra_gaps"].items()}
    full, t, tm_lines, warn = [np.zeros(int(cfg["lead"] * SR), np.float32)], cfg["lead"], [], []
    for i, line in enumerate(lines):
        x = trim(load(f"{d}/voice/l{i:02d}.mp3"))
        dur = len(x) / SR
        ph, ch = phrases(line), chunks(x)
        if len(ch) == len(ph):
            ps = [c[0] for c in ch]
        else:
            sy = [syllables(p) for p in ph]; tot = sum(sy); acc = 0; ps = []
            for s in sy:
                ps.append(dur * acc / tot); acc += s
            for k in range(1, len(ps)):
                near = min((c[0] for c in ch), key=lambda c: abs(c - ps[k]))
                if abs(near - ps[k]) < 0.6:
                    ps[k] = near
        rate = sum(syllables(p) for p in ph) / max(dur, .1)
        if not 4 <= rate <= 10.5:
            warn.append(f"line {i}: {rate:.1f} syllables/s (normal is 5.5-9.5; long '...' pauses lower it), listen to it")
        tm_lines.append({"s": round(t, 3), "e": round(t + dur, 3), "p": [round(t + p, 3) for p in ps]})
        full.append(x); t += dur
        gap = (cfg["gap"] if i < len(lines) - 1 else cfg["tail"]) + extra.get(i, 0)
        full.append(np.zeros(int(gap * SR), np.float32)); t += gap
    y = np.concatenate(full)
    y = y * (0.89 / np.abs(y).max())
    run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-", f"{d}/voice.wav"], input=y.tobytes())
    end = round(len(y) / SR, 3)
    tm = {"lines": tm_lines, "end": end, "text": lines, "phrases": [phrases(l) for l in lines]}
    open(f"{d}/tm.js", "w", encoding="utf-8").write("const TM=" + json.dumps(tm, ensure_ascii=False) + ";\n")
    log(f"voice.wav + tm.js: {len(lines)} lines, {end:.2f} s")
    for w in warn:
        log("WARNING", w)


# ---------------------------------------------------------------- render
def felt_tool(d, name):
    """felt kit script: the reel folder's own copy first, else the one next to make_reel.py."""
    for p in (f"{d}/{name}", os.path.join(os.path.dirname(os.path.abspath(__file__)), name)):
        if os.path.exists(p):
            return p
    sys.exit(f"felt reel but {name} not found: copy smaran-kit/felt/{name} into the reel folder")


def page(pw, d, cfg):
    b = pw.chromium.launch(executable_path=cfg["chrome"], args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1080, "height": 1920})
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto("file://" + os.path.abspath(f"{d}/anim.html")); pg.wait_for_timeout(500)
    return b, pg, errors


def scene_bounds(d, cfg):
    if cfg["renderer"] == "felt":
        r = run([sys.executable, felt_tool(d, "felt_engine.py"), d, "--bounds"], capture_output=True, text=True)
        return json.loads(r.stdout.strip().splitlines()[-1])
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b, pg, errors = page(pw, d, cfg)
        if errors:
            sys.exit("anim.html has errors: " + "; ".join(errors[:3]))
        starts = pg.evaluate("SCN.map((_,i)=>sceneStart(i))")
        end = pg.evaluate("TM.end")
        b.close()
    return starts + [end]


def render_worker(d, cfg, idxs):
    """Runs in its own process: renders scenes idxs to scenes/sN.mp4."""
    from playwright.sync_api import sync_playwright
    fps = cfg["fps"]
    bounds = json.load(open(f"{d}/scenes/bounds.json"))
    with sync_playwright() as pw:
        b, pg, errors = page(pw, d, cfg)
        for i in idxs:
            f0, f1 = round(bounds[i] * fps), round(bounds[i + 1] * fps)
            tmp = f"{d}/scenes/s{i}.tmp.mp4"
            enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "-",
                                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(fps), tmp],
                                   stdin=subprocess.PIPE)
            for k in range(f0, f1):
                pg.evaluate(f"renderAt({k / fps:.5f})")
                enc.stdin.write(pg.screenshot(type="jpeg", quality=92))
            enc.stdin.close()
            if enc.wait() != 0 or errors:
                print(f"FAILED scene {i}", errors[:2], flush=True); sys.exit(1)
            os.replace(tmp, f"{d}/scenes/s{i}.mp4")
            print(f"scene {i} done ({f1 - f0} frames)", flush=True)
        b.close()


def step_render(d, cfg, only=None):
    os.makedirs(f"{d}/scenes", exist_ok=True)
    bounds = scene_bounds(d, cfg)
    json.dump(bounds, open(f"{d}/scenes/bounds.json", "w"))
    n = len(bounds) - 1
    todo = sorted(only) if only else list(range(n))
    felt = cfg["renderer"] == "felt"
    if felt:   # redraw any changed felt sprites first (unchanged ones are skipped)
        run([sys.executable, felt_tool(d, "felt_sprites.py"), d])
    # balance workers by scene length, longest first
    nw = min(cfg["workers"], os.cpu_count() or 2) if felt else cfg["workers"]
    lanes = [[] for _ in range(min(nw, len(todo)))]
    load = [0.0] * len(lanes)
    for i in sorted(todo, key=lambda i: bounds[i] - bounds[i + 1]):
        k = load.index(min(load)); lanes[k].append(i); load[k] += bounds[i + 1] - bounds[i]
    log(f"rendering {len(todo)} of {n} scenes on {len(lanes)} workers, {sum(load):.1f} s of video")
    if felt:
        procs = [subprocess.Popen([sys.executable, felt_tool(d, "felt_engine.py"), d, "--scenes", ",".join(map(str, lane))]) for lane in lanes if lane]
    else:
        procs = [subprocess.Popen([sys.executable, __file__, d, "--worker", ",".join(map(str, lane))]) for lane in lanes if lane]
    bad = [p for p in procs if p.wait() != 0]
    if bad:
        sys.exit("a render worker failed; fix the scene and re-run with --scenes")
    log("render done")


def step_join(d, cfg):
    bounds = json.load(open(f"{d}/scenes/bounds.json"))
    n = len(bounds) - 1
    missing = [i for i in range(n) if not os.path.exists(f"{d}/scenes/s{i}.mp4")]
    if missing:
        sys.exit(f"scenes not rendered yet: {missing}")
    open(f"{d}/scenes/list.txt", "w").write("".join(f"file 's{i}.mp4'\n" for i in range(n)))
    ff("-f", "concat", "-safe", "0", "-i", f"{d}/scenes/list.txt", "-c", "copy", f"{d}/video.mp4")
    log("video.mp4 joined")


# ---------------------------------------------------------------- audio + final
def step_audio(d, cfg):
    run([sys.executable, "audio_build.py", "voice.wav", str(cfg["voice_db"]), str(cfg["drone"]), str(cfg["sfx"])], cwd=d)
    log("mix.wav built")


def step_final(d, cfg):
    os.makedirs(f"{d}/out", exist_ok=True)
    out = f"{d}/out/{cfg['name']}.mp4"
    ff("-i", f"{d}/video.mp4", "-i", f"{d}/mix.wav", "-map", "0:v", "-map", "1:a", "-c:v", "copy",
       "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", out)
    log("final:", out)
    if cfg.get("cover"):
        cover = cfg["cover"] if os.path.isabs(cfg["cover"]) else f"{d}/{cfg['cover']}"
        add_cover(cover, out, f"{d}/out/{cfg['name']}_buffer.mp4")


# ---------------------------------------------------------------- cover for Buffer
COVER_FRAMES = 3   # 0.1 s at 30 fps: Instagram uses frame 0 as the cover (thumbnailOffset 0)


def add_cover(cover, src, dst):
    """Buffer can't upload a separate cover image, only pick a frame. So the designed cover becomes the
    first 3 frames and the audio moves 0.1 s to stay in sync. Schedule with thumbnailOffset 0."""
    delay = round(COVER_FRAMES * 1000 / 30)
    ff("-loop", "1", "-framerate", "30", "-i", cover, "-i", src, "-filter_complex",
       f"[0:v]scale=1080:1920,trim=end_frame={COVER_FRAMES},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[c];"
       f"[1:v]format=yuv420p,setsar=1[v];[c][v]concat=n=2:v=1:a=0[vo];[1:a]adelay={delay}:all=1[ao]",
       "-map", "[vo]", "-map", "[ao]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
       "-r", "30", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst)
    ok = cover_matches(cover, dst)
    log(f"Buffer-ready copy with cover as frame 0: {dst}" + ("" if ok else "  (WARNING: frame 0 does not match the cover)"))
    return ok


def cover_matches(cover, video, tol=14.0):
    """True if the video's first frame looks like the cover image."""
    import numpy as np
    from PIL import Image
    r = run(["ffmpeg", "-v", "error", "-i", video, "-frames:v", "1", "-vf", "scale=108:192", "-f", "rawvideo",
             "-pix_fmt", "rgb24", "-"], capture_output=True)
    f0 = np.frombuffer(r.stdout, np.uint8).astype(float)
    c = np.asarray(Image.open(cover).convert("RGB").resize((108, 192))).astype(float).ravel()
    return f0.size == c.size and float(np.abs(f0 - c).mean()) < tol


# ---------------------------------------------------------------- checks
def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate",
             "-of", "json", path], capture_output=True, text=True)
    return json.loads(r.stdout)


def tile(frames, out, cols, w=270):
    from PIL import Image, ImageDraw
    ims = [Image.open(f).convert("RGB") for f, _ in frames]
    h = int(w * 1920 / 1080)
    rows = math.ceil(len(ims) / cols)
    sheet = Image.new("RGB", (cols * w, rows * (h + 22)), "white")
    dr = ImageDraw.Draw(sheet)
    for k, (im, (_, label)) in enumerate(zip(ims, frames)):
        x, y = (k % cols) * w, (k // cols) * (h + 22)
        sheet.paste(im.resize((w, h)), (x, y + 22)); dr.text((x + 4, y + 4), label, fill="black")
    sheet.save(out, quality=88)


def grab(video, times, prefix):
    out = []
    for k, t in enumerate(times):
        f = f"{prefix}_{k:02d}.jpg"
        ff("-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", "-q:v", "3", f)
        out.append((f, f"{t:.1f}s"))
    return out


def step_check(d, cfg):
    out = f"{d}/out/{cfg['name']}.mp4"
    info = probe(out)
    dur = float(info["format"]["duration"])
    kinds = [s["codec_type"] for s in info["streams"]]
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    tm = json.loads(re.search(r"const TM=(.*);", open(f"{d}/tm.js", encoding="utf-8").read(), re.S).group(1))
    r = subprocess.run(["ffmpeg", "-nostats", "-i", out, "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True)
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    peak = re.findall(r"Peak:\s+(-?[\d.]+) dBFS", r.stderr)
    tmp = f"{d}/out/_check"; shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
    even = grab(out, [dur * (k + .5) / 12 for k in range(12)], f"{tmp}/f")
    tile(even, f"{d}/out/check_frames.jpg", 6)
    caps = grab(out, [min(l["s"] + .35, dur - .1) for l in tm["lines"]], f"{tmp}/c")
    tile([(f, f"L{k} {lab}") for k, (f, lab) in enumerate(caps)], f"{d}/out/check_captions.jpg", 6)
    shutil.rmtree(tmp, ignore_errors=True)
    problems = []
    if "audio" not in kinds: problems.append("no audio stream")
    if (v["width"], v["height"]) != (1080, 1920): problems.append(f"size {v['width']}x{v['height']}")
    if abs(dur - tm["end"]) > 0.25: problems.append(f"duration {dur:.2f}s vs voice {tm['end']:.2f}s")
    if lufs and not -16.5 <= float(lufs[-1]) <= -12.5: problems.append(f"loudness {lufs[-1]} LUFS (aim -14)")
    if peak and float(peak[-1]) > -1.0: problems.append(f"true peak {peak[-1]} dBFS (keep under -1)")
    log(f"CHECK {os.path.basename(out)}: {dur:.2f}s, {v['width']}x{v['height']}, "
        f"{lufs[-1] if lufs else '?'} LUFS, peak {peak[-1] if peak else '?'} dBFS")
    log("look at out/check_frames.jpg and out/check_captions.jpg (caption must match each line)")
    for p in problems:
        log("PROBLEM", p)
    return not problems


def step_sheet(d, cfg):
    """Before any render: screenshot 12 moments straight from anim.html (felt reels: from felt_engine.py)."""
    if cfg["renderer"] == "felt":
        run([sys.executable, felt_tool(d, "felt_sprites.py"), d])
        run([sys.executable, felt_tool(d, "felt_engine.py"), d, "--sheet"])
        return log("out/sheet.jpg written (felt)")
    from playwright.sync_api import sync_playwright
    os.makedirs(f"{d}/out", exist_ok=True)
    tmp = f"{d}/out/_sheet"; shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
    with sync_playwright() as pw:
        b, pg, errors = page(pw, d, cfg)
        lines = pg.evaluate("TM.lines.map(l=>l.s)"); end = pg.evaluate("TM.end")
        times = sorted({round(min(s + .6, end - .1), 2) for s in lines})
        frames = []
        for k, t in enumerate(times):
            pg.evaluate(f"renderAt({t})")
            f = f"{tmp}/k_{k:02d}.jpg"; pg.screenshot(path=f, type="jpeg", quality=85); frames.append((f, f"{t:.1f}s"))
        b.close()
    tile(frames, f"{d}/out/sheet.jpg", 6)
    shutil.rmtree(tmp, ignore_errors=True)
    log("out/sheet.jpg written", "| page errors: " + ("; ".join(errors[:3]) if errors else "none"))


# ---------------------------------------------------------------- main
def main():
    if len(sys.argv) == 5 and sys.argv[1] == "--add-cover":
        # standalone: python3 make_reel.py --add-cover cover.jpg reel.mp4 reel_buffer.mp4
        sys.exit(0 if add_cover(*sys.argv[2:5]) else 2)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    ap.add_argument("--from", dest="start", choices=STEPS, default="voice")
    ap.add_argument("--scenes", help="re-render only these scene indexes, e.g. 3,5")
    ap.add_argument("--sheet", action="store_true", help="contact sheet from anim.html only")
    ap.add_argument("--cover", help="cover image to put in as the first frames (default: cover.jpg in the folder)")
    ap.add_argument("--worker", help=argparse.SUPPRESS)
    a = ap.parse_args()
    d = os.path.abspath(a.dir)
    cfg = dict(DEFAULTS)
    if os.path.exists(f"{d}/reel.json"):
        cfg.update(json.load(open(f"{d}/reel.json")))
    cfg["name"] = cfg["name"] or os.path.basename(d) + "_reel"
    if a.cover:
        cfg["cover"] = os.path.abspath(a.cover)
    elif not cfg.get("cover") and os.path.exists(f"{d}/cover.jpg"):
        cfg["cover"] = "cover.jpg"
    if a.worker:
        return render_worker(d, cfg, [int(x) for x in a.worker.split(",")])
    if a.sheet:
        return step_sheet(d, cfg)
    t0 = time.time()
    if a.scenes:
        step_render(d, cfg, {int(x) for x in a.scenes.split(",")})
        steps = ["join", "audio", "final", "check"]
    else:
        steps = STEPS[STEPS.index(a.start):]
    funcs = {"voice": step_voice, "render": step_render, "join": step_join, "audio": step_audio, "final": step_final, "check": step_check}
    ok = True
    for s in steps:
        res = funcs[s](d, cfg)
        if s == "check":
            ok = res
    log(f"finished in {(time.time() - t0) / 60:.1f} min" + ("" if ok else " WITH PROBLEMS (see above)"))
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
