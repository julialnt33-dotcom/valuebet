import re, requests
t = requests.get("https://clubelo.com/", headers={"User-Agent": "Mozilla/5.0"}, timeout=120).text
for name in ("Viking", "Slavia", "Sabah", "Lens", "Bodoe"):
    i = t.find(f'href="/{name}')
    print("=====", name, i)
    if i > 0:
        print(re.sub(r"\s+", " ", t[i-900:i+700]))
print("lignes de classement probables :", len(re.findall(r'<tr[^>]*>\s*<td[^>]*>\s*\d+\s*</td>', t)))
