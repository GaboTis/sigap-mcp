"""REST API — misma capa de servicios que el MCP, para web/dashboards/bots.

Seguridad: cada ruta exige token con el scope correspondiente (ver app/auth.py).
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.auth import requiere_scope
from app.services import (consultas, contribuyentes, esquema, expedientes,
                          panel, personas, recaudacion)

router = APIRouter()


@router.get('/api/health')
def health():
    return {'status': 'ok', 'servicio': 'sigap-mcp', 'modo': 'solo lectura'}


@router.get('/api/esquema/buscar', dependencies=[Depends(requiere_scope('consultas.read'))])
def api_esquema_buscar(q: str = Query('', max_length=80)):
    """Diccionario de datos: busca tablas por nombre, dominio o sinónimos."""
    return esquema.buscar_esquema(q)


@router.get('/api/esquema/tabla', dependencies=[Depends(requiere_scope('consultas.read'))])
def api_esquema_tabla(tabla: str = Query(..., max_length=60)):
    """Diccionario + columnas reales + muestra de una tabla."""
    return esquema.esquema_tabla(tabla)


@router.get('/api/expedientes/buscar', dependencies=[Depends(requiere_scope('expedientes.read'))])
def api_buscar_expedientes(q: str, limit: int = Query(10, ge=1, le=50)):
    return expedientes.buscar_expedientes(q, limit)


@router.get('/api/expedientes/detalle', dependencies=[Depends(requiere_scope('expedientes.read'))])
def api_detalle_expediente(numero: int, ano: int = None, letra: str = None):
    det = expedientes.detalle_expediente(numero, ano, letra)
    if det is None:
        raise HTTPException(status_code=404, detail='Expediente no encontrado')
    return det


@router.get('/api/expedientes/listar', dependencies=[Depends(requiere_scope('expedientes.read'))])
def api_listar_expedientes(tema: str = Query('', max_length=80),
                           estado: str = Query('en_curso', max_length=20),
                           limite: int = Query(50, ge=1, le=500)):
    """Listado filtrable de expedientes (por tema y estado, ordenado por antigüedad)."""
    return expedientes.listar_expedientes(tema=tema, estado=estado, limite=limite)


@router.get('/api/expedientes/analitica', dependencies=[Depends(requiere_scope('expedientes.analitica'))])
def api_analitica_expedientes():
    return expedientes.analitica_expedientes()


@router.get('/api/contribuyentes/por-dni', dependencies=[Depends(requiere_scope('contribuyentes.identidad'))])
def api_por_dni(dni: int):
    """Búsqueda por DNI — SOLO para verificación de identidad (agente)."""
    return contribuyentes.buscar_por_dni(dni)


@router.post('/api/contribuyentes/verificar', dependencies=[Depends(requiere_scope('contribuyentes.identidad'))])
def api_verificar_identidad(body: dict):
    """Verificación determinística: compara la respuesta del usuario con el padrón."""
    dni = int(body.get('dni') or 0)
    nomenclatura = str(body.get('nomenclatura') or '').strip()
    respuesta = str(body.get('respuesta') or '').strip()
    if dni <= 0 or not nomenclatura or not respuesta:
        raise HTTPException(status_code=400, detail='dni, nomenclatura y respuesta son requeridos')
    return contribuyentes.verificar_identidad(dni, nomenclatura, respuesta)


@router.get('/api/contribuyentes/deuda', dependencies=[Depends(requiere_scope('contribuyentes.deuda'))])
def api_deuda_contribuyente(codigo: str):
    d = contribuyentes.deuda_contribuyente(codigo)
    if d is None:
        raise HTTPException(status_code=404, detail='Contribuyente no encontrado en el padrón')
    return d


@router.get('/api/contribuyentes/direccion', dependencies=[Depends(requiere_scope('contribuyentes.deuda'))])
def api_buscar_direccion(q: str, limit: int = Query(12, ge=1, le=50)):
    """Busca parcelas por dirección: "Gral Mariano Acha Sur 3275, J5425 San Juan".

    Toma la dirección del catastro (CALLE + NUMERO) y tolera abreviaturas,
    direccionales, CP/ciudad y números inexistentes (devuelve los más cercanos).
    """
    return contribuyentes.buscar_direccion(q, limit)

@router.get('/api/contribuyentes/unidades', dependencies=[Depends(requiere_scope('contribuyentes.deuda'))])
def api_unidades_contribuyente(nomenclatura: str, limit: int = Query(80, ge=1, le=200)):
    """Unidades del mismo inmueble (torres y departamentos) de una nomenclatura.

    En el padrón cada unidad es un contribuyente propio; las de un mismo
    edificio comparten el prefijo de bloque de la nomenclatura y la torre de la
    dirección fiscal. Sirve para elegir al contribuyente de un departamento a
    partir de la parcela maestra del terreno.
    """
    u = contribuyentes.unidades_de_inmueble(nomenclatura, limit)
    if u is None:
        raise HTTPException(status_code=404, detail='Nomenclatura no encontrada en el padrón')
    return u

@router.get('/api/contribuyentes/buscar', dependencies=[Depends(requiere_scope('contribuyentes.buscar'))])
def api_buscar_contribuyentes(q: str, limit: int = Query(10, ge=1, le=50)):
    return contribuyentes.buscar_contribuyentes(q, limit)


@router.get('/api/personas/buscar', dependencies=[Depends(requiere_scope('contribuyentes.buscar'))])
def api_buscar_persona(apellido: str = Query(..., max_length=60),
                       nombre: str = Query(None, max_length=60)):
    """Cazador de apellidos: todas las variantes de escritura en toda la base."""
    return personas.buscar_persona(apellido, nombre)


@router.get('/api/recaudacion', dependencies=[Depends(requiere_scope('recaudacion'))])
def api_recaudacion():
    return recaudacion.resumen_recaudacion()


@router.get('/api/recaudacion/ejecucion', dependencies=[Depends(requiere_scope('recaudacion'))])
def api_ejecucion(ejercicio: int = None, top: int = Query(10, ge=1, le=50)):
    return recaudacion.ejecucion_presupuestaria(ejercicio, top)


@router.get('/api/recaudacion/canales', dependencies=[Depends(requiere_scope('recaudacion'))])
def api_canales(anio: int = None):
    """Recaudación del año por canal (cajas, colectores, MP, agentes, banco)."""
    return recaudacion.canales_recaudacion(anio)


@router.get('/api/recaudacion/anulaciones', dependencies=[Depends(requiere_scope('recaudacion'))])
def api_anulaciones(anio: int = None, limit: int = Query(20, ge=1, le=50), mes: int = None):
    """Cobros anulados del año: total por mes y últimos registros con motivo."""
    return recaudacion.anulaciones(anio, limit, mes)


@router.get('/api/recaudacion/colectores', dependencies=[Depends(requiere_scope('recaudacion'))])
def api_colectores(anio: int = None):
    """Ranking de colectores con recaudación y deuda del padrón asignada."""
    return recaudacion.colectores(anio)


@router.get('/api/recaudacion/medios', dependencies=[Depends(requiere_scope('recaudacion'))])
def api_medios(anio: int = None):
    """Composición mensual de la recaudación: efectivo, depósito/cheque, digital."""
    return recaudacion.medios_pago(anio)


@router.get('/api/recaudacion/cobros-del-dia', dependencies=[Depends(requiere_scope('recaudacion'))])
def api_cobros_del_dia():
    """Cobros de HOY discriminados: total, por tipo de boleta, partida y cobrador."""
    return recaudacion.cobros_del_dia()


@router.get('/api/panel/kpis', dependencies=[Depends(requiere_scope('kpis'))])
def api_kpis_ejecutivos():
    return panel.kpis_ejecutivos()


# ── Consultas SQL del agente (solo lectura, con guardas) ──────

@router.get('/api/consulta/esquema', dependencies=[Depends(requiere_scope('sql.consultas'))])
def api_listar_tablas(filtro: str = Query('', max_length=100)):
    """Catálogo de tablas de SIGAP con cantidad de filas (para que el agente arme SQL)."""
    return consultas.listar_tablas(filtro)


@router.get('/api/consulta/columnas', dependencies=[Depends(requiere_scope('sql.consultas'))])
def api_columnas_tabla(tabla: str = Query(..., max_length=100)):
    """Columnas de una tabla de SIGAP."""
    return consultas.columnas_tabla(tabla)


@router.post('/api/consulta/sql', dependencies=[Depends(requiere_scope('sql.consultas'))])
def api_ejecutar_sql(body: dict):
    """Ejecuta una consulta SELECT generada por el agente (validada y limitada)."""
    sql = str(body.get('sql') or '').strip()
    if not sql:
        raise HTTPException(status_code=400, detail='El campo "sql" es requerido.')
    resultado = consultas.ejecutar_sql(sql)
    if not resultado.get('ok'):
        raise HTTPException(status_code=422, detail=resultado.get('error', 'Error en la consulta'))
    return resultado


@router.post('/api/consulta/sql-batch', dependencies=[Depends(requiere_scope('sql.consultas'))])
def api_ejecutar_sql_batch(body: dict):
    """Ejecuta VARIAS consultas SELECT (máx. 6) en una sola llamada."""
    resultado = consultas.ejecutar_consultas(body.get('consultas', []))
    if not resultado.get('ok'):
        raise HTTPException(status_code=422, detail=resultado.get('error', 'Error en las consultas'))
    return resultado


@router.post('/api/consulta/exportar', dependencies=[Depends(requiere_scope('sql.consultas'))])
def api_exportar(body: dict):
    """Ejecuta VARIAS consultas SELECT con tope amplio para EXPORTAR a planillas
    (hasta 5.000 filas por consulta, mismas guardas de solo lectura)."""
    resultado = consultas.exportar_consultas(body.get('consultas', []))
    if not resultado.get('ok'):
        raise HTTPException(status_code=422, detail=resultado.get('error', 'Error en las consultas'))
    return resultado
