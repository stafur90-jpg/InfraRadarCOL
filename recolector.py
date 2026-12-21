"""Recolector de datos públicos de infraestructura colombiana. Sin credenciales."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import unicodedata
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
RUAPP = "https://fd-apiaccesogeneraldnp-dev.azurefd.net/ruapp/api/v1/ruaProyectosFilter?itemPagina=500&pagina="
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
        registros[clave]=dict(id=clave,estudio=(r.get("proEnlaceExterno") or "").strip(),titulo=r["proNombre"].strip(),objeto=r.get("proObjeto") or "",
            entidad=r["ruaEntidades"]["entNombre"].strip(), sector=r["grlSectoresEconomicosProyecto"]["secNombre"].strip(),
            fase=r["ruaEtapasProyectos"]["etaNombre"].strip(),modalidad=r["ruaTiposApps"]["tipNombre"].strip(),
            inversion=r.get("proCostosEstimInversion"),operacion=r.get("proCostosEstimOperacionMtto"),
            publico=r.get("proRecursosPublicosRequeridos"),plazo=r.get("proPlazoAppAnios"),
            fecha=r["proFchTrans"][:10], referencia=r.get("proCodInterno"),
            url="https://ruapp.dnp.gov.co/projects/detail?id="+codigo)
    return list(registros.values())


def registro_completo(descarga=descargar):
    """Leer hasta agotar el listado. Un error invalida el corte, nunca la copia anterior."""
    filas=[]
    vistos=set()
    for pagina in range(1,101):
        lote=json.loads(descarga(RUAPP+str(pagina)))
        if not isinstance(lote,list):
            raise ValueError("Formato RUAPP desconocido")
        if not lote:
            if not filas:
                raise ValueError("Registro sin datos")
            return filas
        ids={int(x["proCodigo"]) for x in lote}
        if len(ids)!=len(lote) or vistos.intersection(ids):
            raise ValueError("Páginas RUAPP solapadas")
        vistos.update(ids)
        filas.extend(ruapp(lote))
    raise ValueError("RUAPP incompleto")


def texto_app(valor):
    normal=unicodedata.normalize("NFD",(valor or "").lower())
    return " ".join(re.findall("[a-z0-9]+","".join(c for c in normal if not unicodedata.combining(c))))


def es_app(r):
    """Exigir evidencia de APP y que el objeto sea el proyecto principal."""
    tipo=texto_app(r.get("tipo_de_contrato"))
    if tipo not in ("concesion","otro","otros","otro tipo de contrato","no definido","app","asociacion publico privada",""):
        return False
    objeto=texto_app(" ".join(r.get(k) or "" for k in ("nombre_del_procedimiento","descripci_n_del_procedimiento")))
    modalidad=texto_app(r.get("modalidad_de_contratacion"))
    if re.search(r"\b(interventor\w*|consultor\w*|asesor\w*|auditor\w*|supervision|evaluador\w*|"
                 r"estructurador\w*|obras? publicas?|contrato de obra|prestacion de servicios|suministros?|"
                 r"apoyo a la gestion|concurso de meritos|gerencia de proyectos?|evaluacion (?:de|del)|"
                 r"estructuracion (?:de|del|tecnica|integral)|aplicacion movil|software)\b",objeto+" "+modalidad):
        return False
    if re.search(r"\bestudios (?:y disenos|de factibilidad)\b", objeto) and not (
            re.search(r"\bfinancia(?:cion|miento)\b",objeto) and "operacion" in objeto):
        return False
    if re.search(r"\b(?:no es|no constituye|sin|distinto de) (?:una? |esquema )?(?:app|asociacion publico privada)\b",objeto):
        return False
    texto=" ".join((objeto,modalidad,tipo))
    explicita=re.search(r"\b(?:asociacion(?:es)? public[oa]s? privad[ao]s?|ley 1508|a p p|app)\b",texto)
    principal=tipo in ("concesion","app","asociacion publico privada") or re.search(
        r"\b(?:concesion(?:ario)?|precalificacion|asociacion publico privada|(?:contrato|proyecto|esquema|modalidad) (?:de |bajo )?app|operacion y mantenimiento)\b",objeto)
    activo=re.search(r"\b(?:infraestructura|vias?|viales?|vial|carreteras?|calzadas?|puentes?|corredor(?:es)?|"
                     r"ferroviari\w*|ferre[oa]s?|ferrocarril|metro|transporte|terminales?|terminal|puertos?|aeropuertos?|"
                     r"aeroportuari\w*|portuari\w*|tunel(?:es)?|muelles?|transmilenio|hospitales?|hospital|salud|"
                     r"educativ\w*|colegios?|escuelas?|universidad|penitenciari\w*|carcel\w*|acueductos?|"
                     r"agua potable|alcantarillado|ptar|ptap|residuos|energia|alumbrado|subestacion|parques?|estadio|edificios?|viviendas?|saneamiento)\b",objeto)
    return bool(explicita and principal and activo)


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
        datos.extend(r for r in lote if es_app(r))
        if len(lote)<1000:
            return datos
    raise ValueError("Corte incompleto")


def consultar(nombre):
    try:
        if nombre=="RUAPP":
            return {"filas":registro_completo(),"completo":True}
        elif nombre=="SECOP II":
            filas=secop()
        else:
            filas=noticias(nombre,descargar(PRENSA[nombre][0]))
        if not filas and nombre!="SECOP II":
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
