import json, re, requests
UA = {"User-Agent": "ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)",
      "Accept-Language": "fr-FR,fr;q=0.9"}
def shape(x, d=0, key=""):
    pad = "  " * d
    if isinstance(x, dict):
        for k, v in list(x.items())[:40]:
            if isinstance(v, (dict, list)) and d < 9:
                print(f"S {pad}{k[:90]}: {type(v).__name__}({len(v)})"); shape(v, d + 1)
            else:
                print(f"S {pad}{k[:90]} = {str(v)[:110]}")
    elif isinstance(x, list) and x:
        shape(x[0], d + 1) if isinstance(x[0], (dict, list)) else print(f"S {pad}[{str(x[0])[:80]}]")
r = requests.get("https://www.unibet.fr/paris-football", headers=UA, timeout=30)
t = r.text
print("S HTTP", r.status_code, len(t))
for l in sorted({"/".join(h.split("/")[:5]) for h in re.findall(r'(/paris-football/[a-z0-9/-]+)', t)}): print("L", l)
ld = json.loads(re.search(r'<script id="sport-main-jsonLd"[^>]*>(.*?)</script>', t, re.S)[1])
print("J", len(ld), json.dumps(next(e for e in ld if "hampions" in json.dumps(e)), ensure_ascii=False)[:2500])
st = json.loads(re.search(r'<script id="serverApp-state"[^>]*>(.*?)</script>', t, re.S)[1])
st.pop("app.config", None); shape(st)
i = t.find('title="Voir plus de paris pour le match : Bayern Munich vs Slavia Prague')
print("H", t[i:i + 5000].replace("\n", " "))
