"""Recolector de datos públicos de infraestructura colombiana. Sin credenciales."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

BOG = ZoneInfo("America/Bogota")
PRENSA = {
    "ANI": ("https://www.ani.gov.co/sala-de-prensa/noticias", "a.article-title-link[href]", "/w/"),
    "Invías": ("https://www.invias.gov.co/publicaciones/noticias/?tema=2", "h2.title a[href]", "/publicaciones/"),
    "MinTransporte": ("https://mintransporte.gov.co/", "a[href]", "/publicaciones/"),
    "MinEnergía": ("https://www.minenergia.gov.co/es/sala-de-prensa/noticias-index/", "a[href]", "/es/sala-de-prensa/noticias-index/"),
    "MinVivienda": ("https://minvivienda.gov.co/", "a[href]", "/sala-de-prensa/"),
    "Portafolio": ("https://www.portafolio.co/economia/infraestructura", "a.c-articulo__titulo__txt[href]", "/economia/infraestructura/"),
}
FUENTES = ["RUAPP", "SECOP II", *PRENSA]
RUAPP = "https://fd-apiaccesogeneraldnp-dev.azurefd.net/ruapp/api/v1/ruaProyectosFilter?itemPagina=100&pagina=1"
SECOP = "https://www.datos.gov.co/resource/p6dx-8zbt.json"
CAMPOS = ("id_del_proceso,referencia_del_proceso,entidad,departamento_entidad,"
          "nombre_del_procedimiento,descripci_n_del_procedimiento,precio_base,"
          "fecha_de_publicacion_del,fecha_de_recepcion_de,estado_resumen,"
          "estado_del_procedimiento,estado_de_apertura_del_proceso,adjudicado,"
          "tipo_de_contrato,modalidad_de_contratacion,urlproceso")


def descargar(url):
    with urlopen(Request(url,headers={"User-Agent":"InfraRadarCOL/1.0"}), timeout=30) as resp:
        data = resp.read(12_000_001)
        if len(data)>12_000_000:
            raise ValueError("Respuesta demasiado grande")
        return data


def noticias(nombre, data):
    base,selector,prefijo=PRENSA[nombre]
    salida={}
    for a in BeautifulSoup(data,"html.parser").select(selector):
        url=urlsplit(urljoin(base,a["href"]))
        if (url.scheme!="https" or url.netloc!=urlsplit(base).netloc
                or not url.path.startswith(prefijo) or url.path==prefijo):
            continue
        titulo=" ".join(next(a.stripped_strings,"").split())
        if nombre=="MinTransporte" and (len(titulo)<65 or titulo.startswith("SICE-TAC")):
            continue
        if len(titulo)<25:
            continue
        enlace=url._replace(query="",fragment="").geturl()
        salida[enlace]={"id":enlace,"titulo":titulo[:350],"url":enlace}
    return list(salida.values())[:50]


def ruapp(datos):
    registros={}
    for r in datos:
        if r.get("proVisible") is not True:
            continue
        codigo=str(int(r["proCodigo"]))
        clave="RUAPP-"+codigo
        registros[clave]=dict(id=clave,titulo=r["proNombre"].strip(),objeto=r.get("proObjeto") or "",
            entidad=r["ruaEntidades"]["entNombre"].strip(), sector=r["grlSectoresEconomicosProyecto"]["secNombre"].strip(),
            fase=r["ruaEtapasProyectos"]["etaNombre"].strip(),modalidad=r["ruaTiposApps"]["tipNombre"].strip(),
            inversion=r.get("proCostosEstimInversion"),operacion=r.get("proCostosEstimOperacionMtto"),
            publico=r.get("proRecursosPublicosRequeridos"),plazo=r.get("proPlazoAppAnios"),
            fecha=r["proFchTrans"][:10], referencia=r.get("proCodInterno"),
            url="https://ruapp.dnp.gov.co/projects/detail?id="+codigo)
    return list(registros.values())


def secop():
    ahora=datetime.now(BOG).replace(tzinfo=None,microsecond=0)
    desde=(ahora.date()-timedelta(days=89)).isoformat()
    condiciones=(f"fecha_de_publicacion_del >= '{desde}T00:00:00' AND "
                 f"fecha_de_publicacion_del <= '{ahora.isoformat()}' AND "
                 f"fecha_de_recepcion_de > '{ahora.isoformat()}' AND "
                 "estado_del_procedimiento='Publicado' AND estado_de_apertura_del_proceso='Abierto' AND adjudicado='No'")
    datos=[]
    for offset in range(0,50000,1000):
        query=urlencode({"$select":CAMPOS,"$where":condiciones,"$limit":1000,
                         "$offset":offset,"$order":"id_del_proceso ASC,:id ASC"})
        lote=json.loads(descargar(SECOP+"?"+query))
        if not isinstance(lote,list):
            raise ValueError()
        datos.extend(lote)
        if len(lote)<1000:
            return datos
    raise ValueError("Corte incompleto")


def consultar(nombre):
    try:
        if nombre=="RUAPP":
            filas=ruapp(json.loads(descargar(RUAPP)))
        elif nombre=="SECOP II":
            filas=secop()
        else:
            filas=noticias(nombre,descargar(PRENSA[nombre][0]))
        if not filas:
            raise ValueError()
        return {"filas":filas}
    except HTTPError as exc:
        return {"error":f"HTTP {exc.code}"}
    except Exception as exc:
        return {"error":type(exc).__name__}


if __name__=="__main__":
    inicio=int(datetime.now(BOG).timestamp())
    with ThreadPoolExecutor(5) as pool:
        cortes=dict(zip(FUENTES,pool.map(consultar,FUENTES)))
    for nombre,corte in cortes.items():
        print(nombre,corte.get("error",len(corte.get("filas",[]))))
    Path("corte-publico.json").write_text(json.dumps({"inicio":inicio,"fuentes":cortes},ensure_ascii=False),encoding="utf8")
    import os
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a",encoding="utf8") as resumen:
            print("## Infraestructura en Colombia ·", datetime.now(BOG).date(), file=resumen)
            for nombre,corte in cortes.items():
                filas=corte.get("filas",[])
                print("###",nombre,"·",corte.get("error",len(filas)),file=resumen)
                for fila in filas[:5]:
                    titulo=fila.get("titulo") or fila.get("nombre_del_procedimiento") or ""
                    print("-", re.sub(r"[^\w .,áéíóúñÁÉÍÓÚÑ-]", " ",titulo)[:160],file=resumen)
    if not any("filas" in corte for corte in cortes.values()):
        raise SystemExit(1)
