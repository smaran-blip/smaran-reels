#!/usr/bin/env python3
"""Smaran outbox: hand a finished reel to the shared GitHub repo so any chat can schedule it in Buffer.

    python3 outbox.py template > post.json        # blank posting file to fill in
    python3 outbox.py check post.json             # run the caption + video checks only
    python3 outbox.py push post.json              # checks, cover frame, upload, public link test
    python3 outbox.py list                        # what's in the outbox and its status
    python3 outbox.py mark <id> instagram scheduled 6b10...   # record Buffer status / post id
                                                  # platform: instagram|youtube, status: ready|scheduled|posted|skip

The repo is smaran-blip/smaran-reels (public). In a new chat, attach it first (add_repo with push access),
clone it to /home/claude/smaran-reels (or set SMARAN_REELS to the clone's path), then run push.

Layout in the repo:
    reels/<id>.mp4     Buffer-ready video (cover as frame 0)
    covers/<id>.jpg    the cover (for the YouTube Studio thumbnail)
    posts/<id>.json    caption, YouTube title/description/tags/pinned comment, slot, status, Buffer ids
<id> = <date>-<HHMM>-<slug>, e.g. 2026-12-04-0700-varaha-avatar
"""
import datetime as dt, json, os, re, shutil, subprocess, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
REPO = os.environ.get("SMARAN_REELS", "/home/claude/smaran-reels")
RAW = "https://raw.githubusercontent.com/smaran-blip/smaran-reels/main/"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

TEMPLATE = {
    "slug": "varaha-avatar",
    "slot": "2026-12-04T07:00:00+05:30",
    "label": "दशावतार भाग 3 · वराह अवतार",
    "video": "/home/claude/varaha/out/varaha_reel.mp4",
    "cover": "/home/claude/varaha/cover.jpg",
    "instagram": {"caption": "line 1 keyword | series (Roman keyword)\nhook question\n\nsummary...\n\n"
                             "easy comment question, one word or a number? कमेंट में लिखिए 👇\n"
                             "📤 इसे उस दोस्त को भेजिए जो ...\n\nnext part tease 🙏\n\n📖 स्रोत: ...\n▶️ YouTube: smaranapp\n\n"
                             "#tag1 #tag2 #tag3 #tag4 #tag5"},
    "youtube": {"title": "Hindi hook | English keywords (under 100 characters)",
                "description": "keyword line\n\nsummary\n\n📤 share line\n📖 स्रोत: ...\n🔔 subscribe line\nInstagram: @smaran.app\n\n#Tag #Tag #दशावतार #Shorts",
                "tags": ["spelling 1", "spelling 2"],
                "pinned_comment": "same easy question 👇"},
    "notes": "",
}

EASY = ["नंबर", " या ", "हाँ", "एक शब्द", "नाम", "कौन", "कितने", "कितनी"]


def log(*a):
    print(*a, flush=True)


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw).stdout


# ---------------------------------------------------------------- checks
def check(post):
    """Returns (errors, warnings)."""
    E, W = [], []
    try:
        slot = dt.datetime.fromisoformat(post["slot"])
        if slot.utcoffset() != dt.timedelta(hours=5, minutes=30):
            E.append("slot must carry the +05:30 offset, e.g. 2026-12-04T07:00:00+05:30")
        elif slot <= dt.datetime.now(IST):
            W.append(f"slot {post['slot']} is in the past")
    except Exception:
        E.append("slot missing or not ISO, e.g. 2026-12-04T07:00:00+05:30")
    if not re.fullmatch(r"[a-z0-9-]+", post.get("slug", "")):
        E.append("slug: lowercase English letters, digits and dashes only, e.g. varaha-avatar")

    cap = post.get("instagram", {}).get("caption", "")
    if not cap:
        E.append("instagram.caption is empty")
    else:
        tags = re.findall(r"#\S+", cap)
        if len(tags) > 5:
            E.append(f"Instagram caption has {len(tags)} hashtags; the limit is 5")
        if "@smaranapp" in cap:
            E.append("Instagram caption has '@smaranapp': on Instagram that tags the Instagram account @smaranapp, "
                     "not the YouTube channel. Write 'YouTube: smaranapp'")
        if len(cap) > 2200:
            E.append(f"Instagram caption is {len(cap)} characters; the limit is 2,200")
        lines = cap.splitlines()
        share = [l for l in lines if l.strip().startswith("📤")]
        if not share:
            E.append("no share line: add a line starting with 📤 that names who to send it to "
                     "(e.g. '📤 इसे उस दोस्त को भेजिए जो रोज़ हनुमान चालीसा पढ़ता है')")
        q = [l for l in lines if "कमेंट" in l]
        if not q:
            E.append("no comment question: add a line with an easy question and 'कमेंट में लिखिए 👇'")
        elif not any(any(k in l for k in EASY) or re.search(r"\d", l) for l in q):
            W.append("comment question may be hard to answer: make it one word, a number, or 'A या B' "
                     f"(now: {q[0].strip()})")
    yt = post.get("youtube", {})
    title = yt.get("title", "")
    if not title:
        E.append("youtube.title is empty")
    elif len(title) > 100:
        E.append(f"YouTube title is {len(title)} characters; the limit is 100")
    if not yt.get("description"):
        E.append("youtube.description is empty")
    elif "#Shorts" not in yt["description"]:
        W.append("YouTube description has no #Shorts")
    if len(",".join(yt.get("tags", []))) > 500:
        E.append("YouTube tags are over 500 characters")
    if not yt.get("pinned_comment"):
        W.append("no youtube.pinned_comment")

    v = post.get("video", "")
    if not os.path.exists(v):
        E.append(f"video not found: {v}")
    else:
        info = json.loads(sh(["ffprobe", "-v", "error", "-show_entries", "format=duration,size:stream=codec_type,width,height",
                              "-of", "json", v]))
        vs = next((s for s in info["streams"] if s["codec_type"] == "video"), {})
        if (vs.get("width"), vs.get("height")) != (1080, 1920):
            E.append(f"video is {vs.get('width')}x{vs.get('height')}, needs 1080x1920")
        if not any(s["codec_type"] == "audio" for s in info["streams"]):
            E.append("video has no audio")
        dur = float(info["format"]["duration"])
        if dur > 180:
            E.append(f"video is {dur:.0f} s; YouTube Shorts allow 3 minutes")
        if int(info["format"]["size"]) > 95e6:
            E.append("video is over 95 MB (GitHub's limit is 100 MB): re-encode with a higher CRF")
    c = post.get("cover")
    if c and not os.path.exists(c):
        E.append(f"cover not found: {c}")
    elif not c:
        W.append("no cover: Instagram will use the video's first frame")
    return E, W


# ---------------------------------------------------------------- repo
def repo_ready():
    if not os.path.isdir(f"{REPO}/.git"):
        sys.exit(f"No clone of smaran-blip/smaran-reels at {REPO}. In this chat: attach the repo with push access "
                 f"(add_repo owner smaran-blip, repo smaran-reels, access push), then "
                 f"git clone --depth 1 https://github.com/smaran-blip/smaran-reels {REPO}")


def sync():
    sh(["git", "-C", REPO, "fetch", "-q", "--depth=1", "origin", "main"])
    sh(["git", "-C", REPO, "checkout", "-q", "-B", "main", "origin/main"])


def commit_push(paths, msg):
    for attempt in range(2):
        sh(["git", "-C", REPO, "add", *paths])
        sh(["git", "-C", REPO, "-c", "user.name=smaran-blip", "-c", "user.email=smaran.help@gmail.com", "commit", "-q", "-m",
            msg + "\n\nCo-Authored-By: Claude <noreply@anthropic.com>"])
        r = subprocess.run(["git", "-C", REPO, "-c", "push.negotiate=true", "push", "-q", "origin", "HEAD:main"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return
        log("push refused (someone pushed first), retrying on top of their commit")
        keep = {p: open(f"{REPO}/{p}", "rb").read() for p in paths if os.path.isfile(f"{REPO}/{p}")}
        sync()
        for p, b in keep.items():
            os.makedirs(os.path.dirname(f"{REPO}/{p}"), exist_ok=True)
            open(f"{REPO}/{p}", "wb").write(b)
    sys.exit("push failed twice: " + r.stderr[-400:])


def link_ok(rel, local):
    size = os.path.getsize(local)
    for _ in range(8):
        try:
            req = urllib.request.Request(RAW + rel, method="HEAD")
            with urllib.request.urlopen(req, timeout=60) as r:
                if int(r.headers.get("Content-Length", -1)) == size:
                    return True
        except Exception:
            pass
        time.sleep(4)
    return False


def load_record(pid):
    p = f"{REPO}/posts/{pid}.json"
    if not os.path.exists(p):
        sys.exit(f"no post {pid} in the outbox")
    return json.load(open(p, encoding="utf-8"))


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w", encoding="utf-8").write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


# ---------------------------------------------------------------- commands
def cmd_check(path):
    post = json.load(open(path, encoding="utf-8"))
    E, W = check(post)
    for w in W: log("WARNING", w)
    for e in E: log("ERROR  ", e)
    log("OK: ready to push" if not E else f"{len(E)} problem(s) to fix before pushing")
    return post, E


def cmd_push(path):
    post, E = cmd_check(path)
    if E:
        sys.exit(2)
    repo_ready(); sync()
    slot = dt.datetime.fromisoformat(post["slot"])
    pid = f"{slot:%Y-%m-%d-%H%M}-{post['slug']}"
    video = post["video"]
    if post.get("cover"):
        import make_reel
        if not make_reel.cover_matches(post["cover"], video):
            fixed = os.path.splitext(video)[0] + "_buffer.mp4"
            log("first frame is not the cover: adding it (0.1 s, audio shifted to match)")
            make_reel.add_cover(post["cover"], video, fixed)
            video = fixed
    rel_v, rel_c, rel_p = f"reels/{pid}.mp4", f"covers/{pid}.jpg", f"posts/{pid}.json"
    os.makedirs(f"{REPO}/reels", exist_ok=True); shutil.copyfile(video, f"{REPO}/{rel_v}")
    paths = [rel_v, rel_p]
    if post.get("cover"):
        os.makedirs(f"{REPO}/covers", exist_ok=True); shutil.copyfile(post["cover"], f"{REPO}/{rel_c}")
        paths.append(rel_c)
    rec = {k: v for k, v in post.items() if k not in ("video", "cover")}
    rec.update({"id": pid, "video_url": RAW + rel_v, "cover_url": RAW + rel_c if post.get("cover") else None,
                "status": {"instagram": "ready", "youtube": "ready"}, "buffer": {},
                "pushed_at": dt.datetime.now(IST).isoformat(timespec="seconds")})
    save_json(f"{REPO}/{rel_p}", rec)
    commit_push(paths, f"Outbox: {pid}")
    ok = link_ok(rel_v, f"{REPO}/{rel_v}")
    log(f"pushed {pid}\n  video: {RAW + rel_v}  ({'public link works' if ok else 'LINK NOT READY YET, check again'})")
    log("Next: schedule it in Buffer from posts/" + pid + ".json (Instagram: reel, shouldShareToFeed, isAiGenerated, "
        "thumbnailOffset 0; YouTube: short, categoryId 1, isAiGenerated, madeForKids false), then "
        f"python3 outbox.py mark {pid} instagram scheduled <buffer id> (and youtube)")


def cmd_list():
    repo_ready(); sync()
    rows = []
    for f in sorted(os.listdir(f"{REPO}/posts")) if os.path.isdir(f"{REPO}/posts") else []:
        r = json.load(open(f"{REPO}/posts/{f}", encoding="utf-8"))
        rows.append((r["slot"][:16].replace("T", " "), r["id"], r["status"].get("instagram"), r["status"].get("youtube"), r.get("label", "")))
    if not rows:
        log("outbox is empty")
    for row in rows:
        log("{:<17} {:<38} IG {:<10} YT {:<10} {}".format(*row))


def cmd_mark(pid, platform, status, buffer_id=None):
    if platform not in ("instagram", "youtube") or status not in ("ready", "scheduled", "posted", "skip"):
        sys.exit("usage: mark <id> instagram|youtube ready|scheduled|posted|skip [buffer post id]")
    repo_ready(); sync()
    rec = load_record(pid)
    rec["status"][platform] = status
    if buffer_id:
        rec["buffer"][platform] = buffer_id
    save_json(f"{REPO}/posts/{pid}.json", rec)
    commit_push([f"posts/{pid}.json"], f"Outbox: {pid} {platform} {status}")
    log(f"{pid}: {platform} = {status}")


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__); return
    cmd = a[0]
    if cmd == "template":
        print(json.dumps(TEMPLATE, ensure_ascii=False, indent=2))
    elif cmd == "check" and len(a) == 2:
        sys.exit(0 if not cmd_check(a[1])[1] else 2)
    elif cmd == "push" and len(a) == 2:
        cmd_push(a[1])
    elif cmd == "list":
        cmd_list()
    elif cmd == "mark" and len(a) in (4, 5):
        cmd_mark(*a[1:])
    else:
        print(__doc__); sys.exit(1)


if __name__ == "__main__":
    main()
