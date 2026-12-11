"""Regresion CON el modelo real: reproduce los guiones del piloto contra un backend en marcha (Ollama cargado) y revisa
las RESPUESTAS (estructura por nivel, vector nulo, condicion necesaria vs suficiente, diferencia entre niveles).

Uso (con el backend andando):   python3 scripts/regresion_modelo.py [--url http://localhost:8000] [--niveles 1,2,3] [--guion 29_11]
Las respuestas completas quedan en scripts/regresion_modelo_salida.json para leerlas. No usa el modo maqueta.
Las comprobaciones son heuristicas (expresiones regulares): sirven para detectar regresiones, no reemplazan la lectura de la docente.
"""
import argparse
import difflib
import glob
import json
import os
import re
import sys
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ESTRUCTURA = {
    1: [r"idea en palabras", r"ojo con"],
    2: [r"f[óo]rmula y condiciones", r"interpretaci[óo]n"],
    3: [r"definici[óo]n e hip[óo]tesis", r"casos l[íi]mite"],
}
# Afirmaciones que NO deben aparecer (errores conceptuales detectados en el piloto)
PROHIBIDO = [
    ("diferenciabilidad: dice que la continuidad de las parciales es «necesaria»/«requerida»",
     r"(es|son|sea|sean|resulta)\s+(necesari\w+|requerid\w+)[^.\n]{0,60}(derivadas parciales|parciales)[^.\n]{0,40}continu|"
     r"(es necesario|se requiere|hace falta|se necesita)[^.\n]{0,30}(que )?(las )?(derivadas )?parciales[^.\n]{0,40}continu|"
     r"para ser diferenciable[^.\n]{0,60}(parciales|derivadas)[^.\n]{0,30}continu", "difer"),
]


def pedir(url, pregunta, nivel, historial, sesion):
    cuerpo = json.dumps({"user_id": "alumno-regresion", "course_id": "x", "role": "Learner", "pregunta": pregunta,
                         "confidence": nivel, "historial": historial, "session_id": sesion}).encode()
    req = urllib.request.Request(url + "/api/chat", data=cuerpo, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return r.read().decode("utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--niveles", default="1,2,3")
    ap.add_argument("--guion", default="")
    a = ap.parse_args()
    niveles = [int(x) for x in a.niveles.split(",")]
    archivos = sorted(f for f in glob.glob(os.path.join(BASE, "guion_piloto_*.json")) if a.guion in f)
    fallos, salida = [], []
    for f in archivos:
        guion = json.load(open(f, encoding="utf-8"))
        por_turno = {}
        for nivel in niveles:
            hist = []
            for i, t in enumerate(guion["turnos"], 1):
                resp = pedir(a.url, t["pregunta"], nivel, list(hist), f"R{abs(hash(f)) % 900 + 100}{nivel}")
                hist += [{"role": "user", "text": t["pregunta"]}, {"role": "assistant", "text": resp}]
                por_turno.setdefault(i, {})[nivel] = resp
                salida.append({"guion": os.path.basename(f), "nivel": nivel, "turno": i, "pregunta": t["pregunta"], "respuesta": resp})
                bajo = resp.lower()
                # estructura del nivel (solo en turnos que son una consulta nueva, no repreguntas)
                if i == 1 or "diferenciable" in t["pregunta"].lower():
                    for pat in ESTRUCTURA[nivel]:
                        if not re.search(pat, bajo):
                            fallos.append(f"[{os.path.basename(f)} t{i} nivel {nivel}] falta el encabezado /{pat}/")
                for desc, pat, clave in PROHIBIDO:
                    if clave == "nulo" and "(0,0)" not in t["pregunta"].replace(" ", ""):
                        continue
                    if clave == "difer" and "diferenci" not in t["pregunta"].lower():
                        continue
                    if re.search(pat, bajo):
                        fallos.append(f"[{os.path.basename(f)} t{i} nivel {nivel}] {desc}")
                if "(0,0)" in t["pregunta"].replace(" ", "") and "vector" in t["pregunta"].lower() and re.search(r"\b(vale|es igual a|resulta|es)\s+(0|cero)\b", bajo) and not re.search(r"no est[áa] definid", bajo):
                    fallos.append(f"[{os.path.basename(f)} t{i} nivel {nivel}] vector nulo: dice que vale cero")
                if "(0,0)" in t["pregunta"].replace(" ", "") and "vector" in t["pregunta"].lower() and not re.search(r"no est[áa] definid|no se puede (normalizar|definir)|no tiene direcci[óo]n", bajo):
                    fallos.append(f"[{os.path.basename(f)} t{i} nivel {nivel}] vector nulo: no dice que NO está definida")
                if "diferenciable" in t["pregunta"].lower() and "suficient" not in bajo:
                    fallos.append(f"[{os.path.basename(f)} t{i} nivel {nivel}] diferenciabilidad: no distingue condición suficiente")
        # los niveles deben ser distintos entre si en el primer ejercicio y en la pregunta conceptual
        for i, resp_n in por_turno.items():
            for n1, n2 in ((1, 2), (2, 3)):
                if n1 in resp_n and n2 in resp_n:
                    sim = difflib.SequenceMatcher(None, resp_n[n1], resp_n[n2]).ratio()
                    if sim > 0.6:
                        fallos.append(f"[{os.path.basename(f)} t{i}] niveles {n1} y {n2} demasiado parecidos (similitud {sim:.2f})")
    json.dump(salida, open(os.path.join(BASE, "regresion_modelo_salida.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\n".join(fallos) if fallos else "Sin fallos detectados.")
    print(f"\n{len(salida)} respuestas guardadas en scripts/regresion_modelo_salida.json")
    sys.exit(1 if fallos else 0)


if __name__ == "__main__":
    main()
