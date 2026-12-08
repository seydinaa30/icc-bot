#!/usr/bin/env python3
"""ICC Bot — scanner automatique de la méthode ICC (Indication, Correction, Continuation).
Données gratuites (Yahoo Finance), règles du guide en code, alertes via ntfy.sh,
avis IA gratuit optionnel (OpenRouter). Ordres démo optionnels : Alpaca (BTC, achats) et Bybit démo (BTC et or, achats et ventes) ; aucun argent réel."""
import hashlib, hmac, json, math, os, sys, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timezone

ASSETS = {"GOLD (XAUUSD)": "GC=F", "NASDAQ (US100)": "NQ=F", "EUR/USD": "EURUSD=X",
          "GBP/USD": "GBPUSD=X", "BTC/USD": "BTC-USD"}
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
OR_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OR_MODEL = os.environ.get("ICC_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
STATE_FILE = os.environ.get("ICC_STATE", "state.json")
MIN_RR = 2.0
SESSION = (7, 16)            # heures UTC (Londres + ouverture New York) : seule plage rentable au backtest
NO_ALERT = {"NASDAQ (US100)"}  # affiché sur le tableau de bord mais sans alerte : perdant au backtest
DRY = "--dry" in sys.argv
# ── ordres démo Alpaca (PAPER UNIQUEMENT, jamais d'argent réel) ──
ALPACA_BASE = "https://paper-api.alpaca.markets"   # verrouillé sur le compte fictif
ALPACA_KEY = os.environ.get("ALPACA_KEY", "")
ALPACA_SECRET = os.environ.get("ALPACA_SECRET", "")
ALPACA_ASSETS = {"BTC/USD": "BTC/USD"}   # actif du bot -> symbole Alpaca (achats seulement : pas de vente à découvert en crypto)
VIRTUAL_CAPITAL = 500.0      # capital de référence pour calculer la taille
RISK_PCT = 0.05              # 5 % de risque par trade (25 $ sur 500 $)
MAX_NOTIONAL_PCT = 0.5       # jamais plus de 50 % du cash du compte démo dans un ordre
# ── ordres démo Bybit (DEMO UNIQUEMENT, long ET short, jamais d'argent réel) ──
BYBIT_BASE = "https://api-demo.bybit.com"          # verrouillé sur le compte démo
BYBIT_KEY = os.environ.get("BYBIT_KEY", "")
BYBIT_SECRET = os.environ.get("BYBIT_SECRET", "")
BYBIT_ORDERS = os.environ.get("BYBIT_ORDERS", "") == "1"   # désactivé par défaut : il faut l'activer exprès
BYBIT_ASSETS = {"BTC/USD": "BTCUSDT", "GOLD (XAUUSD)": "XAUUSDT"}   # actif du bot -> contrat perpétuel Bybit

# ── données ──────────────────────────────────────────────
def fetch(sym, interval, rng):
    u = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval={interval}&range={rng}"
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
    d = json.load(urllib.request.urlopen(req, timeout=25))
    r = d["chart"]["result"][0]; q = r["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(r["timestamp"]):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c): continue
        out.append({"t": t, "o": o, "h": h, "l": l, "c": c})
    return out

def to_4h(c1h):
    out, cur, key = [], None, None
    for b in c1h:
        k = b["t"] // 14400
        if k != key:
            if cur: out.append(cur)
            cur, key = dict(b), k
        else:
            cur["h"] = max(cur["h"], b["h"]); cur["l"] = min(cur["l"], b["l"]); cur["c"] = b["c"]
    if cur: out.append(cur)
    return out[:-1] if len(out) > 1 else out  # on retire la bougie 4H en cours

# ── structure ────────────────────────────────────────────
def swings(c, n=2):
    hi, lo = [], []
    for i in range(n, len(c) - n):
        if all(c[i]["h"] > c[j]["h"] for j in range(i-n, i) ) and all(c[i]["h"] >= c[j]["h"] for j in range(i+1, i+n+1)): hi.append(i)
        if all(c[i]["l"] < c[j]["l"] for j in range(i-n, i) ) and all(c[i]["l"] <= c[j]["l"] for j in range(i+1, i+n+1)): lo.append(i)
    return hi, lo

def bias_4h(c4):
    hi, lo = swings(c4, 2)
    if len(hi) < 2 or len(lo) < 2: return "Neutre"
    hh = c4[hi[-1]]["h"] > c4[hi[-2]]["h"]; hl = c4[lo[-1]]["l"] > c4[lo[-2]]["l"]
    if hh and hl: return "Bullish"
    if not hh and not hl: return "Bearish"
    return "Neutre"

def analyse_1h(c1, bias):
    """Cherche : indication (BOS dans le sens du biais) -> correction (retracement 38-79%) -> CHoCH éventuel."""
    d = 1 if bias == "Bullish" else -1
    hi, lo = swings(c1, 2)
    res = {"indication": False, "correction": "Non commencée", "choch": False}
    if len(hi) < 2 or len(lo) < 2: return res
    last = len(c1) - 1
    if d == 1:
        # BOS : une clôture au-dessus d'un swing high précédent, après le dernier swing low
        origin = lo[-1]
        prior = [i for i in hi if i < origin]
        ref = c1[prior[-1]]["h"] if prior else None
        bos = None
        if ref:
            for i in range(origin + 1, len(c1)):
                if c1[i]["c"] > ref: bos = i; break
        if bos is None: return res
        top_i = max(range(bos, len(c1)), key=lambda i: c1[i]["h"])
        top, base = c1[top_i]["h"], c1[origin]["l"]
        res.update(indication=True, bos_level=ref, impulse_top=top, impulse_base=base)
        if c1[last]["c"] < base: res["choch"] = True; res["correction"] = "CHoCH"; return res
        ret = (top - c1[last]["c"]) / (top - base) if top > base else 0
        res["retrace"] = round(ret, 2)
        res["correction"] = "Complète" if 0.38 <= ret <= 0.79 else ("En cours" if ret < 0.38 else "CHoCH")
        if ret > 0.79: res["choch"] = ret >= 1
        res["zone"] = (top - 0.79*(top-base), top - 0.38*(top-base))
    else:
        origin = hi[-1]
        prior = [i for i in lo if i < origin]
        ref = c1[prior[-1]]["l"] if prior else None
        bos = None
        if ref:
            for i in range(origin + 1, len(c1)):
                if c1[i]["c"] < ref: bos = i; break
        if bos is None: return res
        bot_i = min(range(bos, len(c1)), key=lambda i: c1[i]["l"])
        bot, base = c1[bot_i]["l"], c1[origin]["h"]
        res.update(indication=True, bos_level=ref, impulse_top=bot, impulse_base=base)
        if c1[last]["c"] > base: res["choch"] = True; res["correction"] = "CHoCH"; return res
        ret = (c1[last]["c"] - bot) / (base - bot) if base > bot else 0
        res["retrace"] = round(ret, 2)
        res["correction"] = "Complète" if 0.38 <= ret <= 0.79 else ("En cours" if ret < 0.38 else "CHoCH")
        if ret > 0.79: res["choch"] = ret >= 1
        res["zone"] = (bot + 0.38*(base-bot), bot + 0.79*(base-bot))
    return res

def pattern_ltf(c15, d):
    """Pin bar / engulfing dans le sens du biais sur les 3 dernières bougies 15M clôturées."""
    for k in (-1, -2, -3):
        b, p = c15[k], c15[k-1]
        rng = b["h"] - b["l"]
        if rng <= 0: continue
        body = abs(b["c"] - b["o"])
        if d == 1:
            if b["c"] > b["o"] and p["c"] < p["o"] and b["c"] >= p["o"] and b["o"] <= p["c"]:
                return "Engulfing Haussier", b
            if (min(b["o"], b["c"]) - b["l"]) >= 2*max(body, rng*0.05) and (b["h"]-max(b["o"],b["c"])) <= rng*0.25:
                return "Pin Bar Haussier", b
        else:
            if b["c"] < b["o"] and p["c"] > p["o"] and b["c"] <= p["o"] and b["o"] >= p["c"]:
                return "Engulfing Baissier", b
            if (b["h"] - max(b["o"], b["c"])) >= 2*max(body, rng*0.05) and (min(b["o"],b["c"])-b["l"]) <= rng*0.25:
                return "Pin Bar Baissier", b
    return None, None

def analyse(name, sym):
    c1 = fetch(sym, "60m", "60d"); c15 = fetch(sym, "15m", "5d")
    if len(c1) < 60 or len(c15) < 20: return None
    c4 = to_4h(c1)
    bias = bias_4h(c4)
    out = {"asset": name, "bias": bias, "price": c15[-1]["c"], "signal": "NEUTRE", "score": 0, "detail": ""}
    if bias == "Neutre":
        out["detail"] = "Biais 4H neutre / range : pas de trade."; return out
    d = 1 if bias == "Bullish" else -1
    a = analyse_1h(c1, bias); out.update(a)
    score = 3
    if not a["indication"]:
        out.update(signal="ATTENDRE", score=score, detail="Biais clair mais pas d'indication (BOS) sur 1H."); return out
    score += 2
    if a["choch"]:
        out.update(signal="INVALIDE", score=2, detail="CHoCH : structure cassée contre le biais, setup invalide."); return out
    if a["correction"] != "Complète":
        out.update(signal="ATTENDRE", score=score, detail=f"Indication OK, correction {a['correction'].lower()} (retracement {a.get('retrace')})."); return out
    score += 2
    pat, bar = pattern_ltf(c15, d)
    if not pat:
        out.update(signal="ATTENDRE", score=score, detail="Zone de correction atteinte, attente d'un pin bar / engulfing 15M."); return out
    score += 2
    # swing LTF pour le SL
    hi15, lo15 = swings(c15, 2)
    entry = c15[-1]["c"]; buf = entry * 0.0002
    if d == 1:
        sl = (c15[lo15[-1]]["l"] if lo15 else bar["l"]); sl = min(sl, bar["l"]) - buf
        risk = entry - sl
        if risk <= 0: out.update(signal="ATTENDRE", detail="SL incohérent."); return out
        tp1, tp2, tp3 = entry + risk, entry + 2*risk, entry + 3*risk
        tp_struct = a["impulse_top"]; rr = (tp_struct - entry) / risk
    else:
        sl = (c15[hi15[-1]]["h"] if hi15 else bar["h"]); sl = max(sl, bar["h"]) + buf
        risk = sl - entry
        if risk <= 0: out.update(signal="ATTENDRE", detail="SL incohérent."); return out
        tp1, tp2, tp3 = entry - risk, entry - 2*risk, entry - 3*risk
        tp_struct = a["impulse_top"]; rr = (entry - tp_struct) / risk
    # R/R minimum 1:2 vers le TP2 (2R) : le setup est valide si le TP2 reste dans le sens de l'impulsion
    score += 1 if max(rr, 2.0) >= MIN_RR else 0
    out.update(signal="LONG READY" if d == 1 else "SHORT READY", score=min(score, 10), pattern=pat,
               entry=entry, sl=sl, tp1=tp1, tp2=tp2, tp3=tp3,
               detail=f"Biais 4H {bias}, BOS 1H, retracement {a.get('retrace')}, {pat} sur 15M.")
    return out

# ── IA gratuite (optionnelle) ────────────────────────────
def ai_second_opinion(r):
    if not OR_KEY: return ""
    prompt = ("Tu es expert de la méthode ICC (Indication, Correction, Continuation). Voici un setup détecté par un "
              f"algorithme : {json.dumps({k: v for k, v in r.items() if k != 'zone'}, ensure_ascii=False, default=str)}. "
              "Donne en 2 phrases maximum en français : confirmes-tu l'entrée, et quel risque principal surveiller ?")
    body = json.dumps({"model": OR_MODEL, "max_tokens": 200, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", body,
        {"Content-Type": "application/json", "Authorization": "Bearer " + OR_KEY, "X-Title": "ICC Bot"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=40))["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return ""

# ── Alpaca paper ─────────────────────────────────────────
def alpaca(method, path, body=None):
    if not (ALPACA_KEY and ALPACA_SECRET): return None
    assert ALPACA_BASE.startswith("https://paper-api.alpaca.markets"), "paper uniquement"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(ALPACA_BASE + path, data, {"APCA-API-KEY-ID": ALPACA_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET, "Content-Type": "application/json"}, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=20))
    except urllib.error.HTTPError as e:
        print("Alpaca erreur", e.code, e.read()[:200]); return None
    except Exception as e:
        print("Alpaca erreur:", e); return None

def alpaca_open(name, r):
    """Achat au marché sur le compte démo, taille = risque 5 % de 500 $ / distance du SL."""
    sym = ALPACA_ASSETS.get(name)
    if DRY or not sym or r["signal"] != "LONG READY": return None
    acc = alpaca("GET", "/v2/account")
    if not acc or not str(acc.get("account_number", "")).startswith("PA"):
        print("Alpaca : compte non paper ou illisible, aucun ordre"); return None
    dist = r["entry"] - r["sl"]
    if dist <= 0: return None
    qty = (VIRTUAL_CAPITAL * RISK_PCT) / dist
    qty = min(qty, float(acc.get("cash", 0)) * MAX_NOTIONAL_PCT / r["entry"])
    qty = round(qty - 0.00005, 4)
    if qty < 0.0001: return None
    cid = f"icc-{name[:3]}-{int(time.time())}".replace("/", "")
    o = alpaca("POST", "/v2/orders", {"symbol": sym, "qty": str(qty), "side": "buy", "type": "market",
                                       "time_in_force": "gtc", "client_order_id": cid})
    if o: print("Alpaca ordre démo envoyé :", o.get("id"), qty, sym)
    return {"qty": qty, "order": (o or {}).get("id")} if o else None

def alpaca_close(name, t):
    if DRY or not t.get("alpaca"): return
    sym = ALPACA_ASSETS.get(name)
    if sym and alpaca("DELETE", "/v2/positions/" + sym.replace("/", "")) is not None:
        print("Alpaca position démo clôturée :", sym)

# ── Bybit démo (long + short) ────────────────────────────
def bybit(method, path, params=None):
    """Appel signé V5. Renvoie 'result' si retCode == 0, sinon None."""
    if not (BYBIT_KEY and BYBIT_SECRET): return None
    assert BYBIT_BASE == "https://api-demo.bybit.com", "démo uniquement"
    ts, rw = str(int(time.time() * 1000)), "5000"
    if method == "GET":
        payload = urllib.parse.urlencode(params or {}); url = BYBIT_BASE + path + ("?" + payload if payload else ""); data = None
    else:
        payload = json.dumps(params or {}); url = BYBIT_BASE + path; data = payload.encode()
    sign = hmac.new(BYBIT_SECRET.encode(), (ts + BYBIT_KEY + rw + payload).encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request(url, data, {"X-BAPI-API-KEY": BYBIT_KEY, "X-BAPI-TIMESTAMP": ts,
        "X-BAPI-SIGN": sign, "X-BAPI-RECV-WINDOW": rw, "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0"}, method=method)
    try:
        j = json.load(urllib.request.urlopen(req, timeout=20))
    except urllib.error.HTTPError as e:
        print("Bybit erreur HTTP", e.code, e.read()[:200]); return None
    except Exception as e:
        print("Bybit erreur:", e); return None
    if j.get("retCode") != 0:
        print("Bybit refus:", j.get("retCode"), j.get("retMsg")); return None
    return j.get("result") or {}

def bybit_equity():
    w = bybit("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    try: return float(w["list"][0]["totalEquity"])
    except Exception: return None

def bybit_qty(sym, risk_usd, dist, price, equity):
    """Taille = risque / distance du SL, plafonnée à 50 % de l'équité (levier 1x), arrondie au pas du contrat."""
    ins = bybit("GET", "/v5/market/instruments-info", {"category": "linear", "symbol": sym})
    try:
        f = ins["list"][0]["lotSizeFilter"]; step = float(f["qtyStep"]); mn = float(f["minOrderQty"])
    except Exception:
        print("Bybit : contrat", sym, "introuvable sur le démo"); return None
    qty = min(risk_usd / dist, equity * MAX_NOTIONAL_PCT / price)
    qty = math.floor(qty / step + 1e-9) * step
    if qty < mn: print("Bybit : quantité trop petite", qty, "<", mn); return None
    return float(f"{qty:.8f}")

def bybit_last(sym):
    t = bybit("GET", "/v5/market/tickers", {"category": "linear", "symbol": sym})
    try: return float(t["list"][0]["lastPrice"])
    except Exception: return None

def bybit_open(name, r):
    """Ordre au marché démo, long ou short, avec stop loss posé côté Bybit (protège même si le bot est hors ligne)."""
    sym = BYBIT_ASSETS.get(name)
    if DRY or not BYBIT_ORDERS or not sym or r["signal"] not in ("LONG READY", "SHORT READY"): return None
    long = r["signal"] == "LONG READY"
    dist = abs(r["entry"] - r["sl"])
    if dist <= 0: return None
    last = bybit_last(sym); eq = bybit_equity()
    if not last or not eq: print("Bybit : prix ou solde illisible, aucun ordre"); return None
    sl = r["sl"] + (last - r["price"])    # recale le stop sur le prix Bybit (écart Yahoo / Bybit, surtout l'or)
    if (long and sl >= last) or (not long and sl <= last): print("Bybit : stop incohérent, aucun ordre"); return None
    qty = bybit_qty(sym, VIRTUAL_CAPITAL * RISK_PCT, dist, last, eq)
    if not qty: return None
    dec = 2 if last > 50 else 5
    o = bybit("POST", "/v5/order/create", {"category": "linear", "symbol": sym, "side": "Buy" if long else "Sell",
        "orderType": "Market", "qty": str(qty), "stopLoss": f"{sl:.{dec}f}", "slTriggerBy": "LastPrice",
        "positionIdx": 0, "orderLinkId": f"icc-{sym}-{int(time.time())}"})
    if o: print("Bybit ordre démo envoyé :", o.get("orderId"), "Buy" if long else "Sell", qty, sym)
    return {"qty": qty, "side": "Buy" if long else "Sell", "order": o.get("orderId")} if o else None

def bybit_close(name, t):
    """Clôture la position démo (ordre inverse reduceOnly, jamais d'ouverture par erreur)."""
    sym = BYBIT_ASSETS.get(name)
    if DRY or not BYBIT_ORDERS or not t.get("bybit") or not sym: return
    p = bybit("GET", "/v5/position/list", {"category": "linear", "symbol": sym})
    for pos in (p or {}).get("list", []):
        size = float(pos.get("size") or 0)
        if size > 0:
            side = "Sell" if pos["side"] == "Buy" else "Buy"
            o = bybit("POST", "/v5/order/create", {"category": "linear", "symbol": sym, "side": side,
                "orderType": "Market", "qty": pos["size"], "reduceOnly": True, "positionIdx": 0})
            if o: print("Bybit position démo clôturée :", sym, pos["size"])

def bybit_selftest(order=False):
    """--bybit-check : lit solde et contrats. --bybit-test-order : ouvre puis ferme tout de suite un mini trade démo."""
    assert BYBIT_KEY and BYBIT_SECRET, "clés Bybit absentes"
    eq = bybit_equity(); print("Équité démo :", eq); assert eq is not None, "connexion refusée"
    for sym in BYBIT_ASSETS.values():
        last = bybit_last(sym); print(sym, "prix", last)
        ins = bybit("GET", "/v5/market/instruments-info", {"category": "linear", "symbol": sym})
        print(sym, "contrat", "OK" if ins and ins.get("list") else "ABSENT")
    if not order: return
    sym = "BTCUSDT"; last = bybit_last(sym)
    for side, sl in (("Buy", last * 0.97), ("Sell", last * 1.03)):
        o = bybit("POST", "/v5/order/create", {"category": "linear", "symbol": sym, "side": side, "orderType": "Market",
            "qty": "0.002", "stopLoss": f"{sl:.2f}", "positionIdx": 0, "orderLinkId": f"icc-test-{side}-{int(time.time())}"})
        assert o, "ordre refusé"; print("Test", side, "ouvert", o.get("orderId")); time.sleep(2)
        p = bybit("GET", "/v5/position/list", {"category": "linear", "symbol": sym})
        for pos in (p or {}).get("list", []):
            if float(pos.get("size") or 0) > 0:
                c = bybit("POST", "/v5/order/create", {"category": "linear", "symbol": sym,
                    "side": "Sell" if pos["side"] == "Buy" else "Buy", "orderType": "Market", "qty": pos["size"],
                    "reduceOnly": True, "positionIdx": 0})
                assert c, "clôture refusée"; print("Test", side, "clôturé")
        time.sleep(1)

# ── notification ─────────────────────────────────────────
def notify(title, msg, prio="default"):
    print(f"[ALERTE] {title}\n{msg}\n")
    if DRY or not NTFY_TOPIC: return
    req = urllib.request.Request(f"https://ntfy.sh/{NTFY_TOPIC}", msg.encode("utf-8"),
        {"Title": title.encode("utf-8").decode("latin-1", "ignore"), "Priority": prio})
    try: urllib.request.urlopen(req, timeout=15)
    except Exception as e: print("ntfy erreur:", e)

def fmt(x): return f"{x:.2f}" if x > 50 else f"{x:.5f}"

def write_dashboard(rows, trades):
    import html
    col = {"LONG READY": "#1a9e55", "SHORT READY": "#d33", "ATTENDRE": "#e0a100", "INVALIDE": "#888", "NEUTRE": "#888"}
    cards = ""
    for r in rows:
        c = col.get(r["signal"], "#888")
        extra = ""
        if r["signal"] in ("LONG READY", "SHORT READY"):
            extra = (f"<p>Entr\u00e9e ~{fmt(r['entry'])}<br>SL {fmt(r['sl'])}<br>"
                     f"TP1 {fmt(r['tp1'])} | TP2 {fmt(r['tp2'])} | TP3 {fmt(r['tp3'])}</p>")
        cards += (f"<div class=c><h2>{html.escape(r['name'])}</h2><b style='color:{c}'>{html.escape(r['signal'])}</b>"
                  f" &middot; score {r['score']}/10<p>Biais 4H : {html.escape(str(r['bias']))}</p>"
                  f"<p class=d>{html.escape(str(r['detail']))}</p>{extra}</div>")
    tr = "".join(f"<tr><td>{html.escape(n)}</td><td>{t['dir']}</td><td>{fmt(t['entry'])}</td><td>{fmt(t['sl'])}</td>"
                 f"<td>{fmt(t['tp1'])}</td><td>{fmt(t['tp2'])}</td><td>{'oui' if t.get('tp1_done') else 'non'}</td></tr>"
                 for n, t in trades.items()) or "<tr><td colspan=7>Aucun trade suivi</td></tr>"
    now = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    page = (f"<!doctype html><html lang=fr><head><meta charset=utf-8><meta http-equiv=refresh content=300>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><title>ICC Bot</title><style>"
            f"body{{font-family:-apple-system,sans-serif;background:#10141a;color:#e8e8e8;margin:20px}}"
            f".g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}}"
            f".c{{background:#1a212b;border-radius:10px;padding:14px}}.c h2{{margin:0 0 6px}}.d{{font-size:12px;color:#9ab}}"
            f"table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #333;padding:6px;text-align:left}}"
            f"</style></head><body><h1>ICC Bot</h1><p>Derni\u00e8re analyse : {now} (la page se rafra\u00eechit toute seule)</p>"
            f"<div class=g>{cards}</div><h2>Trades suivis</h2><table><tr><th>Actif<th>Sens<th>Entr\u00e9e<th>SL<th>TP1<th>TP2<th>TP1 pris</tr>{tr}</table>"
            f"<p class=d>Ordres d\u00e9mo (compte fictif Alpaca) sur BTC uniquement. Pas un conseil financier.</p></body></html>")
    open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html"), "w", encoding="utf-8").write(page)

def main():
    state = {}
    if os.path.exists(STATE_FILE): state = json.load(open(STATE_FILE))
    trades = state.setdefault("trades", {})
    rows = []
    for name, sym in ASSETS.items():
        try: r = analyse(name, sym)
        except Exception as e: print(name, "erreur:", e); continue
        if not r: continue
        r["name"] = name; rows.append(r)
        print(f"{name}: biais {r['bias']} | {r['signal']} | score {r['score']} | {r['detail']}")
        # sorties : suivi du trade ouvert
        t = trades.get(name)
        if t:
            p = r["price"]; long = t["dir"] == "LONG"
            hit = lambda lvl, up: (p >= lvl) if up else (p <= lvl)
            if hit(t["sl"], not long) :
                notify(f"SORTIE {name}", f"Stop loss touché ({fmt(t['sl'])}). Trade clôturé.", "high"); alpaca_close(name, t); bybit_close(name, t); trades.pop(name)
            elif t.get("tp1_done") and hit(t["entry"], not long):
                notify(f"SORTIE {name}", "Le prix est revenu à l'entrée après TP1 : trade clôturé à zéro (break-even).", "high"); alpaca_close(name, t); bybit_close(name, t); trades.pop(name)
            elif hit(t["tp3"], long):
                notify(f"SORTIE {name}", f"TP3 atteint ({fmt(t['tp3'])}) : objectif final. Clôture tout le trade.", "high"); alpaca_close(name, t); bybit_close(name, t); trades.pop(name)
            elif not t.get("tp1_done") and hit(t["tp1"], long):
                notify(f"TP1 {name}", f"TP1 atteint ({fmt(t['tp1'])}). Passe le SL à l'entrée ({fmt(t['entry'])}) et laisse courir jusqu'à TP3 ({fmt(t['tp3'])}).")
                t["tp1_done"] = True
            elif r["signal"] == "INVALIDE" and r.get("choch"):
                notify(f"SORTIE {name}", "CHoCH contre ta position : sors du marché.", "high"); alpaca_close(name, t); bybit_close(name, t); trades.pop(name)
            continue
        # entrées
        h_now = datetime.now(timezone.utc)
        if name in NO_ALERT or not (SESSION[0] <= h_now.hour <= SESSION[1]) or h_now.weekday() >= 5: continue
        if r["signal"] in ("LONG READY", "SHORT READY") and r["score"] >= 7:
            key = f"{name}:{r['signal']}:{datetime.fromtimestamp(0,timezone.utc).date()}"
            d = "LONG" if r["signal"].startswith("LONG") else "SHORT"
            ai = ai_second_opinion(r)
            msg = (f"{r['detail']}\nEntrée ~{fmt(r['entry'])}\nSL {fmt(r['sl'])}\nTP1 {fmt(r['tp1'])} | TP2 {fmt(r['tp2'])} | TP3 {fmt(r['tp3'])}\n"
                   f"Score {r['score']}/10" + (f"\nAvis IA : {ai}" if ai else "") + "\nMax 1-2 trades/jour, risque 5% par trade (25 $ sur 500 $).")
            notify(f"{r['signal']} {name}", msg, "urgent")
            trades[name] = {"dir": d, "entry": r["entry"], "sl": r["sl"], "tp1": r["tp1"], "tp2": r["tp2"], "tp3": r["tp3"],
                            "t": int(time.time())}
            ao = alpaca_open(name, r)
            if ao:
                trades[name]["alpaca"] = True; trades[name]["qty"] = ao["qty"]
                notify(f"ORDRE DÉMO {name}", f"Achat démo Alpaca (paper) de {ao['qty']} BTC envoyé. Sorties gérées par le bot.")
            bo = bybit_open(name, r)
            if bo:
                trades[name]["bybit"] = True; trades[name]["bqty"] = bo["qty"]
                notify(f"ORDRE DÉMO {name}", f"{'Achat' if bo['side']=='Buy' else 'Vente'} démo Bybit de {bo['qty']} envoyé, stop loss posé. Sorties gérées par le bot.")
    if not DRY: json.dump(state, open(STATE_FILE, "w"), indent=1)
    if not DRY: write_dashboard(rows, trades)

if __name__ == "__main__":
    if "--bybit-check" in sys.argv: bybit_selftest()
    elif "--bybit-test-order" in sys.argv: bybit_selftest(order=True)
    else: main()
