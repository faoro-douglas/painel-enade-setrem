# -*- coding: utf-8 -*-
"""
Robô de vigilância da legislação do ENADE e da PND.
Lê fontes oficiais e junta tudo que for de ENADE/PND e dos indicadores de
qualidade (CPC, IGC, IDD) — sem perder nada:
  1) INEP — páginas de legislação de ENADE, PND e Indicadores de Qualidade
            (sub-páginas por ano, que o curl lê).
  2) MEC  — mecnormas (API /pesquisa/api/atos), filtrando pelos assuntos
            "ENADE" (153153) e "Prova Nacional Docente - PND" (164503).
Monta a lista COMPLETA de atos (atos.json, mostrada na aba "Legislação" do painel)
e registra as NOVIDADES da semana (novidades_auto.json, aba "Novidades").
Só biblioteca padrão do Python. Roda no GitHub Actions.
"""
import json, re, io, os, gzip, urllib.request, datetime

INEP_URLS = [
 "https://www.gov.br/inep/pt-br/centrais-de-conteudo/legislacao/enade/2026",
 "https://www.gov.br/inep/pt-br/centrais-de-conteudo/legislacao/enade/2025",
 "https://www.gov.br/inep/pt-br/centrais-de-conteudo/legislacao/prova-nacional-docente/2026-1",
 "https://www.gov.br/inep/pt-br/centrais-de-conteudo/legislacao/prova-nacional-docente/2025",
]
# indicadores de qualidade (CPC/IGC/IDD): páginas de legislação por ano (curl lê os links do DOU)
INEP_INDIC_URLS = [
 "https://www.gov.br/inep/pt-br/centrais-de-conteudo/legislacao/indicadores-de-qualidade-da-educacao-superior/2026",
 "https://www.gov.br/inep/pt-br/centrais-de-conteudo/legislacao/indicadores-de-qualidade-da-educacao-superior/2025",
]
MEC_ASSUNTOS = {"ENADE": 153153, "PND": 164503}   # ids de assunto no mecnormas
def mec_url(aid, page=1):
    return ("https://mecnormas.mec.gov.br/pesquisa/api/atos"
            "?exata=false&ordenacao=2&sistema=1&pageSize=40&currentPage=%d&assunto=%d" % (page, aid))

ANO_MIN = 2025                      # ciclo atual (matrizes de licenciatura saíram em 2025)
ATOS = "atos.json"                 # lista completa atual de atos ENADE/PND (para o painel)
NOVI_AUTO = "novidades_auto.json"  # novidades detectadas (aba Novidades)
ATOS_MANUAIS = "atos_manuais.json" # camada fixa: atos verificados à mão que as fontes automáticas não trazem (nunca somem)

# Retificações cuja data de PUBLICAÇÃO não vem do título nem da fonte (o título traz a
# data do edital-mãe, e a origem INEP/DOU não manda dataDePublicacao). Fixadas pelo trecho
# do link. Quando o monitor acusar uma nova retificação, acrescentar a linha aqui.
RET_FIX = {
    "retificacao-740594934": ("27/10/2026", "2026-10-27"),  # ret. 27/10/2026 do Edital 49 (Questionário do Ingressante -> 30/10)
    "edital-de-retificacao-735883304": ("09/09/2026", "2026-09-09"),  # ret. 09/09/2026 do Edital 49 (torna públicas diretrizes/prazos; D.O.U. 09/09, conf. ABMES leg. 5649)
    "edital-730698839": ("10/08/2026", "2026-08-10"),  # republicação 10/08/2026 do Edital 49 (único evento entre 24/04 e 09/09; conf. ABMES leg. 5614, Ed.149 S3 p.58-63)
}

INCLUI = re.compile(r"edital|portaria|retifica|nota t[eé]cnica|instru[cç][aã]o normativa|resolu[cç][aã]o|delibera[cç][aã]o", re.I)
EXCLUI = re.compile(r"medicina|enamed|rede nacional de certificadores|\bRNC\b|"
                    r"interlocutores do enem|chamada p[uú]blica|resultados da chamada|colaboradores|"
                    r"exame nacional do ensino m[eé]dio|\benem\b|\bsaeb\b|celpe-?bras|revalida|encceja", re.I)
RELEV  = re.compile(r"enade|prova nacional docente|\bpnd\b|forma[cç][aã]o geral|"
                    r"licenciatura|docente|agronomia|enfermagem|pedagogia|computa[cç][aã]o", re.I)
# matrizes/diretrizes de componente específico: manter só as dos nossos cursos (as de
# outras licenciaturas/bacharelados — Letras, Dança, Química etc. — são ruído para a SETREM)
MATRIZ = re.compile(r"componentes? espec[ií]ficos?|matriz de refer[eê]ncia|diretrizes de prova", re.I)
# os 7 cursos da SETREM (cada um avaliado no seu ano do ciclo) + Formação Geral (comum)
NOSSOS = re.compile(r"pedagogia|engenharia de computa[cç][aã]o|\bagronomia\b|enfermagem|"
                    r"psicologia|administra[cç][aã]o|\bdireito\b|forma[cç][aã]o geral", re.I)
# indicadores de qualidade: CPC, IGC e IDD (acrescentados a pedido — mapear também quando saírem)
INDIC  = re.compile(r"\bcpc\b|conceito preliminar de curso|\bigc\b|[íi]ndice geral de cursos|"
                    r"\bidd\b|indicador de diferen[cç]a|indicadores? de qualidade", re.I)
MESES = "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro".split()

def incluir(a):
    txt = (a["titulo"] + " " + a.get("ementa", "")).strip()
    if EXCLUI.search(txt):
        return False
    ano = int(a["iso"][:4]) if a["iso"] else None
    if ano is not None and ano <= 2024:
        return False
    if a.get("indic") or INDIC.search(txt):     # página de indicadores, ou texto cita CPC/IGC/IDD: sempre manter (ciclo atual)
        return True
    if ano == 2025:                             # ciclo 2025: só as 2 matrizes de licenciatura ainda vigentes dos nossos (315 Docente, 331 Pedagogia)
        return bool(MATRIZ.search(txt) and re.search(r"pedagogia|forma[cç][aã]o geral docente", txt, re.I))
    if MATRIZ.search(txt):                       # matriz de curso (2026+): só a dos nossos cursos
        return bool(NOSSOS.search(txt))
    return bool(RELEV.search(txt))               # editais, retificações e atos gerais de ENADE/PND (2026+)

def fetch(u):
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    try:
        r = urllib.request.urlopen(req, timeout=60)
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", "replace")
    except Exception as e:
        print("  ! falha ao ler", u[:70], "->", e)
        return ""

def _dmy(d, mo, y):
    return ("%02d/%02d/%d" % (d, mo, y), "%04d-%02d-%02d" % (y, mo, d))

def datas(titulo, datestr=None):
    pub = None
    if datestr:
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", datestr)
        if m:
            pub = _dmy(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    # Em retificação, a data que aparece no título é a do ato RETIFICADO (edital-mãe),
    # não a da retificação em si. Vale a data de PUBLICAÇÃO quando houver.
    if (titulo or "").strip().lower().startswith("retifica") and pub:
        return pub
    m = re.search(r"(\d{1,2}) de (\w+) de (\d{4})", titulo or "")
    if m:
        try:
            return _dmy(int(m.group(1)), MESES.index(m.group(2).lower())+1, int(m.group(3)))
        except Exception:
            pass
    return pub or ("", "")

def chave(titulo):
    t = (titulo or "").lower()
    tm = re.search(r"\b(edital|portaria)\b", t)
    nm = re.search(r"n[ºo°]?\s*([\d.]+)", t)
    am = re.search(r"\b(20\d{2})\b", t)
    if tm and nm and am and not t.strip().startswith("retifica"):
        return "%s-%s-%s" % (tm.group(1), nm.group(1).replace(".", ""), am.group(1))
    return None

def mkato(titulo, link, fonte, ementa="", datestr=None):
    disp, iso = datas(titulo, datestr)
    k = chave(titulo) or re.sub(r"\s+", " ", (titulo or "").lower()).strip()[:90]  # título normalizado p/ deduplicar retificações
    return {"key": k, "d": disp, "iso": iso,
            "titulo": re.sub(r"\s+", " ", titulo).strip()[:200],
            "link": link, "fonte": fonte, "ementa": (ementa or "").strip()[:220]}

def from_inep():
    out, ok, total = [], 0, len(INEP_URLS) + len(INEP_INDIC_URLS)
    for u in INEP_URLS + INEP_INDIC_URLS:
        is_indic = u in INEP_INDIC_URLS
        h = fetch(u)
        if h:
            ok += 1
        for m in re.finditer(r'href="(https?://[^"]*in\.gov\.br/[^"]+)"[^>]*>([^<]{6,220})<', h):
            link = m.group(1).strip().replace("in.gov.br/en/web/dou", "in.gov.br/web/dou")
            titulo = re.sub(r"\s+", " ", m.group(2)).strip()
            if titulo and INCLUI.search(titulo):
                a = mkato(titulo, link, "INEP")
                if is_indic:
                    a["indic"] = True
                if incluir(a):
                    out.append(a)
    return out, ok, total

def from_mec():
    out, ok = [], 0
    for nome, aid in MEC_ASSUNTOS.items():
        for page in range(1, 5):          # páginas de 40 (recentes->antigos), para ao chegar em <ANO_MIN
            raw = fetch(mec_url(aid, page))
            if not raw:
                break
            try:
                ents = json.loads(raw).get("entidades", [])
            except Exception as e:
                print("  ! mecnormas (%s p%d):" % (nome, page), str(e)[:60])
                break
            ok = 1
            parou = False
            for a in ents:
                titulo = a.get("titulo") or ""
                ementa = a.get("ementa") or ""
                disp, iso = datas(titulo, a.get("dataDePublicacaoString"))
                if iso and int(iso[:4]) < ANO_MIN:
                    parou = True
                    continue
                ato = mkato(titulo, "https://mecnormas.mec.gov.br/pesquisa/detalhar/%s" % a.get("id"),
                            "MEC", ementa, a.get("dataDePublicacaoString"))
                if incluir(ato):
                    out.append(ato)
            if parou or len(ents) < 40:
                break
    return out, ok

def load(p, default):
    if os.path.exists(p):
        try:
            return json.load(io.open(p, encoding="utf-8"))
        except Exception:
            return default
    return default

def main():
    inep, ok1, tot1 = from_inep()
    mec, ok2 = from_mec()
    print("Fontes: INEP %d/%d páginas | mecnormas %s" % (ok1, tot1, "ok" if ok2 else "FALHOU"))
    if ok1 == 0 and ok2 == 0:
        print("CHECAGEM PARCIAL: nenhuma fonte respondeu nesta rodada.")
        return

    by = {}
    seen_links = set()
    for a in inep + mec:   # INEP primeiro -> prioriza o link do Diário Oficial na deduplicação
        lk = (a.get("link") or "").strip()
        if (lk and lk in seen_links) or a["key"] in by:   # mesmo ato (mesmo link do DOU, ou mesma key) -> não duplica
            continue
        by[a["key"]] = a
        if lk:
            seen_links.add(lk)
    for a in by.values():                       # corrige datas de retificações conhecidas (pelo link)
        for slug, (dd, ii) in RET_FIX.items():
            if slug in (a.get("link") or ""):
                a["d"], a["iso"] = dd, ii
    cur_auto = sorted(by.values(), key=lambda a: a["iso"] or "0000", reverse=True)

    first = not os.path.exists(ATOS)
    prevkeys = set(a.get("key") for a in load(ATOS, []))

    # Camada fixa (atos_manuais.json): atos verificados à mão — acrescenta os que as fontes
    # automáticas não trazem (ou que poderiam cair) e os mantém SEMPRE, em ordem de data.
    manuais = load(ATOS_MANUAIS, [])
    cur = list(cur_auto)
    have_links = set((a.get("link") or "").strip() for a in cur if (a.get("link") or "").strip())
    have_keys = set(a.get("key") for a in cur)
    nman = 0
    for m in manuais:
        lk = (m.get("link") or "").strip()
        if (lk and lk in have_links) or m.get("key") in have_keys:
            continue
        cur.append(m)
        have_keys.add(m.get("key"))
        if lk:
            have_links.add(lk)
        nman += 1
    if nman:
        cur = sorted(cur, key=lambda a: a.get("iso") or "0000", reverse=True)

    io.open(ATOS, "w", encoding="utf-8").write(json.dumps(cur, ensure_ascii=False, indent=1))
    print("Atos ENADE/PND no total: %d (%d automáticos + %d da camada fixa)" % (len(cur), len(cur_auto), nman))

    if first:
        print("Baseline criado (primeira execução — nada reportado).")
        return

    # Novidades: só o que as FONTES AUTOMÁTICAS trouxeram de novo (a camada fixa não vira "novidade")
    manual_keys = set(m.get("key") for m in manuais)
    novos = [a for a in cur_auto if a["key"] not in prevkeys and a["key"] not in manual_keys]
    if not novos:
        print("Sem novidades nesta semana.")
        return

    auto = load(NOVI_AUTO, [])
    ex = set(x.get("link") for x in auto)
    hoje = datetime.date.today().strftime("%d/%m/%Y")
    add = []
    for a in novos:
        if a["link"] in ex:
            continue
        desc = (a["ementa"] + " ") if a["ementa"] else "Ato detectado automaticamente na legislação do INEP/MEC. "
        add.append({"d": a["d"] or hoje, "t": a["titulo"][:140], "x": desc + "(fonte: %s)" % a["fonte"], "link": a["link"]})
    if add:
        io.open(NOVI_AUTO, "w", encoding="utf-8").write(json.dumps(add + auto, ensure_ascii=False, indent=1))
    print("NOVIDADES RELEVANTES: %d" % len(add))
    for a in add:
        print("  -", a["d"], a["t"])

if __name__ == "__main__":
    main()
