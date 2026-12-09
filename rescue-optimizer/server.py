#!/usr/bin/env python3
"""Emergency Rescue Network Optimizer - backend (Python standard library only).

On first run it downloads Pune's real road network + hospitals / fire / ambulance
stations from OpenStreetMap (Overpass API), builds a weighted directed graph,
stores it in SQLite and serves a REST API + the web UI.

    python3 server.py            ->  http://localhost:8000
"""
import json, math, heapq, sqlite3, time, os, threading, mimetypes, urllib.request, urllib.parse, hashlib, hmac, secrets, re
from collections import Counter, defaultdict
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("RESCUE_DATA", os.path.join(ROOT, "data"))
os.makedirs(DATA, exist_ok=True)
DBF = os.path.join(DATA, "rescue.db")

BBOX = "18.43,73.72,18.65,73.98"  # south,west,north,east  (Pune + Pimpri-Chinchwad)
# Add |residential to ROAD_CLASSES for every street (much bigger graph, slower routing).
ROAD_CLASSES = "motorway|trunk|primary|secondary|tertiary|unclassified"
SPEED = dict(motorway=60, trunk=45, primary=35, secondary=30, tertiary=25, unclassified=20, residential=20)  # km/h, urban
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
ROADS_Q = f'[out:json][timeout:240];way["highway"~"^({ROAD_CLASSES})(_link)?$"]({BBOX});out geom;'
FAC_Q = (f'[out:json][timeout:120];(nwr["amenity"="hospital"]({BBOX});nwr["amenity"="fire_station"]({BBOX});'
         f'nwr["emergency"="ambulance_station"]({BBOX});nwr["amenity"="ambulance_station"]({BBOX}););out center tags;')
INF = 1e18
ALGOS = ("dijkstra", "astar", "bidir")

def hav(p, q):  # km between (lat,lng) tuples
    p1, p2 = math.radians(p[0]), math.radians(q[0])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(q[1] - p[1]) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))

# ------------------------------------------------------------------ database
def db():
    c = sqlite3.connect(DBF); c.row_factory = sqlite3.Row; return c

SCHEMA = """
create table nodes(id integer primary key, lat real, lng real);
create table edges(id integer primary key, a integer, b integer, km real, speed real, name text, hw text,
    oneway int, geom text, traffic real default 1, blocked int default 0);
create table facilities(id integer primary key, type text, name text, lat real, lng real);"""

def init():
    c = db()
    c.execute("create table if not exists requests(id integer primary key autoincrement, ts text default CURRENT_TIMESTAMP,"
              "vehicle text, location text, algo text, station text, minutes real, km real)")
    if "username" not in [r[1] for r in c.execute("pragma table_info(requests)")]: c.execute("alter table requests add column username text")
    c.execute("create table if not exists users(id integer primary key autoincrement, username text unique, salt text, pw_hash text, created text default CURRENT_TIMESTAMP)")
    c.execute("create table if not exists sessions(token text primary key, username text, expires real)")
    c.commit(); c.close()

# ------------------------------------------------------------------ OSM import
S = dict(state="idle", msg="", error="")
NET = None

def fetch(name, query, force):
    fp = os.path.join(DATA, name + ".json")
    if os.path.exists(fp) and not force: return json.load(open(fp))
    err = None
    for url in OVERPASS:
        try:
            req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": query}).encode(),
                                         headers={"User-Agent": "PuneRescueOptimizer/1.0 (student project)"})
            with urllib.request.urlopen(req, timeout=300) as r: data = json.load(r)
            if not data.get("elements"): raise RuntimeError("empty response: " + str(data.get("remark", "")))
            json.dump(data, open(fp, "w")); return data
        except Exception as ex: err = ex
    raise RuntimeError(f"Could not download {name} from OpenStreetMap ({err}). Check your internet connection and retry.")

def build(roads):
    """Overpass ways -> compressed graph (nodes only at junctions / road ends, edges keep real geometry)."""
    ways = [w for w in roads["elements"] if w.get("type") == "way" and len(w.get("nodes", [])) > 1 and len(w.get("nodes", [])) == len(w.get("geometry", []))]
    use = Counter()
    for w in ways: use.update(w["nodes"])
    nodes, edges = {}, []
    for w in ways:
        t = w.get("tags", {}); hw = t.get("highway", "unclassified"); base = hw.replace("_link", "")
        sp = SPEED.get(base, 20) * (0.8 if hw.endswith("_link") else 1)
        ow = t.get("oneway")
        one = ow in ("yes", "true", "1", "-1") or t.get("junction") == "roundabout" or (hw == "motorway" and ow != "no")
        ids = w["nodes"]; g = [(p["lat"], p["lon"]) for p in w["geometry"]]; st = 0
        for i in range(1, len(ids)):
            if i == len(ids) - 1 or use[ids[i]] > 1:
                pts = g[st:i + 1]; km = sum(hav(pts[j], pts[j + 1]) for j in range(len(pts) - 1)); a, b = ids[st], ids[i]
                if km > 0 and a != b:
                    nodes[a], nodes[b] = pts[0], pts[-1]
                    if ow == "-1": a, b, pts = b, a, pts[::-1]
                    edges.append(dict(a=a, b=b, km=km, speed=sp, name=t.get("name") or t.get("ref") or "", hw=hw, oneway=int(one), geom=pts))
                st = i
    # keep only the largest connected component so every point is reachable
    par = {n: n for n in nodes}
    def find(x):
        while par[x] != x: par[x] = par[par[x]]; x = par[x]
        return x
    for e in edges: par[find(e["a"])] = find(e["b"])
    root = Counter(find(n) for n in nodes).most_common(1)[0][0]
    return {n: p for n, p in nodes.items() if find(n) == root}, [e for e in edges if find(e["a"]) == root]

def facilities(fac):
    out, seen = [], set()
    for el in fac["elements"]:
        t = el.get("tags", {}); lat = el.get("lat") or el.get("center", {}).get("lat"); lng = el.get("lon") or el.get("center", {}).get("lon")
        if lat is None: continue
        typ = "hospital" if t.get("amenity") == "hospital" else "fire" if t.get("amenity") == "fire_station" else "ambulance"
        name = t.get("name") or t.get("name:en") or ("Unnamed " + typ.replace("fire", "fire station")) 
        key = (typ, name, round(lat, 3), round(lng, 3))
        if key in seen or (typ == "hospital" and name.startswith("Unnamed")): continue
        seen.add(key); out.append((typ, name, lat, lng))
    return out

def save(nodes, edges, facs):
    c = db()
    c.executescript("drop table if exists nodes; drop table if exists edges; drop table if exists facilities;" + SCHEMA)
    c.executemany("insert into nodes values(?,?,?)", [(n, p[0], p[1]) for n, p in nodes.items()])
    c.executemany("insert into edges(id,a,b,km,speed,name,hw,oneway,geom) values(?,?,?,?,?,?,?,?,?)",
                  [(i, e["a"], e["b"], e["km"], e["speed"], e["name"], e["hw"], e["oneway"],
                    json.dumps([[round(x, 5), round(y, 5)] for x, y in e["geom"]])) for i, e in enumerate(edges, 1)])
    c.executemany("insert into facilities(type,name,lat,lng) values(?,?,?,?)", facs)
    c.commit(); c.close()

def do_import(force=False):
    global NET
    try:
        S.update(state="importing", msg="Downloading Pune road network from OpenStreetMap (first run: 1–3 min)…", error="")
        roads = fetch("roads", ROADS_Q, force)
        S["msg"] = "Downloading hospitals, fire & ambulance stations…"; fac = fetch("facilities", FAC_Q, force)
        S["msg"] = "Building road graph…"; nodes, edges = build(roads); facs = facilities(fac)
        S["msg"] = "Saving to database…"; save(nodes, edges, facs)
        NET = Net(); S.update(state="ready", msg="")
    except Exception as ex:
        S.update(state="error", error=str(ex))

# ------------------------------------------------------------------ in-memory graph + algorithms
class Net:
    def __init__(s):
        c = db()
        s.nodes = {r[0]: (r[1], r[2]) for r in c.execute("select id,lat,lng from nodes")}
        s.edges, s.adj, s.radj = {}, defaultdict(list), defaultdict(list)
        for r in c.execute("select * from edges"):
            e = dict(r); e["geom"] = json.loads(e["geom"]); s.edges[e["id"]] = e
            s.adj[e["a"]].append((e["b"], e["id"])); s.radj[e["b"]].append((e["a"], e["id"]))
            if not e["oneway"]: s.adj[e["b"]].append((e["a"], e["id"])); s.radj[e["a"]].append((e["b"], e["id"]))
        s.fac = [dict(r) for r in c.execute("select * from facilities")]; c.close()
        s.grid = defaultdict(list)
        for n, (la, lo) in s.nodes.items(): s.grid[(int(la * 100), int(lo * 100))].append(n)
        for f in s.fac: f["node"] = s.snap(f["lat"], f["lng"])[0]

    def snap(s, la, lo):  # nearest graph node -> (node, km)
        ci, cj = int(la * 100), int(lo * 100)
        for r in range(40):
            if any(s.grid.get((i, j)) for i in range(ci - r, ci + r + 1) for j in range(cj - r, cj + r + 1)):
                r += 1; cand = [n for i in range(ci - r, ci + r + 1) for j in range(cj - r, cj + r + 1) for n in s.grid.get((i, j), ())]
                n = min(cand, key=lambda n: hav(s.nodes[n], (la, lo))); return n, hav(s.nodes[n], (la, lo))
        return None, 0

    def w(s, e, pen=None):  # edge travel time in minutes (None = blocked)
        if e["blocked"]: return None
        t = e["km"] / e["speed"] * 60 * e["traffic"]
        return t * 1.7 if pen and e["id"] in pen else t

    def trace(s, prev, end, start, rev=True):
        es, n = [], end
        while n != start: n, eid = prev[n][0], prev[n][1]; es.append(eid)
        return es[::-1] if rev else es

    def dijkstra(s, a, b=None, rev=False, stop=None, pen=None):
        adj = s.radj if rev else s.adj; dist, prev, pq, done = {a: 0}, {}, [(0, a)], set()
        while pq:
            d, u = heapq.heappop(pq)
            if u in done: continue
            done.add(u)
            if u == b or (stop and u in stop): return u, prev, len(done)
            for v, eid in adj[u]:
                c = s.w(s.edges[eid], pen)
                if c is not None and d + c < dist.get(v, INF): dist[v] = d + c; prev[v] = (u, eid); heapq.heappush(pq, (d + c, v))
        return None, prev, len(done)

    def astar(s, a, b):  # heuristic: straight-line km at 60 km/h (= km in minutes) -> admissible
        tb = s.nodes[b]; g, prev, pq, done = {a: 0}, {}, [(hav(s.nodes[a], tb), a)], set()
        while pq:
            _, u = heapq.heappop(pq)
            if u in done: continue
            done.add(u)
            if u == b: return u, prev, len(done)
            for v, eid in s.adj[u]:
                c = s.w(s.edges[eid])
                if c is not None and g[u] + c < g.get(v, INF): g[v] = g[u] + c; prev[v] = (u, eid); heapq.heappush(pq, (g[v] + hav(s.nodes[v], tb), v))
        return None, prev, len(done)

    def bidir(s, a, b):  # bidirectional Dijkstra
        d = ({a: 0}, {b: 0}); p = ({}, {}); q = ([(0, a)], [(0, b)]); done = (set(), set()); adjs = (s.adj, s.radj)
        mu, meet = INF, None
        while q[0] and q[1] and q[0][0][0] + q[1][0][0] < mu:
            k = 0 if q[0][0][0] <= q[1][0][0] else 1
            du, u = heapq.heappop(q[k])
            if u in done[k]: continue
            done[k].add(u)
            for v, eid in adjs[k][u]:
                c = s.w(s.edges[eid])
                if c is None: continue
                if du + c < d[k].get(v, INF): d[k][v] = du + c; p[k][v] = (u, eid); heapq.heappush(q[k], (du + c, v))
                if v in d[1 - k] and d[k][v] + d[1 - k][v] < mu: mu, meet = d[k][v] + d[1 - k][v], v
        cnt = len(done[0]) + len(done[1])
        if meet is None: return None, cnt
        return s.trace(p[0], meet, a) + s.trace(p[1], meet, b, rev=False), cnt

    def solve(s, algo, a, b):
        t0 = time.perf_counter()
        if a == b: return dict(edges=[], minutes=0, km=0, explored=1, micros=0)
        if algo == "bidir": eids, cnt = s.bidir(a, b)
        else:
            f, prev, cnt = s.dijkstra(a, b) if algo == "dijkstra" else s.astar(a, b)
            eids = s.trace(prev, b, a) if f == b else None
        if eids is None: raise ValueError("No route found (roads blocked?)")
        us = round((time.perf_counter() - t0) * 1e6); m, k = s.metrics(eids)
        return dict(edges=eids, minutes=round(m, 1), km=round(k, 2), explored=cnt, micros=us)

    def metrics(s, eids): return sum(s.w(s.edges[i]) for i in eids), sum(s.edges[i]["km"] for i in eids)

    def line(s, eids, start):  # real road geometry, correctly oriented
        pts, cur = [], start
        for i in eids:
            e = s.edges[i]; g = e["geom"] if e["a"] == cur else e["geom"][::-1]; cur = e["b"] if e["a"] == cur else e["a"]
            pts += g if not pts else g[1:]
        return pts or [list(s.nodes[start])]

    def steps(s, eids):
        out = []
        for i in eids:
            e = s.edges[i]; nm = e["name"] or "Unnamed " + e["hw"].replace("_", " ")
            if out and out[-1]["name"] == nm: out[-1]["km"] += e["km"]
            else: out.append(dict(name=nm, km=e["km"]))
        return [dict(name=x["name"], km=round(x["km"], 2)) for x in out]

    def nearest_edge(s, la, lo):
        ci, cj, best = int(la * 100), int(lo * 100), None
        for i in range(ci - 1, ci + 2):
            for j in range(cj - 1, cj + 2):
                for n in s.grid.get((i, j), ()):
                    for _, eid in s.adj[n] + s.radj[n]:
                        d = min(hav(p, (la, lo)) for p in s.edges[eid]["geom"])
                        if best is None or d < best[0]: best = (d, eid)
        return s.edges[best[1]] if best and best[0] < 0.6 else None

    def multi(s, src, tg):  # multi-source Dijkstra (one Prim step on the metric closure)
        dist = {n: 0 for n in src}; prev = {}; pq = [(0, n) for n in src]; heapq.heapify(pq); done = set()
        while pq:
            d, u = heapq.heappop(pq)
            if u in done: continue
            done.add(u)
            if u in tg:
                n, es = u, []
                while n not in src: n, eid = prev[n]; es.append(eid)
                return u, n, d, es[::-1]
            for v, eid in s.adj[u]:
                c = s.w(s.edges[eid])
                if c is not None and d + c < dist.get(v, INF): dist[v] = d + c; prev[v] = (u, eid); heapq.heappush(pq, (d + c, v))
        return None

# ------------------------------------------------------------------ API logic
def route(body, user=None):
    la, lo = float(body["lat"]), float(body["lng"]); veh = body.get("vehicle", "ambulance"); algo = body.get("algo", "dijkstra")
    if algo not in ALGOS: raise ValueError("Unknown algorithm")
    t, sd = NET.snap(la, lo)
    if t is None or sd > 2: raise ValueError("That location is outside the imported Pune road network")
    types = ("ambulance", "hospital") if veh == "ambulance" else ("fire",)
    base = {}
    for f in NET.fac:
        if f["type"] in types: base.setdefault(f["node"], f)
    if not base: raise ValueError("No stations of this type found in the data")
    s, _, _ = NET.dijkstra(t, rev=True, stop=set(base))  # nearest station by travel time (reverse search)
    if s is None: raise ValueError("No station can reach this location (roads blocked?)")
    st = base[s]; res = {a: NET.solve(a, s, t) for a in ALGOS}; main = res[algo]
    out = dict(vehicle=veh, algo=algo, snap_m=round(sd * 1000), station=dict(name=st["name"], type=st["type"], lat=st["lat"], lng=st["lng"]),
               accident=[la, lo], main=dict(main, path=NET.line(main["edges"], s), steps=NET.steps(main["edges"])),
               table={a: {k: v[k] for k in ("minutes", "km", "explored", "micros")} for a, v in res.items()})
    for r in (out["main"],): r.pop("edges")
    if main["edges"]:  # alternative route: penalise the main route's roads and search again
        f, pv, _ = NET.dijkstra(s, t, pen=set(main["edges"]))
        if f == t:
            ae = NET.trace(pv, t, s)
            if set(ae) != set(main["edges"]):
                m, k = NET.metrics(ae); out["alt"] = dict(minutes=round(m, 1), km=round(k, 2), path=NET.line(ae, s))
    if veh == "ambulance":
        hn = {}
        for f in NET.fac:
            if f["type"] == "hospital": hn.setdefault(f["node"], f)
        h, pv, _ = NET.dijkstra(t, stop=set(hn))
        if h is not None:
            he = NET.trace(pv, h, t); m, k = NET.metrics(he)
            out["hospital"] = dict(name=hn[h]["name"], minutes=round(m, 1), km=round(k, 2), path=NET.line(he, t))
    c = db(); c.execute("insert into requests(vehicle,location,algo,station,minutes,km,username) values(?,?,?,?,?,?,?)",
                        (veh, body.get("label") or f"{la:.4f}, {lo:.4f}", algo, st["name"], main["minutes"], main["km"], user)); c.commit(); c.close()
    return out

def mst(kind):  # Prim's algorithm over shortest-travel-time distances between key facilities
    types = ("hospital",) if kind == "hospital" else ("fire", "ambulance"); keys = {}
    for f in NET.fac:
        if f["type"] in types: keys.setdefault(f["node"], f)
    ks = list(keys)[:80]
    if len(ks) < 2: return dict(links=[], total=0, nodes=len(ks))
    tree, rest, links, total = {ks[0]}, set(ks[1:]), [], 0
    while rest:
        r = NET.multi(tree, rest)
        if r is None: break
        u, src, d, es = r; tree.add(u); rest.discard(u); total += d
        links.append(dict(a=keys[src]["name"], b=keys[u]["name"], minutes=round(d, 1), path=NET.line(es, src)))
    return dict(links=links, total=round(total, 1), nodes=len(ks))

def stats():
    c = db(); cnt = Counter(f["type"] for f in NET.fac)
    tot = c.execute("select count(*) n, avg(minutes) a from requests").fetchone()
    byv = [dict(r) for r in c.execute("select vehicle, count(*) n, round(avg(minutes),1) avg from requests group by vehicle")]
    hist = [dict(r) for r in c.execute("select * from requests order by id desc limit 50")]; c.close()
    return dict(ambulance=cnt["ambulance"] + cnt["hospital"], fire=cnt["fire"], hospitals=cnt["hospital"], ambulance_stations=cnt["ambulance"],
                nodes=len(NET.nodes), edges=len(NET.edges), requests=tot["n"], avg=round(tot["a"], 1) if tot["a"] else None, by_vehicle=byv, history=hist)

def set_edge(body):
    e = NET.edges[int(body["id"])]; e["traffic"] = max(1.0, float(body.get("traffic", 1))); e["blocked"] = int(bool(body.get("blocked")))
    c = db(); c.execute("update edges set traffic=?, blocked=? where id=?", (e["traffic"], e["blocked"], e["id"])); c.commit(); c.close()

def reset_edges():
    for e in NET.edges.values(): e["traffic"], e["blocked"] = 1.0, 0
    c = db(); c.execute("update edges set traffic=1, blocked=0"); c.commit(); c.close()

# ------------------------------------------------------------------ authentication
FAILS = defaultdict(list)
COOKIE = "; HttpOnly; SameSite=Strict; Path=/"

def hash_pw(pw, salt): return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()

def creds(body): return str(body.get("username", "")).strip().lower(), str(body.get("password", ""))

def register(body):
    u, pw = creds(body)
    if not re.fullmatch(r"[a-z0-9_]{3,30}", u): raise ValueError("Username must be 3-30 letters, numbers or underscore")
    if len(pw) < 6: raise ValueError("Password must be at least 6 characters")
    salt = secrets.token_hex(16); c = db()
    try: c.execute("insert into users(username,salt,pw_hash) values(?,?,?)", (u, salt, hash_pw(pw, salt))); c.commit()
    except sqlite3.IntegrityError: raise ValueError("That username is already taken")
    finally: c.close()
    return u

def login(body):
    u, pw = creds(body); now = time.time(); FAILS[u] = [t for t in FAILS[u] if now - t < 300]
    if len(FAILS[u]) >= 5: raise PermissionError("Too many failed attempts. Try again in 5 minutes.")
    c = db(); r = c.execute("select * from users where username=?", (u,)).fetchone(); c.close()
    ok = r and hmac.compare_digest(hash_pw(pw, r["salt"]), r["pw_hash"])
    if not ok: FAILS[u].append(now); raise ValueError("Wrong username or password")
    return u

def new_session(u):
    tok = secrets.token_hex(32); c = db(); c.execute("delete from sessions where expires<?", (time.time(),))
    c.execute("insert into sessions values(?,?,?)", (tok, u, time.time() + 7 * 86400)); c.commit(); c.close(); return tok

# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    def reply(self, obj, code=200, cookie=None):
        data = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
        if cookie: self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def token(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "session": return v

    def user(self):
        t = self.token()
        if not t: return None
        c = db(); r = c.execute("select username from sessions where token=? and expires>?", (t, time.time())).fetchone(); c.close()
        return r[0] if r else None

    def do_GET(self):
        u = urllib.parse.urlparse(self.path); p = u.path; q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if p.startswith("/api/"):
            if p == "/api/me": u = self.user(); return self.reply({"username": u} if u else {"error": "Not logged in"}, 200 if u else 401)
            if p != "/api/status" and not self.user(): return self.reply({"error": "Please log in"}, 401)
            if p == "/api/status": return self.reply(dict(S, edges=len(NET.edges) if NET else 0))
            if NET is None: return self.reply({"error": "Map data is not ready yet"}, 503)
            try:
                if p == "/api/stats": return self.reply(stats())
                if p == "/api/facilities": return self.reply([{k: f[k] for k in ("id", "type", "name", "lat", "lng")} for f in NET.fac])
                if p == "/api/mst": return self.reply(mst(q.get("kind", "stations")))
                if p == "/api/edges/modified":
                    return self.reply([dict(id=e["id"], name=e["name"], traffic=e["traffic"], blocked=e["blocked"], geom=e["geom"]) for e in NET.edges.values() if e["blocked"] or e["traffic"] > 1])
                if p == "/api/nearest-edge":
                    e = NET.nearest_edge(float(q["lat"]), float(q["lng"]))
                    return self.reply(dict(id=e["id"], name=e["name"] or "Unnamed " + e["hw"], hw=e["hw"], km=round(e["km"], 2), minutes=round(NET.w({**e, "blocked": 0}), 1),
                                           traffic=e["traffic"], blocked=e["blocked"], geom=e["geom"]) if e else {"error": "No road near that point"}, 200 if e else 404)
            except (ValueError, KeyError) as ex: return self.reply({"error": str(ex)}, 400)
            return self.reply({"error": "not found"}, 404)
        f = os.path.normpath(os.path.join(ROOT, "static", "index.html" if p == "/" else p.lstrip("/")))
        if not f.startswith(os.path.join(ROOT, "static")) or not os.path.isfile(f): return self.reply({"error": "not found"}, 404)
        data = open(f, "rb").read(); self.send_response(200); self.send_header("Content-Type", mimetypes.guess_type(f)[0] or "text/plain")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
        if p in ("/api/register", "/api/login"):
            try: u = register(body) if p == "/api/register" else login(body)
            except PermissionError as ex: return self.reply({"error": str(ex)}, 429)
            except ValueError as ex: return self.reply({"error": str(ex)}, 400)
            return self.reply({"username": u}, 200, f"session={new_session(u)}{COOKIE}; Max-Age=604800")
        if p == "/api/logout":
            c = db(); c.execute("delete from sessions where token=?", (self.token(),)); c.commit(); c.close()
            return self.reply({"ok": True}, 200, f"session={COOKIE}; Max-Age=0")
        user = self.user()
        if not user: return self.reply({"error": "Please log in"}, 401)
        if p == "/api/import":
            if S["state"] != "importing": threading.Thread(target=do_import, args=(bool(body.get("force")),), daemon=True).start()
            return self.reply({"ok": True})
        if NET is None: return self.reply({"error": "Map data is not ready yet"}, 503)
        try:
            if p == "/api/route": return self.reply(route(body, user))
            if p == "/api/edge": set_edge(body)
            elif p == "/api/reset": reset_edges()
            elif p == "/api/clear-history": c = db(); c.execute("delete from requests"); c.commit(); c.close()
            else: return self.reply({"error": "not found"}, 404)
            self.reply({"ok": True})
        except (ValueError, KeyError) as ex: self.reply({"error": str(ex)}, 400)

    def log_message(self, *a): pass

if __name__ == "__main__":
    init()
    c = db(); ready = c.execute("select name from sqlite_master where name='edges'").fetchone() and c.execute("select 1 from edges limit 1").fetchone(); c.close()
    if ready: NET = Net(); S["state"] = "ready"
    else: threading.Thread(target=do_import, daemon=True).start()
    print("Emergency Rescue Network Optimizer -> http://localhost:8000" + ("" if ready else "   (first run: downloading Pune data from OpenStreetMap…)"))
    ThreadingHTTPServer(("", 8000), Handler).serve_forever()
