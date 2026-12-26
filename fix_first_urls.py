import pathlib, json, subprocess, concurrent.futures, time, urllib.parse, uuid

base = pathlib.Path(__file__).resolve().parent
tmpdir = base / "_verify_tmp"
tmpdir.mkdir(exist_ok=True)
cfg = json.loads((base / "config.json").read_text(encoding="utf-8"))
txt_path = base / "output" / "china.txt"
lines = txt_path.read_text(encoding="utf-8-sig").splitlines()

# parse canonical channel map (skip favorites group, which is generated from canonical map)
groups_order = []
chans = {}
cur = ""
for line in lines:
    line = line.strip()
    if line.endswith(",#genre#"):
        cur = line[:-8]
        if cur not in groups_order:
            groups_order.append(cur)
    elif "," in line and cur != "常看频道":
        name, u = line.split(",", 1)
        lst = chans.setdefault(name, [])
        if u.strip() not in lst:
            lst.append(u.strip())

# apply blacklist by substring on display name
blocked = cfg.get("channel_blacklist", [])
removed_blacklist = [n for n in chans if any(b in n for b in blocked)]
for n in removed_blacklist:
    del chans[n]

# inject verified CCTV11 URLs at front
for u in reversed(cfg.get("verified_urls", {}).get("CCTV11", [])):
    if u not in chans.get("CCTV-11 戏曲", []):
        chans.setdefault("CCTV-11 戏曲", []).insert(0, u)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

def frame_ok(u):
    tmp = tmpdir / f"_try_{uuid.uuid4().hex[:8]}.jpg"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-rw_timeout", "8000000",
           "-user_agent", UA, "-an", "-i", u, "-frames:v", "1",
           "-vf", "scale=320:180", str(tmp)]
    try:
        subprocess.run(cmd, timeout=14, capture_output=True)
        return tmp.exists() and tmp.stat().st_size > 2500
    except Exception:
        return False

# check every URL of every channel so the first URL on TV is guaranteed to decode a frame
def check_channel(item):
    name, urls = item
    good = []
    for u in urls:
        if frame_ok(u):
            good.append(u)
    return name, good

t0 = time.time()
checked = {}
items = list(chans.items())
with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
    for n, (name, good) in enumerate(ex.map(check_channel, items), 1):
        checked[name] = good
        if n % 40 == 0:
            print(f"checked {n}/{len(items)} ({int(time.time()-t0)}s)", flush=True)

dead = [n for n, g in checked.items() if not g]
reordered = [n for n, g in checked.items() if g and chans[n][0] != g[0]]
print("removed by blacklist:", removed_blacklist)
print("DEAD channels (all URLs failed ffmpeg):", dead)
print("first URL replaced by working backup:", reordered)
for n in dead:
    del checked[n]

# write final outputs
epg = cfg["epg_url"]
logo_base = cfg["logo_base"]
head = f'#EXTM3U x-tvg-url="{epg}" url-tvg="{epg}"'
m3u_lines = [head]
flat_lines = [head]
txt_lines = []
demo_lines = []

import sys
sys.path.insert(0, str(base))
import build
by_display = {name: name for name in checked}
by_canonical = {build.normalize(name)[0]: name for name in checked}
fav_order = []
for key in cfg.get("favorite_channels", []):
    k = key if key in checked else by_display.get(key) or by_canonical.get(key)
    if k and k not in [x[0] for x in fav_order]:
        fav_order.append((k, checked[k]))

out_groups = [("常看频道", fav_order)] + [
    (g, [(n, checked[n]) for n in checked if ((n.startswith("CCTV") or n.startswith("CETV")) and g == "央视频道")
          or (n.endswith("卫视") and g == "省级卫视")
          or (not (n.startswith("CCTV") or n.startswith("CETV")) and not n.endswith("卫视") and g == "地方台")])
    for g in ("央视频道", "省级卫视", "地方台")
]
for group, entries in out_groups:
    if not entries:
        continue
    txt_lines.append(f"{group},#genre#")
    demo_lines.append(f"{group},#genre#")
    for name, urls in entries:
        logo = logo_base + urllib.parse.quote(name) + ".png"
        extinf = (f'#EXTINF:-1 tvg-id="{name}" tvg-name="{name}" tvg-logo="{logo}" '
                  f'group-title="{group}",{name}')
        for u in dict.fromkeys(urls):
            m3u_lines.append(extinf)
            flat_lines.append(extinf)
            m3u_lines.append(u)
            flat_lines.append(u)
            txt_lines.append(name + "," + u)
        demo_lines.append(name)

(base / "output" / "china.m3u").write_text("\n".join(m3u_lines) + "\n", encoding="utf-8-sig", newline="\n")
(base / "output" / "china_flat.m3u").write_text("\n".join(flat_lines) + "\n", encoding="utf-8-sig", newline="\n")
(base / "output" / "china.txt").write_text("\n".join(txt_lines) + "\n", encoding="utf-8-sig", newline="\n")
print("FINAL channels:", len(checked), "urls:", sum(len(v) for v in checked.values()), "favorites:", len(fav_order))
