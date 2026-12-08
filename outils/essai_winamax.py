"""Essai 4 : contenu de la page « Cotes boostées » et mises à jour en direct."""
import re, time, json
from playwright.sync_api import sync_playwright
ID = " ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)"
with sync_playwright() as p:
    b = p.chromium.launch(); ua = b.new_page().evaluate("navigator.userAgent") + ID
    pg = b.new_context(user_agent=ua, locale="fr-FR", timezone_id="Europe/Paris", viewport={"width": 1280, "height": 1600}).new_page(); n = {"ws": 0, "http": 0, "octets": 0}; polls = []
    def ws(w): w.on("framereceived", lambda f: n.update(ws=n["ws"] + 1))
    def resp(r):
        if "socket.io" in r.url:
            n["http"] += 1
            try: polls.append(r.text())
            except Exception as e: polls.append("? " + str(e)[:60])
    pg.on("websocket", ws); pg.on("response", resp)
    pg.goto("https://www.winamax.fr/paris-sportifs/sports/100000", wait_until="domcontentloaded", timeout=45000); t0 = time.time()
    for i in range(30):
        pg.wait_for_timeout(1000); tx = pg.inner_text("body")
        if re.search(r"\d+,\d\d", tx[4000:]): print("cotes affichées après", round(time.time() - t0, 1), "s"); break
    pg.wait_for_timeout(5000); tx = pg.inner_text("body"); i = tx.rfind("Volley"); print("=== TEXTE\n" + tx[i:][:6500])
    print("=== HTML d'une carte"); print(pg.evaluate("""() => { const w=document.createTreeWalker(document.body,4); let x; while(x=w.nextNode()) if(/(marquent|marque |gagne|buts? )/.test(x.data) && x.parentElement.offsetParent && x.data.length<160) break; let e=x&&x.parentElement; for(let k=0;k<7&&e&&e.parentElement;k++) e=e.parentElement; return e?e.outerHTML.slice(0,7000):'rien'; }"""))
    print("=== échanges", n, [len(x) for x in polls][:12])
    for x in polls[:8]:
        for k in ("boost", "100000"):
            j = x.lower().find(k); print(k, j, x[max(0, j - 300):j + 900].replace("\n", " ") if j >= 0 else "") if j >= 0 else None
    a = n["ws"]; pg.wait_for_timeout(60000); print("=== messages en direct en 60 s :", n["ws"] - a); b.close()
