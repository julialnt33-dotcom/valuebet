"""Essai 2 : où sont les cotes dans les pages publiques de Winamax ?"""
import json, re, time
import requests
UA = {"User-Agent": "ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)", "Accept-Language": "fr-FR,fr;q=0.9"}
s = requests.Session(); s.headers.update(UA)
for url in ("https://www.winamax.fr/paris-sportifs/sports/1", "https://www.winamax.fr/paris-sportifs/sports/100000", "https://www.winamax.fr/paris-sportifs/extras"):
    time.sleep(3); x = s.get(url, timeout=30); print("\n==", url, x.status_code, len(x.text))
    for m in re.finditer(r"(?:var |window\.)?([A-Z_]*STATE[A-Z_]*)\s*=\s*", x.text):
        try: d, _ = json.JSONDecoder().raw_decode(x.text[m.end():]); print(m[1], {k: (len(v) if hasattr(v, "__len__") else v) for k, v in d.items()})
        except Exception as e: print(m[1], "illisible", x.text[m.end():m.end() + 80])
    print("titre :", re.findall(r"<title>(.*?)</title>", x.text, re.S)[:1], "| mot boost :", len(re.findall("boost", x.text, re.I)))
    print("scripts :", re.findall(r'<script[^>]+src="([^"]+)"', x.text)[:12])
    print("texte :", re.sub(r"\s+", " ", re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", x.text, flags=re.S))[:400])
    print("réglages :", re.findall(r'"?(?:[a-zA-Z_]*(?:socket|server|api|host|Url|URL)[a-zA-Z_]*)"?\s*[:=]\s*"[^"]{6,120}"', x.text)[:20])
