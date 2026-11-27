"""
Valida os resultados salvos pelo rodar_workflow.py. Executa as consultas de referência
no Neo4j e compara cada consulta gerada com a de referência pelos registros (acerto de
execução) e pelo subgrafo percorrido (PSJS). As métricas estão no README desta pasta.

Os registros do gabarito ficam guardados em output/gabarito/registros.jsonl e a PSJS de
cada cenário em <pasta>/<cenario>/psjs.jsonl, e o Neo4j só é usado de novo quando alguma
consulta muda.

Uso:
  python validar_resultados.py                       # todos os cenários de output/
  python validar_resultados.py --pasta resultados1   # os cenários de outra pasta
  python validar_resultados.py qwen_rag claude_rag   # só estes cenários
  python validar_resultados.py --refazer-gabarito    # executa o gabarito de novo

Resultados são salvos em <pasta>/<cenario>/validacao.csv (uma linha por pergunta),
<pasta>/resumo_cenarios.csv e <pasta>/erros_cyver.csv
"""
import argparse
import csv
import json
import os
import re
import sys
from collections import Counter

AVALIACAO_DIR = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.join(AVALIACAO_DIR, "..", "..")
PERGUNTAS_DIR = os.path.join(RAIZ, "perguntas")
OUTPUT_DIR = os.path.join(AVALIACAO_DIR, "output")
GABARITO_JSONL = os.path.join(OUTPUT_DIR, "gabarito", "registros.jsonl")
ESSENCIAIS_JSON = os.path.join(PERGUNTAS_DIR, "colunas_essenciais.json")
TIMEOUT_GABARITO = 300  # s
TIMEOUT_PSJS = 120      # s, para cada consulta reescrita pela PSJS

# colunas de identificação da convenção de saída, opcionais no EX tolerante
IDENTIFICACAO = {"municipio", "distrito", "subdistrito", "bairro", "codigo_setor"}

sys.path.insert(0, os.path.join(RAIZ, "compartilhado"))

from cypherbench.metrics.execution_accuracy import result_eq
from cypherbench.metrics.provenance_subgraph_jaccard_similarity import get_ps_cypher
from neo4j import Query, unit_of_work
from neo4j.exceptions import Neo4jError

from db import get_neo4j_driver

from comparacao_resultados import mesma_ordem, para_tuplas, resultado_tolerante

CAMPOS = [
    "cenario", "consulta", "eixo", "dificuldade", "tipo_operacao", "valida", "executou",
    "erro_execucao", "n_registros", "n_registros_gabarito", "gabarito_ordenado", "ex_estrito",
    "ex_tolerante", "resultado_vazio", "psjs", "gabarito_no_esquema", "tipo_de_erro",
]

# ---------------------------------------------------------------------------
# GABARITO
# ---------------------------------------------------------------------------


def ler_gabarito_cypher():
    """{consulta: Cypher de referência} das 66 perguntas."""
    consultas = {}
    for eixo in ("ed_basica", "saude", "intersetorial"):
        pasta = os.path.join(PERGUNTAS_DIR, eixo, "neo4j-cypher")
        for arq in os.listdir(pasta):
            achou = re.fullmatch(r"pergunta_(\d+)\.cypher", arq)
            if achou:
                with open(os.path.join(pasta, arq), encoding="utf-8") as f:
                    consultas[f"{eixo}/{achou.group(1)}"] = f.read()
    return consultas


def _ler_cache():
    """{consulta: {cypher, registros}} já guardados."""
    cache = {}
    if os.path.exists(GABARITO_JSONL):
        with open(GABARITO_JSONL, encoding="utf-8") as f:
            for linha in f:
                r = json.loads(linha)
                cache[r["consulta"]] = r
    return cache


def _sessao_de_leitura(driver):
    from neo4j import READ_ACCESS
    return driver.session(database=os.getenv("NEO4J_DATABASE", "neo4j"),
                          default_access_mode=READ_ACCESS)


@unit_of_work(timeout=TIMEOUT_GABARITO)
def _ler_registros(tx, cypher):
    """Registros da consulta, numa transação de leitura com timeout."""
    return [r.data() for r in tx.run(cypher)]


def registros_do_gabarito(consultas, gabarito_cypher, refazer):
    """
    Registros das consultas de referência pedidas. Só executa no Neo4j as que não estão no
    cache ou cujo Cypher mudou; a sessão é de leitura.
    """
    cache = _ler_cache()
    faltam = [c for c in consultas if refazer or c not in cache
              or cache[c]["cypher"] != gabarito_cypher[c]]
    if faltam:
        print(f"[Gabarito] Executando {len(faltam)} consultas de referência no Neo4j...")
        driver = get_neo4j_driver()
        with _sessao_de_leitura(driver) as sessao:
            for c in faltam:
                registros = sessao.execute_read(_ler_registros, gabarito_cypher[c])
                # mesmo caminho dos registros gerados, que passam pelo JSON com default=str
                registros = json.loads(json.dumps(registros, ensure_ascii=False, default=str))
                cache[c] = {"consulta": c, "cypher": gabarito_cypher[c], "registros": registros}
                print(f"[Gabarito] {c}: {len(registros)} registros")
        driver.close()
        os.makedirs(os.path.dirname(GABARITO_JSONL), exist_ok=True)
        with open(GABARITO_JSONL, "w", encoding="utf-8") as f:
            for r in sorted(cache.values(), key=lambda r: r["consulta"]):
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"[JSONL] {GABARITO_JSONL}")
    return {c: cache[c]["registros"] for c in consultas}


# ---------------------------------------------------------------------------
# SIMILARIDADE DE SUBGRAFO (PSJS)
# ---------------------------------------------------------------------------


def _psjs(sessao, gabarito, gerada):
    """
    PSJS do CypherBench: a similaridade de Jaccard entre os nós que o MATCH das duas consultas
    percorre no grafo. As consultas são reescritas pelo get_ps_cypher do CypherBench e
    executadas aqui, para devolver None quando a reescrita falha ou estoura o tempo (a função
    pronta do CypherBench devolve 0 nesses casos, o que se confundiria com um erro do modelo).
    """
    gabarito, gerada = sem_comentarios(gabarito), sem_comentarios(gerada)
    if gabarito == gerada:
        return 1.0
    nos = []
    try:
        for consulta in (gabarito, gerada):
            reescrita = get_ps_cypher(consulta, node_element_id_only=True)
            nos.append({r["elemId"] for r in sessao.run(Query(reescrita, timeout=TIMEOUT_PSJS))})
    except Neo4jError:
        return None
    uniao = nos[0] | nos[1]
    return len(nos[0] & nos[1]) / len(uniao) if uniao else 0.0


def psjs_do_cenario(pasta, cenario, detalhes, gabarito_cypher):
    """
    {consulta: PSJS ou None}. Uma consulta que não passou no CyVer conta 0, como no
    CypherBench. Os valores ficam em <pasta>/<cenario>/psjs.jsonl, e só as consultas novas ou
    alteradas vão para o Neo4j.
    """
    caminho = os.path.join(pasta, cenario, "psjs.jsonl")
    cache = {}
    if os.path.exists(caminho):
        with open(caminho, encoding="utf-8") as f:
            cache = {r["consulta"]: r for r in map(json.loads, f)}

    valores, faltam = {}, []
    for d in detalhes:
        c = d["consulta"]
        guardado = cache.get(c)
        if not d["valida"]:
            valores[c] = 0.0
        elif (guardado and guardado["cypher"] == d["cypher_final"]
              and guardado["gabarito"] == gabarito_cypher[c]):
            valores[c] = guardado["psjs"]
        else:
            faltam.append(d)

    if faltam:
        print(f"[PSJS] {cenario}: calculando {len(faltam)} consultas no Neo4j...")
        driver = get_neo4j_driver()
        with _sessao_de_leitura(driver) as sessao:
            for d in faltam:
                c = d["consulta"]
                valores[c] = _psjs(sessao, gabarito_cypher[c], d["cypher_final"])
                cache[c] = {"consulta": c, "cypher": d["cypher_final"],
                            "gabarito": gabarito_cypher[c], "psjs": valores[c]}
        driver.close()
        with open(caminho, "w", encoding="utf-8") as f:
            for r in sorted(cache.values(), key=lambda r: r["consulta"]):
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"[JSONL] {caminho}")
    return valores


# ---------------------------------------------------------------------------
# COMPARAÇÃO DE UMA PERGUNTA
# ---------------------------------------------------------------------------


def sem_comentarios(cypher):
    """A consulta numa linha só, sem os comentários (// ...) e sem o ';' final."""
    linhas = (linha.split("//")[0] for linha in cypher.splitlines())
    return " ".join(" ".join(linhas).split()).rstrip(";").strip()


def primeira_chave_de_ordenacao(cypher):
    """
    Coluna da primeira chave do ORDER BY final (o que vem depois do último RETURN), ou None
    se a consulta não ordena o resultado. Um ORDER BY dentro de um CALL { }, antes do RETURN
    final, não conta.
    """
    consulta = sem_comentarios(cypher)
    retornos = list(re.finditer(r"\breturn\b", consulta, re.I))
    if not retornos:
        return None
    achou = re.search(r"\border\s+by\s+(\w+)", consulta[retornos[-1].end():], re.I)
    return achou.group(1) if achou else None


def eh_identificacao(coluna):
    """Se a coluna do gabarito é de identificação (município, distrito, setor, equipamento)."""
    return coluna in IDENTIFICACAO or coluna.startswith(("id_", "nome_"))


def comparar_registros(registros_gabarito, registros_gerados, chave, essenciais=None):
    """
    (EX estrito, EX tolerante) dos registros gerados contra os do gabarito.
    chave é a coluna da primeira chave do ORDER BY do gabarito, ou None se ele não ordena;
    essenciais, as colunas que a pergunta pede além das de identificação (None: todas).
    """
    colunas = list(registros_gabarito[0]) if registros_gabarito else []
    gabarito = para_tuplas(registros_gabarito)
    gerado = para_tuplas(registros_gerados)
    # a ordem só conta pela primeira chave do ORDER BY do gabarito
    na_ordem = chave is None or not colunas or mesma_ordem(gabarito, gerado,
                                                           colunas.index(chave))
    estrito = na_ordem and result_eq(gabarito, gerado, order_matters=False)

    # no tolerante, as colunas de apoio saem do gabarito (a consulta gerada pode tê-las,
    # como qualquer coluna a mais), e as de identificação ficam opcionais
    mantidas = [i for i, c in enumerate(colunas)
                if essenciais is None or eh_identificacao(c) or c in essenciais]
    gabarito_tolerante = [tuple(linha[i] for i in mantidas) for linha in gabarito]
    opcionais = [j for j, i in enumerate(mantidas) if eh_identificacao(colunas[i])]
    tolerante = estrito or (na_ordem and resultado_tolerante(gabarito_tolerante, gerado,
                                                             opcionais))
    return estrito, tolerante


def gabarito_no_esquema(detalhe):
    """
    Se as propriedades do gabarito estavam no esquema que o modelo viu ao escrever a consulta
    final: o do schema_retriever, se ela veio depois do fallback, ou o da Camada A.
    """
    tentativas = detalhe.get("tentativas") or []
    if tentativas and tentativas[-1]["depois_do_fallback"]:
        return detalhe["gabarito_recuperado_fallback"] is True
    return detalhe["gabarito_recuperado"]


def tipo_de_erro(ex, no_esquema):
    """acerto, formulação (as propriedades estavam no esquema) ou recuperação (faltou uma)."""
    if ex:
        return "acerto"
    if no_esquema:
        return "formulacao"
    return "recuperacao"


def ler_essenciais():
    """{consulta: colunas que a pergunta pede, além das de identificação}."""
    with open(ESSENCIAIS_JSON, encoding="utf-8") as f:
        return json.load(f)["colunas"]


def validar_pergunta(detalhe, gabarito_cypher, registros_gabarito, essenciais, psjs):
    """Linha do validacao.csv de uma pergunta."""
    valida = detalhe["valida"]
    erro_execucao = detalhe.get("erro_execucao") or ""
    executou = valida and not erro_execucao and detalhe.get("registros") is not None
    chave = primeira_chave_de_ordenacao(gabarito_cypher)
    ordenado = chave is not None

    ex_estrito = ex_tolerante = False
    vazio = False
    if executou:
        ex_estrito, ex_tolerante = comparar_registros(
            registros_gabarito, detalhe["registros"], chave, essenciais)
        vazio = not detalhe["registros"] and bool(registros_gabarito)

    no_esquema = gabarito_no_esquema(detalhe)
    linha = {
        "cenario": detalhe["cenario"],
        "consulta": detalhe["consulta"],
        "eixo": detalhe["eixo"],
        "dificuldade": detalhe["dificuldade"],
        "tipo_operacao": detalhe["tipo_operacao"],
        "valida": valida,
        "executou": executou,
        "erro_execucao": erro_execucao,
        "n_registros": len(detalhe["registros"]) if detalhe.get("registros") is not None else "",
        "n_registros_gabarito": len(registros_gabarito),
        "gabarito_ordenado": ordenado,
        "ex_estrito": ex_estrito,
        "ex_tolerante": ex_tolerante,
        "resultado_vazio": vazio,
        # vazio quando a PSJS não pôde ser calculada (erro ou timeout na consulta reescrita)
        "psjs": "" if psjs is None else round(psjs, 4),
        "gabarito_no_esquema": no_esquema,
        # só as que erram também no tolerante entram na análise de erros
        "tipo_de_erro": tipo_de_erro(ex_tolerante, no_esquema),
    }
    return linha


# ---------------------------------------------------------------------------
# RESUMO
# ---------------------------------------------------------------------------


def _proporcao(linhas, campo):
    if not linhas:
        return ""
    return round(sum(1 for x in linhas if x[campo] is True) / len(linhas), 4)


def _media(linhas, campo):
    valores = [float(x[campo]) for x in linhas if x.get(campo) not in (None, "")]
    return round(sum(valores) / len(valores), 2) if valores else ""


def _soma(linhas, campo):
    valores = [float(x[campo]) for x in linhas if x.get(campo) not in (None, "")]
    return round(sum(valores), 4) if valores else ""


def resumir(cenario, recorte, valor, validacao, execucao):
    """Uma linha do resumo: as métricas de um recorte das perguntas de um cenário."""
    validas = [x for x in validacao if x["valida"]]
    erradas = [x for x in validacao if not x["ex_tolerante"]]
    return {
        "cenario": cenario,
        "recorte": recorte,
        "valor": valor,
        "n": len(validacao),
        "ex_estrito": _proporcao(validacao, "ex_estrito"),
        "ex_tolerante": _proporcao(validacao, "ex_tolerante"),
        # média só das perguntas em que a PSJS pôde ser calculada
        "psjs_media": _media(validacao, "psjs"),
        "psjs_nao_calculada": sum(1 for x in validacao if x["psjs"] == ""),
        "validas_cyver": _proporcao(validacao, "valida"),
        "executou_sem_erro": _proporcao(validacao, "executou"),
        # entre as válidas, as que deram erro ao executar no Neo4j
        "erro_execucao_entre_validas": round(
            sum(1 for x in validas if x["erro_execucao"]) / len(validas), 4) if validas else "",
        "resultado_vazio": _proporcao(validacao, "resultado_vazio"),
        "correcoes_media": _media(execucao, "correcoes"),
        "fallback": _proporcao(execucao, "fallback"),
        "bloqueio_repeticao": _proporcao(execucao, "bloqueio_repeticao"),
        "limpeza_bloco": round(
            sum(1 for x in execucao if int(x["limpeza_bloco"]) > 0) / len(execucao), 4),
        "gabarito_no_esquema": _proporcao(validacao, "gabarito_no_esquema"),
        "erros_formulacao": sum(1 for x in erradas if x["tipo_de_erro"] == "formulacao"),
        "erros_recuperacao": sum(1 for x in erradas if x["tipo_de_erro"] == "recuperacao"),
        "segundos_media": _media(execucao, "segundos"),
        "tokens_entrada_media": _media(execucao, "tokens_entrada"),
        "tokens_saida_media": _media(execucao, "tokens_saida"),
        "custo_total_usd": _soma(execucao, "custo_usd"),
    }


def recortes(validacao):
    """[(recorte, valor, consultas)]: geral, cada dificuldade e cada tipo de operação."""
    lista = [("geral", "todas", [x["consulta"] for x in validacao])]
    for campo in ("dificuldade", "tipo_operacao"):
        for valor in sorted({x[campo] for x in validacao}):
            lista.append((campo, valor, [x["consulta"] for x in validacao if x[campo] == valor]))
    return lista


def contar_erros_cyver(cenario, detalhes):
    """[{cenario, codigo, ocorrencias, perguntas}] dos erros do CyVer em todas as tentativas."""
    ocorrencias = Counter()
    perguntas = Counter()
    for d in detalhes:
        codigos = set()
        for t in d["tentativas"]:
            for erro in t["erros"] or []:
                codigo = erro.split(":", 1)[0].strip()
                ocorrencias[codigo] += 1
                codigos.add(codigo)
        perguntas.update(codigos)
    return [{"cenario": cenario, "codigo": codigo, "ocorrencias": n,
             "perguntas": perguntas[codigo]} for codigo, n in ocorrencias.most_common()]


# ---------------------------------------------------------------------------
# EXECUÇÃO
# ---------------------------------------------------------------------------


def salvar_csv(caminho, linhas, campos=None):
    with open(caminho, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos or list(linhas[0]))
        w.writeheader()
        w.writerows(linhas)
    print(f"[CSV] {caminho}")


def ler_detalhes(pasta, cenario):
    """Registros do detalhes.jsonl do cenário, o último de cada consulta."""
    detalhes = {}
    with open(os.path.join(pasta, cenario, "detalhes.jsonl"), encoding="utf-8") as f:
        for linha in f:
            d = json.loads(linha)
            detalhes[d["consulta"]] = d
    return list(detalhes.values())


def cenarios_salvos(pasta):
    """Subpastas de pasta com o detalhes.jsonl do rodar_workflow.py."""
    if not os.path.isdir(pasta):
        return []
    return sorted(c for c in os.listdir(pasta)
                  if os.path.exists(os.path.join(pasta, c, "detalhes.jsonl")))


def validar_cenario(pasta, cenario, detalhes, gabarito_cypher, gabarito, essenciais):
    """Valida as perguntas de um cenário; devolve (linhas do resumo, erros do CyVer)."""
    psjs = psjs_do_cenario(pasta, cenario, detalhes, gabarito_cypher)
    validacao = [validar_pergunta(d, gabarito_cypher[d["consulta"]], gabarito[d["consulta"]],
                                  essenciais[d["consulta"]], psjs[d["consulta"]])
                 for d in detalhes]
    salvar_csv(os.path.join(pasta, cenario, "validacao.csv"), validacao, CAMPOS)

    por_consulta = {d["consulta"]: d for d in detalhes}
    resumo = []
    for recorte, valor, escolhidas in recortes(validacao):
        v = [x for x in validacao if x["consulta"] in escolhidas]
        e = [por_consulta[c] for c in escolhidas]
        resumo.append(resumir(cenario, recorte, valor, v, e))

    geral = resumo[0]
    print(f"[OK] {cenario}: n={geral['n']}, EX estrito={geral['ex_estrito']}, "
          f"tolerante={geral['ex_tolerante']}, PSJS={geral['psjs_media']}, "
          f"válidas={geral['validas_cyver']}")
    return resumo, contar_erros_cyver(cenario, detalhes)


def main():
    parser = argparse.ArgumentParser(description="Valida os resultados salvos dos cenários.")
    parser.add_argument("cenarios", nargs="*", help="cenários (pastas de output/); padrão: todos")
    parser.add_argument("--pasta", default="output",
                        help="pasta dos cenários, dentro de testes/avaliacao/ (padrão: output)")
    parser.add_argument("--refazer-gabarito", action="store_true",
                        help="executa de novo todas as consultas de referência")
    args = parser.parse_args()
    pasta = os.path.join(AVALIACAO_DIR, args.pasta)

    print("=" * 60)
    print("VALIDAÇÃO: resultados do workflow contra o gabarito")
    print("=" * 60)
    cenarios = args.cenarios or cenarios_salvos(pasta)
    if not cenarios:
        sys.exit(f"[ERRO] Nenhum cenário em {args.pasta}/ (rode antes o rodar_workflow.py)")

    gabarito_cypher = ler_gabarito_cypher()
    detalhes = {c: ler_detalhes(pasta, c) for c in cenarios}
    consultas = sorted({d["consulta"] for lista in detalhes.values() for d in lista})
    gabarito = registros_do_gabarito(consultas, gabarito_cypher, args.refazer_gabarito)
    essenciais = ler_essenciais()
    resumo, erros = [], []
    for cenario in cenarios:
        r, e = validar_cenario(pasta, cenario, detalhes[cenario], gabarito_cypher, gabarito,
                               essenciais)
        resumo += r
        erros += e
    salvar_csv(os.path.join(pasta, "resumo_cenarios.csv"), resumo)
    if erros:
        salvar_csv(os.path.join(pasta, "erros_cyver.csv"), erros)
    print("\n[OK] Validação concluída!")


if __name__ == "__main__":
    main()
