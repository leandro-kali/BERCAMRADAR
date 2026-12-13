"""Gera base_rmbh.json (radares e semáforos da RMBH) a partir do OpenStreetMap.

Uso:
    python gerar_base_rmbh.py                      # consulta o Overpass e gera a base
    python gerar_base_rmbh.py --reprocessar ARQ    # limpa um JSON já existente, sem internet
"""
import json
import math
import sys

# Sul, Oeste, Norte, Este (Belo Horizonte e RMBH)
BBOX = "-20.15,-44.20,-19.70,-43.70"

ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

QUERY = f"""
[out:json][timeout:90];
(
  node["highway"="speed_camera"]({BBOX});
  node["enforcement"="maxspeed"]({BBOX});
  node["enforcement"="traffic_signals"]({BBOX});
  node["enforcement"="average_speed"]({BBOX});
  node["highway"="traffic_signals"]({BBOX});
);
out body;
"""

# Distâncias de agrupamento (metros)
RAIO_SEMAFORO = 50   # vários nós do mesmo cruzamento viram um ponto só
RAIO_RADAR = 22      # mesmo equipamento mapeado duas vezes
ANGULO_RADAR = 45    # radares próximos só são fundidos se tiverem sentido parecido

CARDEAIS = {
    "N": 0, "NNE": 22, "NE": 45, "ENE": 67, "E": 90, "ESE": 112, "SE": 135, "SSE": 157,
    "S": 180, "SSW": 202, "SW": 225, "WSW": 247, "W": 270, "WNW": 292, "NW": 315, "NNW": 337,
}


def haversine(lat1, lon1, lat2, lon2):
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def diff_angulo(a, b):
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def extrair_velocidade(tags):
    raw = str(tags.get("maxspeed", "")).strip().lower()
    if not raw or "mph" in raw:
        return None  # mph é raro no Brasil; melhor não inventar um valor
    digits = "".join(c for c in raw.split(";")[0] if c.isdigit())
    return int(digits) if digits else None


def extrair_direcao(tags):
    """Rumo (0-359) para onde o equipamento fiscaliza, se o OSM informar."""
    raw = tags.get("camera:direction") or tags.get("direction")
    if not raw:
        return None
    raw = str(raw).split(";")[0].strip().upper()
    if raw in CARDEAIS:
        return CARDEAIS[raw]
    try:
        return int(round(float(raw))) % 360
    except ValueError:
        return None  # "forward"/"backward" dependem da geometria da via


def normalizar_label(label, tipo, vel, media):
    if tipo == "semaforo":
        return "Semáforo"
    if media:
        return "Radar de velocidade média"
    if vel:
        return f"Radar {vel} km/h"
    low = (label or "").lower()
    if low in ("", "radar / avanco", "radar / avanço"):
        return "Radar de avanço"
    return label


def eh_media(texto):
    t = (texto or "").lower().replace("é", "e")
    return "velocidade media" in t or "average" in t


def elemento_para_item(el):
    if "lat" not in el or "lon" not in el:
        return None
    tags = el.get("tags", {})
    is_radar = (
        tags.get("highway") == "speed_camera"
        or tags.get("enforcement") in ("maxspeed", "traffic_signals", "average_speed")
    )
    tipo = "radar" if is_radar else "semaforo"
    vel = extrair_velocidade(tags) if is_radar else None
    nome = tags.get("name") or tags.get("ref") or ""
    media = is_radar and (tags.get("enforcement") == "average_speed" or eh_media(nome))
    item = {
        "id": f"osm_{el['id']}",
        "type": tipo,
        "lat": round(el["lat"], 6),
        "lon": round(el["lon"], 6),
        "maxspeed": vel,
        "label": normalizar_label(nome, tipo, vel, media),
        "custom": False,
    }
    direcao = extrair_direcao(tags) if is_radar else None
    if direcao is not None:
        item["dir"] = direcao
    if media:
        item["avg"] = True
    return item


def limpar(itens):
    """Agrupa semáforos por cruzamento e remove radares duplicados."""
    semaforos = [i for i in itens if i["type"] == "semaforo"]
    radares = [i for i in itens if i["type"] == "radar"]

    # --- semáforos: cluster guloso, ponto final = centro do grupo
    grupos = []
    for s in semaforos:
        destino = None
        for g in grupos:
            if haversine(g["lat"], g["lon"], s["lat"], s["lon"]) < RAIO_SEMAFORO:
                destino = g
                break
        if destino is None:
            grupos.append({"lat": s["lat"], "lon": s["lon"], "n": 1, "base": s,
                           "slat": s["lat"], "slon": s["lon"]})
        else:
            destino["n"] += 1
            destino["slat"] += s["lat"]
            destino["slon"] += s["lon"]
            destino["lat"] = destino["slat"] / destino["n"]
            destino["lon"] = destino["slon"] / destino["n"]
    saida_sem = []
    for g in grupos:
        item = dict(g["base"])
        item["lat"] = round(g["lat"], 6)
        item["lon"] = round(g["lon"], 6)
        saida_sem.append(item)

    # --- radares: só funde se estiver perto E tiver sentido compatível
    saida_rad = []
    for r in radares:
        duplicado = False
        for e in saida_rad:
            if haversine(e["lat"], e["lon"], r["lat"], r["lon"]) >= RAIO_RADAR:
                continue
            d1, d2 = e.get("dir"), r.get("dir")
            if d1 is not None and d2 is not None and diff_angulo(d1, d2) > ANGULO_RADAR:
                continue  # pistas opostas: mantém os dois
            if not e.get("maxspeed") and r.get("maxspeed"):
                e["maxspeed"] = r["maxspeed"]
                e["label"] = r["label"]
            if e.get("dir") is None and r.get("dir") is not None:
                e["dir"] = r["dir"]
            duplicado = True
            break
        if not duplicado:
            saida_rad.append(dict(r))

    return saida_rad + saida_sem


def reprocessar_arquivo(item):
    """Normaliza um item de um JSON antigo (sem tags do OSM)."""
    item = dict(item)
    media = eh_media(item.get("label"))
    if item["type"] == "radar" and media:
        item["avg"] = True
    item["label"] = normalizar_label(item.get("label"), item["type"], item.get("maxspeed"), media)
    return item


def consultar_overpass():
    import requests
    headers = {"User-Agent": "Mozilla/5.0 CopilotoRMBH/2.0"}
    for url in ENDPOINTS:
        try:
            print(f"Consultando {url}...")
            resp = requests.post(url, data={"data": QUERY}, headers=headers, timeout=120)
            resp.raise_for_status()
            elements = resp.json().get("elements", [])
            print(f"Resposta de {url}: {len(elements)} elementos.")
            if elements:
                return elements
        except Exception as e:
            print(f"Falha em {url}: {e}")
    return []


def salvar(limpos, caminho="base_rmbh.json"):
    # radares primeiro, ordenados por coordenada: diffs do git ficam legíveis
    limpos.sort(key=lambda x: (x["type"] != "radar", x["lat"], x["lon"]))
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(limpos, f, ensure_ascii=False, separators=(",", ":"))
    radares = sum(1 for x in limpos if x["type"] == "radar")
    semaforos = len(limpos) - radares
    com_dir = sum(1 for x in limpos if "dir" in x)
    print(f"Concluído! '{caminho}': {radares} radares ({com_dir} com direção) e {semaforos} semáforos.")


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--reprocessar":
        with open(sys.argv[2], encoding="utf-8") as f:
            antigos = [reprocessar_arquivo(i) for i in json.load(f)]
        print(f"Lidos {len(antigos)} pontos de {sys.argv[2]}.")
        saida = sys.argv[3] if len(sys.argv) >= 4 else "base_rmbh.json"
        salvar(limpar(antigos), saida)
        return

    elements = consultar_overpass()
    print(f"Total bruto recebido: {len(elements)} pontos.")
    if not elements:
        print("Nenhum dado recebido; base anterior mantida.")
        return
    brutos = [i for i in (elemento_para_item(e) for e in elements) if i]
    salvar(limpar(brutos))


if __name__ == "__main__":
    main()
