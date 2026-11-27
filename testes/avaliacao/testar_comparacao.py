"""
Testes rápidos, com casos sintéticos, das comparações do validar_resultados.py: EX
estrito, EX tolerante e regra da ordem. Não precisa do Neo4j nem de nenhum modelo.

Uso:
  python testar_comparacao.py
"""
import sys

from validar_resultados import comparar_registros, primeira_chave_de_ordenacao

# ---------------------------------------------------------------------------
# EX
# ---------------------------------------------------------------------------

GABARITO = [{"municipio": "Campinas", "total": 10}, {"municipio": "Santos", "total": 7},
            {"municipio": "Sorocaba", "total": 7}]

# com duas colunas de identificação, para o EX tolerante
GABARITO_SETORES = [{"municipio": "Campinas", "codigo_setor": "1", "pop": 30},
                    {"municipio": "Campinas", "codigo_setor": "2", "pop": 20},
                    {"municipio": "Santos", "codigo_setor": "3", "pop": 10}]


# com uma coluna de apoio (pop_total), que a pergunta não pede: só a taxa é essencial
GABARITO_APOIO = [{"municipio": "Campinas", "pop_total": 1000, "taxa": 2.5},
                  {"municipio": "Santos", "pop_total": 400, "taxa": 1.0}]


def casos_ex():
    """
    [(descrição, gabarito, gerado, chave do ORDER BY, colunas essenciais, estrito esperado,
    tolerante esperado)]. Com as colunas essenciais em None, todas são essenciais.
    """
    g, s, a = GABARITO, GABARITO_SETORES, GABARITO_APOIO
    trocadas = [{"n": r["total"], "cidade": r["municipio"]} for r in g]
    a_mais = [dict(r, uf="SP") for r in g]
    invertida = list(reversed(g))
    empate_trocado = [g[0], g[2], g[1]]
    duplicada = [g[0], g[1], g[1]]
    return [
        ("igual", g, g, None, None, True, True),
        ("colunas trocadas e renomeadas", g, trocadas, None, None, True, True),
        ("colunas trocadas, com ORDER BY", g, trocadas, "total", None, True, True),
        ("coluna a mais", g, a_mais, None, None, False, True),
        ("coluna a mais, ordem diferente, com ORDER BY", g, list(reversed(a_mais)), "total",
         None, False, False),
        ("ordem diferente, sem ORDER BY", g, invertida, None, None, True, True),
        ("ordem diferente, com ORDER BY", g, invertida, "total", None, False, False),
        ("empate na chave em outra ordem, com ORDER BY", g, empate_trocado, "total", None,
         True, True),
        ("multiconjunto diferente (linha repetida)", g, duplicada, None, None, False, False),
        ("float e int: 10.0 e 7.004", g, [{"m": "Campinas", "t": 10.0},
                                          {"m": "Santos", "t": 7.004},
                                          {"m": "Sorocaba", "t": 7}], None, None, True, True),
        ("meio para cima: 1.075 e 1.08", [{"r": 1.08}], [{"r": 1.075}],
         None, None, True, True),
        ("nulo e 0", [{"m": "Santos", "t": 0}], [{"m": "Santos", "t": None}], None, None,
         True, True),
        ("gabarito com 1 casa: 1.2 e 1.234", [{"d": 1.2}, {"d": 3.5}],
         [{"d": 1.234}, {"d": 3.46}], None, None, True, True),
        ("gabarito com 1 casa, valor diferente", [{"d": 1.2}, {"d": 3.5}],
         [{"d": 1.234}, {"d": 3.6}], None, None, False, False),
        ("valor diferente", g, [{"m": "Campinas", "t": 11}, {"m": "Santos", "t": 7},
                                {"m": "Sorocaba", "t": 7}], None, None, False, False),
        ("vazio, com gabarito não vazio", g, [], None, None, False, False),
        ("só a coluna de identificação", g, [{"m": r["municipio"]} for r in g], None, None,
         False, False),
        ("sem nenhuma coluna de identificação", g, [{"t": r["total"]} for r in g], None,
         None, False, False),
        ("sem o município, com o setor", s, [{"setor": r["codigo_setor"], "p": r["pop"]}
                                            for r in s], None, None, False, True),
        ("sem o setor, com o município e uma coluna a mais", s,
         [{"mun": r["municipio"], "p": r["pop"], "uf": "SP"} for r in s], None, None, False,
         True),
        ("sem o setor, com valor diferente", s, [{"mun": r["municipio"], "p": 1} for r in s],
         None, None, False, False),
        ("sem a coluna de apoio", a, [{"m": r["municipio"], "t": r["taxa"]} for r in a], None,
         ["taxa"], False, True),
        ("com a coluna de apoio", a, a, None, ["taxa"], True, True),
        ("sem a coluna essencial", a, [{"m": r["municipio"], "p": r["pop_total"]} for r in a],
         None, ["taxa"], False, False),
        ("sem a de apoio, com valor diferente", a, [{"m": r["municipio"], "t": 9} for r in a],
         None, ["taxa"], False, False),
    ]


def testar_ex():
    falhas = 0
    for caso in casos_ex():
        descricao, gabarito, gerado, chave, essenciais, estrito_esperado, tolerante_esperado = caso
        estrito, tolerante = comparar_registros(gabarito, gerado, chave, essenciais)
        ok = estrito == estrito_esperado and tolerante == tolerante_esperado
        falhas += not ok
        print(f"  [{'OK' if ok else 'FALHOU'}] {descricao}: estrito={estrito}, "
              f"tolerante={tolerante}")

    # quatro colunas permutadas (o test-suite poda as permutações com mais de 3 colunas)
    largo = [{"a": i, "b": i * 2, "c": f"x{i}", "d": i % 2 == 0} for i in range(30)]
    permutado = [{"d": r["d"], "c": r["c"], "a": r["a"], "b": r["b"]} for r in largo]
    ok = comparar_registros(largo, permutado, "a")[0]
    falhas += not ok
    print(f"  [{'OK' if ok else 'FALHOU'}] quatro colunas permutadas: estrito={ok}")

    ok = comparar_registros([], [], None)[0]
    falhas += not ok
    print(f"  [{'OK' if ok else 'FALHOU'}] os dois vazios: estrito={ok}")
    return falhas


# ---------------------------------------------------------------------------
# REGRA DA ORDEM
# ---------------------------------------------------------------------------


def testar_chave_de_ordenacao():
    casos = [
        ("ORDER BY final",
         "MATCH (m) RETURN m.nm AS nome, count(*) AS total\nORDER BY total DESC LIMIT 5", "total"),
        ("ORDER BY num comentário", "MATCH (n) // ORDER BY x\nRETURN n", None),
        ("ORDER BY dentro de CALL",
         "CALL (n) { MATCH (m) RETURN m ORDER BY m.x LIMIT 1 }\nRETURN n, m", None),
    ]
    falhas = 0
    for descricao, cypher, esperada in casos:
        chave = primeira_chave_de_ordenacao(cypher)
        ok = chave == esperada
        falhas += not ok
        print(f"  [{'OK' if ok else 'FALHOU'}] {descricao}: chave={chave}")
    return falhas


# ---------------------------------------------------------------------------
# EXECUÇÃO
# ---------------------------------------------------------------------------


def main():
    print("=" * 60)
    print("TESTE RÁPIDO: comparações da validação")
    print("=" * 60)
    print("\nEX estrito e tolerante:")
    falhas = testar_ex()
    print("\nPrimeira chave do ORDER BY:")
    falhas += testar_chave_de_ordenacao()
    print(f"\n{'[OK] tudo certo' if not falhas else f'[ERRO] {falhas} caso(s) falharam'}")
    sys.exit(1 if falhas else 0)


if __name__ == "__main__":
    main()
