"""Servicio de contribuyentes y deuda (padrón DWH oficial).

La deuda del padrón sale de la tabla DWH más reciente (DWH_Deudas_Items_YYYYMM).
Los snapshots acumulan una fila POR DÍA por nomencla → la deuda real es la fila
más reciente por nomencla (ROW_NUMBER por FechaActualizacion). Coincide con el
padrón SIGAP (validado en QA).
"""
from app import oraculo_deuda
from app.db import get_conn


def _ultima_tabla_dwh(cur):
    cur.execute(
        "SELECT MAX(table_name) FROM INFORMATION_SCHEMA.TABLES "
        "WHERE table_name LIKE 'DWH_Deudas_Items_%' AND table_name NOT LIKE '%web%'")
    row = cur.fetchone()
    return row[0] if row and row[0] else None


def deuda_contribuyente(codigo):
    """Deuda de un contribuyente (por nomenclatura, ej. IM344002000008).

    La cuenta sale del ORÁCULO DE DEUDA (app/oraculo_deuda.py), la misma
    fuente única que usan la app web, el mapa, el panel y el bot:
    padrón DWH oficial (TotalGral + InteresCertEjec) para IM/CO/CM/PT y
    cálculo interno para CG/DC/JF/PN/MA.
    """
    codigo = str(codigo or '').strip()
    if not codigo:
        return None

    conn = get_conn()
    cur = conn.cursor()

    # Identidad: padrón DWH si existe, si no contribu
    identidad = None
    tabla = _ultima_tabla_dwh(cur)
    if tabla:
        # PERFORMANCE: TOP 1 por nomencla (sin ROW_NUMBER sobre toda la
        # historia — la tabla tiene millones de filas y sin índices).
        cur.execute(f"""
            SELECT TOP 1 Nomencla, NombreRazonSocial, Domicilio, tipocontribuyente, Nombre_Barrio
            FROM [{tabla}] WITH (NOLOCK)
            WHERE Nomencla = ?
            ORDER BY CONVERT(datetime, FechaActualizacion, 103) DESC""", (codigo,))
        r = cur.fetchone()
        if r:
            identidad = {'nomenclatura': str(r[0]), 'nombre': str(r[1] or ''),
                         'domicilio': str(r[2] or ''), 'tipo': str(r[3] or ''),
                         'barrio': str(r[4] or '')}
    if not identidad:
        cur.execute("SELECT TOP 1 NOMENCLA, RAZONSOCI, TIPOCONTRIBUYENTE "
                    "FROM contribu c WITH (NOLOCK) WHERE c.NOMENCLA = ?", (codigo,))
        fila = cur.fetchone()
        if not fila:
            conn.close()
            return None
        identidad = {'nomenclatura': str(fila[0]), 'nombre': str(fila[1] or ''),
                     'domicilio': '', 'tipo': str(fila[2] or ''), 'barrio': ''}

    reg = oraculo_deuda.deuda_de_nomencla(conn, codigo, identidad['tipo'], tabla)
    conn.close()
    if not reg:
        return None
    return {
        'nomenclatura': identidad['nomenclatura'],
        'nombre': identidad['nombre'],
        'domicilio': identidad['domicilio'],
        'tipo': identidad['tipo'],
        'barrio': identidad['barrio'],
        'deuda': {
            'boletas': reg.get('boletas', 0),
            'planes_pago': reg.get('planes_pago', 0),
            'certificados': reg.get('certificados', 0),
            'valores': reg.get('valores', 0),
            'total': reg.get('total', 0),
        },
        'actualizado': reg.get('actualizado'),
        'fuente': reg.get('fuente'),
    }


def _deuda_interna(codigo):
    """Cálculo interno para tipos sin padrón (CG, DC, JF, PN, MA):
    cuotas pendientes netas de pagos por boleta + planes + certificados."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT TOP 1 c.NOMENCLA, c.RAZONSOCI, c.TIPOCONTRIBUYENTE
            FROM contribu c WITH (NOLOCK) WHERE c.NOMENCLA = ?""", (codigo,))
        fila = cur.fetchone()
        if not fila:
            return None
        cur.execute("""
            SELECT ISNULL(SUM((CASE WHEN IMPORTE0 > 0 THEN IMPORTE0 - ISNULL(DESCTO0,0) ELSE 0 END)
                            + (CASE WHEN ISNULL(IMPORTE1,0) > 0 THEN IMPORTE1 ELSE 0 END)
                            + (CASE WHEN ISNULL(IMPORTE2,0) > 0 THEN IMPORTE2 + ISNULL(RECARGO2,0) ELSE 0 END)
                            + (CASE WHEN ISNULL(IMPORTE3,0) > 0 THEN IMPORTE3 + ISNULL(RECARGO3,0) ELSE 0 END)), 0)
            FROM boletas WITH (NOLOCK) WHERE NOMENCLA = ? AND ANULA = 0""", (codigo,))
        brutas = float(cur.fetchone()[0] or 0)
        cur.execute("""SELECT ISNULL(SUM(ci.total),0) FROM cobritem ci WITH (NOLOCK)
                       INNER JOIN cobros c WITH (NOLOCK) ON ci.NROCOBRO = c.NROCOBRO
                       WHERE c.ANULADO = 0 AND c.NOMENCLA = ? AND ci.BOLETA IS NOT NULL""", (codigo,))
        pagos = float(cur.fetchone()[0] or 0)
        boletas = max(0.0, brutas - pagos)
        cur.execute("""SELECT ISNULL(SUM(CASE WHEN TOTALDEUDA - MONTOPAGADO > 0
                                THEN TOTALDEUDA - MONTOPAGADO ELSE 0 END),0)
                       FROM planpago WITH (NOLOCK) WHERE NOMENCLA = ? AND ANULA = 0 AND ESTADO IN (0,1,3)""",
                    (codigo,))
        planes = float(cur.fetchone()[0] or 0)
        cur.execute("""SELECT ISNULL(SUM(CAPITAL + INTERESES),0)
                       FROM certejec WITH (NOLOCK) WHERE NOMENCLA = ? AND ANULA = 0 AND ESTADO IN (1,2,3)""",
                    (codigo,))
        certs = float(cur.fetchone()[0] or 0)
        return {
            'nomenclatura': str(fila[0]).strip(),
            'nombre': (fila[1] or '').strip(),
            'domicilio': '',
            'tipo': str(fila[2] or '').strip(),
            'barrio': '',
            'deuda': {
                'boletas': round(boletas, 2),
                'planes_pago': round(planes, 2),
                'certificados': round(certs, 2),
                'valores': 0.0,
                'total': round(boletas + planes + certs, 2),
            },
            'actualizado': '',
            'fuente': 'operativo (tipo sin padrón)',
        }
    finally:
        conn.close()


def buscar_contribuyentes(q, limit=10):
    """Busca en el padrón DWH por nomenclatura o nombre (todas las palabras)."""
    import re as _re
    q = str(q or '').strip()
    if not q:
        return {'total': 0, 'resultados': []}
    limit = max(1, min(int(limit or 10), 50))
    like = f'%{q}%'
    # Palabras para coincidencia AND en el nombre (soporta espacios múltiples
    # en la base: 'PEREIRA  GISELA' matchea con 'pereira gisela').
    palabras = [p for p in _re.split(r'\s+', q.replace(',', ' ')) if p]

    conn = get_conn()
    cur = conn.cursor()
    tabla = _ultima_tabla_dwh(cur)
    if not tabla:
        conn.close()
        return {'total': 0, 'resultados': []}

    cond_nombre = ' AND '.join(['NombreRazonSocial LIKE ?'] * len(palabras)) \
        if palabras else '1=0'
    params = [like] + [f'%{p}%' for p in palabras]
    # Rango del DÍA más reciente (cada fila tiene su propio timestamp)
    # Alias 'DeudaTotal' (no 'Total': la tabla DWH tiene una columna Total y
    # el ORDER BY por el alias quedaba ambiguo → error 209).
    cur.execute(f"""
        SELECT TOP {limit} Nomencla, NombreRazonSocial, Domicilio, tipocontribuyente,
               Nombre_Barrio, TotalGral + ISNULL(InteresCertEjec, 0) as DeudaTotal,
               COUNT(*) OVER() as total
        FROM [{tabla}] WITH (NOLOCK)
        WHERE FechaActualizacion >= (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK))
          AND FechaActualizacion < DATEADD(day, 1, (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK)))
          AND (Nomencla LIKE ? OR ({cond_nombre}))
        ORDER BY DeudaTotal DESC""", params)
    raw = cur.fetchall()
    conn.close()

    total = int(raw[0][6]) if raw else 0
    resultados = [{
        'nomenclatura': str(r[0]), 'nombre': str(r[1] or ''), 'domicilio': str(r[2] or ''),
        'tipo': str(r[3] or ''), 'barrio': str(r[4] or ''), 'deuda_total': float(r[5] or 0),
    } for r in raw]
    return {'total': total, 'resultados': resultados}


def buscar_por_dni(dni):
    """Busca contribuyentes por DNI (para verificación de identidad).

    Busca en contribu (DNIOCUIT o DNI) y une el padrón DWH para nombre,
    domicilio y deuda. Devuelve los datos completos al LLM — el agente es
    responsable de NO mostrarlos al usuario antes de la verificación.
    """
    dni = int(dni or 0)
    if dni <= 0:
        return {'total': 0, 'resultados': []}

    conn = get_conn()
    cur = conn.cursor()
    tabla = _ultima_tabla_dwh(cur)

    cur.execute("""
        SELECT c.NOMENCLA, c.TIPOCONTRIBUYENTE, c.RAZONSOCI,
               RTRIM(ISNULL(c.CALLEFISCAL,'')) + ' ' + ISNULL(CAST(c.NUMEROFISCAL AS varchar), '') as domicilio,
               ISNULL(c.BARRIO,'') as barrio,
               CASE WHEN c.FECHABAJA = CONVERT(datetime,'1900-01-01') THEN 1 ELSE 0 END as activo
        FROM contribu c WITH (NOLOCK)
        WHERE (c.DNIOCUIT = ? OR c.DNI = ?)
        ORDER BY activo DESC""", (dni, dni))
    filas = cur.fetchall()
    conn.close()
    if not filas:
        return {'total': 0, 'dni': dni, 'resultados': []}

    resultados = []
    for r in filas[:10]:
        nomencla = str(r[0]).strip()
        resultados.append({
            'nomenclatura': nomencla,
            'tipo': str(r[1] or '').strip(),
            'nombre': str(r[2] or '').strip(),
            'domicilio': str(r[3] or '').strip(),
            'barrio': str(r[4] or '').strip(),
            'activo': bool(r[5]),
        })

    # Enriquecer con la deuda del padrón (sin volver a abrir otra conexión pesada)
    if tabla and resultados:
        conn = get_conn()
        cur = conn.cursor()
        nomenclas = [x['nomenclatura'] for x in resultados]
        placeholders = ','.join('?' * len(nomenclas))
        # PERFORMANCE: solo el día más reciente (sin ROW_NUMBER sobre la historia)
        cur.execute(f"""
            SELECT Nomencla, TotalGral
            FROM [{tabla}] WITH (NOLOCK)
            WHERE Nomencla IN ({placeholders})
              AND FechaActualizacion >= (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK))
              AND FechaActualizacion < DATEADD(day, 1, (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK)))""",
            nomenclas)
        deudas = {str(r[0]): float(r[1] or 0) for r in cur.fetchall()}
        conn.close()
        for x in resultados:
            x['deuda_total'] = round(deudas.get(x['nomenclatura'], 0), 2)

    return {'total': len(resultados), 'dni': dni, 'resultados': resultados}


def _normalizar(texto):
    """Normaliza para comparar: mayúsculas, sin acentos, espacios colapsados."""
    import unicodedata
    t = unicodedata.normalize('NFKD', str(texto or '')).encode('ascii', 'ignore').decode()
    return ' '.join(t.upper().split())


def verificar_identidad(dni, nomenclatura, respuesta):
    """Verifica la identidad comparando la respuesta del usuario con el padrón.

    Reglas de coincidencia (sobre texto normalizado):
    - respuesta == calle completa (ej. "CANO 0")
    - respuesta == calle sin número (ej. "CANO" contra "CANO 0")
    - respuesta == nombre del titular
    - respuesta contenida en la calle registrada
    """
    datos = buscar_por_dni(dni)
    cuenta = next((x for x in datos.get('resultados', [])
                   if x['nomenclatura'] == str(nomenclatura).strip()), None)
    if not cuenta:
        return {'verificada': False, 'motivo': 'La cuenta no corresponde al DNI indicado.'}

    resp_n = _normalizar(respuesta)
    if not resp_n:
        return {'verificada': False, 'motivo': 'Respuesta vacía.'}

    calle_n = _normalizar(cuenta['domicilio'])
    nombre_n = _normalizar(cuenta['nombre'])
    calle_sin_numero = ' '.join(calle_n.split(' ')[:-1]) if ' ' in calle_n else calle_n

    coincide = (resp_n == calle_n or resp_n == calle_sin_numero or resp_n == nombre_n
                or resp_n in calle_n)
    return {
        'verificada': coincide,
        'cuenta': cuenta['nomenclatura'],
        'motivo': 'Identidad verificada.' if coincide else
                  'La respuesta no coincide con el dato registrado en el padrón.',
    }


def resumen_deuda():
    """Deuda municipal total del padrón (por componente y tipo de contribuyente)."""
    conn = get_conn()
    cur = conn.cursor()
    tabla = _ultima_tabla_dwh(cur)
    if not tabla:
        conn.close()
        return None

    # PERFORMANCE: solo las filas del día más reciente (una por nomencla).
    # Sin ROW_NUMBER sobre toda la historia (millones de filas sin índices).
    cur.execute(f"""
        SELECT COUNT(*), SUM(TotalBoleta), SUM(TotalPlanPago), SUM(TotalCertEjec),
               SUM(TotalValores), SUM(TotalGral)
        FROM [{tabla}] WITH (NOLOCK)
        WHERE FechaActualizacion >= (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK))
          AND FechaActualizacion < DATEADD(day, 1, (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK)))""")
    n, boletas, planes, cert, valores, total = cur.fetchone()

    cur.execute(f"""
        SELECT tipocontribuyente, COUNT(*), SUM(TotalGral)
        FROM [{tabla}] WITH (NOLOCK)
        WHERE FechaActualizacion >= (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK))
          AND FechaActualizacion < DATEADD(day, 1, (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK)))
        GROUP BY tipocontribuyente ORDER BY 3 DESC""")
    por_tipo = [{'tipo': str(r[0]), 'contribuyentes': int(r[1]), 'deuda': float(r[2] or 0)}
                for r in cur.fetchall()]
    conn.close()

    return {
        'contribuyentes_con_deuda': int(n or 0),
        'total': float(total or 0),
        'componentes': {'boletas': float(boletas or 0), 'planes_pago': float(planes or 0),
                        'certificados': float(cert or 0), 'valores': float(valores or 0)},
        'por_tipo': por_tipo,
        'fuente': tabla,
    }

# ── Unidades de un inmueble (torres y departamentos) ────────────────────────
import re as _re_unidades

_RE_TORRE = _re_unidades.compile(r'\b([TM])\s*0?(\d{1,3})\b', _re_unidades.I)
_RE_PISO = _re_unidades.compile(r'\bP\s*(B|\d{1,2})\b|\b(\d{1,2})\s*°?\s*P\b', _re_unidades.I)
_RE_DPTO = _re_unidades.compile(r'\bD\s*([A-Z])\b|\bDPTO\.?\s*([A-Z0-9]{1,4})\b', _re_unidades.I)


def partir_direccion_unidad(calle):
    """Separa la dirección fiscal de una unidad en (torre, piso, depto).

    En el padrón las unidades de un edificio se registran con la dirección
    fiscal codificada: "<calle> T<torre> P<piso> D<depto>" (o M<manzana>,
    "MJE<edificio>" en barrios como C.G.T.). Devuelve cadenas vacías cuando el
    dato no está codificado. Primero se prueba el formato con espacios
    ("L.CAÑITAS T11 P1 DC") y, si no hay inmueble, el formato compacto
    ("B°C.G.T. S4MJE7PBD25").
    """
    s = str(calle or '').upper()
    torre = piso = depto = ''
    m = _RE_TORRE.search(s)
    if m:
        torre = f'{m.group(1)}{int(m.group(2))}'
    m = _RE_PISO.search(s)
    if m:
        piso = (m.group(1) or m.group(2) or '').upper()
    m = _RE_DPTO.search(s)
    if m:
        depto = (m.group(1) or m.group(2) or '').upper()
    if not torre:
        tc, pc, dc = _partir_compacto(s)
        if tc:
            torre = tc
            piso = piso or pc
            depto = depto or dc
    return torre, piso, depto


# Estructura de la nomenclatura del padrón de Rawson:
#   IM + SECCION(2) + PARCELA(6) + PISO(2) + DEPTO(2)   (12 dígitos)
# La sección+parcela identifica el TERRENO; piso y depto, la partida dentro de él.
_RE_NOMENCLA = _re_unidades.compile(r'^([A-Z]{2})(\d{2})(\d{6})(\d{2})(\d{2})$')


def partes_nomenclatura(nomenclatura):
    """Descompone la nomenclatura en tipo, sección, parcela, piso y depto.

    Devuelve None si no tiene la estructura esperada.
    """
    m = _RE_NOMENCLA.match(str(nomenclatura or '').strip().upper())
    if not m:
        return None
    return {'tipo': m.group(1), 'seccion': m.group(2), 'parcela': m.group(3),
            'piso': m.group(4), 'depto': m.group(5)}


def _neto_boleta_sql(alias='b'):
    """Expresión SQL del importe neto de una boleta (sin descuentos, con recargos).

    Sin paréntesis extra por CASE: el driver ODBC 17 falla al preparar la
    variante con paréntesis anidados cuando lleva parámetros.
    """
    return (f"CASE WHEN {alias}.IMPORTE0>0 THEN {alias}.IMPORTE0-ISNULL({alias}.DESCTO0,0) ELSE 0 END"
            f" + CASE WHEN ISNULL({alias}.IMPORTE1,0)>0 THEN {alias}.IMPORTE1 ELSE 0 END"
            f" + CASE WHEN ISNULL({alias}.IMPORTE2,0)>0 THEN {alias}.IMPORTE2+ISNULL({alias}.RECARGO2,0) ELSE 0 END"
            f" + CASE WHEN ISNULL({alias}.IMPORTE3,0)>0 THEN {alias}.IMPORTE3+ISNULL({alias}.RECARGO3,0) ELSE 0 END")


def unidades_de_inmueble(nomenclatura, limit=120):
    """Partidas del mismo terreno (sección + parcela) con sus contribuyentes.

    La nomenclatura se compone de IM + sección(2) + parcela(6) + piso(2) +
    depto(2): todas las partidas que comparten sección+parcela son el mismo
    terreno (torres, edificios, lotes subdivididos). Cada partida trae su
    piso/depto, el titular del padrón y la deuda oficial; además, los
    contribuyentes que registra la cuenta (boletas agrupadas por DNI/CUIT,
    porque una partida puede tener más de un responsable).
    """
    codigo = str(nomenclatura or '').strip().upper()
    if not codigo:
        return None
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT TOP 1 NOMENCLA, RAZONSOCI, CALLEFISCAL FROM contribu c WITH (NOLOCK) "
                    "WHERE c.NOMENCLA = ?", (codigo,))
        fila = cur.fetchone()
        if not fila:
            solo_digitos = ''.join(ch for ch in codigo if ch.isdigit())
            if solo_digitos:
                cur.execute("SELECT TOP 1 NOMENCLA, RAZONSOCI, CALLEFISCAL FROM contribu c WITH (NOLOCK) "
                            "WHERE c.NOMENCLACATAS = ?", (solo_digitos,))
                fila = cur.fetchone()
        if not fila:
            return None
        nomen = str(fila[0]).strip().upper()
        propio = str(fila[1] or '').strip()
        calle = str(fila[2] or '').strip()
        partes = partes_nomenclatura(nomen)
        base = nomen[:10]

        cur.execute("SELECT NOMENCLA, RAZONSOCI, CALLEFISCAL FROM contribu c WITH (NOLOCK) "
                    "WHERE c.NOMENCLA LIKE ?", (base + '%',))
        filas = cur.fetchall() or []
        partidas = []
        for n, razon, dirf in filas:
            n = str(n or '').strip().upper()
            p = partes_nomenclatura(n) or {}
            t, _, _ = partir_direccion_unidad(dirf)
            partidas.append({
                'nomenclatura': n,
                'nombre': str(razon or '').strip(),
                'direccion': str(dirf or '').strip(),
                'edificio': t,
                'piso': (p.get('piso') or '').lstrip('0') or ('0' if p.get('piso') else ''),
                'depto': (p.get('depto') or '').lstrip('0'),
            })
        # primero los que tienen edificio identificado, luego los de dirección desconocida
        partidas.sort(key=lambda u: (0 if u['edificio'] else 1, u['edificio'] or '', int(u['piso'] or 0), u['depto'] or ''))
        total_partidas = len(partidas)
        partidas = partidas[:limit]

        if partidas:
            noms = [u['nomenclatura'] for u in partidas]
            marcas = ','.join('?' * len(noms))
            tabla = _ultima_tabla_dwh(cur)
            if tabla:
                cur.execute(f"""
                    SELECT Nomencla, TotalGral + ISNULL(InteresCertEjec, 0) AS deuda
                    FROM [{tabla}] WITH (NOLOCK)
                    WHERE Nomencla IN ({marcas})
                      AND FechaActualizacion >= (SELECT MAX(CONVERT(date, FechaActualizacion)) FROM [{tabla}] WITH (NOLOCK))""",
                            noms)
                deudas = {str(r[0]).strip().upper(): float(r[1] or 0) for r in (cur.fetchall() or [])}
            else:
                deudas = {}
            # contribuyentes por partida: cuentas separadas por DNI/CUIT en boletas
            cur.execute(f"""
                SELECT b.NOMENCLA, b.DNIOCUIT, SUM({_neto_boleta_sql('b')}) AS bruto
                FROM boletas b WITH (NOLOCK)
                WHERE b.NOMENCLA IN ({marcas}) AND b.ANULA = 0 AND b.DNIOCUIT > 0
                GROUP BY b.NOMENCLA, b.DNIOCUIT""", noms)
            por_partida = {}
            for n, dni, bruto in (cur.fetchall() or []):
                por_partida.setdefault(str(n).strip().upper(), []).append(
                    {'dni': str(int(dni)), 'boletas_netas': round(float(bruto or 0), 2)})
            # nombres de los responsables
            dnis = sorted({c['dni'] for lst in por_partida.values() for c in lst})
            nombres = {}
            if dnis:
                marcas_dni = ','.join('?' * len(dnis))
                cur.execute(f"SELECT DISTINCT DNIOCUIT, RAZONSOCI FROM contribu WITH (NOLOCK) "
                            f"WHERE DNIOCUIT IN ({marcas_dni})", dnis)
                for d, razon in (cur.fetchall() or []):
                    nombres.setdefault(str(int(d)), str(razon or '').strip())
            for u in partidas:
                u['deuda_total'] = round(deudas.get(u['nomenclatura'], 0.0), 2)
                contris = por_partida.get(u['nomenclatura'], [])
                for c in contris:
                    c['nombre'] = nombres.get(c['dni'], '')
                u['contribuyentes'] = contris

        return {
            'nomenclatura': nomen,
            'nombre': propio,
            'calle': calle,
            'seccion': (partes or {}).get('seccion'),
            'parcela': (partes or {}).get('parcela'),
            'piso': (partes or {}).get('piso'),
            'depto': (partes or {}).get('depto'),
            'total': total_partidas,
            'unidades': partidas,
        }
    finally:
        conn.close()

# ── parser compacto: inmuebles codificados sin espacios ─────────────────────
# Barrios como C.G.T. usan "B°C.G.T. S4MJE7PBD25" = sector, MJE (edificio),
# piso (PB/P1...) y depto. Se intenta después del parser con espacios.
_RE_COMP_INMUEBLE = _re_unidades.compile(r'(?:MJE|MJ|EDIF(?:ICIO)?|MONOBLOCK|TORRE|T)(\d{1,4})', _re_unidades.I)
_RE_COMP_PISO_DEPTO = _re_unidades.compile(r'(PB|P(\d{1,2}))(?:D(\d{1,3}|[A-Z]))?', _re_unidades.I)


def _partir_compacto(calle):
    """Parser para direcciones codificadas sin espacios (ej. S4MJE7PBD25)."""
    c = _re_unidades.sub(r'[^A-Z0-9]', '', str(calle or '').upper())
    m = _RE_COMP_INMUEBLE.search(c)
    if not m:
        return '', '', ''
    bruto = m.group(0)
    tipo = _re_unidades.sub(r'\d+$', '', bruto).upper()
    num = int(m.group(1))
    torre = ('MJE' if tipo.startswith(('MJE', 'MJ', 'EDIF')) else tipo[0]) + str(num)
    piso = depto = ''
    m2 = _RE_COMP_PISO_DEPTO.search(c[m.end():])
    if m2:
        piso = (m2.group(1) or '').upper()
        if piso.startswith('P') and len(piso) > 2:
            piso = piso[1:]
        if piso == 'P':
            piso = ''
        depto = (m2.group(3) or '').upper()
    return torre, piso, depto

# ── Búsqueda por dirección (calle + número, con CP/ciudad) ──────────────────
import unicodedata as _unicodedata

_ABREV_CALLE = {
    'GRAL': 'GENERAL', 'AV': 'AVENIDA', 'AVDA': 'AVENIDA', 'BO': 'BARRIO', 'B': 'BARRIO',
    'DR': 'DOCTOR', 'DRA': 'DOCTORA', 'MONS': 'MONSENOR', 'ING': 'INGENIERO',
    'PROF': 'PROFESOR', 'CNEL': 'CORONEL', 'TTE': 'TENIENTE', 'SGTO': 'SARGENTO',
    'CBO': 'CABO', 'PJE': 'PASAJE', 'PJ': 'PASAJE', 'MTRO': 'MAESTRO', 'STA': 'SANTA',
    'STO': 'SANTO', 'GOB': 'GOBERNADOR', 'INT': 'INTENDENTE', 'NAC': 'NACIONAL',
    'PROV': 'PROVINCIAL', 'M': 'MONSEÑOR', 'SG': 'SARGENTO',
}
_GENERICAS_CALLE = {'SUR', 'NORTE', 'ESTE', 'OESTE', 'BIS', 'CALLE', 'AVENIDA', 'PASAJE',
                    'DE', 'DEL', 'LA', 'LAS', 'LOS', 'EL', 'Y', 'E', 'AL', 'A'}


def _sin_acentos(s):
    s = _unicodedata.normalize('NFD', str(s or ''))
    return ''.join(c for c in s if _unicodedata.category(c) != 'Mn')


def _tokens_calle(nombre):
    """Tokens normalizados de un nombre de calle (para comparar con tolerancia)."""
    txt = _sin_acentos(nombre).upper().replace('.', ' ').replace('-', ' ')
    toks = []
    for t in txt.split():
        t = _ABREV_CALLE.get(t, t)
        if t and t not in _GENERICAS_CALLE:
            toks.append(t)
    return toks


def buscar_direccion(q, limit=12):
    """Busca parcelas por dirección: "<calle> <número>[, CP ciudad]".

    La dirección del catastro está en la tabla `catastro` (CALLE + NUMERO +
    NOMENCLATU). Se toleran abreviaturas (Gral↔General), direccionales
    (Sur/Norte), acentos, el código postal/ciudad al final y palabras extra
    (ej. "Gral Mariano Acha Sur" ↔ "GRAL ACHA"). Si el número exacto no
    existe en el catastro, devuelve los números más cercanos de esa calle.
    """
    import re as _re
    s = str(q or '').strip()
    vacio = {'consulta': s, 'calle': '', 'numero': None, 'exacto': False, 'resultados': []}
    if not s:
        return vacio
    # tramo principal: antes de la primera coma (el resto suele ser CP/ciudad)
    principal = s.split(',')[0]
    principal = _re.sub(r'\b[A-Za-z]{1,2}\d{4}\b', ' ', principal)          # J5425
    principal = _re.sub(r'\b(?:CP|C\.?P\.?)\s*\d{4}\b', ' ', principal, flags=_re.I)
    principal = principal.strip()
    # número: el último número del tramo principal (solo si es la parte final de la dirección)
    tokens = principal.split()
    numero = None
    calle_partes = tokens
    if tokens and _re.fullmatch(r'\d{1,5}[A-Za-z]?', tokens[-1]):
        numero = int(_re.match(r'\d{1,5}', tokens[-1]).group(0))
        calle_partes = tokens[:-1]
    calle_q = ' '.join(calle_partes)
    toks_q = set(_tokens_calle(calle_q))
    if not toks_q:
        return vacio

    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("SELECT DISTINCT LTRIM(RTRIM(CALLE)) FROM catastro WITH (NOLOCK) "
                    "WHERE CALLE IS NOT NULL AND LTRIM(RTRIM(CALLE)) <> ''")
        calles = [str(r[0]) for r in (cur.fetchall() or [])]
        mejor = None
        for c in calles:
            tc = set(_tokens_calle(c))
            if not tc:
                continue
            inter = len(tc & toks_q)
            if not inter:
                continue
            score = 2 * inter / (len(tc) + len(toks_q))    # Dice
            if tc == toks_q:
                score += 1.0
            if mejor is None or score > mejor[0]:
                mejor = (score, c)
        if not mejor:
            return vacio
        calle = mejor[1]
        cur.execute("SELECT CALLE, NUMERO, NOMENCLATU, NOMBRE FROM catastro WITH (NOLOCK) "
                    "WHERE LTRIM(RTRIM(CALLE)) = ? ORDER BY NUMERO", (calle,))
        filas = cur.fetchall() or []
    finally:
        conn.close()

    def _num(v):
        m = _re.match(r'\s*(\d{1,5})', str(v or ''))
        return int(m.group(1)) if m else None

    cands = []
    for r in filas:
        nomen = _re.sub(r'\s+', '', str(r[2] or '')).upper()
        cands.append({'calle': str(r[0] or '').strip(), 'numero': str(r[1] or '').strip(),
                      'nomenclatura': nomen, 'nombre': str(r[3] or '').strip(),
                      'nc2': nomen if nomen[:2].isalpha() else 'IM' + nomen})
    exacto = False
    if numero is not None:
        con_num = [c for c in cands if _num(c['numero']) is not None]
        exacto = any(_num(c['numero']) == numero for c in con_num)
        con_num.sort(key=lambda c: (abs(_num(c['numero']) - numero), _num(c['numero']), c['nombre']))
        cands = con_num
    else:
        cands.sort(key=lambda c: (_num(c['numero']) is None, _num(c['numero']) or 0, c['nombre']))
    vistos = set()
    out = []
    for c in cands:
        if c['nomenclatura'] in vistos:
            continue
        vistos.add(c['nomenclatura'])
        out.append(c)
        if len(out) >= limit:
            break
    return {'consulta': s, 'calle': calle, 'numero': numero, 'exacto': exacto, 'resultados': out}
