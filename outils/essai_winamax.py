"""Essai 3 : la page publique ouverte dans un navigateur normal (identifié) affiche-t-elle les cotes boostées ?"""
import re, time
from playwright.sync_api import sync_playwright
ID = " ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)"
with sync_playwright() as p:
    b = p.chromium.launch()
    ua = b.new_page().evaluate("navigator.userAgent") + ID; print("navigateur :", ua)
    c = b.new_context(user_agent=ua, locale="fr-FR", timezone_id="Europe/Paris", viewport={"width": 1280, "height": 1600})
    pg = c.new_page(); frames, bad = [], []
    pg.on("websocket", lambda ws: (print("connexion", ws.url[:140]), ws.on("framereceived", lambda f: frames.append((time.time(), f if isinstance(f, str) else repr(f[:200]))) )))
    pg.on("response", lambda r: bad.append((r.status, r.url[:110])) if r.status >= 400 else None)
    for url in ("https://www.winamax.fr/paris-sportifs/sports/100000",):
        t = time.time(); pg.goto(url, wait_until="domcontentloaded", timeout=45000); pg.wait_for_timeout(15000)
        tx = pg.inner_text("body"); print("\n==", pg.url, len(tx), "| captcha :", bool(re.search("captcha|robot", tx, re.I)), "| refus :", bad[:6])
        print(tx[:3500])
        print("liens :", pg.eval_on_selector_all("a[href*='paris-sportifs']", "x=>[...new Set(x.map(a=>a.getAttribute('href')+' '+a.innerText.trim().slice(0,30).replace(/\\n/g,' ')))].slice(0,60)"))
    print("messages reçus :", len(frames), "longueurs", [len(f) for _, f in frames][:25])
    for _, f in frames[:14]: print(">", f[:700].replace("\n", " "))
    b.close()
