# -*- coding: utf-8 -*-
"""
NBA Résumé — application de bureau.
Un petit serveur local fournit les données ; l'interface (web/index.html) s'ouvre
dans une fenêtre d'application Edge (ou Chrome, ou le navigateur par défaut).
"""
import datetime as dt
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
import hashlib
import logging
import logging.handlers
import traceback
import urllib.request
from urllib.parse import urlparse, parse_qs

import nba_core as core
import nba_extras as ex

# En mode .exe « fenêtré », stdout/stderr n'existent pas.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

# --------------------------------------------------------------------------- #
# Journal (nba_data/journal.txt) : utile pour diagnostiquer un problème
# --------------------------------------------------------------------------- #
LOG_PATH = os.path.join(core.DATA_DIR, "journal.txt")
log = logging.getLogger("nba")
log.setLevel(logging.INFO)
try:
    os.makedirs(core.DATA_DIR, exist_ok=True)
    _h = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=500_000, backupCount=2, encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(_h)
except OSError:
    log.addHandler(logging.NullHandler())

TEAM_COLORS = {
    "ATL": "#E03A3E", "BOS": "#00A651", "BKN": "#A1A1AA", "CHA": "#00788C", "CHI": "#CE1141",
    "CLE": "#A6192E", "DAL": "#0064B1", "DEN": "#FEC524", "DET": "#C8102E", "GS": "#FFC72C",
    "HOU": "#CE1141", "IND": "#FDBB30", "LAC": "#C8102E", "LAL": "#8B5CF6", "MEM": "#5D76A9",
    "MIA": "#D0103A", "MIL": "#2E8B57", "MIN": "#3A7BD5", "NO": "#B4975A", "NY": "#F58426",
    "OKC": "#007AC1", "ORL": "#0077C0", "PHI": "#006BB6", "PHX": "#E56020", "POR": "#E03A3E",
    "SAC": "#7B4FB5", "SA": "#C4CED4", "TOR": "#CE1141", "UTAH": "#753BBD", "WSH": "#E31837",
}


def resource(path):
    """Fichier livré avec le code : à côté du code (version mise à jour) sinon dans le .exe."""
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
    if os.path.exists(here):
        return here
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), path)


# --------------------------------------------------------------------------- #
# Mises à jour automatiques : le code est publié sur GitHub (dépôt Juiiceez/nba-resume).
# Le lanceur (dans le .exe) démarre la version la plus récente téléchargée.
# --------------------------------------------------------------------------- #
UPDATE_URL = os.environ.get("NBA_UPDATE_URL", "https://raw.githubusercontent.com/Juiiceez/nba-resume/main/")
UPDATE = {"state": "idle"}      # idle | checking | none | downloading | ready | exe | error


def _vt(v):
    import re
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0")))


def code_root():
    if os.environ.get("NBA_CODE_DIR"):
        return os.environ["NBA_CODE_DIR"]
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "NBA-Resume", "code")


def _get(url):
    req = urllib.request.Request(url + ("&" if "?" in url else "?") + f"t={int(time.time() // 60)}",
                                 headers={"User-Agent": core.HEADERS["User-Agent"], "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def check_update():
    """Regarde s'il existe une version plus récente et la télécharge (vérifiée fichier par fichier)."""
    launcher = int(os.environ.get("NBA_LAUNCHER", "0") or 0)
    if not launcher:
        UPDATE.update(state="none", why="lanceur absent (mode développement)")
        return
    UPDATE.update(state="checking")
    try:
        man = json.loads(_get(UPDATE_URL + "version.json"))
        v = str(man["version"])
        if _vt(v) <= _vt(core.VERSION):
            UPDATE.update(state="none", latest=v, checked=dt.datetime.now().strftime("%d/%m %Hh%M"))
            set_health("maj", True, f"appli à jour (version {core.VERSION})")
            return
        if int(man.get("min_launcher", 1)) > launcher:
            UPDATE.update(state="exe", version=v, notes=man.get("notes", ""))
            set_health("maj", True, f"version {v} disponible : elle demande un nouveau .exe")
            return
        root = code_root()
        try:
            with open(os.path.join(root, "bad.json"), "r", encoding="utf-8") as f:
                if v in json.load(f):
                    UPDATE.update(state="none", latest=v, why="version mise de côté (plantait au démarrage)")
                    set_health("maj", False, f"la version {v} plantait au démarrage : on reste en {core.VERSION}")
                    return
        except (OSError, ValueError):
            pass
        cur = {}
        try:
            with open(os.path.join(root, "current.json"), "r", encoding="utf-8") as f:
                cur = json.load(f)
        except (OSError, ValueError):
            pass
        if cur.get("version") == v and os.path.isdir(os.path.join(root, cur.get("dir", "?"))):
            UPDATE.update(state="ready", version=v, notes=man.get("notes", ""))
            return
        UPDATE.update(state="downloading", version=v)
        folder = "v" + "_".join(str(x) for x in _vt(v))
        tmp = os.path.join(root, folder + ".part")
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
        for rel, sha in man["files"].items():
            if ".." in rel or rel.startswith(("/", "\\")):
                raise ValueError(f"chemin refusé : {rel}")
            data = _get(UPDATE_URL + "app/" + rel)
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(f"fichier abîmé : {rel}")
            dest = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
        final = os.path.join(root, folder)
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
        with open(os.path.join(root, "current.json.tmp"), "w", encoding="utf-8") as f:
            prev = {"version": cur.get("version"), "dir": cur.get("dir"), "min_launcher": cur.get("min_launcher", 1),
                    "notes": cur.get("notes", "")} if cur.get("version") and cur.get("dir") != folder else cur.get("prev")
            json.dump({"version": v, "dir": folder, "min_launcher": int(man.get("min_launcher", 1)),
                       "notes": man.get("notes", ""), "prev": prev}, f, ensure_ascii=False)
        os.replace(os.path.join(root, "current.json.tmp"), os.path.join(root, "current.json"))
        # on garde la version précédente au cas où, on supprime les plus vieilles
        keep = {folder, (prev or {}).get("dir")}
        for d in os.listdir(root):
            if d.startswith("v") and d not in keep and os.path.isdir(os.path.join(root, d)):
                shutil.rmtree(os.path.join(root, d), ignore_errors=True)
        UPDATE.update(state="ready", version=v, notes=man.get("notes", ""))
        set_health("maj", True, f"version {v} téléchargée, prête au prochain démarrage")
        log.info("Mise à jour %s téléchargée", v)
    except Exception as e:  # noqa: BLE001
        UPDATE.update(state="error", error=str(e))
        set_health("maj", False, str(e))
        log.warning("Mise à jour : vérification impossible (%s)", e)


def _update_loop():
    time.sleep(4)
    while True:
        check_update()
        time.sleep(2 * 3600)


def restart_app():
    """Relance l'appli (le lanceur démarrera la nouvelle version) puis ferme celle-ci."""
    if getattr(sys, "frozen", False):
        args = [sys.executable] + sys.argv[1:]
    else:
        lanceur = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "lanceur.py")
        args = [sys.executable, lanceur if os.path.exists(lanceur) else sys.argv[0]] + sys.argv[1:]
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0
    # PyInstaller : la nouvelle appli doit repartir de zéro (sinon elle se croit « enfant » de celle-ci)
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    subprocess.Popen(args, close_fds=True, creationflags=flags, env=env, cwd=os.path.dirname(sys.executable) or None)
    threading.Timer(0.8, lambda: os._exit(0)).start()


# --------------------------------------------------------------------------- #
# Heure de Paris sans dépendance (règle européenne d'heure d'été)
# --------------------------------------------------------------------------- #
def _last_sunday(year, month):
    d = dt.date(year, month + 1, 1) - dt.timedelta(days=1) if month < 12 else dt.date(year, 12, 31)
    return d - dt.timedelta(days=(d.weekday() + 1) % 7)


def paris_dt(iso):
    try:
        t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).replace(tzinfo=None)
    except (ValueError, AttributeError):
        return None
    y = t.year
    start = dt.datetime.combine(_last_sunday(y, 3), dt.time(1))
    end = dt.datetime.combine(_last_sunday(y, 10), dt.time(1))
    return t + dt.timedelta(hours=2 if start <= t < end else 1)


# --------------------------------------------------------------------------- #
# Construction des données pour l'interface
# --------------------------------------------------------------------------- #
def top_player(box, abbr):
    pl = [p for p in box.get("players", []) if p["team"] == abbr and p["played"]]
    if not pl:
        return None
    b = max(pl, key=lambda p: (p["pts"], p["reb"] + p["ast"]))
    return {"id": b["id"], "name": b["name"], "pts": b["pts"], "reb": b["reb"], "ast": b["ast"]}


def lines_for(model, team, opp, pts, margin, injuries=None):
    out = []
    proj = model.players.project(team, opp, pts, margin, injuries)
    keep = [x for x in proj if not x["out"]][:10] + [x for x in proj if x["out"]]
    for x in keep:
        out.append({"id": x["id"], "name": x["name"], "pos": x["pos"], "note": x["note"], "out": x["out"],
                    "back": x.get("back", 0),
                    **{k: round(x[k], 1) for k in ("min", "pts", "reb", "ast", "tpm", "stl", "blk", "tov",
                                                     "lo", "hi", "pra")}})
    return out


def pred_dict(model, d, h, a, injuries=None):
    p = model.predict(h, a, d, model.avail_from_injuries(h, injuries), model.avail_from_injuries(a, injuries))
    prob = max(p["p_home"], 1 - p["p_home"])
    sh, sa = round(p["pts_home"]), round(p["pts_away"])
    if sh == sa:
        if p["p_home"] >= 0.5:
            sh += 1
        else:
            sa += 1
    return {"p_home": round(p["p_home"], 4), "pts_home": sh, "pts_away": sa,
            "conf": "Forte" if prob >= 0.75 else "Moyenne" if prob >= 0.6 else "Faible",
            "notes": p["notes"],
            "impact": p.get("lineup", {"home": 0, "away": 0}),
            "lines": {"home": lines_for(model, h, a, p["pts_home"], p["margin"], injuries),
                      "away": lines_for(model, a, h, p["pts_away"], -p["margin"], injuries)}}


def build_payload(season, model, players):
    teams = {}
    for games in season.days.values():
        for g in games:
            for side in ("home", "away"):
                t = g[side]
                a = t["abbr"]
                cur = teams.setdefault(a, {"abbr": a, "name": t["name"], "short": t.get("short", a),
                                           "conf": "Est" if a in core.EAST else "Ouest",
                                           "color": TEAM_COLORS.get(a, "#64748b"), "logo": ""})
                if t.get("logo"):
                    cur["logo"] = t["logo"]

    today = core.Season._us_today()
    nights, team_games, preds = [], {}, []
    wl = {}
    for d in sorted(season.days):
        night_games, perfs = [], []
        for g in season.days[d]:
            h, a = g["home"]["abbr"], g["away"]["abbr"]
            pdt = paris_dt(g.get("date") or "")
            item = {"id": g["id"], "state": g["state"], "completed": g["completed"], "detail": g["detail"],
                    "time": pdt.strftime("%Hh%M") if pdt else "", "period": g.get("period", 0),
                    "clock": g.get("clock", ""),
                    "home": {"abbr": h, "score": g["home"]["score"], "lines": g["home"].get("lines", [])},
                    "away": {"abbr": a, "score": g["away"]["score"], "lines": g["away"].get("lines", [])}}
            if g.get("cup_final"):
                item["cup"] = "Finale NBA Cup · ne compte pas au classement"
            if g["completed"] and g["home"]["score"] is not None and not g.get("cup_final"):
                hw = g["home"]["score"] > g["away"]["score"]
                for t, won in ((h, hw), (a, not hw)):
                    r = wl.setdefault(t, [0, 0])
                    r[0 if won else 1] += 1
            item["home"]["rec"] = "-".join(map(str, wl.get(h, [0, 0])))
            item["away"]["rec"] = "-".join(map(str, wl.get(a, [0, 0])))
            box = season.box.get(g["id"])
            if box:
                item["home"]["top"] = top_player(box, h)
                item["away"]["top"] = top_player(box, a)
                for p in box["players"]:
                    if p["played"]:
                        cats = sum(1 for v in (p["pts"], p["reb"], p["ast"], p["stl"], p["blk"]) if v >= 10)
                        perfs.append({"id": p["id"], "name": p["name"], "team": p["team"], "pts": p["pts"],
                                      "reb": p["reb"], "ast": p["ast"], "stl": p["stl"], "blk": p["blk"],
                                      "fgm": p["fgm"], "fga": p["fga"], "tpm": p["tpm"], "game": g["id"],
                                      "dd": "Triple-double" if cats >= 3 else "Double-double" if cats == 2 else ""})
            if box and box.get("articles"):
                item["articles"] = box["articles"]
            if box:
                item["nvid"] = len(box.get("videos") or [])
            if g["state"] == "pre":
                item["pred"] = pred_dict(model, d, h, a, season.injuries)
            if g["completed"] and g["home"]["score"] is not None:
                sh, sa = g["home"]["score"], g["away"]["score"]
                team_games.setdefault(h, []).append({"date": d.isoformat(), "opp": a, "home": True, "pf": sh,
                                                     "pa": sa, "won": sh > sa, "id": g["id"]})
                team_games.setdefault(a, []).append({"date": d.isoformat(), "opp": h, "home": False, "pf": sa,
                                                     "pa": sh, "won": sa > sh, "id": g["id"]})
            night_games.append(item)
        perfs.sort(key=lambda p: (p["pts"] + 1.2 * p["reb"] + 1.5 * p["ast"] + 2 * (p["stl"] + p["blk"])),
                   reverse=True)
        news = []
        if d <= today:
            lo = dt.datetime.combine(d, dt.time(16)).strftime("%Y-%m-%dT%H:%M")
            hi = dt.datetime.combine(d + dt.timedelta(days=1), dt.time(16)).strftime("%Y-%m-%dT%H:%M")
            for art in season.news:
                if lo <= (art.get("date") or "")[:16] < hi:
                    a2 = dict(art)
                    for x in night_games:
                        if x["home"]["abbr"] in art["teams"] and x["away"]["abbr"] in art["teams"]:
                            a2["game"] = x["id"]
                    news.append(a2)
        nights.append({"date": d.isoformat(), "label": core.fr_night(d),
                       "past": d <= today, "games": night_games, "perfs": perfs[:8], "news": news})
        if d >= today:
            pre = [x for x in night_games if x["state"] == "pre"]
            if pre:
                preds.append({"date": d.isoformat(), "label": core.fr_night(d), "games": pre})

    st = core.standings(season, model)
    for key, rev in (("ortg", True), ("drtg", False), ("net", True), ("pace", True)):
        for i, r in enumerate(sorted(st, key=lambda r: r[key], reverse=rev), 1):
            r[key + "_rk"] = i
    for conf in ("Est", "Ouest"):
        rows = sorted([r for r in st if r["conf"] == conf], key=lambda r: (-r["pct"], -r["diff"]))
        if rows:
            lead = rows[0]
            for i, r in enumerate(rows, 1):
                r["rank"] = i
                r["gb"] = ((lead["w"] - r["w"]) + (r["l"] - lead["l"])) / 2
    for r in st:
        r["last10"] = model.t[r["abbr"]]["results"][-10:]

    history, by_date = [], {}
    real = read_pronos()
    for x in model.log:
        if x["min_gp"] < 3 and x["id"] not in real:
            continue
        by_date.setdefault(x["date"], []).append(x)
    buckets = {k: [0, 0] for k in ("50-60", "60-70", "70-80", "80+")}
    real_ok = real_n = 0
    for d in sorted(by_date):
        games = []
        for x in by_date[d]:
            r = real.get(x["id"])
            p_home = r["p_home"] if r else x["p_home"]
            fav_home = p_home >= 0.5
            ok = fav_home == x["home_won"]
            prob = max(p_home, 1 - p_home)
            b = "80+" if prob >= .8 else "70-80" if prob >= .7 else "60-70" if prob >= .6 else "50-60"
            buckets[b][0] += 1
            buckets[b][1] += ok
            if r:
                ph, pa = r["pts_home"], r["pts_away"]
                real_n += 1
                real_ok += ok
                props = []
                box = season.box.get(x["id"]) or {"players": []}
                actual = {p["id"]: p for p in box["players"] if p["played"]}
                for side in (x["home"], x["away"]):
                    for ln in [l for l in r.get("lines", []) if l["team"] == side and not l.get("out")][:4]:
                        a = actual.get(ln["id"])
                        if a and a["min"] >= 10:
                            props.append({"id": ln["id"], "name": ln["name"], "team": side, "pts": ln["pts"],
                                          "reb": ln["reb"], "ast": ln["ast"], "lo": round(ln["lo"]), "hi": round(ln["hi"]),
                                          "rpts": a["pts"], "rreb": a["reb"], "rast": a["ast"],
                                          "ok": round(ln["lo"]) <= a["pts"] <= round(ln["hi"])})
            else:
                ph, pa = round(x["pts_home"]), round(x["pts_away"])
                if ph == pa:                       # pas d'égalité en NBA : on départage selon le favori
                    ph, pa = (ph + 1, pa) if fav_home else (ph, pa + 1)
                props = model.players.hist.get(x["id"], [])
            games.append({"id": x["id"], "home": x["home"], "away": x["away"], "p_home": round(p_home, 3),
                          "ph": ph, "pa": pa, "sh": x["sh"], "sa": x["sa"], "ok": ok, "props": props, "real": bool(r)})
        history.append({"date": d.isoformat(), "label": core.fr_night(d), "games": games,
                        "ok": sum(g["ok"] for g in games), "n": len(games)})
    calib = [{"range": k, "n": v[0], "pct": (v[1] / v[0]) if v[0] else None} for k, v in buckets.items()]

    acc, n, mae = model.accuracy()
    recent = [x for x in model.log if x["min_gp"] >= 3][-60:]
    recent_acc = (sum(1 for x in recent if (x["p_home"] >= 0.5) == x["home_won"]) / len(recent)) if recent else None

    return {
        "updated": dt.datetime.now().strftime("%Hh%M"),
        "today": today.isoformat(),
        "teams": teams,
        "nights": nights,
        "standings": st,
        "players": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in p.items()} for p in players],
        "teamGames": team_games,
        "predictions": preds,
        "accuracy": {"pct": acc, "n": n, "mae": mae, "recent": recent_acc, "recent_n": len(recent),
                     "players": model.players.accuracy()},
        "errors": len(season.errors),
        "newsErrors": season.news_errors,
        "injuries": season.injuries or {},
        "injuriesError": season.injuries_error,
        "history": history,
        "realPronos": {"n": real_n, "ok": real_ok},
        "calibration": calib,
    }


# --------------------------------------------------------------------------- #
# État + chargement
# --------------------------------------------------------------------------- #
class State:
    lock = threading.Lock()
    season = None
    model = None
    payload = None
    payload_json = b"null"
    progress = {"loading": False, "msg": "", "frac": 0.0, "error": None, "ready": False, "stale": False}
    last_ping = None
    health = {}            # source -> {"ok": bool, "msg": str, "when": "HHhMM"}
    last_full = None       # heure de la dernière mise à jour complète réussie
    rookies = None         # pid -> {rookie, age} (effectifs ESPN)
    sim = None             # simulateur de fin de saison (résultats + historique)
    extras_at = 0.0        # dernier calcul des extras (recrues + simulation)
    translating = False    # traduction automatique en cours


def set_health(key, ok, msg=""):
    prev = State.health.get(key, {})
    State.health[key] = {"ok": ok, "msg": msg, "when": dt.datetime.now().strftime("%d/%m %Hh%M") if ok else prev.get("when", "")}
    if not ok:
        log.warning("%s : %s", key, msg)


def start_load():
    with State.lock:
        if State.progress["loading"]:
            return
        State.progress.update(loading=True, error=None, frac=0.0, msg="Démarrage…")
    threading.Thread(target=_load, daemon=True).start()


def _build(store):
    def prog(msg, frac):
        State.progress.update(msg=msg, frac=frac)
    season = core.Season().load(store, progress=prog)
    model = core.build_model(season)
    players = core.player_stats(season)
    payload = build_payload(season, model, players)
    add_extras(season, payload)
    return season, model, payload


def add_extras(season, payload):
    """TTFL, trophées et simulation : ajoutés au paquet de données."""
    try:
        payload["ttfl"] = ex.ttfl_block(season, payload, ex.player_logs(season))
    except Exception:  # noqa: BLE001
        log.exception("TTFL : calcul impossible")
        payload["ttfl"] = None
    if State.rookies is None:
        State.rookies = ex.read_json("recrues.json", {}) or None
    try:
        payload["awards"] = ex.awards(season, State.rookies)
    except Exception:  # noqa: BLE001
        log.exception("Trophées : calcul impossible")
        payload["awards"] = None
    payload["sim"] = State.sim
    try:
        ex.translate_payload(payload)
        if ex.pending_count() and not State.translating:
            State.translating = True
            threading.Thread(target=_translate_bg, daemon=True).start()
    except Exception:  # noqa: BLE001
        log.exception("Traduction : erreur")


def _translate_bg():
    """Traduit en arrière-plan les textes anglais, puis remet à jour ce qui est affiché."""
    try:
        total = 0
        for _ in range(4):
            if not ex.pending_count():
                break
            total += ex.translate_pending()
        if total and State.payload is not None:
            payload = State.payload
            ex.translate_payload(payload)
            _publish(State.season, State.model, payload, stale=payload.get("stale", False))
        set_health("traduction", True, f"{total} texte(s) traduit(s) en français" if total else "textes déjà traduits")
    except Exception as e:  # noqa: BLE001
        set_health("traduction", False, f"traduction indisponible pour l'instant : {e}")
        log.warning("Traduction impossible (%s)", e)
    finally:
        State.translating = False


def _publish(season, model, payload, stale):
    State.season, State.payload, State.model = season, payload, model
    payload["stale"] = stale
    State.payload_json = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    State.progress.update(ready=True, stale=stale)


def _record_health(season):
    today = core.Season._us_today()
    day_err = [e for e in season.errors if not e.startswith("match")]
    box_err = [e for e in season.errors if e.startswith("match")]
    recent_err = [e for e in day_err if e[:10] >= (today - dt.timedelta(days=2)).isoformat()]
    set_health("scores", not recent_err, f"{len(recent_err)} jour(s) récents non chargés : {recent_err[0]}" if recent_err else
               f"{sum(len(g) for g in season.days.values())} matchs au calendrier")
    set_health("box", not box_err, f"{len(box_err)} feuille(s) non chargée(s) : {box_err[0]}" if box_err else f"{len(season.box)} feuilles de match")
    news_err = {e.split(" : ")[0]: e for e in season.news_errors}
    for src in ("ESPN", "CBS Sports", "BasketUSA"):
        set_health("news_" + src, src not in news_err, news_err.get(src, "articles récupérés"))
    set_health("injuries", season.injuries is not None and not season.injuries_error,
               season.injuries_error or f"{sum(len(v) for v in (season.injuries or {}).values())} joueurs sur le rapport")
    set_health("prior", bool(season.prior), core.PRIOR_SOURCE)


def _load():
    t0 = time.time()
    try:
        store = core.Store()
        has_cache = any(f.endswith(".json") for f in os.listdir(store.days_dir))
        # 1) démarrage instantané : tout depuis le disque, sans réseau
        if State.payload is None and has_cache:
            core.OFFLINE = True
            try:
                State.progress.update(msg="Ouverture…")
                season, model, payload = _build(store)
                if season.days:
                    _publish(season, model, payload, stale=True)
                    log.info("Démarrage rapide depuis le cache en %.1f s", time.time() - t0)
            except Exception:  # noqa: BLE001
                log.exception("Démarrage rapide impossible")
            finally:
                core.OFFLINE = False
        # 2) mise à jour complète en ligne
        State.progress.update(msg="Mise à jour des données…", frac=0.0)
        t1 = time.time()
        season, model, payload = _build(store)
        if not season.days and season.errors:
            raise RuntimeError(season.errors[0])
        try:
            save_pronos(payload)
        except Exception:  # noqa: BLE001
            log.exception("Enregistrement des pronos impossible")
        _publish(season, model, payload, stale=False)
        _record_health(season)
        State.last_full = dt.datetime.now().strftime("%d/%m %Hh%M")
        State.progress.update(msg="Terminé", frac=1.0)
        if time.time() - State.extras_at > 30 * 60:      # recrues + simulation : au plus toutes les 30 min
            State.extras_at = time.time()
            threading.Thread(target=_extras, daemon=True).start()
        log.info("Mise à jour complète en %.1f s (%d matchs, %d erreurs)", time.time() - t1,
                 len(season.completed_games()), len(season.errors))
    except Exception as e:  # noqa: BLE001
        log.error("Échec du chargement : %s\n%s", e, traceback.format_exc())
        set_health("scores", False, str(e))
        State.progress.update(error=str(e))
    finally:
        State.progress["loading"] = False


def league_sync_safe(force=False):
    try:
        r = ex.league_sync(force_pub=force)
        if not r.get("skipped"):
            set_health("ligue", True, f"ligue synchronisée ({r.get('members', 0)} autre(s) membre(s) actif(s) ces 12 h)")
        return r
    except Exception as e:  # noqa: BLE001
        log.warning("Ligue : synchronisation impossible (%s)", e)
        set_health("ligue", False, str(e))
        return {"error": "Synchronisation impossible : vérifie ta connexion internet."}


def _league_timer():
    """Toutes les 15 min tant que l'appli est ouverte : la ligue reste à jour."""
    while True:
        time.sleep(15 * 60)
        if ex.league_read().get("room"):
            league_sync_safe()


def _extras():
    """En arrière-plan : recrues (effectifs ESPN) puis simulation de la fin de saison."""
    try:
        rk, errs = ex.load_rookies()
        if rk:
            State.rookies = rk
            ex.write_json("recrues.json", rk)
        set_health("rosters", bool(rk), errs[0] if errs and not rk else f"{sum(1 for v in rk.values() if v['rookie'])} recrues repérées")
    except Exception as e:  # noqa: BLE001
        set_health("rosters", False, str(e))
    try:
        season, model = State.season, State.model
        t0 = time.time()
        rest, errs = ex.remaining_schedule(season)
        if rest:
            res = ex.simulate(season, model, rest)
            today = core.Season._us_today().isoformat()
            hist = ex.sim_history_update(today, res)
            State.sim = {"teams": res, "n": ex.SIM_N, "games_left": len(rest), "when": dt.datetime.now().strftime("%d/%m %Hh%M"),
                         "hist": hist}
            log.info("Simulation : %d matchs restants, %d saisons en %.1f s", len(rest), ex.SIM_N, time.time() - t0)
        set_health("sim", bool(rest), errs[0] if errs and not rest else f"{len(rest)} matchs restants simulés"
                   + (f" ({len(errs)} calendrier(s) manquant(s))" if errs else ""))
    except Exception as e:  # noqa: BLE001
        log.exception("Simulation impossible")
        set_health("sim", False, str(e))
    if ex.league_read().get("room"):
        league_sync_safe()
    # on remet à jour le paquet publié (trophées avec les recrues, simulation)
    try:
        if State.payload is not None:
            payload = dict(State.payload)
            add_extras(State.season, payload)
            _publish(State.season, State.model, payload, stale=State.payload.get("stale", False))
    except Exception:  # noqa: BLE001
        log.exception("Mise à jour des extras impossible")


# --------------------------------------------------------------------------- #
# Pronos réellement annoncés (enregistrés avant chaque match)
# --------------------------------------------------------------------------- #
PRONOS_LOCK = threading.Lock()


def pronos_path():
    return os.path.join(core.DATA_DIR, "pronos.json")


def read_pronos():
    try:
        with open(pronos_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_pronos(payload):
    """Pour chaque match pas encore commencé, on garde le dernier prono annoncé (blessures comprises).
    Une fois le match commencé, l'enregistrement n'est plus modifié."""
    with PRONOS_LOCK:
        store = read_pronos()
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        changed = 0
        for n in payload["nights"]:
            for g in n["games"]:
                if g["state"] != "pre" or not g.get("pred"):
                    continue
                p = g["pred"]
                lines = []
                for side in ("home", "away"):
                    for x in p["lines"].get(side, []):
                        lines.append({"id": x["id"], "name": x["name"], "team": g[side]["abbr"], "out": x.get("out", False),
                                      "pts": x["pts"], "reb": x["reb"], "ast": x["ast"], "lo": x["lo"], "hi": x["hi"]})
                store[g["id"]] = {"date": n["date"], "home": g["home"]["abbr"], "away": g["away"]["abbr"],
                                  "p_home": p["p_home"], "pts_home": p["pts_home"], "pts_away": p["pts_away"],
                                  "notes": p["notes"], "lines": lines, "saved": now}
                changed += 1
        os.makedirs(core.DATA_DIR, exist_ok=True)
        tmp = pronos_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False)
        os.replace(tmp, pronos_path())
        return changed


# --------------------------------------------------------------------------- #
# Images (logos, photos, vignettes) gardées sur le PC
# --------------------------------------------------------------------------- #
IMG_DIR = os.path.join(core.DATA_DIR, "images")
IMG_MAX_AGE = 30 * 24 * 3600


def cached_image(url):
    """Renvoie (octets, type) depuis le cache disque, en téléchargeant si besoin."""
    if not url.startswith("https://") or len(url) > 1000:
        return None, None
    os.makedirs(IMG_DIR, exist_ok=True)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()
    path = os.path.join(IMG_DIR, key)
    try:
        if time.time() - os.path.getmtime(path) < IMG_MAX_AGE:
            with open(path, "rb") as f:
                data = f.read()
            with open(path + ".type", "r") as f:
                return data, f.read().strip()
    except OSError:
        pass
    if core.OFFLINE:
        return None, None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": core.HEADERS["User-Agent"]})
        with urllib.request.urlopen(req, timeout=15) as r:
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            if not ctype.startswith("image/"):
                return None, None
            data = r.read(4_000_001)
            if len(data) > 4_000_000:
                return None, None
        with open(path, "wb") as f:
            f.write(data)
        with open(path + ".type", "w") as f:
            f.write(ctype)
        return data, ctype
    except Exception:  # noqa: BLE001
        try:                                  # hors ligne : on garde une ancienne version
            with open(path, "rb") as f:
                data = f.read()
            with open(path + ".type", "r") as f:
                return data, f.read().strip()
        except OSError:
            return None, None


def image_cache_stats():
    try:
        files = [f for f in os.listdir(IMG_DIR) if not f.endswith(".type")]
        size = sum(os.path.getsize(os.path.join(IMG_DIR, f)) for f in files)
        return len(files), size
    except OSError:
        return 0, 0


def health_report():
    n, size = image_cache_stats()
    labels = [("scores", "Scores et calendrier", "ESPN"), ("box", "Feuilles de match", "ESPN"),
              ("injuries", "Rapport des blessures", "ESPN"), ("news_ESPN", "Articles", "ESPN"),
              ("news_CBS Sports", "Articles", "CBS Sports"), ("news_BasketUSA", "Articles", "BasketUSA"),
              ("prior", "Point de départ du modèle", "saison passée"), ("schedule", "Calendrier complet des équipes", "ESPN"),
              ("career", "Carrières des joueurs", "ESPN"), ("history", "Saisons précédentes des équipes", "ESPN"),
              ("rosters", "Effectifs (recrues)", "ESPN"), ("sim", "Simulation de fin de saison", "calendriers ESPN"),
              ("pbp", "Déroulé des matchs (tirs, chances)", "ESPN"),
              ("ligue", "Ligue de pronos entre potes", "ntfy.sh"),
              ("maj", "Mises à jour automatiques", "GitHub"),
              ("traduction", "Traduction en français", "Google Traduction")]
    rows = []
    for key, label, src in labels:
        h = State.health.get(key)
        rows.append({"key": key, "label": label, "source": src, "ok": None if h is None else h["ok"],
                     "msg": (h or {}).get("msg", "pas encore utilisé"), "when": (h or {}).get("when", "")})
    try:
        with open(LOG_PATH, "r", encoding="utf-8") as f:
            tail = f.readlines()[-40:]
    except OSError:
        tail = []
    return {"version": core.VERSION, "data_dir": core.DATA_DIR, "log_path": LOG_PATH, "last_full": State.last_full,
            "sources": rows, "images": {"count": n, "mb": round(size / 1e6, 1)},
            "pronos": len(read_pronos()), "log_tail": [l.rstrip() for l in tail]}


EN_SITES = ("espn.com", "cbssports.com", "nba.com", "bleacherreport.com", "theathletic.com", "nytimes.com",
            "yahoo.com", "si.com", "foxsports.com", "usatoday.com", "theringer.com", "apnews.com", "reuters.com")


def translated_link(u):
    """Un article d'un site américain s'ouvre traduit en français par Google Traduction."""
    host = (urlparse(u).hostname or "").lower()
    if any(host == d or host.endswith("." + d) for d in EN_SITES):
        from urllib.parse import quote
        return "https://translate.google.com/translate?sl=en&tl=fr&u=" + quote(u, safe="")
    return u


def open_path(path):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa: S606
        else:
            webbrowser.open("file://" + path)
    except Exception:  # noqa: BLE001
        log.exception("Ouverture impossible : %s", path)


def player_detail(pid):
    s, P = State.season, State.payload
    if not s or not P:
        return None
    games, info = [], None
    for d, g in s.completed_games():
        box = s.box.get(g["id"])
        if not box:
            continue
        for p in box["players"]:
            if p["id"] != pid:
                continue
            info = p
            home = p["team"] == g["home"]["abbr"]
            me, op = (g["home"], g["away"]) if home else (g["away"], g["home"])
            games.append({"id": g["id"], "date": d.isoformat(), "team": p["team"], "opp": op["abbr"], "home": home,
                          "pf": me["score"], "pa": op["score"], "won": me["score"] > op["score"],
                          "played": p["played"], "reason": p["reason"],
                          **{k: p[k] for k in ("min", "pts", "reb", "ast", "stl", "blk", "tov", "fgm", "fga",
                                               "tpm", "tpa", "ftm", "fta", "pm", "starter")}})
    if not info:
        return None
    season_row = next((x for x in P["players"] if x["id"] == pid), None)
    team = (season_row or {}).get("team") or info["team"]
    injury = next((i for i in (P.get("injuries") or {}).get(team, [])
                   if i["id"] == pid or i["name"].lower() == info["name"].lower()), None)
    nxt = None
    for n in P["predictions"]:
        for g in n["games"]:
            for side in ("home", "away"):
                if g[side]["abbr"] == team:
                    line = next((l for l in g["pred"]["lines"][side] if l["id"] == pid), None)
                    if not nxt:
                        nxt = {"game": g["id"], "label": n["label"], "time": g["time"], "home": side == "home",
                               "opp": g["away" if side == "home" else "home"]["abbr"], "line": line}
    return {"id": pid, "name": info["name"], "pos": info["pos"], "team": team, "season": season_row,
            "games": games, "injury": injury, "next": nxt}


def team_schedule(abbr):
    """Calendrier complet + chances de victoire pour chaque match restant."""
    s, m = State.season, State.model
    if not s or not m or abbr not in core.NBA_TEAMS:
        return None
    store_dir = os.path.dirname(core.Store().days_dir)
    try:
        events = core.load_schedule(abbr, store_dir)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e), "games": []}
    # on complète avec les résultats/états les plus frais déjà connus
    known = {g["id"]: g for games in s.days.values() for g in games}
    out, exp_w, exp_l = [], 0.0, 0.0
    t = m.t.get(abbr, {})
    for ev in events:
        g = known.get(ev["id"], ev)
        pdt = paris_dt(g.get("date") or "")
        try:
            us_d = (dt.datetime.fromisoformat((g.get("date") or "").replace("Z", "+00:00")).replace(tzinfo=None)
                    - dt.timedelta(hours=5)).date()
        except ValueError:
            continue
        home = g["home"]["abbr"] == abbr
        opp = g["away" if home else "home"]["abbr"]
        item = {"id": g["id"], "date": us_d.isoformat(), "night": core.fr_night(us_d),
                "time": pdt.strftime("%Hh%M") if pdt else "", "home": home, "opp": opp,
                "state": g["state"], "completed": g["completed"]}
        if g["completed"] and g["home"]["score"] is not None:
            me, op = (g["home"], g["away"]) if home else (g["away"], g["home"])
            item.update(pf=me["score"], pa=op["score"], won=me["score"] > op["score"])
        elif g["state"] == "pre":
            p = m.predict(g["home"]["abbr"], g["away"]["abbr"], us_d)
            pw = p["p_home"] if home else 1 - p["p_home"]
            item["p"] = round(pw, 3)
            exp_w += pw
            exp_l += 1 - pw
        out.append(item)
    return {"games": out, "w": t.get("w", 0), "l": t.get("l", 0),
            "proj_w": round(t.get("w", 0) + exp_w), "proj_l": round(t.get("l", 0) + exp_l)}


PREFS_LOCK = threading.Lock()


def prefs_path():
    return os.path.join(core.DATA_DIR, "preferences.json")


def prefs_owner():
    """Identifie l'ordinateur et le compte Windows : les préférences d'un autre PC sont ignorées."""
    try:
        import getpass
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = os.environ.get("USERNAME", "")
    return f"{os.environ.get('COMPUTERNAME', '')}\\{user}".lower()


def read_prefs():
    try:
        with open(prefs_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    owner = data.get("_owner")
    if owner and owner != prefs_owner():
        log.info("préférences d'un autre ordinateur ignorées")
        return {}
    return data


def write_prefs(update):
    with PREFS_LOCK:
        data = read_prefs()
        data.update({str(k): v for k, v in update.items() if isinstance(v, (str, int, float, bool)) or v is None})
        data["_owner"] = prefs_owner()
        os.makedirs(core.DATA_DIR, exist_ok=True)
        tmp = prefs_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, prefs_path())
        return data


def notify(title, body):
    """Notification Windows (via PowerShell, sans dépendance)."""
    if not sys.platform.startswith("win"):
        return
    q = lambda t: str(t).replace("'", "''")[:200]
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
          "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          "$x = $t.GetElementsByTagName('text');"
          f"$x.Item(0).AppendChild($t.CreateTextNode('{q(title)}')) > $null;"
          f"$x.Item(1).AppendChild($t.CreateTextNode('{q(body)}')) > $null;"
          "$n = [Windows.UI.Notifications.ToastNotification]::new($t);"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($n);")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        pass


def game_detail(gid):
    s = State.season
    if not s:
        return None
    for d, games in s.days.items():
        for g in games:
            if g["id"] == gid:
                box = s.box.get(gid) or {"players": [], "teams": {}}
                pdt = paris_dt(g.get("date") or "")
                return {"game": {**g, "night": core.fr_night(d), "time": pdt.strftime("%Hh%M") if pdt else ""},
                        "players": box["players"], "teams": box["teams"], "videos": box.get("videos", [])}
    return None


# --------------------------------------------------------------------------- #
# Serveur HTTP local
# --------------------------------------------------------------------------- #
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body, ctype="application/json; charset=utf-8", code=200):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        try:
            self._get()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            log.error("Erreur sur %s : %s\n%s", self.path, e, traceback.format_exc())
            try:
                self._send(json.dumps({"error": str(e)}), code=500)
            except Exception:  # noqa: BLE001
                pass

    def _get(self):
        path = urlparse(self.path).path
        State.last_ping = time.time()
        if path in ("/", "/index.html"):
            with open(resource(os.path.join("web", "index.html")), "rb") as f:
                return self._send(f.read(), "text/html; charset=utf-8")
        if path == "/favicon.ico":
            try:
                with open(resource("nba.ico"), "rb") as f:
                    return self._send(f.read(), "image/x-icon")
            except OSError:
                return self._send(b"", "image/x-icon", 404)
        if path == "/api/status":
            return self._send(json.dumps(State.progress))
        if path == "/api/maj":
            cur = {}
            try:
                with open(os.path.join(code_root(), "current.json"), "r", encoding="utf-8") as f:
                    cur = json.load(f)
            except (OSError, ValueError):
                pass
            return self._send(json.dumps({**UPDATE, "running": core.VERSION, "source": os.environ.get("NBA_CODE_SOURCE", "dev"),
                                          "notes_running": next((c.get("notes", "") for c in (cur, cur.get("prev") or {}) if c.get("version") == core.VERSION), "")},
                                         ensure_ascii=False))
        if path == "/api/data":
            return self._send(State.payload_json)
        if path.startswith("/api/career/"):
            pid = path.rsplit("/", 1)[1]
            try:
                det = core.load_career(pid, os.path.dirname(core.Store().days_dir)) if pid.isdigit() else None
                if det is not None:
                    set_health("career", True, f"{len(det.get('seasons', []))} saisons (dernier joueur consulté)")
            except Exception as e:  # noqa: BLE001
                det = {"error": str(e), "seasons": []}
                set_health("career", False, str(e))
            return self._send(json.dumps(det, ensure_ascii=False), code=200 if det else 404)
        if path.startswith("/api/history/"):
            abbr = path.rsplit("/", 1)[1].upper()
            if abbr not in core.NBA_TEAMS:
                return self._send("{}", code=404)
            det = core.team_history(abbr, os.path.dirname(core.Store().days_dir))
            set_health("history", bool(det["seasons"]), det["errors"][0] if det["errors"] and not det["seasons"]
                       else f"{len(det['seasons'])} saisons ({abbr})")
            return self._send(json.dumps(det, ensure_ascii=False))
        if path.startswith("/api/schedule/"):
            det = team_schedule(path.rsplit("/", 1)[1].upper())
            if det is not None:
                set_health("schedule", not det.get("error"), det.get("error") or f"{len(det['games'])} matchs")
            return self._send(json.dumps(det, ensure_ascii=False, default=str), code=200 if det else 404)
        if path.startswith("/api/player/"):
            det = player_detail(path.rsplit("/", 1)[1])
            return self._send(json.dumps(det, ensure_ascii=False, default=str), code=200 if det else 404)
        if path.startswith("/api/deroule/"):
            gid = path.rsplit("/", 1)[1]
            det = game_detail(gid)
            if not det:
                return self._send("{}", code=404)
            try:
                data = ex.pbp(gid, det["game"]["completed"])
                data["zones"] = {t: ex.zone_summary([x for x in data["shots"] if x["t"] == t]) for t in {x["t"] for x in data["shots"]}}
                set_health("pbp", True, "déroulé du dernier match ouvert")
            except Exception as e:  # noqa: BLE001
                set_health("pbp", False, str(e))
                data = {"error": str(e)}
            return self._send(json.dumps(data, ensure_ascii=False))
        if path.startswith("/api/tirs/"):
            if not State.season:
                return self._send("{}", code=404)
            data = ex.player_shots(State.season, path.rsplit("/", 1)[1])
            return self._send(json.dumps(data, ensure_ascii=False))
        if path == "/api/ttfl":
            return self._send(json.dumps(ex.ttfl_state(State.season), ensure_ascii=False))
        if path == "/api/ligue":
            if not State.season:
                return self._send("{}", code=404)
            return self._send(json.dumps(ex.league_view(State.season, State.model, read_pronos()), ensure_ascii=False))
        if path == "/api/ligue/code":
            return self._send(json.dumps({"code": ex.league_code(State.season)}))
        if path.startswith("/api/game/"):
            det = game_detail(path.rsplit("/", 1)[1])
            if det:
                try:
                    det = ex.translate_detail(det)
                except Exception:  # noqa: BLE001
                    log.exception("Traduction de la fiche : erreur")
            return self._send(json.dumps(det, ensure_ascii=False, default=str), code=200 if det else 404)
        if path == "/img":
            u = (parse_qs(urlparse(self.path).query).get("u") or [""])[0]
            data, ctype = cached_image(u)
            if not data:
                return self._send(b"", "image/png", 404)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            return self.wfile.write(data)
        if path == "/api/health":
            return self._send(json.dumps(health_report(), ensure_ascii=False))
        if path == "/api/open_data":
            open_path(core.DATA_DIR)
            return self._send("{}")
        if path == "/api/open_log":
            open_path(LOG_PATH)
            return self._send("{}")
        if path == "/api/open":
            u = (parse_qs(urlparse(self.path).query).get("u") or [""])[0]
            if u.startswith(("https://", "http://")):
                webbrowser.open(translated_link(u))
            return self._send("{}")
        if path == "/api/prefs":
            return self._send(json.dumps(read_prefs(), ensure_ascii=False))
        if path == "/api/ping":
            return self._send("{}")
        self._send("{}", code=404)

    def do_POST(self):
        if urlparse(self.path).path == "/api/prefs":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                return self._send(json.dumps(write_prefs(body if isinstance(body, dict) else {}), ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                return self._send(json.dumps({"error": str(e)}), code=500)
        if urlparse(self.path).path == "/api/notify":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                notify(body.get("title", "NBA Résumé"), body.get("body", ""))
            except Exception:  # noqa: BLE001
                pass
            return self._send("{}")
        if urlparse(self.path).path == "/api/refresh":
            start_load()
            return self._send("{}")
        if urlparse(self.path).path == "/api/redemarrer":
            self._send("{}")
            restart_app()
            return
        if urlparse(self.path).path == "/api/maj/verifier":
            check_update()
            return self._send(json.dumps(UPDATE, ensure_ascii=False))
        path = urlparse(self.path).path
        if path.startswith(("/api/ttfl", "/api/ligue")):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:  # noqa: BLE001
                body = {}
            err, extra = None, {}
            if path == "/api/ttfl":
                ex.ttfl_pick(str(body.get("date", "")), body.get("pick"))
                return self._send(json.dumps(ex.ttfl_state(State.season), ensure_ascii=False))
            if path == "/api/ligue/prono":
                err = ex.league_pick(State.season, str(body.get("id", "")), body.get("t"))
                if not err:
                    threading.Thread(target=league_sync_safe, daemon=True).start()   # les autres voient le prono
            elif path == "/api/ligue/sync":
                res = league_sync_safe(force=bool(body.get("force")))
                if res.get("error"):
                    err = res["error"]
            elif path == "/api/ligue/creer":
                extra = {"invite": ex.league_create()}
                threading.Thread(target=league_sync_safe, kwargs={"force": True}, daemon=True).start()
            elif path == "/api/ligue/rejoindre":
                what, err = ex.league_join(body.get("code", ""))
                if what:
                    extra = {"kind": what[0], "added": what[1]}
                    if what[0] == "join":
                        res = league_sync_safe(force=True)
                        extra["sync_error"] = res.get("error")
            elif path == "/api/ligue/quitter":
                ex.league_leave()
            elif path == "/api/ligue/nom":
                ex.league_set_name(body.get("name"))
            elif path == "/api/ligue/import":
                name, err = ex.league_import(body.get("code", ""))
                extra = {"added": name}
            elif path == "/api/ligue/retirer":
                ex.league_remove(body.get("key") or body.get("name"))
            return self._send(json.dumps({"error": err, **extra}, ensure_ascii=False), code=400 if err else 200)
        self._send("{}", code=404)


def find_app_browser():
    env = os.environ
    cands = []
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
        base = env.get(var)
        if base:
            cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
            cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    return next((c for c in cands if os.path.isfile(c)), None)


def set_windows_app_id():
    """Icône et regroupement propres dans la barre des tâches Windows."""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NBAResume.App.1")
    except Exception:  # noqa: BLE001
        pass


def run_native_window(url):
    """Vraie fenêtre d'application (pywebview + moteur WebView2 de Windows).
    Renvoie False si ce n'est pas possible, pour basculer sur le mode Edge."""
    try:
        import webview
    except Exception:  # noqa: BLE001
        return False
    try:
        webview.create_window("NBA Résumé", url, width=1440, height=900, min_size=(1100, 700),
                              background_color="#0A0E17")
        storage = os.path.join(core.DATA_DIR, "fenetre_app")
        os.makedirs(storage, exist_ok=True)
        try:
            webview.start(gui="edgechromium", private_mode=False, storage_path=storage, icon=resource("nba.ico"))
        except TypeError:                       # anciennes versions de pywebview
            webview.start(gui="edgechromium")
        return True
    except Exception:  # noqa: BLE001
        return False


def run_edge_window(url):
    browser = find_app_browser()
    started = time.time()
    if browser:
        profile = os.path.join(core.DATA_DIR, "fenetre")
        os.makedirs(profile, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen([browser, f"--app={url}", f"--user-data-dir={profile}",
                                 "--window-size=1440,900", "--no-first-run", "--no-default-browser-check",
                                 "--disable-features=Translate,msEdgeSidebarV2"], creationflags=flags)
        proc.wait()
        if time.time() - started > 10:   # la fenêtre a été fermée : on quitte
            return
    else:
        webbrowser.open(url)
    # Repli : on reste actif tant que la page donne signe de vie.
    State.last_ping = time.time()
    while time.time() - State.last_ping < 180:
        time.sleep(5)


def main():
    log.info("=== NBA Résumé %s — démarrage (données : %s) ===", core.VERSION, core.DATA_DIR)
    set_windows_app_id()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=_league_timer, daemon=True).start()
    threading.Thread(target=_update_loop, daemon=True).start()
    start_load()

    if "--serveur" in sys.argv:          # mode test : pas de fenêtre
        print(url, flush=True)
        while True:
            time.sleep(3600)

    if "--edge" in sys.argv or not run_native_window(url):
        log.info("Fenêtre native indisponible : passage en mode Edge")
        run_edge_window(url)
    server.shutdown()


if __name__ == "__main__":
    main()
