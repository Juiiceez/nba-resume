"""Fonctions en plus : conseiller TTFL, course aux trophées, simulateur de fin de saison,
déroulé des matchs (chances de victoire + carte des tirs) et ligue de pronos entre potes."""
import base64
import datetime as dt
import json
import math
import os
import random
import re
import secrets
import urllib.request
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

import nba_core as core

LOCK = threading.Lock()


def _path(name):
    return os.path.join(core.DATA_DIR, name)


def read_json(name, default):
    try:
        with open(_path(name), "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, type(default)) else default
    except (OSError, ValueError):
        return default


def write_json(name, data):
    os.makedirs(core.DATA_DIR, exist_ok=True)
    tmp = _path(name) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, _path(name))


# =========================================================================== #
# TTFL
# =========================================================================== #
TTFL_BLOCK_DAYS = 30


def ttfl_score(p):
    """Barème TTFL : pts + reb + pd + int + ctr + tirs réussis (2, 3, LF) − tirs ratés (2, 3, LF) − balles perdues."""
    return (p["pts"] + p["reb"] + p["ast"] + p["stl"] + p["blk"]
            + p["fgm"] + p["tpm"] + p["ftm"]
            - (p["fga"] - p["fgm"]) - (p["tpa"] - p["tpm"]) - (p["fta"] - p["ftm"]) - p["tov"])


def player_logs(season):
    """pid -> liste chronologique de (date, game_id, ligne de stats) pour les matchs joués."""
    logs = {}
    for d, g in season.completed_games():
        box = season.box.get(g["id"])
        if not box:
            continue
        for p in box["players"]:
            if p["played"]:
                logs.setdefault(p["id"], []).append((d, g["id"], p))
    return logs


def ttfl_block(season, payload, logs):
    """Prévisions TTFL de la prochaine nuit à venir + meilleurs scores des nuits passées."""
    prof = {}
    for pid, lg in logs.items():
        if len(lg) < 3:
            continue
        sc = [ttfl_score(p) for _, _, p in lg]
        pts = sum(p["pts"] for _, _, p in lg)
        shoot = sum(p["fgm"] + p["tpm"] + p["ftm"] - (p["fga"] - p["fgm"]) - (p["tpa"] - p["tpm"]) - (p["fta"] - p["ftm"])
                    for _, _, p in lg)
        m = sum(sc) / len(sc)
        sd = math.sqrt(sum((x - m) ** 2 for x in sc) / max(1, len(sc) - 1))
        prof[pid] = {"avg": m, "sd": sd, "l5": sum(sc[-5:]) / len(sc[-5:]), "best": max(sc),
                     "r": shoot / pts if pts else 0.0, "gp": len(sc), "last": [round(x) for x in sc[-10:]]}
    # prochaine nuit avec des matchs pas encore commencés
    night = None
    for n in payload["nights"]:
        if any(g["state"] == "pre" and g.get("pred") for g in n["games"]):
            night = n
            break
    rows = []
    if night:
        for g in night["games"]:
            if g["state"] != "pre" or not g.get("pred"):
                continue
            for side, opp_side in (("home", "away"), ("away", "home")):
                for x in g["pred"]["lines"].get(side, []):
                    if x.get("out"):
                        continue
                    pr = prof.get(x["id"])
                    if not pr:
                        continue
                    base = x["pts"] + x["reb"] + x["ast"] + x["stl"] + x["blk"] - x["tov"]
                    proj = base + pr["r"] * x["pts"]
                    rows.append({"id": x["id"], "name": x["name"], "pos": x.get("pos", ""), "team": g[side]["abbr"],
                                 "opp": g[opp_side]["abbr"], "home": side == "home", "gid": g["id"], "time": g.get("time", ""),
                                 "min": x["min"], "proj": round(proj, 1),
                                 "lo": round(max(0, proj - 0.85 * pr["sd"]), 0), "hi": round(proj + 0.85 * pr["sd"], 0),
                                 "avg": round(pr["avg"], 1), "l5": round(pr["l5"], 1), "best": pr["best"],
                                 "sd": round(pr["sd"], 1), "last": pr["last"], "note": x.get("note", ""),
                                 "p_win": round(g["pred"]["p_home"] if side == "home" else 1 - g["pred"]["p_home"], 3)})
        rows.sort(key=lambda r: -r["proj"])
    # meilleurs scores TTFL de chaque nuit passée (le « choix parfait »)
    tops = {}
    for pid, lg in logs.items():
        for d, gid, p in lg:
            tops.setdefault(d.isoformat(), []).append({"id": pid, "name": p["name"], "team": p["team"], "s": ttfl_score(p)})
    best = [{"date": d, "night": core.fr_night(dt.date.fromisoformat(d)),
             "top": sorted(v, key=lambda r: -r["s"])[:5]} for d, v in sorted(tops.items())[-21:]]
    best.reverse()
    return {"date": night["date"] if night else None, "label": night["label"] if night else "",
            "rows": rows[:60], "best": best, "block_days": TTFL_BLOCK_DAYS}


def ttfl_state(season):
    """Choix enregistrés + score réel de chaque choix déjà joué."""
    picks = read_json("ttfl.json", {})
    out = []
    by_date = {}
    if season:
        for d, g in season.completed_games():
            box = season.box.get(g["id"])
            if box:
                for p in box["players"]:
                    by_date.setdefault(d.isoformat(), {})[p["id"]] = p
    for d, pk in sorted(picks.items(), reverse=True):
        p = by_date.get(d, {}).get(pk.get("id"))
        played = bool(p and p["played"])
        out.append({"date": d, "night": core.fr_night(dt.date.fromisoformat(d)), "id": pk.get("id"), "name": pk.get("name", ""),
                    "team": pk.get("team", ""), "proj": pk.get("proj"),
                    "score": ttfl_score(p) if played else (0 if d in by_date and pk.get("id") else None),
                    "done": d in by_date})
    done = [x for x in out if x["score"] is not None]
    return {"picks": out, "total": sum(x["score"] for x in done), "n": len(done),
            "avg": round(sum(x["score"] for x in done) / len(done), 1) if done else None}


def ttfl_pick(date, pick):
    with LOCK:
        picks = read_json("ttfl.json", {})
        if pick:
            picks[date] = {k: pick.get(k) for k in ("id", "name", "team", "proj")}
        else:
            picks.pop(date, None)
        write_json("ttfl.json", picks)


# =========================================================================== #
# Course aux trophées
# =========================================================================== #
ROSTER_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{t}/roster"


def load_rookies():
    """Recrues de la saison (expérience 0 sur l'effectif ESPN), avec l'âge. Effectifs gardés 3 jours."""
    out, errors = {}, []
    store = os.path.join(core.DATA_DIR, "effectifs")

    def one(abbr):
        js = core._cached_json(os.path.join(store, f"{abbr}.json"), ROSTER_URL.format(t=abbr.lower()), 3 * 24 * 3600)
        res = {}
        for a in js.get("athletes") or []:
            items = a.get("items") if isinstance(a, dict) and "items" in a else [a]
            for x in items or []:
                exp = (x.get("experience") or {}).get("years")
                if x.get("id") is not None:
                    res[str(x["id"])] = {"rookie": exp == 0, "age": x.get("age"), "exp": exp}
        return res

    with ThreadPoolExecutor(max_workers=6) as ex:
        for abbr, fut in [(a, ex.submit(one, a)) for a in sorted(core.NBA_TEAMS)]:
            try:
                out.update(fut.result())
            except Exception as e:  # noqa: BLE001
                errors.append(f"{abbr} : {e}")
    return out, errors


AWARDS = [("mvp", "MVP", "Meilleur joueur de la saison"),
          ("roy", "Rookie de l'année", "Meilleure recrue"),
          ("dpoy", "Défenseur de l'année", "Meilleur défenseur"),
          ("6moy", "6e homme de l'année", "Meilleur remplaçant")]


def awards(season, roster_info=None):
    """Indices maison recalculés chaque semaine depuis le début de saison (pour suivre l'évolution)."""
    games = season.completed_games()
    if not games:
        return {"list": [], "snapshots": []}
    roster_info = roster_info or {}
    agg, team = {}, {}
    first = games[0][0]
    marks = []
    d = first + dt.timedelta(days=13)
    while d < games[-1][0]:
        marks.append(d)
        d += dt.timedelta(days=7)
    marks.append(games[-1][0])
    snaps = []
    gi = 0

    def compute():
        lg_opp = [t["pa"] / t["gp"] for t in team.values() if t["gp"]]
        lg = sum(lg_opp) / len(lg_opp) if lg_opp else 112
        res = {k: [] for k, _, _ in AWARDS}
        for pid, a in agg.items():
            gp = a["gp"]
            t = team.get(a["team"], {"gp": 1, "w": 0, "pa": lg})
            tgp = max(1, t["gp"])
            if gp < max(4, 0.45 * tgp):
                continue
            avail = min(1.0, gp / (0.8 * tgp))
            g = a["gs_sum"] / gp
            mpg = a["min"] / gp
            pct = t["w"] / tgp
            base = {"id": pid, "name": a["name"], "team": a["team"], "gp": gp, "tgp": tgp,
                    "pts": a["pts"] / gp, "reb": a["reb"] / gp, "ast": a["ast"] / gp, "stl": a["stl"] / gp,
                    "blk": a["blk"] / gp, "min": mpg, "gmsc": g, "pct": pct,
                    "ts": a["pts"] / (2 * (a["fga"] + 0.44 * a["fta"])) if a["fga"] + a["fta"] else 0}
            res["mvp"].append({**base, "idx": g * (0.55 + 0.9 * pct) * avail})
            info = roster_info.get(pid)
            if info and info.get("rookie"):
                res["roy"].append({**base, "age": info.get("age"), "idx": g * avail})
            if mpg >= 20:
                tdef = lg - t["pa"] / tgp
                res["dpoy"].append({**base, "idx": (2.2 * base["stl"] + 1.6 * base["blk"] + 0.35 * a["dreb"] / gp + 0.4 * tdef) * avail,
                                    "tdef": tdef})
            if a["gs"] / gp <= 0.33:
                res["6moy"].append({**base, "bench": gp - a["gs"], "idx": g * avail})
        for k in res:
            res[k].sort(key=lambda r: -r["idx"])
        return res

    for mk in marks:
        while gi < len(games) and games[gi][0] <= mk:
            gd, g = games[gi]
            gi += 1
            sh, sa = g["home"]["score"], g["away"]["score"]
            for side, pf, pa in (("home", sh, sa), ("away", sa, sh)):
                t = team.setdefault(g[side]["abbr"], {"gp": 0, "w": 0, "pa": 0})
                t["gp"] += 1
                t["w"] += 1 if pf > pa else 0
                t["pa"] += pa
            box = season.box.get(g["id"])
            if not box:
                continue
            for p in box["players"]:
                if not p["played"]:
                    continue
                a = agg.setdefault(p["id"], {"name": p["name"], "team": p["team"], "gp": 0, "gs": 0, "gs_sum": 0.0,
                                             **{k: 0 for k in ("min", "pts", "reb", "ast", "stl", "blk", "dreb", "fga", "fta")}})
                a["gp"] += 1
                a["gs"] += 1 if p["starter"] else 0
                a["gs_sum"] += core.gmsc(p)
                a["team"] = p["team"]
                for k in ("min", "pts", "reb", "ast", "stl", "blk", "dreb", "fga", "fta"):
                    a[k] += p[k]
        snaps.append((mk, compute()))
    final = snaps[-1][1]
    out = []
    for key, label, sub in AWARDS:
        top = final[key][:10]
        hist_ids = [r["id"] for r in top[:5]]
        hist = []
        for mk, res in snaps:
            ranks = {r["id"]: i + 1 for i, r in enumerate(res[key][:15])}
            hist.append({"date": mk.isoformat(), "ranks": {pid: ranks.get(pid) for pid in hist_ids}})
        out.append({"key": key, "label": label, "sub": sub,
                    "top": [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()} for r in top],
                    "hist": hist, "needs_roster": key == "roy" and not roster_info})
    return {"list": out, "asof": marks[-1].isoformat()}


# =========================================================================== #
# Simulateur de fin de saison
# =========================================================================== #
SIM_N = 10000
TEAM_SD = 2.2      # incertitude sur le niveau réel de chaque équipe (points)


def _phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def remaining_schedule(season):
    """Matchs de saison régulière pas encore joués (calendriers des 30 équipes, gardés 6 h)."""
    known = {g["id"]: g for games in season.days.values() for g in games}
    store_dir = os.path.dirname(core.Store().days_dir)
    seen, rest, errors = set(), [], []
    for abbr in sorted(core.NBA_TEAMS):
        try:
            evs = core.load_schedule(abbr, store_dir)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{abbr} : {e}")
            continue
        for ev in evs:
            key = (ev["home"]["abbr"], ev["away"]["abbr"], (ev.get("date") or "")[:10])
            if ev["id"] in seen or key in seen or ev.get("season_type") not in (2, None):
                continue
            seen.add(ev["id"])
            seen.add(key)
            g = known.get(ev["id"], ev)
            if g["completed"] or g.get("cup_final"):
                continue
            rest.append((g["home"]["abbr"], g["away"]["abbr"]))
    return rest, errors


def simulate(season, model, rest, n=SIM_N, seed=None):
    rnd = random.Random(seed)
    teams = sorted(core.NBA_TEAMS)
    idx = {t: i for i, t in enumerate(teams)}
    T = len(teams)
    sd = model.P["SD"]
    # tableau des écarts prévus pour chaque affiche (domicile, extérieur)
    marg = [[0.0] * T for _ in range(T)]
    for h in teams:
        for a in teams:
            if h != a:
                marg[idx[h]][idx[a]] = model.predict(h, a)["margin"]
    w0 = [model.t.get(t, {}).get("w", 0) for t in teams]
    l0 = [model.t.get(t, {}).get("l", 0) for t in teams]
    games = [(idx[h], idx[a]) for h, a in rest if h in idx and a in idx]
    east = [idx[t] for t in teams if t in core.EAST]
    west = [idx[t] for t in teams if t in core.WEST]
    cnt = {k: [0] * T for k in ("top6", "playin", "playoffs", "seed1", "best", "conf", "title")}
    wins_sum = [0] * T
    seed_hist = [[0] * 15 for _ in range(T)]
    gauss, rand = rnd.gauss, rnd.random

    def pwin(h, a, off):
        return _phi((marg[h][a] + off[h] - off[a]) / sd)

    def game(h, a, off):
        return h if rand() < pwin(h, a, off) else a

    def series(hi, lo, off):
        need, wh, wl = 4, 0, 0
        for k in range(7):
            home = hi if k in (0, 1, 4, 6) else lo
            away = lo if home == hi else hi
            win = game(home, away, off)
            if win == hi:
                wh += 1
            else:
                wl += 1
            if wh == need:
                return hi
            if wl == need:
                return lo
        return hi

    for _ in range(n):
        off = [gauss(0, TEAM_SD) for _ in range(T)]
        w = w0[:]
        for h, a in games:
            if rand() < _phi((marg[h][a] + off[h] - off[a]) / sd):
                w[h] += 1
            else:
                w[a] += 1
        tie = [rand() for _ in range(T)]
        for i in range(T):
            wins_sum[i] += w[i]
        best = max(range(T), key=lambda i: (w[i], tie[i]))
        cnt["best"][best] += 1
        champs = []
        for conf in (east, west):
            order = sorted(conf, key=lambda i: (-w[i], tie[i]))
            for s, i in enumerate(order):
                seed_hist[i][s] += 1
            cnt["seed1"][order[0]] += 1
            for i in order[:6]:
                cnt["top6"][i] += 1
            for i in order[6:10]:
                cnt["playin"][i] += 1
            # play-in : 7-8 → 7e ; perdant contre vainqueur 9-10 → 8e
            s7, s8, s9, s10 = order[6:10]
            win78 = game(s7, s8, off)
            lose78 = s8 if win78 == s7 else s7
            win910 = game(s9, s10, off)
            seed8 = game(lose78, win910, off)
            seeds = order[:6] + [win78, seed8]
            for i in seeds:
                cnt["playoffs"][i] += 1
            r1 = [series(seeds[0], seeds[7], off), series(seeds[3], seeds[4], off),
                  series(seeds[2], seeds[5], off), series(seeds[1], seeds[6], off)]
            rk = {t: k for k, t in enumerate(seeds)}
            r2 = [series(*sorted(r1[:2], key=rk.get), off), series(*sorted(r1[2:], key=rk.get), off)]
            cf = series(*sorted(r2, key=rk.get), off)
            cnt["conf"][cf] += 1
            champs.append(cf)
        a, b = champs
        hi, lo = (a, b) if (w[a], tie[a]) >= (w[b], tie[b]) else (b, a)
        cnt["title"][series(hi, lo, off)] += 1
    out = {}
    for t in teams:
        i = idx[t]
        out[t] = {"w": w0[i], "l": l0[i], "proj_w": round(wins_sum[i] / n, 1),
                  "proj_l": round(w0[i] + l0[i] + sum(1 for h, a in games if i in (h, a)) - wins_sum[i] / n, 1),
                  **{k: round(cnt[k][i] / n, 4) for k in cnt},
                  "seeds": [round(x / n, 3) for x in seed_hist[i]]}
    return out


def sim_history_update(today, res):
    hist = read_json("simulations.json", {})
    hist[today] = {t: [r["playoffs"], r["title"], r["proj_w"]] for t, r in res.items()}
    keep = sorted(hist)[-200:]
    write_json("simulations.json", {k: hist[k] for k in keep})
    return {k: hist[k] for k in keep}


# =========================================================================== #
# Déroulé d'un match : chances de victoire minute par minute + tirs
# =========================================================================== #
def _clock_sec(s):
    try:
        if ":" in str(s):
            m, sec = str(s).split(":")
            return int(m) * 60 + float(sec)
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def _elapsed(period, clock):
    period = max(1, int(period or 1))
    if period <= 4:
        return (period - 1) * 720 + (720 - _clock_sec(clock))
    return 4 * 720 + (period - 5) * 300 + (300 - _clock_sec(clock))


def parse_pbp(js):
    teams = {}
    for t in ((js.get("boxscore") or {}).get("teams") or []):
        tm = t.get("team") or {}
        if tm.get("id"):
            teams[str(tm["id"])] = tm.get("abbreviation", "?")
    home = away = None
    for c in (((js.get("header") or {}).get("competitions") or [{}])[0].get("competitors") or []):
        ab = (c.get("team") or {}).get("abbreviation")
        if c.get("homeAway") == "home":
            home = ab
        elif c.get("homeAway") == "away":
            away = ab
    plays = js.get("plays") or []
    by_id, shots, periods = {}, [], 4
    for p in plays:
        per = (p.get("period") or {}).get("number") or 1
        periods = max(periods, per)
        t = _elapsed(per, (p.get("clock") or {}).get("displayValue"))
        by_id[str(p.get("id"))] = (t, p.get("homeScore"), p.get("awayScore"))
        if not p.get("shootingPlay"):
            continue
        txt = (p.get("text") or "")
        typ = ((p.get("type") or {}).get("text") or "")
        if "free throw" in typ.lower() or "free throw" in txt.lower():
            continue
        c = p.get("coordinate") or {}
        x, y = c.get("x"), c.get("y")
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or x < -5 or x > 55 or y < -5 or y > 100:
            continue
        if y > 47:
            x, y = 50 - x, 94 - y
        val = p.get("pointsAttempted") or p.get("scoreValue") or (3 if "three" in txt.lower() else 2)
        if val not in (2, 3):
            val = 3 if "three point" in txt.lower() or "three pt" in txt.lower() else 2
        parts = p.get("participants") or []
        pid = str(((parts[0] if parts else {}).get("athlete") or {}).get("id", ""))
        shots.append({"p": pid, "t": teams.get(str((p.get("team") or {}).get("id")), "?"), "x": round(x, 1), "y": round(y, 1),
                      "m": bool(p.get("scoringPlay")), "v": int(val), "q": per, "s": round(t)})
    wp = []
    last_t, last_p = -99, -1
    raw = js.get("winprobability") or []
    for i, w in enumerate(raw):
        info = by_id.get(str(w.get("playId")))
        if not info:
            continue
        t, hs, as_ = info
        ph = w.get("homeWinPercentage")
        if ph is None:
            continue
        if t - last_t >= 10 or abs(ph - last_p) >= 0.03 or i == len(raw) - 1:
            wp.append([round(t), round(ph, 3), hs, as_])
            last_t, last_p = t, ph
    # séries de points (runs)
    score = []
    for p in plays:
        hs, as_ = p.get("homeScore"), p.get("awayScore")
        if p.get("scoringPlay") and hs is not None:
            per = (p.get("period") or {}).get("number") or 1
            score.append([round(_elapsed(per, (p.get("clock") or {}).get("displayValue"))), hs, as_])
    return {"home": home, "away": away, "wp": wp, "shots": shots, "score": score, "periods": periods, "_v": 1}


PBP_LOCK = threading.Lock()


def pbp(game_id, completed, live_max_age=40):
    """Déroulé d'un match, gardé sur le disque (définitif une fois le match terminé)."""
    path = os.path.join(core.Store().games_dir, f"{game_id}_deroule.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("_final") or time.time() - os.path.getmtime(path) < live_max_age:
            return cached
    except (OSError, ValueError):
        cached = None
    try:
        data = parse_pbp(core.http_json(core.SUMMARY.format(id=game_id), retries=2))
    except Exception:
        if cached is not None:
            return cached
        raise
    data["_final"] = bool(completed)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        pass
    return data


def shot_zone(s):
    d = math.hypot(s["x"] - 25, s["y"] - 4.75)
    if s["v"] == 3:
        return "c3" if s["y"] < 14 else "a3"
    if d < 4.5:
        return "ra"
    if abs(s["x"] - 25) < 8 and s["y"] < 19:
        return "paint"
    return "mid"


ZONES = [("ra", "Près du cercle"), ("paint", "Raquette"), ("mid", "Mi-distance"), ("c3", "3 pts dans le coin"), ("a3", "3 pts de face")]


def zone_summary(shots):
    z = {k: [0, 0] for k, _ in ZONES}
    for s in shots:
        k = shot_zone(s)
        z[k][1] += 1
        z[k][0] += 1 if s["m"] else 0
    return [{"k": k, "label": lab, "m": z[k][0], "a": z[k][1]} for k, lab in ZONES]


def player_shots(season, pid, n_games=12):
    """Tirs d'un joueur sur ses derniers matchs (déroulés téléchargés au besoin, puis gardés)."""
    games = []
    for d, g in reversed(season.completed_games()):
        box = season.box.get(g["id"])
        if box and any(p["id"] == pid and p["played"] for p in box["players"]):
            games.append((d, g))
            if len(games) >= n_games:
                break
    shots, errors = [], []

    def one(item):
        d, g = item
        return d, g, pbp(g["id"], True)

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(one, it) for it in games]
        for f in futs:
            try:
                d, g, data = f.result()
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
                continue
            for s in data.get("shots", []):
                if s["p"] == pid:
                    shots.append({**s, "g": g["id"], "d": d.isoformat()})
    return {"shots": shots, "games": len(games), "zones": zone_summary(shots), "errors": errors[:3]}


# =========================================================================== #
# Ligue de pronos entre potes
# =========================================================================== #
def league_read():
    d = read_json("ligue.json", {})
    d.setdefault("name", "")
    d.setdefault("picks", {})
    d.setdefault("friends", {})
    d.setdefault("room", None)          # ligue partagée (un seul code pour tout le monde)
    if not d.get("uid"):
        d["uid"] = secrets.token_hex(6)  # identifiant de ce joueur dans la ligue
    return d


# --------------------------------------------------------------------------- #
# Ligue partagée : un seul code d'invitation.
# Chaque appli dépose ses pronos dans un « salon » sur ntfy.sh (service gratuit,
# sans compte ; le nom du salon, très long et aléatoire, sert de mot de passe)
# et y lit ceux des autres. ntfy.sh garde les messages 12 h : chaque appli
# redépose ses pronos régulièrement et garde chez elle tout ce qu'elle a reçu.
# --------------------------------------------------------------------------- #
NTFY = "https://ntfy.sh"
ROOM_PREFIX = "nbaresume-"
PUB_EVERY = 3 * 3600


def ntfy_request(method, path, data=None):
    """Appel à ntfy.sh (remplaçable pour les tests)."""
    req = urllib.request.Request(NTFY + path, data=data, method=method,
                                 headers={"User-Agent": core.HEADERS["User-Agent"], "Cache": "yes"})
    with urllib.request.urlopen(req, timeout=12) as r:
        return r.read().decode("utf-8", "replace")


def league_invite(d=None):
    d = d or league_read()
    return "NBA2-" + d["room"][len(ROOM_PREFIX):] if d.get("room") else None


def league_create():
    with LOCK:
        d = league_read()
        if not d.get("room"):
            d["room"] = ROOM_PREFIX + secrets.token_urlsafe(18).replace("-", "a").replace("_", "b")
            d["pub_at"], d["pub_hash"] = 0, None
        write_json("ligue.json", d)
    return league_invite(d)


def league_join(code):
    """Code NBA2 : rejoindre la ligue. Code NBA1 (ancien système) : ajouter un pote à la main."""
    code = re.sub(r"\s+", "", code or "")
    if code.startswith("NBA1-"):
        name, err = league_import(code)
        return ("import", name), err
    if not code.startswith("NBA2-") or not re.fullmatch(r"[A-Za-z0-9]{16,40}", code[5:]):
        return None, "Ce n'est pas un code de ligue NBA Résumé (il commence par NBA2-)."
    room = ROOM_PREFIX + code[5:]
    with LOCK:
        d = league_read()
        if d.get("room") == room:
            return None, "Tu es déjà dans cette ligue."
        d["room"] = room
        d["pub_at"], d["pub_hash"] = 0, None
        write_json("ligue.json", d)
    return ("join", None), None


def league_leave():
    with LOCK:
        d = league_read()
        d["room"] = None
        d["friends"] = {k: f for k, f in d["friends"].items() if not f.get("uid")}   # on garde les potes ajoutés à la main
        write_json("ligue.json", d)


def _pack(d):
    """Mes pronos des 30 derniers jours, compressés (un message ntfy fait au plus 4 096 octets)."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).isoformat()
    picks = sorted(((gid, p) for gid, p in d["picks"].items() if p.get("at", "") >= cutoff),
                   key=lambda kv: kv[1].get("at", ""), reverse=True)
    while True:
        raw = json.dumps({"v": 2, "u": d["uid"], "n": d["name"] or "Anonyme", "p": {g: p["t"] for g, p in picks}},
                         separators=(",", ":")).encode()
        body = "NBA2:" + base64.b64encode(zlib.compress(raw, 9)).decode()
        if len(body) < 3900 or not picks:
            return body
        picks = picks[: int(len(picks) * 0.8)]


def _unpack(msg):
    if not msg.startswith("NBA2:"):
        return None
    try:
        js = json.loads(zlib.decompress(base64.b64decode(msg[5:])))
        return {"u": str(js["u"])[:20], "n": (str(js.get("n") or "").strip() or "Anonyme")[:24],
                "p": {str(k): str(v) for k, v in (js.get("p") or {}).items()}}
    except Exception:  # noqa: BLE001
        return None


def league_sync(force_pub=False):
    """Dépose mes pronos dans le salon (si changés ou toutes les 3 h) puis lit ceux des autres."""
    d = league_read()
    room = d.get("room")
    if not room:
        return {"ok": True, "skipped": True}
    body = _pack(d)
    h = str(zlib.crc32(body.encode()))
    now = time.time()
    if force_pub or h != d.get("pub_hash") or now - (d.get("pub_at") or 0) > PUB_EVERY:
        ntfy_request("POST", "/" + room, body.encode())
        d["pub_hash"], d["pub_at"] = h, now
    raw = ntfy_request("GET", f"/{room}/json?poll=1&since=12h")
    got = {}
    for line in raw.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") != "message":
            continue
        m = _unpack(ev.get("message") or "")
        if not m or m["u"] == d["uid"]:
            continue
        prev = got.get(m["u"])
        if not prev or ev.get("time", 0) >= prev[0]:
            got[m["u"]] = (ev.get("time", 0), m)
    with LOCK:
        cur = league_read()
        if cur.get("room") != room:            # on a quitté / changé de ligue entre-temps
            return {"ok": True}
        cur["pub_hash"], cur["pub_at"] = d.get("pub_hash"), d.get("pub_at")
        for uid, (t, m) in got.items():
            key = "u:" + uid
            old = cur["friends"].get(key, {})
            cur["friends"][key] = {"uid": uid, "name": m["n"], "picks": {**old.get("picks", {}), **m["p"]},
                                   "updated": dt.datetime.fromtimestamp(t).strftime("%d/%m %Hh%M") if t else old.get("updated")}
        cur["last_sync"] = dt.datetime.now().strftime("%d/%m %Hh%M")
        write_json("ligue.json", cur)
    return {"ok": True, "members": len(got)}


def league_pick(season, gid, team):
    g = None
    for games in season.days.values():
        for x in games:
            if x["id"] == gid:
                g = x
    if not g:
        return "Match introuvable."
    if g["state"] != "pre":
        return "Trop tard : le match a déjà commencé."
    if team and team not in (g["home"]["abbr"], g["away"]["abbr"]):
        return "Équipe invalide."
    with LOCK:
        d = league_read()
        if team:
            d["picks"][gid] = {"t": team, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        else:
            d["picks"].pop(gid, None)
        write_json("ligue.json", d)
    return None


def league_set_name(name):
    with LOCK:
        d = league_read()
        d["name"] = str(name or "")[:24].strip()
        write_json("ligue.json", d)


def league_code(season):
    """Code à envoyer aux potes : tes pronos (compressés). Seuls les pronos faits avant le match comptent."""
    d = league_read()
    picks = {gid: p["t"] for gid, p in d["picks"].items()}
    raw = json.dumps({"n": d["name"] or "Anonyme", "p": picks, "v": 1}, separators=(",", ":")).encode()
    return "NBA1-" + base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode().rstrip("=")


def league_import(code):
    code = re.sub(r"\s+", "", code or "")
    if not code.startswith("NBA1-"):
        return None, "Ce n'est pas un code de ligue NBA Résumé."
    b = code[5:]
    try:
        raw = zlib.decompress(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        js = json.loads(raw)
        name = str(js.get("n") or "").strip()[:24] or "Anonyme"
        picks = {str(k): str(v) for k, v in (js.get("p") or {}).items()}
    except Exception:  # noqa: BLE001
        return None, "Code abîmé : demande à ton pote de le recopier en entier."
    with LOCK:
        d = league_read()
        if d["name"] and name.lower() == d["name"].lower():
            return None, "C'est ton propre code (même pseudo)."
        d["friends"][name] = {"picks": picks, "updated": dt.datetime.now().strftime("%d/%m %Hh%M")}
        write_json("ligue.json", d)
    return name, None


def league_remove(key):
    with LOCK:
        d = league_read()
        d["friends"].pop(key, None)
        write_json("ligue.json", d)


def league_view(season, model, pronos):
    d = league_read()
    games = {}
    for day, gs in season.days.items():
        for g in gs:
            games[g["id"]] = (day, g)
    ia = {x["id"]: (x["home"] if x["p_home"] >= 0.5 else x["away"]) for x in model.log}
    for gid, p in pronos.items():
        ia[gid] = p["home"] if p["p_home"] >= 0.5 else p["away"]

    def score(picks):
        rows = []
        for gid, t in picks.items():
            if gid not in games:
                continue
            day, g = games[gid]
            if not g["completed"] or g["home"]["score"] is None:
                continue
            win = g["home"]["abbr"] if g["home"]["score"] > g["away"]["score"] else g["away"]["abbr"]
            rows.append((day, gid, t == win))
        rows.sort()
        ok = sum(1 for r in rows if r[2])
        streak = 0
        for r in reversed(rows):
            if r[2]:
                streak += 1
            else:
                break
        nights = {}
        for day, gid, good in rows:
            k = nights.setdefault(day.isoformat(), [0, 0])
            k[0] += good
            k[1] += 1
        best = max(nights.items(), key=lambda kv: (kv[1][0], -kv[1][1]), default=None)
        return {"n": len(rows), "ok": ok, "pct": ok / len(rows) if rows else None, "streak": streak,
                "best": {"night": core.fr_night(dt.date.fromisoformat(best[0])), "ok": best[1][0], "n": best[1][1]} if best else None,
                "ids": {gid for _, gid, _ in rows}}

    me_picks = {gid: p["t"] for gid, p in d["picks"].items()}
    me = score(me_picks)
    ia_same = score({gid: ia[gid] for gid in me["ids"] if gid in ia})
    board = [{"name": d["name"] or "Moi", "me": True, **{k: v for k, v in me.items() if k != "ids"}},
             {"name": "L'IA (sur tes matchs)", "ia": True, **{k: v for k, v in ia_same.items() if k != "ids"}}]
    for key, f in d["friends"].items():
        name = f.get("name") or key
        s = score(f["picks"])
        common = me["ids"] & s["ids"]
        h2h_me = sum(1 for gid in common if me_picks.get(gid) == _winner(games, gid))
        h2h_f = sum(1 for gid in common if f["picks"].get(gid) == _winner(games, gid))
        board.append({"name": name, "updated": f.get("updated"), "auto": bool(f.get("uid")), **{k: v for k, v in s.items() if k != "ids"},
                      "h2h": {"n": len(common), "me": h2h_me, "them": h2h_f}})
    board.sort(key=lambda r: (-(r["pct"] or 0), -r["n"]))
    # matchs à pronostiquer (nuits à venir) + derniers résultats
    upcoming, recent = [], []
    for day in sorted(season.days):
        for g in season.days[day]:
            gid = g["id"]
            friends = {(f.get("name") or n): f["picks"].get(gid) for n, f in d["friends"].items() if f["picks"].get(gid)}
            item = {"id": gid, "date": day.isoformat(), "night": core.fr_night(day), "home": g["home"]["abbr"],
                    "away": g["away"]["abbr"], "state": g["state"], "mine": me_picks.get(gid), "ia": ia.get(gid),
                    "friends": friends}
            if g["state"] == "pre":
                upcoming.append(item)
            elif g["completed"] and gid in me_picks:
                item.update(sh=g["home"]["score"], sa=g["away"]["score"], win=_winner(games, gid))
                recent.append(item)
    return {"name": d["name"], "board": board, "upcoming": upcoming[:40], "recent": recent[-30:][::-1],
            "friends": [{"key": n, "name": f.get("name") or n, "auto": bool(f.get("uid")), "updated": f.get("updated"), "n": len(f["picks"])}
                        for n, f in d["friends"].items()],
            "invite": league_invite(d), "last_sync": d.get("last_sync")}


def _winner(games, gid):
    if gid not in games:
        return None
    _, g = games[gid]
    if not g["completed"] or g["home"]["score"] is None:
        return None
    return g["home"]["abbr"] if g["home"]["score"] > g["away"]["score"] else g["away"]["abbr"]


# =========================================================================== #
# Traduction automatique en français (articles, vidéos, commentaires de blessure)
# Google Traduction (adresse gratuite), sinon MyMemory ; chaque texte n'est traduit
# qu'une fois (cache sur le disque). En cas d'échec, le texte reste en anglais.
# =========================================================================== #
import urllib.parse as _up

TR_LOCK = threading.Lock()
_TR = None
_TR_OUT = set()          # textes déjà traduits (à ne pas retraduire)
_TR_PENDING = set()
_TR_FAILS = {"n": 0, "until": 0.0}


def _tr_cache():
    global _TR
    if _TR is None:
        _TR = read_json("traductions.json", {})
        _TR_OUT.update(_TR.values())
    return _TR


def _looks_french(t):
    low = " " + t.lower() + " "
    fr = sum(low.count(w) for w in (" le ", " la ", " les ", " des ", " du ", " et ", " est ", " une ", " pour ", " avec ", " dans ", "é", "è", "à "))
    en = sum(low.count(w) for w in (" the ", " and ", " is ", " of ", " to ", " with ", " for ", " in ", " on ", "'s "))
    return fr > en


def fr(text):
    """Texte en français si on l'a déjà traduit ; sinon le texte d'origine (et on le met en attente)."""
    t = (text or "").strip()
    if not t or len(t) < 3 or t in core.FR_DONE or not re.search(r"[A-Za-z]{2}", t):
        return text
    c = _tr_cache()
    if t in c:
        return c[t]
    if t in _TR_OUT:
        return text
    if _looks_french(t):
        return text
    with TR_LOCK:
        _TR_PENDING.add(t)
    return text


def _google(t):
    url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=fr&dt=t&q="
           + _up.quote(t))
    req = urllib.request.Request(url, headers={"User-Agent": core.HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=10) as r:
        js = json.loads(r.read().decode("utf-8"))
    out = "".join(seg[0] for seg in (js[0] or []) if seg and seg[0])
    if not out:
        raise ValueError("réponse vide")
    return out


def _mymemory(t):
    url = "https://api.mymemory.translated.net/get?langpair=en|fr&q=" + _up.quote(t[:480])
    req = urllib.request.Request(url, headers={"User-Agent": core.HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=10) as r:
        js = json.loads(r.read().decode("utf-8"))
    out = ((js.get("responseData") or {}).get("translatedText") or "").strip()
    if not out or js.get("responseStatus") not in (200, "200") or "MYMEMORY WARNING" in out.upper():
        raise ValueError(js.get("responseDetails") or "quota atteint")
    return out


def translate_pending(limit=250):
    """Traduit les textes en attente (4 à la fois). Renvoie le nombre de nouvelles traductions."""
    if time.time() < _TR_FAILS["until"]:
        return 0
    with TR_LOCK:
        todo = list(_TR_PENDING)[:limit]
    if not todo:
        return 0
    done, errors = {}, []

    def one(t):
        try:
            return t, _google(t)
        except Exception as e1:  # noqa: BLE001
            try:
                return t, _mymemory(t)
            except Exception as e2:  # noqa: BLE001
                errors.append(f"{e1} / {e2}")
                return t, None

    with ThreadPoolExecutor(max_workers=4) as exe:
        for t, res in exe.map(one, todo):
            if res:
                done[t] = _html_unescape(res)
    with TR_LOCK:
        c = _tr_cache()
        c.update(done)
        _TR_OUT.update(done.values())
        for t in done:
            _TR_PENDING.discard(t)
        if len(c) > 6000:                     # on garde le cache raisonnable
            for k in list(c)[:len(c) - 5000]:
                c.pop(k, None)
        if done:
            write_json("traductions.json", c)
    if errors and not done:                   # service indisponible : on réessaiera dans 15 min
        _TR_FAILS["n"] += 1
        _TR_FAILS["until"] = time.time() + 15 * 60
        raise RuntimeError(errors[0])
    _TR_FAILS["n"] = 0
    return len(done)


def translate_now(texts, timeout=6.0):
    """Traduit tout de suite quelques textes (fiche d'un match) ; ce qui n'aboutit pas reste en anglais."""
    for t in texts:
        fr(t)
    t0 = time.time()
    try:
        translate_pending(limit=40)
    except Exception:  # noqa: BLE001
        pass
    return time.time() - t0


def _html_unescape(s):
    import html
    return html.unescape(s)


def pending_count():
    with TR_LOCK:
        return len(_TR_PENDING)


def translate_payload(payload):
    """Remplace dans le paquet de données tous les textes anglais déjà traduits (et note les autres)."""
    def art(a):
        if a.get("lang", "us") != "fr":
            a["title"] = fr(a.get("title"))
            if a.get("desc"):
                a["desc"] = fr(a["desc"])
    for n in payload.get("nights") or []:
        for a in n.get("news") or []:
            art(a)
        for g in n.get("games") or []:
            for a in g.get("articles") or []:
                art(a)
            if g.get("detail"):
                g["detail"] = core.fr_status(g["detail"])
    for a in payload.get("news") or []:
        art(a)
    for lst in (payload.get("injuries") or {}).values():
        for i in lst:
            for k in ("comment", "detail"):
                if i.get(k):
                    i[k] = fr(i[k])
    return payload


def translate_detail(det):
    """Fiche d'un match : vidéos, raisons d'absence, articles."""
    texts = [v.get("title") for v in det.get("videos") or []] + [p.get("reason") for p in det.get("players") or [] if p.get("reason")]
    if pending_count() or any(t and fr(t) == t for t in texts):
        translate_now([t for t in texts if t])
    for v in det.get("videos") or []:
        v["title"] = fr(v.get("title"))
    for p in det.get("players") or []:
        if p.get("reason"):
            p["reason"] = fr(p["reason"])
    return det
