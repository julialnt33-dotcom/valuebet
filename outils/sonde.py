"""Test d'accès : les pages publiques de cotes sont-elles lisibles depuis GitHub, sans contourner de blocage ?"""
import re, requests
UA = {"User-Agent": "ValueBet/1.0 (releve personnel de cotes publiques; +https://github.com/julialnt33-dotcom/valuebet)",
      "Accept-Language": "fr-FR,fr;q=0.9"}
for u in ("https://www.betclic.fr/robots.txt", "https://www.unibet.fr/robots.txt",
          "https://www.betclic.fr/football-sfootball/ligue-des-champions-c8", "https://www.unibet.fr/paris-football"):
    try:
        r = requests.get(u, headers=UA, timeout=30)
    except Exception as e:
        print("==", u, "ECHEC", type(e).__name__, str(e)[:200]); continue
    t = r.text
    print("==", u, r.status_code, r.url, len(t), r.headers.get("server"), r.headers.get("content-type"))
    if u.endswith("robots.txt"):
        print(t[:3000]); continue
    print("titre :", re.findall(r"<title[^>]*>(.*?)</title>", t, re.S)[:1])
    print("captcha/blocage :", sorted(set(re.findall(r"(?i)captcha|datadome|access denied|cf-chl|incapsula|geo.?block", t)))[:5])
    for m in re.finditer(r"<script([^>]*)>(.*?)</script>", t, re.S):
        if len(m[2]) > 3000:
            print("script", m[1][:120], len(m[2])); print("   ", m[2][:600].replace("\n", " "))
    i = t.find("Barcelon")
    print("extrait :", t[max(0, i - 1500):i + 2500] if i >= 0 else "aucune équipe trouvée")
