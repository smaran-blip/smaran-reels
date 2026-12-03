# smaran-reels: the Smaran outbox

Finished reels for Instagram **@smaran.app** and YouTube **@smaranapp** wait here until they're scheduled in Buffer. Buffer needs each video at a public direct link, and this repo is public, so every file here is public too: only put in reels that are going out anyway.

Any Claude chat can hand a reel over, and any other chat can schedule it. Nobody has to download and re-attach files.

## Layout
| Path | What |
|---|---|
| `reels/<id>.mp4` | Buffer-ready video: 1080x1920, the cover as the first 3 frames (0.1 s) |
| `covers/<id>.jpg` | The cover, for the YouTube Studio thumbnail (Buffer can't set Shorts thumbnails) |
| `posts/<id>.json` | Slot, Instagram caption, YouTube title / description / tags / pinned comment, status, Buffer post ids |
| `tools/outbox.py`, `tools/make_reel.py` | The scripts below (same as `smaran-kit/reel/` in the claude.ai Project "Smaran Content") |

`<id>` = `<date>-<HHMM>-<slug>`, e.g. `2026-12-04-0700-varaha-avatar`.

## Handing a reel over (the chat that made it)
1. Attach this repo with push access (`add_repo` owner `smaran-blip`, repo `smaran-reels`, access `push`), then clone it: `git clone --depth 1 https://github.com/smaran-blip/smaran-reels /home/claude/smaran-reels`.
2. `python3 /home/claude/smaran-reels/tools/outbox.py template > post.json`, then fill it in: slug, slot (with `+05:30`), video path, cover path, caption, YouTube block.
3. `python3 /home/claude/smaran-reels/tools/outbox.py push post.json`. It checks the post, puts the cover in as frame 0 if it isn't already, uploads, and tests the public link.

The push is refused until the caption follows the house rules:
- **A share line**: a line starting with 📤 that names who to send it to, e.g. "📤 इसे उस दोस्त को भेजिए जो रोज़ हनुमान चालीसा पढ़ता है". Kaal Bhairav's caption had one and got 43 shares; मत्स्य had none and got 0.
- **An easy comment question** with "कमेंट में लिखिए 👇": one word, a number, or "A या B" (e.g. "आपका पसंदीदा अवतार कौन सा? 1 से 10 तक नंबर लिखिए"). A warning shows when the question looks hard to answer.
- At most 5 hashtags. No "@smaranapp" on Instagram (it tags a different Instagram account): write "YouTube: smaranapp".
- YouTube title under 100 characters; description present.

## Scheduling (any chat with the Buffer connector)
- `python3 tools/outbox.py list` shows every post, its slot and status.
- Buffer organization "My organization" `6b1003595203e0bf98644b49`; Instagram `6b10043c8541f09ecb1b2ee6`; YouTube `6b100a2f8541f09ecb1b7d77`.
- Instagram: `type: reel`, `shouldShareToFeed: true`, `isAiGenerated: true`, video `thumbnailOffset: 0`. YouTube: `type: short`, `categoryId: "1"`, `isAiGenerated: true`, `madeForKids: false`.
- Show the person the exact post and time and get their OK first. Then record it: `python3 tools/outbox.py mark <id> instagram scheduled <buffer id>` (and `youtube`). Change to `posted` once it's out.
- After a Short is live, by hand in YouTube Studio: upload `covers/<id>.jpg` as the thumbnail, add the tags, pin the comment.
