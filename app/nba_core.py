# -*- coding: utf-8 -*-
"""
Données et modèle de prédiction pour NBA Résumé.
Source : API publique d'ESPN (site.api.espn.com). Aucune dépendance externe.
"""
import datetime as dt
import json
import math
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d}&limit=100"
SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={id}"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "application/json",
}

EAST = {"ATL", "BOS", "BKN", "CHA", "CHI", "CLE", "DET", "IND", "MIA", "MIL",
        "NY", "ORL", "PHI", "TOR", "WSH"}
WEST = {"DAL", "DEN", "GS", "HOU", "LAC", "LAL", "MEM", "MIN", "NO", "OKC",
        "PHX", "POR", "SAC", "SA", "UTAH"}
NBA_TEAMS = EAST | WEST

MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août",
        "sept.", "oct.", "nov.", "déc."]
JOURS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]


# --------------------------------------------------------------------------- #
# Utilitaires
# --------------------------------------------------------------------------- #
def base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def data_root():
    """Windows : %LOCALAPPDATA%\\NBA-Resume (l'appli peut être lancée de n'importe où).
    Les données d'une ancienne version (dossier nba_data à côté de l'appli) sont reprises."""
    la = os.environ.get("LOCALAPPDATA")
    old = os.path.join(base_dir(), "nba_data")
    if sys.platform.startswith("win") and la:
        new = os.path.join(la, "NBA-Resume", "nba_data")
        if not os.path.isdir(os.path.join(new, "jours")) and os.path.isdir(os.path.join(old, "jours")):
            try:
                import shutil
                shutil.copytree(old, new, dirs_exist_ok=True, ignore=shutil.ignore_patterns("fenetre*", "_*", "preferences*"))
            except Exception:  # noqa: BLE001
                pass
        return new
    return old


DATA_DIR = data_root()


def fr_date(d):
    return f"{JOURS[d.weekday()]} {d.day} {MOIS[d.month - 1]}"


def fr_night(d):
    """Date US d -> 'Nuit du 26 au 27 nov.' (heure française)."""
    n = d + dt.timedelta(days=1)
    if d.month == n.month:
        return f"Nuit du {d.day} au {n.day} {MOIS[n.month - 1]}"
    return f"Nuit du {d.day} {MOIS[d.month - 1]} au {n.day} {MOIS[n.month - 1]}"


# --------------------------------------------------------------------------- #
# Textes courts d'ESPN traduits en français (dictionnaire : pas besoin d'internet)
# --------------------------------------------------------------------------- #
_PER = {"1st": "1er QT", "2nd": "2e QT", "3rd": "3e QT", "4th": "4e QT", "OT": "prol.", "1OT": "prol."}


def _per_fr(p):
    p = p.strip()
    if p in _PER:
        return _PER[p]
    m = re.fullmatch(r"(\d)OT", p)
    return f"{m.group(1)}e prol." if m else p


FR_DONE = set()      # textes produits par le dictionnaire : déjà en français


def _done(x):
    FR_DONE.add(x)
    return x


def fr_status(s):
    """'Final' -> 'Terminé', '4:12 - 3rd' -> 'Q3 4:12', 'End of 2nd' -> 'Fin du 2e QT'…"""
    t = (s or "").strip()
    if not t:
        return t
    exact = {"final": "Terminé", "halftime": "Mi-temps", "postponed": "Reporté", "canceled": "Annulé",
             "cancelled": "Annulé", "delayed": "Retardé", "suspended": "Suspendu", "forfeit": "Forfait",
             "scheduled": "Programmé", "in progress": "En cours", "tbd": "Horaire à venir"}
    if t.lower() in exact:
        return _done(exact[t.lower()])
    m = re.fullmatch(r"Final/(\d*)OT", t, re.I)
    if m:
        return "Terminé (prol.)" if m.group(1) in ("", "1") else f"Terminé ({m.group(1)} prol.)"
    m = re.fullmatch(r"(\d+:\d+|\d+(?:\.\d+)?)\s*-\s*(1st|2nd|3rd|4th|\d?OT)", t, re.I)
    if m:
        per = m.group(2).upper() if "OT" in m.group(2).upper() else m.group(2)
        q = {"1st": "Q1", "2nd": "Q2", "3rd": "Q3", "4th": "Q4"}.get(per)
        return f"{q or _per_fr(per).capitalize()} {m.group(1)}"
    m = re.fullmatch(r"(End|Start|Beginning) of (?:the )?(1st|2nd|3rd|4th|\d?OT)(?: Quarter)?", t, re.I)
    if m:
        per = m.group(2).upper() if "OT" in m.group(2).upper() else m.group(2)
        lab = _per_fr(per)
        de = "de la" if "prol" in lab else "du"
        return f"{'Fin' if m.group(1).lower() == 'end' else 'Début'} {de} {lab}"
    return t


INJ_WORDS = {  # détails de blessure (ESPN) -> français
    "soreness": "douleur", "sore": "douleur", "sprain": "entorse", "strain": "élongation", "surgery": "opération",
    "fracture": "fracture", "contusion": "contusion", "bruise": "contusion", "tendinitis": "tendinite",
    "tendinopathy": "tendinopathie", "tendonitis": "tendinite", "inflammation": "inflammation", "spasms": "spasmes",
    "tear": "déchirure", "torn": "déchirure", "rupture": "rupture", "dislocation": "luxation", "subluxation": "subluxation",
    "bursitis": "bursite", "impingement": "conflit articulaire", "tightness": "raideur", "stiffness": "raideur",
    "injury": "blessure", "illness": "maladie", "rest": "repos", "management": "gestion", "load management": "gestion de la charge",
    "recovery": "récupération", "reconditioning": "remise en forme", "laceration": "coupure", "infection": "infection",
    "fatigue": "fatigue", "cramps": "crampes", "cramping": "crampes", "bone bruise": "œdème osseux", "stress reaction": "réaction de stress osseux",
    "torn acl": "rupture du ligament croisé", "acl": "ligament croisé antérieur", "mcl": "ligament latéral interne",
    "meniscus": "ménisque", "ligament": "ligament", "tendon": "tendon", "personal": "raisons personnelles",
    "not injury related": "hors blessure", "concussion protocol": "protocole commotion", "concussion": "commotion",
    "flu": "grippe", "covid-19": "Covid-19", "health and safety protocols": "protocole sanitaire", "other": "autre",
    "suspension": "suspension", "g league": "G League", "two-way": "contrat two-way", "undisclosed": "non communiqué",
}
_FEM = {"cheville", "hanche", "épaule", "main", "aine", "cuisse", "jambe", "poitrine", "tête", "mâchoire", "côtes", "lombaires"}


def fr_injury(text):
    """'Left Knee; Soreness' -> 'genou gauche (douleur)'. Mot inconnu : laissé tel quel."""
    t = (text or "").strip()
    if not t:
        return t
    low = t.lower()
    if low in INJ_WORDS:
        return INJ_WORDS[low]
    if low in BODY_FR:
        return BODY_FR[low]
    parts = [x.strip() for x in re.split(r"[;,]| - ", t) if x.strip()]
    out = []
    for part in parts:
        pl = part.lower()
        side = ""
        m = re.match(r"(left|right)\s+(.*)", pl)
        if m:
            side, pl = m.group(1), m.group(2)
        word = BODY_FR.get(pl) or INJ_WORDS.get(pl)
        extra = ""
        if word is None:                 # « hamstring strain » : partie du corps + type de blessure
            for body in sorted(BODY_FR, key=len, reverse=True):
                rest = pl[len(body):].strip()
                if pl.startswith(body + " ") and rest in INJ_WORDS:
                    word, extra = BODY_FR[body], INJ_WORDS[rest]
                    break
        if word is None:
            return t                     # phrase inconnue : la traduction automatique s'en charge
        if side:
            word += " " + ("gauche" if side == "left" else ("droite" if word in _FEM else "droit"))
        out.append(word)
        if extra:
            out.append(extra)
    return _done(out[0] + (f" ({', '.join(out[1:])})" if len(out) > 1 else ""))


def fr_reason(reason):
    """Raison pour laquelle un joueur n'a pas joué (ESPN, souvent en MAJUSCULES)."""
    r = re.sub(r"^DNP\s*-\s*", "", (reason or "").strip(), flags=re.I)
    if not r:
        return ""
    low = r.lower().replace("’", "'")
    table = {"coach's decision": "Choix de l'entraîneur", "coaches decision": "Choix de l'entraîneur",
             "not with team": "Pas avec l'équipe", "rest": "Repos", "inactive": "Inactif",
             "personal reasons": "Raisons personnelles", "personal": "Raisons personnelles", "suspended": "Suspendu",
             "suspension": "Suspendu", "illness": "Malade", "injured": "Blessé", "injury": "Blessé",
             "not dressed": "Pas en tenue", "did not play": "N'a pas joué", "g league - on assignment": "Envoyé en G League",
             "assigned to g league": "Envoyé en G League", "on assignment": "Envoyé en G League",
             "two-way": "Contrat two-way", "health and safety protocols": "Protocole sanitaire", "concussion protocol": "Protocole commotion"}
    if low in table:
        return _done(table[low])
    if low in ("illness - illness", "injury/illness - illness"):
        return "Malade"
    m = re.match(r"(injury|illness|injury/illness)\s*-\s*(.+)", low)
    if m:
        what = fr_injury(m.group(2))
        if what != m.group(2):
            return _done(f"Blessure : {what}" if m.group(1) != "illness" else f"Maladie : {what}")
    return r[:1].upper() + r[1:].lower() if r.isupper() else r


def to_int(x, default=0):
    """'28', 28, 28.0, '28.0', '+5' -> entier (ESPN donne parfois des nombres à virgule)."""
    try:
        return int(str(x).replace("+", "").strip())
    except (TypeError, ValueError):
        try:
            return int(round(float(str(x).replace("+", "").strip())))
        except (TypeError, ValueError):
            return default


def split_ma(x):
    """'6-15' -> (6, 15)"""
    try:
        a, b = str(x).split("-")
        return int(a), int(b)
    except (ValueError, AttributeError):
        return 0, 0


# Démarrage rapide : pendant ce mode, aucun accès réseau (tout vient du cache disque).
OFFLINE = False
VERSION = "2026.20"


class OfflineError(ConnectionError):
    pass


def http_json(url, retries=3):
    if OFFLINE:
        raise OfflineError("mode hors ligne (démarrage rapide)")
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def season_start(today):
    year = today.year if today.month >= 8 else today.year - 1
    return dt.date(year, 10, 1)


# --------------------------------------------------------------------------- #
# Parsing ESPN
# --------------------------------------------------------------------------- #
def parse_event(ev):
    comp = ev["competitions"][0]
    st = (comp.get("status") or ev.get("status") or {}).get("type", {})
    sides = {}
    for c in comp.get("competitors", []):
        tm = c.get("team", {})
        score = c.get("score")
        if isinstance(score, dict):
            score = score.get("value")
        sides[c.get("homeAway")] = {
            "abbr": tm.get("abbreviation", "?"),
            "name": tm.get("displayName", tm.get("abbreviation", "?")),
            "short": tm.get("shortDisplayName") or tm.get("name") or tm.get("abbreviation", "?"),
            "score": to_int(score, None) if score not in (None, "") else None,
            "logo": tm.get("logo") or "",
            "color": tm.get("color") or "",
            "record": next((r.get("summary") for r in (c.get("records") or [])
                            if r.get("type") in ("total", None) or r.get("name") == "overall"), ""),
            "lines": [to_int(l.get("displayValue", l.get("value"))) for l in (c.get("linescores") or [])],
        }
    full = comp.get("status") or ev.get("status") or {}
    label = " · ".join(n.get("headline", "") for n in (comp.get("notes") or []) if n.get("headline"))
    return {
        "id": str(ev["id"]),
        "label": label,
        # la finale de la NBA Cup ne compte pas dans le bilan ni dans les stats de la saison
        "cup_final": is_cup_final(label),
        "date": ev.get("date"),
        "season_type": (ev.get("season") or {}).get("type"),
        "state": st.get("state", "pre"),
        "completed": bool(st.get("completed")),
        "detail": fr_status(st.get("shortDetail") or st.get("detail") or ""),
        "period": full.get("period") or 0,
        "clock": full.get("displayClock") or "",
        "home": sides.get("home", {"abbr": "?", "name": "?", "short": "?", "score": None}),
        "away": sides.get("away", {"abbr": "?", "name": "?", "short": "?", "score": None}),
    }


def is_cup_final(label):
    t = (label or "").lower()
    if "cup" not in t or re.search(r"semi|quarter|demi|quart", t):
        return False
    return bool(re.search(r"championship|\bfinals?\b|finale", t))


def parse_summary(js):
    out = {"players": [], "teams": {}, "_v": 3, "articles": [], "videos": []}
    art = js.get("article") or {}
    seen = set()
    for v in (js.get("videos") or []) + (art.get("videos") or []):
        links = v.get("links") or {}
        src = links.get("source") or {}
        mp4 = (src.get("HD") or {}).get("href") or src.get("href") or ""
        web = (links.get("web") or {}).get("href") or ""
        if not (mp4 or web) or v.get("headline") in seen:
            continue
        seen.add(v.get("headline"))
        out["videos"].append({"title": v.get("headline") or "", "dur": v.get("duration") or 0,
                              "thumb": v.get("thumbnail") or "", "mp4": mp4, "url": web})
        if len(out["videos"]) >= 16:
            break
    if art.get("headline"):
        out["articles"].append({
            "title": art.get("headline"), "desc": art.get("description") or "",
            "url": ((art.get("links") or {}).get("web") or {}).get("href") or "",
            "date": art.get("published") or art.get("lastModified") or "",
            "img": next((i.get("url") for i in (art.get("images") or []) if i.get("type") in ("Media", "header")), ""),
            "kind": "Compte rendu"})
    for n in ((js.get("news") or {}).get("articles") or [])[:6]:
        url = ((n.get("links") or {}).get("web") or {}).get("href") or ""
        if n.get("headline") and url:
            out["articles"].append({"title": n.get("headline"), "desc": n.get("description") or "",
                                    "url": url, "date": n.get("published") or "",
                                    "img": next((i.get("url") for i in (n.get("images") or [])), ""),
                                    "kind": n.get("type") or "Article"})
    bs = js.get("boxscore", {}) or {}
    for p in bs.get("players", []) or []:
        abbr = (p.get("team") or {}).get("abbreviation", "?")
        for grp in p.get("statistics", []) or []:
            labels = [str(l).upper() for l in (grp.get("labels") or grp.get("names") or [])]
            for a in grp.get("athletes", []) or []:
                ath = a.get("athlete") or {}
                stats = a.get("stats") or []
                row = dict(zip(labels, stats))
                fgm, fga = split_ma(row.get("FG"))
                tpm, tpa = split_ma(row.get("3PT"))
                ftm, fta = split_ma(row.get("FT"))
                played = bool(stats) and not a.get("didNotPlay") and row.get("MIN") not in (None, "", "0", "--")
                out["players"].append({
                    "id": str(ath.get("id", ath.get("displayName", "?"))),
                    "name": ath.get("displayName", "?"),
                    "pos": (ath.get("position") or {}).get("abbreviation", ""),
                    "team": abbr,
                    "starter": bool(a.get("starter")),
                    "played": played,
                    "reason": fr_reason(a.get("reason") or "") if not played else "",
                    "min": to_int(row.get("MIN")), "pts": to_int(row.get("PTS")),
                    "reb": to_int(row.get("REB")), "ast": to_int(row.get("AST")),
                    "stl": to_int(row.get("STL")), "blk": to_int(row.get("BLK")),
                    "tov": to_int(row.get("TO")), "pf": to_int(row.get("PF")),
                    "oreb": to_int(row.get("OREB")), "dreb": to_int(row.get("DREB")),
                    "pm": to_int(row.get("+/-")),
                    "fgm": fgm, "fga": fga, "tpm": tpm, "tpa": tpa, "ftm": ftm, "fta": fta,
                })
    for t in bs.get("teams", []) or []:
        abbr = (t.get("team") or {}).get("abbreviation", "?")
        stats = {}
        for s in t.get("statistics", []) or []:
            stats[s.get("name")] = {"label": s.get("label") or s.get("name"),
                                    "value": s.get("displayValue")}
        out["teams"][abbr] = stats
    return out


# --------------------------------------------------------------------------- #
# Stockage / téléchargement
# --------------------------------------------------------------------------- #
class Store:
    def __init__(self, data_dir=DATA_DIR):
        self.days_dir = os.path.join(data_dir, "jours")
        self.games_dir = os.path.join(data_dir, "matchs")
        os.makedirs(self.days_dir, exist_ok=True)
        os.makedirs(self.games_dir, exist_ok=True)

    @staticmethod
    def _load(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    @staticmethod
    def _save(path, obj):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)

    def day(self, d, today):
        path = os.path.join(self.days_dir, d.strftime("%Y%m%d") + ".json")
        cached = self._load(path)
        if cached is not None:
            # (une ancienne version enregistrait des quarts-temps à 0 : on retélécharge ces nuits-là)
            all_final = all(g["completed"] for g in cached) and all("lines" in g["home"] and "cup_final" in g for g in cached) \
                and not any(g["completed"] and (g["home"]["score"] or 0) > 0 and not any(g["home"]["lines"] or [0]) for g in cached)
            if d < today - dt.timedelta(days=1) and (all_final or not cached):
                return cached
            if cached and all_final:
                return cached
        try:
            js = http_json(SCOREBOARD.format(d=d.strftime("%Y%m%d")))
        except Exception:
            if cached is not None:      # hors ligne : on garde la dernière version connue
                return cached
            raise
        games = []
        for ev in js.get("events", []) or []:
            try:
                g = parse_event(ev)
            except (KeyError, IndexError, TypeError):
                continue
            if g["season_type"] == 1:          # présaison
                continue
            if g["home"]["abbr"] not in NBA_TEAMS or g["away"]["abbr"] not in NBA_TEAMS:
                continue                        # All-Star, matchs d'exhibition…
            games.append(g)
        self._save(path, games)
        return games

    def summary(self, game_id, completed, recent=True):
        path = os.path.join(self.games_dir, f"{game_id}.json")
        cached = self._load(path)
        if cached is not None and cached.get("_final") and \
                (cached.get("_v", 1) >= 3 or (cached.get("_v", 1) >= 2 and not recent)):
            return cached
        try:
            data = parse_summary(http_json(SUMMARY.format(id=game_id)))
        except Exception:
            if cached is not None:
                return cached
            raise
        data["_final"] = bool(completed)
        self._save(path, data)
        return data


# --------------------------------------------------------------------------- #
# Saison : chargement complet
# --------------------------------------------------------------------------- #
class Season:
    def __init__(self):
        self.days = {}        # date -> [game]
        self.box = {}         # game_id -> summary
        self.errors = []
        self.news = []
        self.news_errors = []
        self.injuries = None
        self.injuries_error = None
        self.prior = {}

    def load(self, store, today=None, progress=None, ahead=7, workers=8):
        today = today or self._us_today()
        start = season_start(today)
        dates = [start + dt.timedelta(days=i)
                 for i in range((today - start).days + ahead + 1)]

        def p(msg, frac):
            if progress:
                progress(msg, frac)

        p("Calendrier de la saison…", 0.0)
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(store.day, d, today): d for d in dates}
            for f in as_completed(futs):
                d = futs[f]
                try:
                    games = f.result()
                    if games:
                        self.days[d] = games
                except Exception as e:  # noqa: BLE001
                    self.errors.append(f"{d}: {e}")
                done += 1
                p(f"Calendrier : {done}/{len(dates)} jours", 0.4 * done / len(dates))

        todo = [(d, g) for d in sorted(self.days) for g in self.days[d] if g["state"] in ("in", "post")]
        recent_from = today - dt.timedelta(days=14)
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(store.summary, g["id"], g["completed"], d >= recent_from): g for d, g in todo}
            for f in as_completed(futs):
                g = futs[f]
                try:
                    self.box[g["id"]] = f.result()
                except Exception as e:  # noqa: BLE001
                    self.errors.append(f"match {g['id']}: {e}")
                done += 1
                p(f"Feuilles de match : {done}/{len(todo)}", 0.4 + 0.6 * done / max(1, len(todo)))
        p("Actualités…", 0.99)
        try:
            self.news, news_err = load_news(os.path.dirname(store.days_dir))
            self.news_errors = news_err
        except Exception as e:  # noqa: BLE001
            self.news, self.news_errors = [], [str(e)]
        try:
            self.prior = load_prior(os.path.dirname(store.days_dir))
        except Exception:  # noqa: BLE001
            self.prior = {}
        p("Blessures…", 0.995)
        self.injuries, self.injuries_error = load_injuries(os.path.dirname(store.days_dir))
        p("Terminé", 1.0)
        return self

    @staticmethod
    def _us_today():
        # Les dates ESPN sont en heure de l'Est des États-Unis (UTC-5 environ).
        return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date()

    # ---- vues pratiques ----
    def completed_games(self):
        out = []
        for d in sorted(self.days):
            for g in self.days[d]:
                if g["completed"] and g["home"]["score"] is not None and not g.get("cup_final"):
                    out.append((d, g))
        return out

    def upcoming_games(self, today=None):
        today = today or self._us_today()
        out = []
        for d in sorted(self.days):
            if d < today:
                continue
            for g in self.days[d]:
                if g["state"] == "pre":
                    out.append((d, g))
        return out

    def team_names(self):
        names = {}
        for games in self.days.values():
            for g in games:
                for side in ("home", "away"):
                    names[g[side]["abbr"]] = g[side]["name"]
        return names


# --------------------------------------------------------------------------- #
# Actualités (ESPN, CBS Sports, BasketUSA)
# --------------------------------------------------------------------------- #
import html as _html
import re as _re
import xml.etree.ElementTree as _ET
from email.utils import parsedate_to_datetime as _parse_rfc822

NEWS_ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/news?limit=100"
RSS_SOURCES = [
    # (nom, url, langue, filtre sur le lien)
    ("CBS Sports", "https://www.cbssports.com/rss/headlines/nba/", "us", "/nba/"),
    ("BasketUSA", "https://www.basketusa.com/feed/", "fr", ""),
]

TEAM_WORDS = {
    "ATL": ["Hawks", "Atlanta"], "BOS": ["Celtics", "Boston"], "BKN": ["Nets", "Brooklyn"],
    "CHA": ["Hornets", "Charlotte"], "CHI": ["Bulls", "Chicago"], "CLE": ["Cavaliers", "Cavs", "Cleveland"],
    "DAL": ["Mavericks", "Mavs", "Dallas"], "DEN": ["Nuggets", "Denver"], "DET": ["Pistons", "Detroit"],
    "GS": ["Warriors", "Golden State"], "HOU": ["Rockets", "Houston"], "IND": ["Pacers", "Indiana"],
    "LAC": ["Clippers"], "LAL": ["Lakers"], "MEM": ["Grizzlies", "Memphis"], "MIA": ["Heat", "Miami"],
    "MIL": ["Bucks", "Milwaukee"], "MIN": ["Timberwolves", "Wolves", "Minnesota"], "NO": ["Pelicans", "New Orleans"],
    "NY": ["Knicks", "New York"], "OKC": ["Thunder", "Oklahoma"], "ORL": ["Magic", "Orlando"],
    "PHI": ["76ers", "Sixers", "Philadelphie", "Philadelphia"], "PHX": ["Suns", "Phoenix"],
    "POR": ["Trail Blazers", "Blazers", "Portland"], "SAC": ["Kings", "Sacramento"], "SA": ["Spurs", "San Antonio"],
    "TOR": ["Raptors", "Toronto"], "UTAH": ["Jazz", "Utah"], "WSH": ["Wizards", "Washington"],
}
_TEAM_RE = {a: _re.compile(r"\b(" + "|".join(_re.escape(w) for w in ws) + r")\b") for a, ws in TEAM_WORDS.items()}


def _clean(txt, n=280):
    t = _re.sub(r"<[^>]+>", " ", _html.unescape(txt or ""))
    t = _re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def tag_teams(text):
    return [a for a, rx in _TEAM_RE.items() if rx.search(text or "")]


def _iso(dt_obj):
    if dt_obj.tzinfo is not None:
        dt_obj = dt_obj.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return dt_obj.strftime("%Y-%m-%dT%H:%M:%SZ")


def http_text(url):
    if OFFLINE:
        raise OfflineError("mode hors ligne (démarrage rapide)")
    req = urllib.request.Request(url, headers={**HEADERS, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def fetch_espn_news():
    out = []
    for a in (http_json(NEWS_ESPN, retries=2).get("articles") or []):
        url = ((a.get("links") or {}).get("web") or {}).get("href") or ""
        if not url or not a.get("headline"):
            continue
        teams_cat = [c.get("description", "") for c in (a.get("categories") or []) if c.get("type") == "team"]
        img = next((i.get("url") for i in (a.get("images") or []) if i.get("type") in ("Media", "header")), "") \
            or next((i.get("url") for i in (a.get("images") or [])), "")
        out.append({"source": "ESPN", "lang": "us", "title": a["headline"], "desc": _clean(a.get("description")),
                    "url": url, "date": a.get("published") or "", "img": img,
                    "kind": {"Recap": "Compte rendu", "HeadlineNews": "Actu", "Story": "Analyse",
                             "Preview": "Avant-match"}.get(a.get("type"), "Actu"),
                    "teams": tag_teams(a["headline"] + " " + " ".join(teams_cat))})
    return out


def fetch_rss(name, url, lang, must):
    root = _ET.fromstring(http_text(url))
    out = []
    for it in root.iter("item"):
        get = lambda tag: (it.findtext(tag) or "").strip()
        link, title = get("link"), get("title")
        if not link or not title or (must and must not in link):
            continue
        try:
            date = _iso(_parse_rfc822(get("pubDate")))
        except (TypeError, ValueError):
            date = ""
        img = ""
        for el in it.iter():
            tag = el.tag.split("}")[-1]
            if tag in ("content", "thumbnail", "enclosure") and el.get("url") and \
                    (el.get("medium") in (None, "image") and not (el.get("type") or "image").startswith(("video", "audio"))):
                img = el.get("url")
                break
            if tag == "image" and (el.text or "").startswith("http"):
                img = el.text.strip()
                break
        raw = get("description")
        encoded = next((el.text for el in it if el.tag.endswith("encoded") and el.text), "")
        if not img:
            m = _re.search(r'<img[^>]+src="([^"]+)"', encoded or raw)
            img = m.group(1) if m else ""
        out.append({"source": name, "lang": lang, "title": _html.unescape(title), "desc": _clean(raw or encoded),
                    "url": link, "date": date, "img": img, "kind": "Actu",
                    "teams": tag_teams(title + " " + _clean(raw, 400))})
    return out


def load_news(store_dir=None):
    """Récupère les actus et les ajoute à l'historique local (pour garder les nuits passées)."""
    path = os.path.join(store_dir or DATA_DIR, "actus.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            known = {a["url"]: a for a in json.load(f)}
    except (OSError, ValueError):
        known = {}
    errors = []
    jobs = [("ESPN", fetch_espn_news, ())] + [(n, fetch_rss, (n, u, l, m)) for n, u, l, m in RSS_SOURCES]
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(fn, *args): name for name, fn, args in jobs}
        for f in as_completed(futs):
            try:
                for a in f.result():
                    known[a["url"]] = a
            except Exception as e:  # noqa: BLE001
                errors.append(f"{futs[f]} : {e}")
    items = sorted(known.values(), key=lambda a: a.get("date", ""), reverse=True)[:1500]
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    return items, errors


# --------------------------------------------------------------------------- #
# Calendrier complet d'une équipe
# --------------------------------------------------------------------------- #
SCHEDULE_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{t}/schedule"


def load_schedule(abbr, store_dir=None, max_age=6 * 3600):
    path = os.path.join(store_dir or DATA_DIR, f"calendrier_{abbr}.json")
    try:
        if time.time() - os.path.getmtime(path) < max_age:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except (OSError, ValueError):
        pass
    try:
        js = http_json(SCHEDULE_URL.format(t=abbr.lower()), retries=2)
    except Exception:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            raise
    out = []
    for ev in js.get("events") or []:
        try:
            g = parse_event(ev)
        except (KeyError, IndexError, TypeError):
            continue
        if g["season_type"] not in (2, 3, 5, None):
            continue
        if g["home"]["abbr"] not in NBA_TEAMS or g["away"]["abbr"] not in NBA_TEAMS:
            continue
        out.append(g)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
    except OSError:
        pass
    return out


# --------------------------------------------------------------------------- #
# Saisons précédentes (carrière d'un joueur, historique d'une équipe)
# --------------------------------------------------------------------------- #
CAREER_URL = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{id}/stats"
STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings?season={y}"


def _cached_json(path, url, max_age):
    """Télécharge avec cache disque ; max_age=None = jamais périmé ; repli sur le cache si hors ligne."""
    try:
        if max_age is None or time.time() - os.path.getmtime(path) < max_age:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except (OSError, ValueError):
        pass
    try:
        js = http_json(url, retries=2)
    except Exception:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            raise
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(js, f, ensure_ascii=False)
    except OSError:
        pass
    return js


def _num(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def load_career(pid, store_dir=None):
    base = os.path.join(store_dir or DATA_DIR, "carrieres")
    js = _cached_json(os.path.join(base, f"{pid}.json"), CAREER_URL.format(id=pid), 24 * 3600)
    slug2abbr = {slug: (t.get("abbreviation") or "?") for slug, t in (js.get("teams") or {}).items()}
    id2abbr = {str(t.get("id")): (t.get("abbreviation") or "?") for t in (js.get("teams") or {}).values()}
    cat = next((c for c in js.get("categories") or [] if c.get("name") == "averages"), None)
    if not cat:
        return {"seasons": [], "career": None}
    labels = [str(l).upper() for l in cat.get("labels") or []]

    def row(stats):
        r = dict(zip(labels, stats))
        three = r.get("3PT", "")
        tpm_avg = _num(str(three).split("-")[0]) if "-" in str(three) else 0.0
        return {"gp": int(_num(r.get("GP"))), "gs": int(_num(r.get("GS"))), "min": _num(r.get("MIN")),
                "pts": _num(r.get("PTS")), "reb": _num(r.get("REB")), "ast": _num(r.get("AST")),
                "stl": _num(r.get("STL")), "blk": _num(r.get("BLK")), "tov": _num(r.get("TO")),
                "fg%": _num(r.get("FG%")), "3p%": _num(r.get("3P%")), "ft%": _num(r.get("FT%")),
                "3pm": tpm_avg}

    seasons = []
    for st in cat.get("statistics") or []:
        season = st.get("season") or {}
        tid, slug = str(st.get("teamId") or ""), st.get("teamSlug") or ""
        if not tid and "total" in slug.lower():
            continue                       # ligne « Totaux » d'une saison à plusieurs équipes
        seasons.append({"year": season.get("year"), "label": season.get("displayName") or str(season.get("year")),
                        "team": id2abbr.get(tid) or slug2abbr.get(slug, "?"), **row(st.get("stats") or [])})
    career = row(cat.get("totals") or []) if cat.get("totals") else None
    seasons.sort(key=lambda x: (x["year"] or 0))
    return {"seasons": seasons, "career": career}


def load_standings(year, current_year, store_dir=None):
    """Classement final d'une saison (year = année de fin, ex. 2025 pour 2024-25) -> {équipe: ligne}."""
    path = os.path.join(store_dir or DATA_DIR, "historique", f"classement_{year}.json")
    js = _cached_json(path, STANDINGS_URL.format(y=year), None if year < current_year else 6 * 3600)
    out = {}
    for conf in js.get("children") or []:
        cname = "Est" if "East" in (conf.get("name") or conf.get("abbreviation") or "") else "Ouest"
        st = conf.get("standings") or {}
        for e in st.get("entries") or []:
            team = e.get("team") or {}
            vals = {}
            for x in e.get("stats") or []:
                key = x.get("name") or x.get("type")
                if key and key not in vals:
                    vals[key] = x.get("value") if x.get("value") is not None else x.get("displayValue")
                    if key == "clincher":
                        vals[key] = x.get("displayValue") or ""
            out[team.get("abbreviation", "?")] = {
                "year": year, "label": st.get("seasonDisplayName") or f"{year - 1}-{str(year)[2:]}",
                "conf": cname, "name": team.get("displayName", ""),
                "w": int(_num(vals.get("wins"))), "l": int(_num(vals.get("losses"))),
                "pct": _num(vals.get("winPercent")), "seed": int(_num(vals.get("playoffSeed"))),
                "ppg": _num(vals.get("avgPointsFor")), "oppg": _num(vals.get("avgPointsAgainst")),
                "diff": _num(vals.get("differential")), "clincher": str(vals.get("clincher") or "")}
    return out


def team_history(abbr, store_dir=None, n=10):
    cur = season_start(Season._us_today()).year + 1          # ex. 2027 pour 2026-27
    years = list(range(cur - n, cur))
    rows, errors = [], []
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(load_standings, y, cur, store_dir): y for y in years}
        for f in as_completed(futs):
            try:
                r = f.result().get(abbr)
                if r:
                    rows.append(r)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{futs[f]}: {e}")
    rows.sort(key=lambda r: r["year"], reverse=True)
    return {"seasons": rows, "errors": errors}


# --------------------------------------------------------------------------- #
# Blessures (rapport ESPN)
# --------------------------------------------------------------------------- #
INJURIES_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
INJ_STATUS = {  # code, libellé, le joueur est-il retiré des prévisions ?
    "out": ("Absent", True), "doubtful": ("Douteux", True), "questionable": ("Incertain", False),
    "day-to-day": ("Incertain (au jour le jour)", False), "probable": ("Probable", False),
    "suspension": ("Suspendu", True),
}
BODY_FR = {
    "knee": "genou", "ankle": "cheville", "hamstring": "ischio-jambiers", "hip": "hanche", "back": "dos",
    "foot": "pied", "calf": "mollet", "shoulder": "épaule", "wrist": "poignet", "hand": "main",
    "groin": "aine", "achilles": "tendon d'Achille", "illness": "maladie", "concussion": "commotion",
    "toe": "orteil", "thigh": "cuisse", "elbow": "coude", "finger": "doigt", "thumb": "pouce", "neck": "cou",
    "quadriceps": "quadriceps", "quad": "quadriceps", "rest": "repos", "personal": "raisons personnelles",
    "abdomen": "abdomen", "oblique": "oblique", "ribs": "côtes", "rib": "côtes", "face": "visage", "eye": "œil",
    "lower leg": "jambe", "shin": "tibia", "heel": "talon", "chest": "poitrine", "head": "tête", "nose": "nez",
    "jaw": "mâchoire", "pelvis": "bassin", "lumbar": "lombaires", "leg": "jambe", "arm": "bras",
    "lower back": "bas du dos", "upper back": "haut du dos", "low back": "bas du dos", "forearm": "avant-bras",
    "patella": "rotule", "kneecap": "rotule", "glute": "fessier", "adductor": "adducteur", "collarbone": "clavicule",
    "plantar fascia": "aponévrose plantaire", "not injury related": "hors blessure", "suspension": "suspension",
}


def _athlete_id(ath):
    for src in [((ath.get("headshot") or {}).get("href") or "")] + \
               [l.get("href") or "" for l in (ath.get("links") or [])]:
        m = _re.search(r"/(?:full|id)/(\d+)", src)
        if m:
            return m.group(1)
    return ""


def parse_injuries(js):
    out = {}
    for team in js.get("injuries") or []:
        for inj in team.get("injuries") or []:
            ath = inj.get("athlete") or {}
            abbr = (ath.get("team") or {}).get("abbreviation")
            if not abbr:
                continue
            raw = (inj.get("status") or "").strip()
            code = raw.lower()
            if code not in INJ_STATUS:
                fs = (((inj.get("details") or {}).get("fantasyStatus") or {}).get("abbreviation") or "").upper()
                code = {"OUT": "out", "GTD": "day-to-day", "Q": "questionable", "D": "doubtful",
                        "O": "out", "SUSP": "suspension"}.get(fs, "questionable")
            label, removed = INJ_STATUS[code]
            det = inj.get("details") or {}
            body = (det.get("type") or "").strip()
            out.setdefault(abbr, []).append({
                "id": _athlete_id(ath), "name": ath.get("displayName", "?"),
                "pos": (ath.get("position") or {}).get("abbreviation", ""),
                "code": code, "label": label, "removed": removed,
                "body": BODY_FR.get(body.lower(), body.lower()), "detail": fr_injury(det.get("detail") or ""),
                "ret": det.get("returnDate") or "", "comment": inj.get("shortComment") or "",
                "date": inj.get("date") or ""})
    order = list(INJ_STATUS)
    for lst in out.values():
        lst.sort(key=lambda x: (order.index(x["code"]), x["name"]))
    return out


def load_injuries(store_dir=None):
    path = os.path.join(store_dir or DATA_DIR, "blessures.json")
    try:
        data = parse_injuries(http_json(INJURIES_URL, retries=2))
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except OSError:
            pass
        return data, None
    except Exception as e:  # noqa: BLE001
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f), f"blessures : données hors ligne ({e})"
        except (OSError, ValueError):
            return None, f"blessures : {e}"


# --------------------------------------------------------------------------- #
# Statistiques
# --------------------------------------------------------------------------- #
def team_totals_from_box(box, abbr):
    """Totaux d'une équipe dans un match, à partir des joueurs."""
    t = {"fga": 0, "fta": 0, "oreb": 0, "tov": 0, "pts": 0}
    for pl in box.get("players", []):
        if pl["team"] == abbr and pl["played"]:
            for k in t:
                t[k] += pl[k]
    # Les pertes de balle d'équipe ne sont pas attribuées aux joueurs.
    tb = box.get("teams", {}).get(abbr, {})
    tot = tb.get("totalTurnovers", {}).get("value")
    if tot is not None:
        t["tov"] = to_int(tot, t["tov"])
    return t


def possessions(t):
    return t["fga"] - t["oreb"] + t["tov"] + 0.44 * t["fta"]


def player_stats(season):
    agg = {}
    for d, g in season.completed_games():
        box = season.box.get(g["id"])
        if not box:
            continue
        for pl in box["players"]:
            if not pl["played"]:
                continue
            a = agg.setdefault(pl["id"], {"name": pl["name"], "team": pl["team"], "pos": pl["pos"],
                                          "gp": 0, "gs": 0, "last": d,
                                          **{k: 0 for k in ("min", "pts", "reb", "ast", "stl", "blk",
                                                            "tov", "pm", "fgm", "fga", "tpm", "tpa",
                                                            "ftm", "fta", "oreb", "dreb")}})
            a["gp"] += 1
            a["gs"] += 1 if pl["starter"] else 0
            if d >= a["last"]:
                a["team"], a["last"] = pl["team"], d
            for k in ("min", "pts", "reb", "ast", "stl", "blk", "tov", "pm", "fgm", "fga",
                      "tpm", "tpa", "ftm", "fta", "oreb", "dreb"):
                a[k] += pl[k]
    rows = []
    for pid, a in agg.items():
        gp = a["gp"]
        rows.append({
            "id": pid, "name": a["name"], "team": a["team"], "pos": a["pos"], "gp": gp, "gs": a["gs"],
            "min": a["min"] / gp, "pts": a["pts"] / gp, "reb": a["reb"] / gp, "ast": a["ast"] / gp,
            "stl": a["stl"] / gp, "blk": a["blk"] / gp, "tov": a["tov"] / gp, "pm": a["pm"] / gp,
            "fg%": 100 * a["fgm"] / a["fga"] if a["fga"] else 0.0,
            "3p%": 100 * a["tpm"] / a["tpa"] if a["tpa"] else 0.0,
            "ft%": 100 * a["ftm"] / a["fta"] if a["fta"] else 0.0,
            "3pm": a["tpm"] / gp,
            "eval": (a["pts"] + a["reb"] + a["ast"] + a["stl"] + a["blk"]
                     - (a["fga"] - a["fgm"]) - (a["fta"] - a["ftm"]) - a["tov"]) / gp,
        })
    return rows


# --------------------------------------------------------------------------- #
# Modèle de prédiction : Elo (avec marge) + ratings offensifs/défensifs
# --------------------------------------------------------------------------- #
# Saison 2025-26 : écart de points moyen par match (classement final ESPN).
# Sert de point de départ si le classement de la saison passée ne peut pas être téléchargé.
PRIOR_FALLBACK = {2027: {
    "DET": 8.2, "ATL": 2.5, "BOS": 7.7, "PHI": -0.2, "ORL": 0.6, "TOR": 2.8, "CLE": 4.1, "NY": 6.4,
    "MIA": 2.4, "CHA": 4.8, "WSH": -12.0, "IND": -8.0, "BKN": -10.0, "CHI": -5.2, "MIL": -6.2,
    "POR": -0.3, "PHX": 1.5, "MIN": 3.4, "HOU": 5.2, "DEN": 5.2, "GS": -0.6, "LAC": 1.2, "SAC": -10.0,
    "UTAH": -8.4, "MEM": -6.0, "NO": -4.5, "DAL": -5.5, "OKC": 11.1, "SA": 8.3, "LAL": 1.7}}


PRIOR_SOURCE = ""


def load_prior(store_dir=None):
    """Écart moyen par équipe la saison passée (point de départ du modèle)."""
    global PRIOR_SOURCE
    cur = season_start(Season._us_today()).year + 1
    try:
        rows = load_standings(cur - 1, cur, store_dir)
        prior = {a: r["diff"] for a, r in rows.items() if r["w"] + r["l"] > 0}
        if len(prior) >= 25:
            PRIOR_SOURCE = "classement ESPN de la saison passée"
            return prior
    except Exception:  # noqa: BLE001
        pass
    fb = PRIOR_FALLBACK.get(cur, {})
    PRIOR_SOURCE = "valeurs intégrées à l'appli" if fb else "indisponible (départ à égalité)"
    return fb


def gmsc(p):
    """Game Score de Hollinger : valeur d'un match en points."""
    return (p["pts"] + 0.4 * p["fgm"] - 0.7 * p["fga"] - 0.4 * (p["fta"] - p["ftm"]) + 0.7 * p["oreb"]
            + 0.3 * p["dreb"] + p["stl"] + 0.7 * p["ast"] + 0.7 * p["blk"] - 0.4 * p["pf"] - p["tov"])


class Model:
    """Modèle v2 — réglé et validé sur les matchs de la saison 2026-27
    (réglage sur la 1re moitié, vérification sur la 2e moitié).

    marge prévue = 60 % Elo (avec écart de points) + 40 % net rating (pts/100 possessions)
      - point de départ : écart de la saison passée, ramené à 60 % vers la moyenne
      - net rating = 80 % saison + 20 % forme récente (moyenne pondérée, demi-vie 10 matchs)
      - avantage du terrain 1,6 pt, fatigue (2 soirs de suite) 0,75 pt
      - effectif disponible (absents / retours), poids faible car l'effet mesuré est faible
    """
    P = dict(K=28.0, HCA_PTS=1.6, ELO_PER_PT=28.0, SD=12.75, W_ELO=0.6,
             PRIOR_REG=0.6, PRIOR_GP=10.0, W_FORM=0.2, FORM_HL=10.0,
             B2B=0.75, LINEUP_C=0.1, REPL=0.22)
    LEAGUE_ORTG = 114.0
    LEAGUE_PACE = 99.0

    def __init__(self, prior=None):
        self.prior = prior or {}
        self.elo = {}
        self.t = {}
        self.pl = {}            # joueur -> {team, name, games: [(date, min, gmsc, team)]}
        self.log = []

    # ---------- équipes ----------
    def _team(self, a):
        if a not in self.t:
            self.t[a] = {"gp": 0, "w": 0, "l": 0, "pf": 0, "pa": 0, "games": [], "dates": [],
                         "home_w": 0, "home_l": 0, "away_w": 0, "away_l": 0, "results": [], "last_date": None}
            if a in self.prior:
                self.elo.setdefault(a, 1500.0 + self.prior[a] * self.P["PRIOR_REG"] * self.P["ELO_PER_PT"])
        return self.t[a]

    def ratings(self, a):
        t = self._team(a)
        g = [x for x in t["games"] if x["poss"] > 50]
        if not g:
            if t["gp"]:
                return {"ortg": 100 * t["pf"] / t["gp"] / self.LEAGUE_PACE,
                        "drtg": 100 * t["pa"] / t["gp"] / self.LEAGUE_PACE, "pace": self.LEAGUE_PACE}
            return {"ortg": self.LEAGUE_ORTG, "drtg": self.LEAGUE_ORTG, "pace": self.LEAGUE_PACE}
        poss = sum(x["poss"] for x in g)
        return {"ortg": 100 * sum(x["pf"] for x in g) / poss, "drtg": 100 * sum(x["pa"] for x in g) / poss,
                "pace": poss / len(g)}

    def net_est(self, a):
        """Net rating estimé : saison + forme récente, mélangé avec la saison passée tant que peu de matchs."""
        P = self.P
        t = self._team(a)
        g = [x for x in t["games"] if x["poss"] > 50]
        prior = self.prior.get(a, 0.0) * P["PRIOR_REG"]
        if not g:
            return prior, 0
        poss = sum(x["poss"] for x in g)
        season = 100 * (sum(x["pf"] for x in g) - sum(x["pa"] for x in g)) / poss
        num = den = 0.0
        for i, x in enumerate(reversed(g)):
            w = 0.5 ** (i / P["FORM_HL"])
            num += w * 100 * (x["pf"] - x["pa"]) / x["poss"]
            den += w
        net = (1 - P["W_FORM"]) * season + P["W_FORM"] * num / den
        n = len(g)
        return (n * net + P["PRIOR_GP"] * prior) / (n + P["PRIOR_GP"]), n

    # ---------- effectif disponible ----------
    def roster_ids(self, team):
        return {pid for pid, info in self.pl.items() if info["team"] == team}

    def lineup_value(self, team, avail=None):
        """Points gagnés/perdus selon l'effectif disponible ce soir par rapport à l'effectif habituel récent."""
        if avail is None:
            return 0.0, []
        dates = self._team(team)["dates"]
        if len(dates) < 3:
            return 0.0, []
        last10 = dates[-10:]
        s10 = set(last10)
        repl = self.P["REPL"]
        adj, missing = 0.0, []
        for pid, info in self.pl.items():
            if info["team"] != team:
                continue
            gs = [x for x in info["games"] if x[3] == team]
            if len(gs) < 2:
                continue
            tot_min = sum(x[1] for x in gs)
            if tot_min <= 0:
                continue
            rate = (sum(x[2] for x in gs) + repl * 120) / (tot_min + 120)
            min_play = tot_min / len(gs)
            if min_play < 10:
                continue
            recent = {x[0]: x[1] for x in gs if x[0] in s10}
            typ = sum(recent.get(d, 0) for d in last10) / len(last10)
            now = min_play if pid in avail else 0.0
            adj += (now - typ) * (rate - repl)
            if pid not in avail and typ >= 15:
                missing.append((typ * (rate - repl), info["name"]))
        missing.sort(reverse=True)
        return adj, [n for _, n in missing]

    def avail_from_injuries(self, team, injuries):
        """Joueurs disponibles d'après le rapport des blessures (None si rapport indisponible)."""
        if injuries is None:
            return None
        out_ids, out_names = set(), set()
        for i in injuries.get(team, []):
            if i.get("removed"):
                if i.get("id"):
                    out_ids.add(i["id"])
                out_names.add(i.get("name", "").lower())
        return {pid for pid in self.roster_ids(team)
                if pid not in out_ids and self.pl[pid]["name"].lower() not in out_names}

    # ---------- prédiction ----------
    def predict(self, home, away, date=None, avail_home=None, avail_away=None):
        P = self.P
        th, ta = self._team(home), self._team(away)
        eh, ea = self.elo.get(home, 1500.0), self.elo.get(away, 1500.0)
        hca_elo = P["HCA_PTS"] * P["ELO_PER_PT"]
        margin_elo = (eh + hca_elo - ea) / P["ELO_PER_PT"]
        nh, gh = self.net_est(home)
        na, ga = self.net_est(away)
        rh, ra = self.ratings(home), self.ratings(away)
        pace = (rh["pace"] + ra["pace"]) / 2
        margin_net = (nh - na) * pace / 100 + P["HCA_PTS"]
        margin = P["W_ELO"] * margin_elo + (1 - P["W_ELO"]) * margin_net
        notes = []
        if date is not None:
            for team, t, sgn in ((home, th, -1), (away, ta, 1)):
                if t["dates"] and (date - t["dates"][-1]).days == 1:
                    margin += sgn * P["B2B"]
                    notes.append(f"{team} joue 2 soirs de suite")
        vh, mh = self.lineup_value(home, avail_home)
        va, ma = self.lineup_value(away, avail_away)
        margin += P["LINEUP_C"] * (vh - va)
        for team, miss in ((home, mh), (away, ma)):
            if miss:
                notes.append(f"{team} sans " + ", ".join(n.split(" ", 1)[-1] for n in miss[:3]))
        p_home = 0.5 * (1 + math.erf(margin / (P["SD"] * math.sqrt(2))))
        # score attendu : attaque de l'un face à la défense de l'autre (lissé vers la moyenne)
        lg = self.LEAGUE_ORTG
        wh, wa = gh / (gh + 10.0), ga / (ga + 10.0)
        oh = (rh["ortg"] * wh + lg * (1 - wh) + ra["drtg"] * wa + lg * (1 - wa)) / 2
        oa = (ra["ortg"] * wa + lg * (1 - wa) + rh["drtg"] * wh + lg * (1 - wh)) / 2
        total = (oh + oa) * pace / 100
        return {"p_home": p_home, "margin": margin, "pts_home": total / 2 + margin / 2,
                "pts_away": total / 2 - margin / 2, "elo_home": eh, "elo_away": ea, "notes": notes,
                "lineup": {"home": round(P["LINEUP_C"] * vh, 1), "away": round(P["LINEUP_C"] * va, 1)}}

    # ---------- mise à jour ----------
    def update(self, d, g, box=None):
        P = self.P
        h, a = g["home"]["abbr"], g["away"]["abbr"]
        sh, sa = g["home"]["score"], g["away"]["score"]
        th, ta = self._team(h), self._team(a)
        ah = aa = None
        if box:
            ah = {p["id"] for p in box["players"] if p["team"] == h and p["played"]}
            aa = {p["id"] for p in box["players"] if p["team"] == a and p["played"]}
        pred = self.predict(h, a, d, ah, aa)
        self.log.append({"date": d, "id": g["id"], "sh": sh, "sa": sa, "pts_home": pred["pts_home"],
                         "pts_away": pred["pts_away"], "home": h, "away": a, "p_home": pred["p_home"],
                         "home_won": sh > sa, "min_gp": min(th["gp"], ta["gp"]),
                         "pred_margin": pred["margin"], "real_margin": sh - sa})
        # Elo (formule type FiveThirtyEight)
        eh, ea = self.elo.get(h, 1500.0), self.elo.get(a, 1500.0)
        diff = eh + P["HCA_PTS"] * P["ELO_PER_PT"] - ea
        exp_h = 1 / (1 + 10 ** (-diff / 400))
        mov = sh - sa
        win_diff = diff if mov > 0 else -diff
        mult = ((abs(mov) + 3) ** 0.8) / (7.5 + 0.006 * win_diff)
        delta = P["K"] * mult * ((1.0 if mov > 0 else 0.0) - exp_h)
        self.elo[h], self.elo[a] = eh + delta, ea - delta
        poss = {}
        if box:
            for team in (h, a):
                tt = team_totals_from_box(box, team)
                poss[team] = possessions(tt)
        game_poss = (poss.get(h, 0) + poss.get(a, 0)) / 2 if poss else 0
        for team, me, opp, pf, pa, home in ((h, th, a, sh, sa, True), (a, ta, h, sa, sh, False)):
            me["gp"] += 1
            me["pf"] += pf
            me["pa"] += pa
            won = pf > pa
            me["w" if won else "l"] += 1
            me[("home_" if home else "away_") + ("w" if won else "l")] += 1
            me["results"].append("V" if won else "D")
            me["games"].append({"date": d, "pf": pf, "pa": pa, "poss": game_poss, "opp": opp})
            me["dates"].append(d)
            me["last_date"] = d
        if box:
            for p in box["players"]:
                if p["team"] not in (h, a):
                    continue
                info = self.pl.setdefault(p["id"], {"team": p["team"], "name": p["name"], "games": []})
                info["team"], info["name"] = p["team"], p["name"]
                if p["played"] and p["min"] > 0:
                    info["games"].append((d, p["min"], gmsc(p), p["team"]))

    def accuracy(self, min_gp=3):
        rel = [x for x in self.log if x["min_gp"] >= min_gp]
        if not rel:
            return None, 0, None
        ok = sum(1 for x in rel if (x["p_home"] >= 0.5) == x["home_won"])
        mae = sum(abs(x["pred_margin"] - x["real_margin"]) for x in rel) / len(rel)
        return ok / len(rel), len(rel), mae


# --------------------------------------------------------------------------- #
# Prévisions individuelles (stat lines)
# --------------------------------------------------------------------------- #
PROP_KEYS = ("pts", "reb", "ast", "tpm", "stl", "blk", "tov")


class PlayerProjector:
    """Projette la stat line de chaque joueur pour un match à venir.

    minutes probables (60 % forme récente / 40 % saison)
    x production par minute (60 % saison / 40 % 10 derniers matchs)
    x ajustement adverse (ce que l'adversaire concède par rapport à la moyenne)
    puis recalage des points sur le score prédit de l'équipe.
    """

    def __init__(self):
        self.logs = {}          # id joueur -> liste de matchs
        self.info = {}          # id joueur -> nom, poste
        self.team_dates = {}    # équipe -> dates de ses matchs
        self.allowed = {}       # équipe -> stats concédées (somme)
        self.league = {k: 0.0 for k in PROP_KEYS}
        self.league_gp = 0
        self.err = {"n": 0, "pts": 0.0, "reb": 0.0, "ast": 0.0, "in_range": 0}
        self.hist = {}          # id match -> prévisions des principaux joueurs vs réalité

    def add_game(self, d, g, box):
        h, a = g["home"]["abbr"], g["away"]["abbr"]
        sums = {h: {k: 0 for k in PROP_KEYS}, a: {k: 0 for k in PROP_KEYS}}
        for p in box.get("players", []):
            if p["team"] not in sums:
                continue
            opp = a if p["team"] == h else h
            if p["played"]:
                for k in PROP_KEYS:
                    sums[p["team"]][k] += p[k]
            self.info[p["id"]] = {"name": p["name"], "pos": p["pos"]}
            self.logs.setdefault(p["id"], []).append({
                "date": d, "team": p["team"], "opp": opp, "played": p["played"], "reason": p["reason"],
                "min": p["min"], **{k: p[k] for k in PROP_KEYS}})
        for team, opp in ((h, a), (a, h)):
            self.team_dates.setdefault(team, []).append(d)
            al = self.allowed.setdefault(opp, {"gp": 0, **{k: 0.0 for k in PROP_KEYS}})
            al["gp"] += 1
            for k in PROP_KEYS:
                al[k] += sums[team][k]
                self.league[k] += sums[team][k]
            self.league_gp += 1

    def _opp_factor(self, opp, k):
        al = self.allowed.get(opp)
        if not al or not al["gp"] or not self.league_gp or not self.league[k]:
            return 1.0
        f = (al[k] / al["gp"]) / (self.league[k] / self.league_gp)
        w = al["gp"] / (al["gp"] + 8.0)
        return max(0.85, min(1.15, 1 + (f - 1) * w))

    def _inj_map(self, team, injuries):
        """id joueur -> info blessure (correspondance par id, sinon par nom)."""
        if injuries is None:
            return None
        lst = injuries.get(team, [])
        by_id = {i["id"]: i for i in lst if i["id"]}
        by_name = {i["name"].lower(): i for i in lst}
        res = {}
        for pid, inf in self.info.items():
            hit = by_id.get(pid) or by_name.get(inf["name"].lower())
            if hit:
                res[pid] = hit
        return res

    def project(self, team, opp, team_pts=None, margin=0.0, injuries=None):
        """injuries : rapport complet {équipe: [...]} ou None si indisponible."""
        dates = self.team_dates.get(team, [])
        if not dates:
            return []
        inj = self._inj_map(team, injuries)
        last5 = set(dates[-5:])
        last12 = set(dates[-12:])
        last_game = dates[-1]
        out = []
        for pid, logs in self.logs.items():
            if logs[-1]["team"] != team:
                continue                      # joueur transféré ailleurs
            played = [l for l in logs if l["played"] and l["team"] == team] or [l for l in logs if l["played"]]
            if len(played) < 2:
                continue
            i = inj.get(pid) if inj else None
            back = 0
            if not any(l["date"] in last5 for l in played) and not (i and i["removed"]):
                # absent récemment mais plus sur la liste des blessés : il revient
                if inj is not None and any(l["date"] in last12 for l in played):
                    back = sum(1 for d in dates if d > played[-1]["date"])
                else:
                    continue                  # hors rotation depuis longtemps
            tot_min = sum(l["min"] for l in played)
            if tot_min <= 0:
                continue
            season_min = tot_min / len(played)
            recent = played[-5:]
            minutes = 0.6 * sum(l["min"] for l in recent) / len(recent) + 0.4 * season_min
            if minutes < 10:
                continue
            removed, note, warn = False, "", ""
            last_log = logs[-1]
            missed_last = last_log["date"] == last_game and not last_log["played"]
            if i:
                note = i["label"] + (f" ({i['body']})" if i["body"] else "")
                removed = i["removed"]
                warn = "" if removed else note
            elif missed_last and inj is None:
                note = warn = "Absent au dernier match" + (f" ({last_log['reason'].lower()})" if last_log["reason"] else "")
                removed = True
            elif back:
                warn = f"De retour après {back} match{'s' if back > 1 else ''} d'absence"
                minutes *= 0.85               # minutes souvent limitées au retour
            elif missed_last:
                warn = "Absent au dernier match, annoncé disponible"
            if abs(margin) > 12:
                minutes *= 0.95                # risque de match plié
            last10 = played[-10:]
            m10 = sum(l["min"] for l in last10) or 1
            proj = {}
            for k in PROP_KEYS:
                rate = 0.6 * sum(l[k] for l in played) / tot_min + 0.4 * sum(l[k] for l in last10) / m10
                proj[k] = rate * minutes * self._opp_factor(opp, k)
            pts_games = [l["pts"] for l in played[-15:]]
            mean = sum(pts_games) / len(pts_games)
            sd = max(3.0, (sum((x - mean) ** 2 for x in pts_games) / len(pts_games)) ** 0.5)
            out.append({"id": pid, "name": self.info[pid]["name"], "pos": self.info[pid]["pos"],
                        "min": minutes, "sd": sd, "note": note if removed else warn, "out": removed, "back": back,
                        "played_recent": any(l["date"] in last5 for l in played), **proj})

        healthy = [p for p in out if not p["out"]]
        freed = sum(p["min"] for p in out if p["out"] and p["played_recent"])
        tot_min = sum(p["min"] for p in healthy)
        if tot_min > 0:
            target = min(240.0, tot_min + freed) if tot_min < 240 else 240.0
            f = max(0.0, min(1.25, target / tot_min))
            if abs(f - 1) > 1e-6:
                for p in healthy:
                    newm = min(40.0, p["min"] * f)
                    g = newm / p["min"]
                    p["min"] = newm
                    for k in PROP_KEYS:
                        p[k] *= g
            tot_min = sum(p["min"] for p in healthy)
        if team_pts and healthy:
            share = sum(p["pts"] for p in healthy)
            target = team_pts * min(1.0, tot_min / 240) * 0.97
            if share > 0:
                f = max(0.85, min(1.15, target / share))
                for p in healthy:
                    p["pts"] *= f
        for p in out:
            p["lo"] = max(0.0, p["pts"] - 1.2 * p["sd"])
            p["hi"] = p["pts"] + 1.2 * p["sd"]
            p["pra"] = p["pts"] + p["reb"] + p["ast"]
        out.sort(key=lambda p: (p["out"], -p["pts"]))
        return out

    def injury_impact(self, team, injuries):
        """Points de marge perdus à cause des absents (0 si rien de notable)."""
        inj = self._inj_map(team, injuries)
        if not inj:
            return 0.0, []
        dates = self.team_dates.get(team, [])[-10:]
        total, names = 0.0, []
        for pid, i in inj.items():
            if not i["removed"]:
                continue
            logs = [l for l in self.logs.get(pid, []) if l["team"] == team]
            played = [l for l in logs if l["played"]]
            if not played or not dates:
                continue
            n = len(played)
            val = sum(l["pts"] + 0.7 * l["reb"] + l["ast"] + 1.5 * (l["stl"] + l["blk"]) - l["tov"] for l in played) / n
            share = sum(1 for l in played if l["date"] in set(dates)) / len(dates)
            imp = max(0.0, val - 10) * 0.2 * share * (0.75 if i["code"] == "doubtful" else 1.0)
            if imp >= 0.5:
                total += imp
                names.append((imp, i["name"]))
        names.sort(reverse=True)
        return min(10.0, total), [n for _, n in names]

    def score(self, proj, box, team, game_id=None):
        """Compare les prévisions faites avant le match à la réalité."""
        real = {p["id"]: p for p in box.get("players", []) if p["team"] == team and p["played"]}
        if game_id:
            keep = []
            for p in [x for x in proj if not x.get("out")][:4]:
                r = real.get(p["id"])
                if r and r["min"] >= 10:
                    keep.append({"id": p["id"], "name": p["name"], "team": team,
                                 "pts": round(p["pts"], 1), "reb": round(p["reb"], 1), "ast": round(p["ast"], 1),
                                 "lo": round(p["lo"]), "hi": round(p["hi"]),
                                 "rpts": r["pts"], "rreb": r["reb"], "rast": r["ast"],
                                 "ok": round(p["lo"]) <= r["pts"] <= round(p["hi"])})
            self.hist.setdefault(game_id, []).extend(keep)
        for p in proj:
            r = real.get(p["id"])
            if p.get("out") or p["note"] or not r or r["min"] < 10:
                continue
            e = self.err
            e["n"] += 1
            e["pts"] += abs(p["pts"] - r["pts"])
            e["reb"] += abs(p["reb"] - r["reb"])
            e["ast"] += abs(p["ast"] - r["ast"])
            e["in_range"] += 1 if p["lo"] <= r["pts"] <= p["hi"] else 0

    def accuracy(self):
        e = self.err
        if not e["n"]:
            return None
        return {"n": e["n"], "pts": e["pts"] / e["n"], "reb": e["reb"] / e["n"],
                "ast": e["ast"] / e["n"], "in_range": e["in_range"] / e["n"]}


def build_model(season, prior=None):
    m = Model(prior if prior is not None else getattr(season, "prior", None))
    m.players = PlayerProjector()
    for d, g in season.completed_games():
        box = season.box.get(g["id"])
        if box:
            h, a = g["home"]["abbr"], g["away"]["abbr"]
            pr = m.predict(h, a, d)
            if m.players.league_gp >= 60:      # on ne note qu'après quelques semaines
                m.players.score(m.players.project(h, a, pr["pts_home"], pr["margin"]), box, h, g["id"])
                m.players.score(m.players.project(a, h, pr["pts_away"], -pr["margin"]), box, a, g["id"])
        m.update(d, g, box)
        if box:
            m.players.add_game(d, g, box)
    return m


def standings(season, model):
    names = season.team_names()
    rows = []
    for abbr, t in model.t.items():
        gp = t["gp"]
        if not gp:
            continue
        r = model.ratings(abbr)
        res = t["results"]
        streak_kind, streak_n = (res[-1], 0) if res else ("", 0)
        for x in reversed(res):
            if x == streak_kind:
                streak_n += 1
            else:
                break
        last10 = res[-10:]
        rows.append({
            "abbr": abbr, "name": names.get(abbr, abbr),
            "conf": "Est" if abbr in EAST else "Ouest" if abbr in WEST else "?",
            "w": t["w"], "l": t["l"], "pct": t["w"] / gp,
            "home": f"{t['home_w']}-{t['home_l']}", "away": f"{t['away_w']}-{t['away_l']}",
            "ppg": t["pf"] / gp, "oppg": t["pa"] / gp, "diff": (t["pf"] - t["pa"]) / gp,
            "ortg": r["ortg"], "drtg": r["drtg"], "net": r["ortg"] - r["drtg"], "pace": r["pace"],
            "elo": model.elo.get(abbr, 1500.0),
            "l10": f"{last10.count('V')}-{last10.count('D')}",
            "streak": f"{streak_kind}{streak_n}" if streak_n else "",
        })
    return rows


def night_summary(season, d):
    """Texte récapitulatif d'une nuit."""
    games = season.days.get(d, [])
    lines = [fr_night(d).upper(), ""]
    finals = [g for g in games if g["completed"]]
    if not games:
        return "Aucun match."
    lines.append(f"{len(games)} match(s) au programme, {len(finals)} terminé(s).")
    lines.append("")
    perfs = []
    for g in games:
        h, a = g["home"], g["away"]
        if g["state"] == "pre":
            lines.append(f"• {a['name']} @ {h['name']} — {g['detail']}")
            continue
        win, los = (h, a) if (h["score"] or 0) > (a["score"] or 0) else (a, h)
        status = "" if g["completed"] else f"  [{g['detail']}]"
        lines.append(f"• {win['name']} {win['score']} – {los['score']} {los['name']}"
                     f"{'  (à domicile)' if win is h else '  (à l’extérieur)'}{status}")
        box = season.box.get(g["id"])
        if box:
            pl = [p for p in box["players"] if p["played"]]
            for team in (win["abbr"], los["abbr"]):
                tp = [p for p in pl if p["team"] == team]
                if tp:
                    best = max(tp, key=lambda p: p["pts"])
                    lines.append(f"     {team} : {best['name']} {best['pts']} pts, "
                                 f"{best['reb']} reb, {best['ast']} pd")
            perfs.extend(pl)
    if finals:
        lines.append("")
        big = max(finals, key=lambda g: abs(g["home"]["score"] - g["away"]["score"]))
        close = min(finals, key=lambda g: abs(g["home"]["score"] - g["away"]["score"]))
        lines.append(f"Plus large écart : {big['away']['abbr']} {big['away']['score']} – "
                     f"{big['home']['score']} {big['home']['abbr']}")
        lines.append(f"Match le plus serré : {close['away']['abbr']} {close['away']['score']} – "
                     f"{close['home']['score']} {close['home']['abbr']}")
    if perfs:
        lines.append("")
        lines.append("TOP PERFORMANCES DE LA NUIT")
        for p in sorted(perfs, key=lambda p: (p["pts"] + p["reb"] + p["ast"]), reverse=True)[:6]:
            extra = []
            cats = sum(1 for v in (p["pts"], p["reb"], p["ast"], p["stl"], p["blk"]) if v >= 10)
            if cats >= 3:
                extra.append("triple-double")
            elif cats == 2:
                extra.append("double-double")
            lines.append(f"  {p['name']} ({p['team']}) : {p['pts']} pts, {p['reb']} reb, {p['ast']} pd, "
                         f"{p['fgm']}/{p['fga']} aux tirs" + (f" — {', '.join(extra)}" if extra else ""))
    return "\n".join(lines)
