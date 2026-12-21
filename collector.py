# -*- coding: utf-8 -*-
"""클래시 로얄 덱 수집기

슈퍼셀 공식 API에서 구간별 유저의 전투 기록을 모아 덱(카드 8장 + 진화/영웅 + 타워) 승률을 계산하고
data.json을 만든다. 파이썬 기본 기능만 사용한다.

GitHub Actions가 자동으로 실행한다. 필요한 값은 환경 변수로 받는다.
  CR_TOKEN   (필수) 공식 API 키
  CR_TAG     (선택) 내 플레이어 태그. 넣으면 화면에 '내 구간'이 표시된다
PC에서는 `python collector.py --serve`로 실행하면 수집 후 화면까지 띄운다.
"""
import collections
import hashlib
import http.server
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("CR_OUT", HERE)
DB = os.path.join(HERE, "battles.db")
# RoyaleAPI가 개발자에게 제공하는 중계 서버. 실행할 때마다 IP가 바뀌는 GitHub에서도 키 하나로 동작한다
BASE = os.environ.get("CR_API", "https://proxy.royaleapi.dev/v1").rstrip("/")
PLAYERS = int(os.environ.get("CR_PLAYERS", "2500"))     # 한 번에 조회할 유저 수
MINUTES = int(os.environ.get("CR_MINUTES", "25"))       # 최대 수집 시간
DAYS = int(os.environ.get("CR_DAYS", "7"))              # 집계 기간
STEP, LOWEST = 1000, 4000                               # 트로피 구간 간격, 수집할 최저 트로피
MIN_BATTLES, MIN_PLAYERS = 5, 2                         # 이보다 적은 덱은 제외 (화면에서 '표본 적음'으로 표시)
MODES = {"PvP": "trophy", "pathOfLegend": "ranked"}
TOP_LEAGUE = 7                                          # 얼티밋 챔피언


class Stop(Exception):
    """사용자에게 보여줄 오류"""


def say(*a):
    print(datetime.now().strftime("[%H:%M]"), *a, flush=True)


def api(path):
    req = urllib.request.Request(BASE + path, headers={
        "Authorization": "Bearer " + os.environ["CR_TOKEN"].strip(),
        "Accept": "application/json", "User-Agent": "my-deck-finder/2.0"})
    err = ""
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err = "HTTP %d %s" % (e.code, e.read().decode("utf-8", "replace")[:200])
            if e.code in (400, 404):
                return {}
            if e.code in (401, 403):
                raise Stop("API 키가 거부됐습니다. 키를 만들 때 허용 IP에 45.79.218.79를 넣었는지, "
                           "키를 끝까지 복사했는지 확인하세요.\n  서버 응답: " + err)
        except (OSError, ValueError) as e:
            err = str(e)
        time.sleep(2 ** attempt)
    raise Stop("API가 응답하지 않습니다. 게임 점검 중일 수 있으니 나중에 다시 실행하세요. (%s)" % err)


def quote(tag):
    return urllib.parse.quote("#" + tag.strip().lstrip("#").upper().replace("O", "0"), safe="")


def h64(s):
    return int.from_bytes(hashlib.blake2b(s.encode(), digest_size=8).digest(), "big", signed=True)


# ---------- 저장 ----------
def open_db():
    db = sqlite3.connect(DB)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS deck(id INTEGER PRIMARY KEY, body TEXT);
    CREATE TABLE IF NOT EXISTS play(bid INTEGER, who INTEGER, deck INTEGER, mode TEXT, grp INTEGER, win INTEGER, t INTEGER,
      PRIMARY KEY(bid, who)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS player(tag TEXT PRIMARY KEY, mode TEXT, grp INTEGER, seen INTEGER, done INTEGER DEFAULT 0);
    """)
    return db


def parse(b):
    """전투 한 판을 (모드, 구간, 시각, [(플레이어, 승패), ...])로 바꾼다. 대상이 아니면 None."""
    mode = MODES.get(b.get("type"))
    sides = (b.get("team") or []) + (b.get("opponent") or [])
    if not mode or len(sides) != 2 or any(len(s.get("cards") or []) != 8 or not s.get("tag") for s in sides):
        return None
    if mode == "trophy":
        tr = [s["startingTrophies"] for s in sides if s.get("startingTrophies")]
        if not tr:
            return None
        grp = sum(tr) // len(tr) // STEP * STEP
        if grp < LOWEST:
            return None
    else:
        grp = b.get("leagueNumber")
        if not grp:
            return None
    t = int(datetime.strptime(b["battleTime"][:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).timestamp())
    x, y = sides[0].get("crowns", 0), sides[1].get("crowns", 0)
    return mode, grp, t, ((sides[0], x > y), (sides[1], y > x))


def deck_body(s):
    """게임의 특수 슬롯 순서로 정리한다: 1번 진화, 2번 영웅/챔피언, 3번 둘 중 하나. 나머지는 정렬해 같은 덱을 하나로 묶는다."""
    evo, hero, rest = [], [], []
    for c in sorted(s["cards"], key=lambda c: c["id"]):
        form = c.get("evolutionLevel") or 0
        group = evo if form == 1 else hero if form == 2 or c.get("rarity") == "champion" else rest
        group.append((c["id"], form))
    slots = [evo.pop(0) if evo else None, hero.pop(0) if hero else None]
    slots += evo + hero
    order = [c or rest.pop(0) for c in slots] + rest
    tower = (s.get("supportCards") or [{}])[0].get("id") or 159000000
    return json.dumps([[c[0] for c in order], [c[1] for c in order], tower], separators=(",", ":"))


# ---------- 수집 ----------
class Queues:
    """구간별 대기열. 가장 덜 조회한 구간부터 꺼내 특정 구간만 쌓이지 않게 한다. 내 구간은 2배로 조회한다."""

    def __init__(self, skip):
        self.q, self.count, self.known, self.mine = collections.defaultdict(collections.deque), collections.Counter(), set(skip), set()

    def add(self, tag, key):
        if tag not in self.known:
            self.known.add(tag)
            self.q[key].append(tag)

    def pop(self):
        keys = [k for k, v in self.q.items() if v]
        if not keys:
            return None
        k = min(keys, key=lambda k: self.count[k] / (2 if k in self.mine else 1))
        self.count[k] += 1
        return self.q[k].popleft()


def seed(q):
    """얼티밋 챔피언 순위표와 여러 클랜의 멤버를 출발점으로 삼는다."""
    now = datetime.now(timezone.utc)
    for d in (now, now.replace(day=1) - timedelta(days=1)):
        for p in api("/locations/global/pathoflegend/%s/rankings/players?limit=300" % d.strftime("%Y-%m")).get("items", []):
            q.add(p["tag"], ("ranked", TOP_LEAGUE))
    for score in (20000, 40000, 55000, 70000, 85000, 100000):
        for clan in api("/clans?minMembers=30&limit=4&minScore=%d" % score).get("items", []):
            for m in api("/clans/%s/members" % quote(clan["tag"])).get("items", []):
                grp = (m.get("trophies") or 0) // STEP * STEP
                if grp >= LOWEST:
                    q.add(m["tag"], ("trophy", grp))


def collect():
    if not os.environ.get("CR_TOKEN", "").strip():
        raise Stop("API 키(CR_TOKEN)가 없습니다.")
    db, now, started = open_db(), int(time.time()), time.time()
    cards = api("/cards")
    q = Queues(r[0] for r in db.execute("SELECT tag FROM player WHERE done >= ?", (now - 12 * 3600,)))
    me = {}
    my_tag = os.environ.get("CR_TAG", "").strip()
    if my_tag:
        p = api("/players/" + quote(my_tag))
        if p.get("tag"):
            grp = (p.get("trophies") or 0) // STEP * STEP
            league = (p.get("currentPathOfLegendSeasonResult") or {}).get("leagueNumber")
            me = {"trophy": str(grp)}
            q.mine.add(("trophy", grp))
            if league:
                me["ranked"] = str(league)
                q.mine.add(("ranked", league))
            q.add(p["tag"], ("trophy", grp))
        else:
            say("플레이어 태그를 찾지 못해 '내 구간' 없이 진행합니다.")
    seed(q)
    for tag, mode, grp in db.execute("SELECT tag, mode, grp FROM player WHERE mode IS NOT NULL AND done < ? ORDER BY seen DESC LIMIT 20000",
                                     (now - 12 * 3600,)):
        q.add(tag, (mode, grp))

    oldest, done, added = now - DAYS * 86400, 0, 0
    while done < PLAYERS and time.time() - started < MINUTES * 60:
        tag = q.pop()
        if not tag:
            break
        try:
            log = api("/players/%s/battlelog" % quote(tag)) or []
        except Stop as e:
            if done < 50:
                raise
            say(str(e))      # 도중에 끊기면 지금까지 모은 자료로 집계한다
            break
        for b in log:
            r = parse(b)
            if not r or r[2] < oldest:
                continue
            mode, grp, t, sides = r
            bid = h64("%d%s" % (t, "".join(sorted(s["tag"] for s, _ in sides))))
            for s, win in sides:
                body = deck_body(s)
                did = h64(body)
                db.execute("INSERT OR IGNORE INTO deck VALUES(?,?)", (did, body))
                added += db.execute("INSERT OR IGNORE INTO play VALUES(?,?,?,?,?,?,?)",
                                    (bid, h64(s["tag"]), did, mode, grp, int(win), t)).rowcount
                db.execute("INSERT INTO player(tag,mode,grp,seen) VALUES(?,?,?,?) ON CONFLICT(tag) DO UPDATE SET "
                           "mode=excluded.mode, grp=excluded.grp, seen=excluded.seen", (s["tag"], mode, grp, now))
                q.add(s["tag"], (mode, grp))
        db.execute("INSERT INTO player(tag,seen,done) VALUES(?,?,?) ON CONFLICT(tag) DO UPDATE SET done=excluded.done", (tag, now, now))
        done += 1
        if done % 250 == 0:
            db.commit()
            say("유저 %d명 조회, 덱 기록 %s건 추가" % (done, format(added, ",")))
        time.sleep(0.05)
    db.execute("DELETE FROM play WHERE t < ?", (oldest,))
    db.execute("DELETE FROM player WHERE seen < ?", (now - 21 * 86400,))
    db.execute("DELETE FROM deck WHERE id NOT IN (SELECT deck FROM play)")
    db.commit()
    say("수집 완료: 유저 %d명, 덱 기록 %s건 추가" % (done, format(added, ",")))
    export(db, cards, me)
    db.execute("VACUUM")
    db.close()


# ---------- 집계 ----------
def summarize(db, where, args, limit):
    rows = db.execute("SELECT deck, COUNT(*), SUM(win), COUNT(DISTINCT who) FROM play WHERE " + where +
                      " GROUP BY deck HAVING COUNT(*) >= ? AND COUNT(DISTINCT who) >= ? ORDER BY COUNT(*) DESC LIMIT ?",
                      args + (MIN_BATTLES, MIN_PLAYERS, limit)).fetchall()
    decks = []
    for did, n, w, p in rows:
        c, f, t = json.loads(db.execute("SELECT body FROM deck WHERE id=?", (did,)).fetchone()[0])
        decks.append({"c": c, "f": f, "t": t, "n": n, "w": w, "p": p})
    return db.execute("SELECT COUNT(DISTINCT bid) FROM play WHERE " + where, args).fetchone()[0], decks


def synergy(db, mode):
    """두 카드가 한 덱에 함께 쓰인 횟수와 승수. 새 덱을 짤 때 궁합 점수로 쓴다.
    한 사람이 같은 덱을 많이 돌린 기록이 결과를 좌우하지 않도록 1인당 5판까지만 센다."""
    single, pairs = collections.Counter(), {}
    for body, n, w, p in db.execute("SELECT body, COUNT(*), SUM(win), COUNT(DISTINCT who) FROM play JOIN deck ON deck.id = play.deck "
                                    "WHERE mode=? GROUP BY deck", (mode,)):
        c, f, _ = json.loads(body)
        weight = min(n, p * 5)
        keys = sorted("%d:%d" % x for x in zip(c, f))
        for i, a in enumerate(keys):
            single[a] += weight
            for b in keys[i + 1:]:
                q = pairs.setdefault((a, b), [0, 0.0])
                q[0] += weight
                q[1] += weight * w / n
    index = {k: i for i, k in enumerate(single)}
    flat = []
    for (a, b), (n, w) in pairs.items():
        if n >= 5:
            flat += [index[a], index[b], n, round(w)]
    return {"k": list(index), "n": list(single.values()), "p": flat}


def export(db, api_cards, me):
    with open(os.path.join(HERE, "names.json"), encoding="utf-8") as f:
        names = json.load(f)
    cards = {}
    for c in api_cards.get("items", []) + api_cards.get("supportItems", []):
        u = c.get("iconUrls") or {}
        cards[str(c["id"])] = [names.get(str(c["id"]), c["name"]), c["name"],
                               c.get("elixirCost") or (1 if c["name"] == "Mirror" else None),
                               u.get("medium"), u.get("evolutionMedium"), u.get("heroMedium"), c.get("rarity")]
    modes = {}
    for mode in ("trophy", "ranked"):
        n, decks = summarize(db, "mode=?", (mode,), 4000)
        out = [{"id": "all", "label": "전체", "battles": n, "decks": decks}]
        for (g,) in db.execute("SELECT DISTINCT grp FROM play WHERE mode=? ORDER BY grp DESC", (mode,)).fetchall():
            n, decks = summarize(db, "mode=? AND grp=?", (mode, g), 1000)
            if mode == "trophy":
                label = "%s~%s" % (format(g, ","), format(g + STEP - 1, ","))
            else:
                label = "얼티밋 챔피언" if g == TOP_LEAGUE else "리그 %d" % g
            out.append({"id": str(g), "label": label, "battles": n, "decks": decks})
        # 내 구간은 '전체' 바로 다음에 둔다
        out[1:] = sorted(out[1:], key=lambda b: b["id"] != me.get(mode))
        modes[mode] = out
        for b in out:
            say("%s %s: %s판, 덱 %d개" % ("트로피전" if mode == "trophy" else "경쟁전", b["label"], format(b["battles"], ","), len(b["decks"])))
    if not modes["trophy"][0]["battles"] and not modes["ranked"][0]["battles"]:
        raise Stop("모인 전투 기록이 없어 화면 자료를 바꾸지 않았습니다.")
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "data.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"updated": int(time.time() * 1000), "days": DAYS, "me": me, "repo": os.environ.get("GITHUB_REPOSITORY", ""),
                   "modes": modes, "cards": cards,
                   "syn": {m: synergy(db, m) for m in modes}}, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)


# ---------- PC에서 실행할 때 ----------
class Page(http.server.BaseHTTPRequestHandler):
    FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/data.json": ("data.json", "application/json; charset=utf-8")}

    def do_GET(self):
        item = self.FILES.get(self.path.split("?")[0])
        path = item and os.path.join(HERE, item[0])
        if not path or not os.path.exists(path):
            self.send_error(404)
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", item[1])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def serve():
    conf = os.path.join(HERE, "config.json")
    if os.path.exists(conf):
        with open(conf, encoding="utf-8") as f:
            cfg = json.load(f)
    else:
        print("\n처음 설정입니다. 입력한 내용은 이 PC의 config.json에만 저장됩니다.\n키의 허용 IP는 45.79.218.79 로 만드세요.\n")
        cfg = {"CR_TOKEN": input("API 키: ").strip(), "CR_TAG": input("플레이어 태그 (없으면 엔터): ").strip()}
        with open(conf, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
    os.environ.update(cfg)
    try:
        collect()
    except Stop as e:
        print("\n%s\n키를 바꾸려면 config.json을 지우고 다시 실행하세요. 이전 자료로 화면을 엽니다.\n" % e)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 8787), Page)
    print("\n브라우저에서 여세요: http://127.0.0.1:8787  (이 창을 닫으면 종료됩니다)")
    webbrowser.open("http://127.0.0.1:8787")
    server.serve_forever()


if __name__ == "__main__":
    for st in (sys.stdout, sys.stderr):
        if hasattr(st, "reconfigure"):
            st.reconfigure(errors="replace")
    try:
        serve() if "--serve" in sys.argv else collect()
    except Stop as e:
        print("\n" + str(e))
        sys.exit(1)
    except KeyboardInterrupt:
        pass
