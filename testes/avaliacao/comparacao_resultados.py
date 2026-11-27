"""
Comparação dos registros da consulta gerada com os da consulta de referência
(acerto de execução, EX), usada pelo validar_resultados.py.

A comparação básica vem do CypherBench (Feng et al., 2024), que adapta ao Neo4j o código
do test-suite-sql-eval (Zhong, Yu e Klein, 2020): o to_tuples, usado aqui, e o result_eq,
usado no validar_resultados.py. Aqui ficam só as regras deste trabalho: a normalização dos
valores, o EX tolerante e a regra da ordem pela primeira chave do ORDER BY.
"""
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations, product

from cypherbench.metrics.execution_accuracy import to_tuples

# casas decimais dos números na comparação
CASAS_DECIMAIS = 2

# limite de combinações de colunas testadas na versão tolerante
MAX_COMBINACOES = 200_000

# ---------------------------------------------------------------------------
# NORMALIZAÇÃO DOS VALORES
# ---------------------------------------------------------------------------


def _chave_de_ordenacao(valor):
    """Ordena valores de tipos diferentes (ex.: texto e número) sem erro."""
    return (type(valor).__name__, str(valor))


def _arredondar(numero, casas):
    """
    Arredonda com o meio para cima, como o round do Neo4j.
    """
    casa = Decimal(1).scaleb(-casas)
    arredondado = Decimal(repr(float(numero))).quantize(casa, rounding=ROUND_HALF_UP)
    # o + 0.0 deixa -0.0 e 0.0 iguais
    return float(arredondado) + 0.0


def normalizar(valor, casas=CASAS_DECIMAIS):
    """
    Valor comparável e hashable: nulo vira 0, bool fica bool, int e float viram float
    arredondado, listas viram tuplas ordenadas e dicionários (nós e mapas) viram tuplas de
    pares ordenados.
    """
    # o gabarito usa coalesce(..., 0) e as consultas geradas muitas vezes não
    if valor is None:
        return 0.0
    if isinstance(valor, (bool, str)):
        return valor
    if isinstance(valor, (int, float)):
        return _arredondar(valor, casas)
    if isinstance(valor, (list, tuple, set)):
        itens = [normalizar(v, casas) for v in valor]
        return tuple(sorted(itens, key=_chave_de_ordenacao))
    if isinstance(valor, dict):
        pares = [(str(k), normalizar(v, casas)) for k, v in valor.items()]
        return tuple(sorted(pares, key=_chave_de_ordenacao))
    return str(valor)


def casas_do_gabarito(registros):
    """
    Casas decimais da comparação: CASAS_DECIMAIS, ou menos, se o gabarito arredonda com
    menos (ex.: saude/26, com round(distancia, 1), e a consulta gerada sem arredondar).
    Em cada coluna com números não inteiros, vale o valor com mais casas.
    """
    if not registros:
        return CASAS_DECIMAIS
    casas = CASAS_DECIMAIS
    for coluna in registros[0]:
        decimais = [r[coluna] for r in registros
                    if isinstance(r[coluna], float) and not r[coluna].is_integer()]
        if decimais:
            casas_da_coluna = max(-Decimal(repr(v)).as_tuple().exponent for v in decimais)
            casas = min(casas, casas_da_coluna)
    return casas


def para_tuplas(registros, casas=CASAS_DECIMAIS):
    """Registros [{coluna: valor}] em tuplas de valores normalizados, na ordem das colunas."""
    if not registros:
        return []
    return to_tuples([{k: normalizar(v, casas) for k, v in r.items()} for r in registros])


# ---------------------------------------------------------------------------
# VERSÃO TOLERANTE
# ---------------------------------------------------------------------------


def resultado_contido(gabarito, gerado):
    """
    Se as colunas do gabarito, casadas pelos valores, estão no resultado gerado, que pode ter
    colunas a mais. O número de linhas tem de ser o mesmo, e as linhas projetadas são
    comparadas como multiconjunto (a ordem é conferida à parte, pelo mesma_ordem). Depois de
    MAX_COMBINACOES combinações de colunas sem acerto, desiste e devolve False.
    """
    if not gabarito and not gerado:
        return True
    if len(gabarito) != len(gerado):
        return False
    n_gabarito, n_gerado = len(gabarito[0]), len(gerado[0])
    if n_gerado < n_gabarito:
        return False

    # coluna j do gerado só pode fazer o papel da coluna i do gabarito se tiver os mesmos
    # valores (condição necessária, já que as linhas projetadas têm de ser iguais)
    valores_gabarito = [{linha[i] for linha in gabarito} for i in range(n_gabarito)]
    valores_gerado = [{linha[j] for linha in gerado} for j in range(n_gerado)]
    candidatas = []
    for i in range(n_gabarito):
        colunas = [j for j in range(n_gerado) if valores_gerado[j] == valores_gabarito[i]]
        if not colunas:
            return False
        candidatas.append(colunas)

    contagem_gabarito = Counter(gabarito)
    for n, escolha in enumerate(product(*candidatas)):
        if n == MAX_COMBINACOES:
            break
        if len(set(escolha)) != len(escolha):
            continue
        projetado = [tuple(linha[j] for j in escolha) for linha in gerado]
        if Counter(projetado) == contagem_gabarito:
            return True
    return False


def resultado_tolerante(gabarito, gerado, opcionais):
    """
    EX tolerante: como o resultado_contido, mas as colunas de identificação do gabarito (os
    índices em opcionais) podem faltar no resultado gerado, desde que ao menos uma delas fique.
    Testa primeiro com todas as colunas de identificação e depois com cada vez menos.
    """
    if not gabarito or not opcionais:
        return resultado_contido(gabarito, gerado)
    obrigatorias = [i for i in range(len(gabarito[0])) if i not in opcionais]
    for n in range(len(opcionais), 0, -1):
        for mantidas in combinations(opcionais, n):
            colunas = sorted(obrigatorias + list(mantidas))
            projetado = [tuple(linha[i] for i in colunas) for linha in gabarito]
            if resultado_contido(projetado, gerado):
                return True
    return False


# ---------------------------------------------------------------------------
# REGRA DA ORDEM
# ---------------------------------------------------------------------------


def mesma_ordem(gabarito, gerado, coluna):
    """
    Se os valores da primeira chave de ordenação do gabarito (a coluna de índice coluna)
    aparecem na mesma sequência em alguma coluna do resultado gerado. As linhas empatadas
    nessa chave podem vir em qualquer ordem.
    """
    if not gabarito or not gerado:
        return len(gabarito) == len(gerado)
    sequencia = [linha[coluna] for linha in gabarito]
    return any([linha[j] for linha in gerado] == sequencia for j in range(len(gerado[0])))
